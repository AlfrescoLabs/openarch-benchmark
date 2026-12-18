"""Search speed under load, and the resources of the deployment.

For each search path and each number of concurrent users, every worker searches without pause for a fixed time,
taking searches in turn from that path's list (every golden question, users who may read a right document), in a
seeded shuffled order, so the mix does not depend on the corpus size. The workers run in several client processes
(THREADS_PER_PROCESS each), so the client does not limit the rate. The run reports throughput and latency per
path and level, checks every result against the oracle (a leak fails the run), and samples CPU and memory of each
container. The index sizes come at the end: OpenSearch from its _cat API, MongoDB from dbStats.
"""

import json
import multiprocessing
import random
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

from .deploy import PROJECT
from .embed import Vectors
from .engine import REFUSED, Client, EngineError
from .oracle import Oracle, _rows
from .search import PRIVATE_PATHS, Searcher, percentiles

LEVELS = (1, 8, 32)
# One Python process drives at most this many concurrent searches. With more threads, one process is held by its
# own interpreter lock (a vector search response is about 1 MB of JSON) and measures itself, not the engine.
THREADS_PER_PROCESS = 4


def _size(text: str) -> float:
    """Bytes from a docker stats size such as '1.2GiB' or '512MiB'."""
    units = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "kB": 1e3, "MB": 1e6, "GB": 1e9}
    for u in sorted(units, key=len, reverse=True):
        if text.endswith(u):
            return float(text[: -len(u)]) * units[u]
    return float(text)


class Sampler:
    """Samples `docker stats` of the deployment every `every` seconds in a thread."""

    def __init__(self, every: float = 5.0):
        self.every, self.samples, self._stop = every, [], threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self._stop.is_set():
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}"], capture_output=True,
                                 text=True)
            t = time.time()
            for line in out.stdout.splitlines():
                s = json.loads(line)
                if s["Name"].startswith(f"{PROJECT}-") and "-init" not in s["Name"]:
                    self.samples.append({"t": t, "name": s["Name"].removeprefix(f"{PROJECT}-").rsplit("-", 1)[0],
                                         "cpu": float(s["CPUPerc"].rstrip("%")),
                                         "mem": _size(s["MemUsage"].split("/")[0].strip())})
            self._stop.wait(self.every)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()

    def summary(self, since: float = 0.0) -> dict:
        return summarize([s for s in self.samples if s["t"] >= since])


def summarize(samples: list[dict]) -> dict:
    out = {}
    for name in sorted({s["name"] for s in samples}):
        rows = [s for s in samples if s["name"] == name]
        out[name] = {"cpu_avg_pct": round(sum(r["cpu"] for r in rows) / len(rows), 1),
                     "cpu_max_pct": round(max(r["cpu"] for r in rows), 1),
                     "mem_max_mb": round(max(r["mem"] for r in rows) / 2**20)}
    return out


def index_sizes(opensearch: str = "http://127.0.0.1:9200") -> dict:
    with urllib.request.urlopen(opensearch + "/_cat/indices?format=json&bytes=b", timeout=60) as resp:
        indices = json.load(resp)
    mongo = subprocess.run(["docker", "exec", f"{PROJECT}-mongodb-1", "mongosh", "--quiet", "openarch", "--eval",
                            "JSON.stringify(db.stats())"], capture_output=True, text=True)
    stats = json.loads(mongo.stdout) if mongo.returncode == 0 else {}
    return {
        "opensearch": {i["index"]: {"docs": int(i["docs.count"] or 0), "bytes": int(i["store.size"] or 0)}
                       for i in indices if not i["index"].startswith(".")},
        "mongodb": {"data_bytes": stats.get("dataSize"), "storage_bytes": stats.get("storageSize"),
                    "index_bytes": stats.get("indexSize"), "objects": stats.get("objects")},
    }


