"""Search speed under load, and the resources of the deployment.

For each search path and each number of concurrent users, every worker searches without pause for a fixed time,
taking searches in turn from that path's list (every golden question, users who may read a right document), in a
seeded shuffled order, so the mix does not depend on the corpus size. The run reports throughput and latency per
path and level, checks every result against the oracle (a leak fails the run), and samples CPU and memory of each
container. The index sizes come at the end: OpenSearch from its _cat API, MongoDB from dbStats.
"""

import json
import random
import subprocess
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .deploy import PROJECT
from .embed import Vectors
from .engine import Client
from .oracle import Oracle, _rows
from .search import PRIVATE_PATHS, Searcher, percentiles

LEVELS = (1, 8, 32)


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


def measure(data: Path, run: Path, base: str, user_password: str, seconds: int = 20,
            levels: tuple[int, ...] = LEVELS, out: str = "speed.json", seed: int = 1) -> dict:
    data, run = Path(data), Path(run)
    oracle = Oracle(data)
    searcher = Searcher(data, run, base)
    qvec = Vectors(data).question_vectors()
    tasks: dict[str, list] = {"hxql_title": [], "vector": [], "hybrid": []}
    for q in _rows(data / "golden/title_questions.jsonl"):
        tasks["hxql_title"] += [(q, u) for u in q["users_with_access"]]
    for q in _rows(data / "golden/questions.jsonl"):
        for path in ("vector", "hybrid"):
            tasks[path] += [(q, u) for u in q["users_with_access"]]
    for path, items in tasks.items():
        random.Random(f"{seed}:{path}").shuffle(items)

    report = {"seconds_per_run": seconds, "paths": {}, "leaks": []}
    with Sampler() as sampler:
        for path, items in tasks.items():
            report["paths"][path] = {"private": path in PRIVATE_PATHS, "levels": {}}
            for level in levels:
                lock, results, nxt = threading.Lock(), [], [0]
                deadline = time.monotonic() + seconds

                def worker():
                    clients: dict[str, Client] = {}
                    while time.monotonic() < deadline:
                        with lock:
                            q, user = items[nxt[0] % len(items)]
                            nxt[0] += 1
                        client = clients.setdefault(user, Client(base, user, user_password))
                        t = time.monotonic()
                        if path == "hxql_title":
                            docs = searcher.hxql_title(client, q["query"])
                        else:
                            docs = searcher.vector(client, qvec[q["id"]], q["question"] if path == "hybrid" else None)
                        ms = (time.monotonic() - t) * 1000
                        leaks = [d for d in docs if d is not None and not oracle.may_read(user, d)]
                        with lock:
                            results.append(ms)
                            report["leaks"] += [{"level": level, "path": path, "user": user, "doc": d} for d in leaks]

                started, t0 = time.monotonic(), time.time()
                with ThreadPoolExecutor(level) as pool:
                    for f in [pool.submit(worker) for _ in range(level)]:
                        f.result()
                elapsed = time.monotonic() - started
                report["paths"][path]["levels"][str(level)] = {
                    "searches": len(results), "per_s": round(len(results) / elapsed, 1), **percentiles(results),
                    "resources": sampler.summary(since=t0),
                }
    report["index_sizes"] = index_sizes()
    report["result"] = "FAIL" if report["leaks"] else "PASS"
    (run / out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report