def _split(level: int) -> list[int]:
    """Threads per client process for one level: at most THREADS_PER_PROCESS each, spread evenly."""
    procs = -(-level // THREADS_PER_PROCESS)
    return [level // procs + (1 if k < level % procs else 0) for k in range(procs)]


_child: dict = {}


def _init_child(data: str, run: str, base: str, user_password: str) -> None:
    _child.update(searcher=Searcher(Path(data), Path(run), base), qvec=Vectors(Path(data)).question_vectors(),
                  base=base, password=user_password)


def _warm(_: int) -> bool:
    time.sleep(0.5)
    return True


def _drive(path: str, items: list, threads: int, start_at: float, end_at: float) -> list:
    """One client process: `threads` workers search without pause from start_at to end_at (wall clock), taking
    items in turn. Returns (ms, user, documents) per search; the parent checks the documents against the oracle."""
    searcher, qvec = _child["searcher"], _child["qvec"]
    lock, results, nxt = threading.Lock(), [], [0]

    def worker():
        clients: dict[str, Client] = {}
        while time.time() < end_at:
            with lock:
                q, user = items[nxt[0] % len(items)]
                nxt[0] += 1
            client = clients.setdefault(user, Client(_child["base"], user, _child["password"], retry_refused=False))
            t = time.monotonic()
            try:
                if path == "hxql_title":
                    docs = searcher.hxql_title(client, q["query"])
                else:
                    docs = searcher.vector(client, qvec[q["id"]], q["question"] if path == "hybrid" else None)
            except EngineError as e:
                if e.status not in REFUSED:
                    raise
                docs = None  # refused: counted by the parent, not part of the latency
            ms = (time.monotonic() - t) * 1000
            with lock:
                results.append((ms, user, docs))

    time.sleep(max(0.0, start_at - time.time()))
    with ThreadPoolExecutor(threads) as pool:
        for f in [pool.submit(worker) for _ in range(threads)]:
            f.result()
    return results


def measure(data: Path, run: Path, base: str, user_password: str, seconds: int = 20,
            levels: tuple[int, ...] = LEVELS, out: str = "speed.json", seed: int = 1) -> dict:
    data, run = Path(data), Path(run)
    oracle = Oracle(data)
    tasks: dict[str, list] = {"hxql_title": [], "vector": [], "hybrid": []}
    for q in _rows(data / "golden/title_questions.jsonl"):
        tasks["hxql_title"] += [(q, u) for u in q["users_with_access"]]
    for q in _rows(data / "golden/questions.jsonl"):
        for path in ("vector", "hybrid"):
            tasks[path] += [(q, u) for u in q["users_with_access"]]
    for path, items in tasks.items():
        random.Random(f"{seed}:{path}").shuffle(items)

    procs = len(_split(max(levels)))
    report = {"seconds_per_run": seconds, "threads_per_process": THREADS_PER_PROCESS, "paths": {}, "leaks": [],
              "refused": 0}
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(procs, mp_context=ctx, initializer=_init_child,
                             initargs=(str(data), str(run), base, user_password)) as clients, Sampler() as sampler:
        # Start and load every client process before the first measured level.
        list(clients.map(_warm, range(procs)))
        for path, items in tasks.items():
            report["paths"][path] = {"private": path in PRIVATE_PATHS, "levels": {}}
            for level in levels:
                split = _split(level)
                start_at = time.time() + 1.0
                end_at = start_at + seconds
                # Process k takes every len(split)-th item from k, so together they walk the shuffled list in turn.
                futures = [clients.submit(_drive, path, items[k::len(split)], n, start_at, end_at)
                           for k, n in enumerate(split)]
                rows = [r for f in futures for r in f.result()]
                elapsed = max(seconds, time.time() - start_at)
                refused = sum(1 for r in rows if r[2] is None)
                rows = [r for r in rows if r[2] is not None]
                report["refused"] += refused
                for _, user, docs in rows:
                    report["leaks"] += [{"level": level, "path": path, "user": user, "doc": d}
                                        for d in docs if d is not None and not oracle.may_read(user, d)]
                ms = [r[0] for r in rows]
                report["paths"][path]["levels"][str(level)] = {
                    "searches": len(ms), "per_s": round(len(ms) / elapsed, 1), "client_processes": len(split),
                    "refused": refused,
                    **percentiles(ms), "resources": sampler.summary(since=start_at),
                }
    report["index_sizes"] = index_sizes()
    # A refused search is an error of the system under test, not a slow answer: it fails the run like a leak.
    report["result"] = "FAIL" if report["leaks"] or report["refused"] else "PASS"
    (run / out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report
