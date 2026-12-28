"""Time to searchable: the delay from a write to Hyland OpenArch until a search shows the change.

Each probe is one document that goes through three changes:

- new: a new document with a unique word in its title and its own vector.
- version: a new version with a new title word and a new vector. Two delays: until the new state is found, and
  until the old state is gone.
- delete: the document is deleted. The delay is until it is gone.

Paths: hxql_title (HXQL full-text on the title word) and vector (vector search with the probe vector; a hit counts
only when its vector is the probe vector). A probe vector is a corpus chunk vector with a little noise: unique, but
in the same region as real vectors. Random vectors lie far from every corpus vector, and approximate search often
does not reach them even when they are indexed. The clock starts when the write call that changes the path returns:
the document call for hxql_title, the vectors call for vector. It stops when a search shows the change. The delay
is the indexing lag after the API answered, at the resolution of one poll.

Conditions: idle, and under_load while a background batch writes corpus documents (text and stored vectors) with
the load's number of workers. The batch stops when the probes end or after BATCH_LIMIT documents, so the index
cannot grow without bound; each row says whether the batch was still running when the probe ended.

For a version, the gap is the time with no vector at all: the old vector is gone and the new one is not found yet.
Each probe's start time (seconds since the condition started) is kept, so a delay that grows while the batch runs
shows in the raw rows. When a vector change is not found in time, the probe reads the vector index directly: a
vector that is indexed but not returned is counted as `indexed_not_found` (a recall miss of the approximate search),
not as a failure.

Large documents: when the corpus has size tiers (`generate --long`), a third condition, `large`, runs first. For
LARGE_SAMPLES documents of each tier it writes a copy (same text and stored vectors) as a new document, then
replaces its vectors with those of another document of the same tier (a new version), and deletes it. It reports per
tier the write time, the time until the vector index holds every vector, the time until vector search finds the last
chunk, the same for the new version (and until the old vectors are gone), and the growth of the vector and document
indices for the one document, per million characters (approximate: refreshes and merges move the sizes).

Probe and batch documents live in their own folder /oabench-fresh-<time>, which one test user may read; that user
runs every search. The corpus folder is not touched. The folder is deleted at the end.
"""

import json
import math
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .deploy import ADMIN_USER, admin_password, principal_id
from .embed import DEFAULT_MODEL, Vectors, slug
from .deploy import OPENSEARCH
from .engine import EVERYONE_ID, REFUSED, Client, EngineError, _opensearch, parquet, text_mode
from .oracle import _rows
from .search import percentiles

LETTERS = "bcdfghjklmnpqrstvwxz"
POLL_S = 0.1  # pause between two searches of one poller
TIMEOUT_S = 600.0  # a change not visible after this fails the run
WARMUP_S = 30.0  # the background batch runs this long before the first probe
NOISE = 0.1  # probe vector = chunk vector + noise of this relative size (cosine to the chunk about 0.995)
BATCH_LIMIT = 20_000  # most documents the background batch writes
LARGE_SAMPLES = 3  # documents per size tier in the large condition


def word(rng: random.Random) -> str:
    """A unique search word: consonants only, so it is no English word and no stem of one."""
    return "fq" + "".join(rng.choice(LETTERS) for _ in range(10))


def unit_vector(rng: random.Random, dim: int) -> list[float]:
    v = [rng.gauss(0.0, 1.0) for _ in range(dim)]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def near_vector(rng: random.Random, base: list[float], noise: float = NOISE) -> list[float]:
    """A unique vector close to `base`, with the length of `base`."""
    n = math.sqrt(sum(x * x for x in base))
    d = unit_vector(rng, len(base))
    v = [x + noise * n * y for x, y in zip(base, d)]
    m = math.sqrt(sum(x * x for x in v))
    return [x * n / m for x in v]


def same_vector(a: list[float], b: list[float]) -> bool:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return na > 0 and nb > 0 and dot / (na * nb) > 0.9999


class Probe:
    """Writes as the administrator; searches as the test user, without retries (a refused search is counted)."""

    def __init__(self, writer: Client, reader: Client, root: str, typ: str, body: bool = False):
        self.writer, self.reader, self.root, self.typ = writer, reader, root, typ
        self.fields, self.mixins = text_mode(body)
        self.refused = 0
        self.lock = threading.Lock()

    def hxql_has(self, token: str, node: str) -> bool | None:
        hx = f"SELECT * FROM SysFile WHERE sys_fulltext = '{token}' AND sys_path STARTSWITH '{self.root}/'"
        out = self._search("POST", "/api/query", {"query": hx, "limit": 10})
        return None if out is None else any(d["sys_id"] == node for d in out["documents"])

    def vector_has(self, vector: list[float], node: str) -> bool | None:
        body = {"vector": vector, "embeddingType": self.typ, "limit": 5,
                "query": f"SELECT * FROM SysContent WHERE sys_path STARTSWITH '{self.root}/'"}
        out = self._search("POST", "/api/query/embeddings", body)
        if out is None:
            return None
        return any(e["sysembed_docId"] == node and same_vector(e["sysembed_vector"], vector) for e in out["embeddings"])

    def vector_indexed(self, vector: list[float], node: str) -> bool:
        """Whether the vector index holds this vector for this document. Read from OpenSearch directly, to tell a
        change that is not indexed from one that is indexed but not returned by the approximate search."""
        out = _opensearch(OPENSEARCH, "/nuxeo_embeddings/_search",
                          {"size": 20, "query": {"term": {"sysembed_docId": node}}, "_source": ["sysembed_vector"]})
        return any(same_vector(h["_source"]["sysembed_vector"], vector) for h in out["hits"]["hits"])

    def _search(self, method: str, path: str, body: dict):
        try:
            return self.reader.call(method, path, body, retries=0)
        except EngineError as e:
            if e.status not in REFUSED:
                raise
            with self.lock:
                self.refused += 1
            return None


def wait_for(check, want: bool, t0: float, timeout_s: float = TIMEOUT_S) -> dict:
    """Searches until check() gives `want`. Returns the delay from t0 (monotonic) in ms, or a timeout."""
    polls = 0
    while True:
        seen = check()
        polls += 1
        now = time.monotonic()
        if seen is want:
            return {"ms": round((now - t0) * 1000, 1), "polls": polls}
        if now - t0 > timeout_s:
            return {"ms": None, "polls": polls}
        time.sleep(POLL_S)


def run_probe(p: Probe, folder: str, rng: random.Random, base, k: int, t_cond: float = 0.0,
              batch=None) -> dict:
    """The three changes of one probe, one after the other. Each search waits in its own thread, started right when
    its write returned."""
    w = p.writer
    out: dict[str, dict] = {}
    writes: dict[str, float] = {}

    def background(name, fn, *args):
        box = {}
        t = threading.Thread(target=lambda: box.update(fn(*args)), daemon=True)
        t.start()
        return name, t, box

    def join(waits):
        for name, t, box in waits:
            t.join()
            out[name] = dict(box)

    name = f"fresh-{k}.txt"
    a_word, a_vec = word(rng), near_vector(rng, base(rng))
    b_word, b_vec = word(rng), near_vector(rng, base(rng))
    text_a, text_b = f"fresh probe {k} {a_word}", f"fresh probe {k} {b_word}"

    # new
    t = time.monotonic()
    start_s = round(t - t_cond, 1)
    blob = w.upload(name, "text/plain", text_a.encode("ascii"))
    node = w.create(folder, {"sys_primaryType": "SysFile", "sys_name": name, "sys_title": f"fresh {a_word}",
                             "sysfile_blob": {"uploadId": blob}, **p.fields(text_a),
                             "sys_mixinTypes": p.mixins})["sys_id"]
    t_doc = time.monotonic()
    waits = [background("new/hxql_title", wait_for, lambda: p.hxql_has(a_word, node), True, t_doc)]
    emb = w.upload("embeddings.parquet", "application/x-parquet", parquet(p.typ, [_row(k, "a", a_vec, text_a)]))
    child = w.create(node, {"sys_primaryType": "SysEmbeddings", "sys_name": f"_e_{p.typ}", "sys_title": "Embeddings",
                            "sysemb_embeddings": {"uploadId": emb}})["sys_id"]
    t_vec = time.monotonic()
    writes["new"] = (t_vec - t) * 1000
    waits.append(background("new/vector", wait_for, lambda: p.vector_has(a_vec, node), True, t_vec))
    join(waits)
    if out["new/vector"]["ms"] is None:
        out["new/vector"]["indexed"] = p.vector_indexed(a_vec, node)

    # version
    t = time.monotonic()
    blob = w.upload(name, "text/plain", text_b.encode("ascii"))
    w.update(node, {"sys_title": f"fresh {b_word}", "sysfile_blob": {"uploadId": blob}, **p.fields(text_b)})
    t_doc = time.monotonic()
    waits = [background("version/hxql_title", wait_for, lambda: p.hxql_has(b_word, node), True, t_doc),
             background("version/hxql_title_old_gone", wait_for, lambda: p.hxql_has(a_word, node), False, t_doc)]
    emb = w.upload("embeddings.parquet", "application/x-parquet", parquet(p.typ, [_row(k, "b", b_vec, text_b)]))
    w.update(child, {"sysemb_embeddings": {"uploadId": emb}})
    t_vec = time.monotonic()
    writes["version"] = (t_vec - t) * 1000
    waits += [background("version/vector", wait_for, lambda: p.vector_has(b_vec, node), True, t_vec),
              background("version/vector_old_gone", wait_for, lambda: p.vector_has(a_vec, node), False, t_vec)]
    join(waits)
    if out["version/vector"]["ms"] is None:
        out["version/vector"]["indexed"] = p.vector_indexed(b_vec, node)

    # delete
    t = time.monotonic()
    w.call("DELETE", f"/api/documents/{node}")
    t_del = time.monotonic()
    writes["delete"] = (t_del - t) * 1000
    waits = [background("delete/hxql_title", wait_for, lambda: p.hxql_has(b_word, node), False, t_del),
             background("delete/vector", wait_for, lambda: p.vector_has(b_vec, node), False, t_del)]
    join(waits)
    new, old = out["version/vector"]["ms"], out["version/vector_old_gone"]["ms"]
    if new is not None and old is not None:
        out["version/vector_gap"] = {"ms": round(max(0.0, new - old), 1), "polls": 0}
    return {"probe": k, "start_s": start_s, "batch_running": None if batch is None else batch.running(), "delays": out, "write_ms": {c: round(v, 1) for c, v in writes.items()}}


def _row(k: int, label: str, vector: list[float], text: str) -> dict:
    return {"id": f"fresh-{k}/{label}/0", "vector": vector, "text": text,
            "location": json.dumps({"start": 0, "end": len(text)})}


class Batch:
    """Background load: workers write corpus documents (first version text and stored vectors) into a folder,
    without pause, until stopped."""

    def __init__(self, writer: Client, folder: str, data: Path, model: str, workers: int, limit: int = BATCH_LIMIT,
                 body: bool = False):
        self.writer, self.folder, self.workers, self.limit = writer, folder, workers, limit
        self.fields, self.mixins = text_mode(body)
        self.vectors = Vectors(data, model)
        self.typ = slug(model)
        by_version = self.vectors.by_version()
        self.docs = [(d["id"], d["versions"][0], by_version[(d["id"], d["versions"][0]["label"])])
                     for d in _rows(Path(data) / "tree/documents.jsonl")]
        self.stop = threading.Event()
        self.next, self.written, self.lock = 0, 0, threading.Lock()
        self.threads = [threading.Thread(target=self._loop, daemon=True) for _ in range(workers)]

    def _loop(self):
        w = self.writer
        while not self.stop.is_set():
            with self.lock:
                if self.next >= self.limit:
                    break
                i, self.next = self.next, self.next + 1
            doc_id, v, chunks = self.docs[i % len(self.docs)]
            name = f"batch-{i}.txt"
            blob = w.upload(name, "text/plain", v["text"].encode("ascii"))
            node = w.create(self.folder, {"sys_primaryType": "SysFile", "sys_name": name, "sys_title": name,
                                          "sysfile_blob": {"uploadId": blob}, **self.fields(v["text"]),
                                          "sys_mixinTypes": self.mixins})["sys_id"]
            rows = []
            for j in chunks:
                r = self.vectors.rows[j]
                rows.append({"id": f"batch-{i}/{r['chunk']}", "vector": self.vectors.vector(j),
                             "text": v["text"][r["start"]:r["end"]],
                             "location": json.dumps({"start": r["start"], "end": r["end"]})})
            emb = w.upload("embeddings.parquet", "application/x-parquet", parquet(self.typ, rows))
            w.create(node, {"sys_primaryType": "SysEmbeddings", "sys_name": f"_e_{self.typ}",
                            "sys_title": "Embeddings", "sysemb_embeddings": {"uploadId": emb}})
            with self.lock:
                self.written += 1

    def __enter__(self):
        self.started = time.monotonic()
        for t in self.threads:
            t.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        for t in self.threads:
            t.join()
        self.elapsed = time.monotonic() - self.started

    def running(self) -> bool:
        return not self.stop.is_set() and any(t.is_alive() for t in self.threads)

    def summary(self) -> dict:
        return {"workers": self.workers, "limit": self.limit, "documents": self.written,
                "per_s": round(self.written / max(self.elapsed, 0.1), 1)}


STORE_STATS_WAIT_S = 11.0  # OpenSearch caches store sizes for index.store.stats_refresh_interval (10 s)


def _store_bytes() -> dict[str, int]:
    _opensearch(OPENSEARCH, "/nuxeo,nuxeo_embeddings/_refresh", {})
    time.sleep(STORE_STATS_WAIT_S)
    out = _opensearch(OPENSEARCH, "/nuxeo,nuxeo_embeddings/_stats/store")["indices"]
    return {"vectors": out["nuxeo_embeddings"]["primaries"]["store"]["size_in_bytes"],
            "documents": out["nuxeo"]["primaries"]["store"]["size_in_bytes"]}


def _vector_count(node: str) -> int:
    return _opensearch(OPENSEARCH, "/nuxeo_embeddings/_count", {"query": {"term": {"sysembed_docId": node}}})["count"]


def _until(check, t0: float, timeout_s: float = TIMEOUT_S) -> float | None:
    while time.monotonic() - t0 < timeout_s:
        if check():
            return round(time.monotonic() - t0, 2)
        time.sleep(0.25)
    return None


def measure_large(p: Probe, folder: str, data: Path, vectors: Vectors, rng: random.Random, log=print) -> dict:
    """Time to searchable and index growth for whole large documents, per size tier (see the module docstring)."""
    by_version = vectors.by_version()
    tiers: dict[str, list[dict]] = {}
    for d in _rows(Path(data) / "tree/documents.jsonl"):
        if "size_tier" in d:
            tiers.setdefault(d["size_tier"], []).append(d)
    out = {}
    for tier in sorted(tiers):
        docs = sorted(tiers[tier], key=lambda d: d["id"])[:LARGE_SAMPLES + 1]
        if len(docs) < 2:
            continue
        rows = []
        for i, d in enumerate(docs[:LARGE_SAMPLES]):
            nxt = docs[(i + 1) % len(docs)]
            log(f"fresh: large {tier} {i + 1}/{min(LARGE_SAMPLES, len(docs))}")
            rows.append(_large_one(p, folder, d, nxt, by_version, vectors, rng, f"{tier}-{i}"))
        out[tier] = _large_summary(rows)
    return out


def _chunk_rows(d: dict, by_version: dict, vectors: Vectors, tag: str) -> list[dict]:
    v = d["versions"][0]
    rows = []
    for j in by_version[(d["id"], v["label"])]:
        r = vectors.rows[j]
        rows.append({"id": f"large-{tag}/{r['chunk']}", "vector": vectors.vector(j), "text": v["text"][r["start"]:r["end"]],
                     "location": json.dumps({"start": r["start"], "end": r["end"]})})
    return rows


def _large_one(p: Probe, folder: str, d: dict, nxt: dict, by_version: dict, vectors: Vectors, rng, tag: str) -> dict:
    w = p.writer
    text = d["versions"][0]["text"]
    first = _chunk_rows(d, by_version, vectors, tag + "-a")
    second = _chunk_rows(nxt, by_version, vectors, tag + "-b")
    before = _store_bytes()
    row: dict = {"doc": d["id"], "chars": len(text), "vectors": len(first)}
    t = time.monotonic()
    blob = w.upload(f"{tag}.txt", "text/plain", text.encode("ascii"))
    token = word(rng)
    node = w.create(folder, {"sys_primaryType": "SysFile", "sys_name": f"large-{tag}.txt", "sys_title": f"large {token}",
                             "sysfile_blob": {"uploadId": blob}, **p.fields(text), "sys_mixinTypes": p.mixins})["sys_id"]
    emb = w.upload("embeddings.parquet", "application/x-parquet", parquet(p.typ, first))
    child = w.create(node, {"sys_primaryType": "SysEmbeddings", "sys_name": f"_e_{p.typ}", "sys_title": "Embeddings",
                            "sysemb_embeddings": {"uploadId": emb}})["sys_id"]
    t0 = time.monotonic()
    row["new"] = {"write_s": round(t0 - t, 2),
                  "indexed_s": _until(lambda: _vector_count(node) >= len(first), t0),
                  "searchable_s": _until(lambda: p.vector_has(first[-1]["vector"], node) is True, t0),
                  "hxql_title_s": _until(lambda: p.hxql_has(token, node) is True, t0)}
    after = _store_bytes()
    million = max(len(text), 1) / 1e6
    row["index_bytes_per_million_chars"] = {k: round((after[k] - before[k]) / million) for k in after}
    t = time.monotonic()
    emb = w.upload("embeddings.parquet", "application/x-parquet", parquet(p.typ, second))
    w.update(child, {"sysemb_embeddings": {"uploadId": emb}})
    t0 = time.monotonic()
    row["version"] = {"write_s": round(t0 - t, 2),
                      "indexed_s": _until(lambda: _vector_count(node) == len(second), t0),
                      "searchable_s": _until(lambda: p.vector_has(second[-1]["vector"], node) is True, t0),
                      "old_gone_s": _until(lambda: p.vector_has(first[0]["vector"], node) is False, t0)}
    w.call("DELETE", f"/api/documents/{node}")
    return row


def _large_summary(rows: list[dict]) -> dict:
    def med(xs):
        xs = sorted(x for x in xs if x is not None)
        return xs[len(xs) // 2] if xs else None
    out = {"documents": len(rows), "chars_p50": med([r["chars"] for r in rows]),
           "vectors_p50": med([r["vectors"] for r in rows]), "rows": rows}
    for change in ("new", "version"):
        keys = rows[0][change].keys()
        out[change] = {f"{k}_p50": med([r[change][k] for r in rows]) for k in keys}
        out[change]["timeouts"] = sum(1 for r in rows for k in keys if r[change][k] is None)
    out["index_bytes_per_million_chars_p50"] = {
        k: med([r["index_bytes_per_million_chars"][k] for r in rows]) for k in rows[0]["index_bytes_per_million_chars"]}
    return out


def summarize(results: list[dict]) -> dict:
    names = sorted({n for r in results for n in r["delays"]})
    delays = {}
    for n in names:
        ms = [r["delays"][n]["ms"] for r in results if n in r["delays"]]
        found = [x for x in ms if x is not None]
        delays[n] = {**percentiles(found), "max_ms": max(found) if found else None,
                     "timeouts": len(ms) - len(found),
                     # timeouts where the vector was in the index: the approximate search did not return it
                     "indexed_not_found": sum(1 for r in results if r["delays"].get(n, {}).get("indexed"))}
    writes = {c: percentiles([r["write_ms"][c] for r in results]) for c in ("new", "version", "delete")}
    return {"probes": len(results), "delays": delays, "write_ms": writes}


def measure(data: Path, run: Path, base: str, user_password: str, changes: int = 50, parallel: int = 4,
            batch_workers: int = 16, model: str = DEFAULT_MODEL, seed: int = 1, out: str = "fresh.json",
            log=print, body: bool = False) -> dict:
    data, run = Path(data), Path(run)
    users = [u["name"] for u in _rows(data / "world/users.jsonl")]
    reader_name = users[0]
    writer = Client(base, ADMIN_USER, admin_password(run))
    reader = Client(base, reader_name, user_password, retry_refused=False)
    vectors = Vectors(data, model)
    base = lambda r: vectors.vector(r.randrange(len(vectors.rows)))
    typ = slug(model)

    root_name = f"oabench-fresh-{int(time.time())}"
    repo_root = writer.call("GET", "/api/documents/path/")["sys_id"]
    acl = [{"user": {"id": principal_id("user", reader_name)}, "permission": "Read", "granted": True},
           {"user": {"id": EVERYONE_ID}, "permission": "Everything", "granted": False}]
    root = writer.create(repo_root, {"sys_primaryType": "SysFolder", "sys_name": root_name, "sys_title": root_name,
                                     "sys_acl": acl})["sys_id"]

    def folder(name):
        return writer.create(root, {"sys_primaryType": "SysFolder", "sys_name": name, "sys_title": name})["sys_id"]

    probe = Probe(writer, reader, f"/{root_name}", typ, body)
    rng = random.Random(seed)
    report = {"root": f"/{root_name}", "reader": reader_name, "changes_per_type": changes, "parallel": parallel,
              "poll_pause_ms": POLL_S * 1000, "timeout_s": TIMEOUT_S, "conditions": {}}

    def probes(cond: str, offset: int, batch=None) -> list[dict]:
        target = folder(cond)
        seeds = [random.Random(rng.getrandbits(64)) for _ in range(changes)]
        t_cond = time.monotonic()
        with ThreadPoolExecutor(parallel) as pool:
            return list(pool.map(lambda k: run_probe(probe, target, seeds[k], base, offset + k, t_cond, batch),
                                 range(changes)))

    try:
        if any("size_tier" in d for d in _rows(data / "tree/documents.jsonl")):
            report["large"] = measure_large(probe, folder("large"), data, vectors, rng, log)
        log(f"fresh: idle, {changes} probes")
        idle = probes("idle", 0)
        report["conditions"]["idle"] = {**summarize(idle), "rows": idle}
        log(f"fresh: under load ({batch_workers} batch workers, {WARMUP_S:.0f} s warm-up), {changes} probes")
        with Batch(writer, folder("batch"), data, model, batch_workers, body=body) as batch:
            time.sleep(WARMUP_S)
            loaded = probes("under_load", changes, batch)
        report["conditions"]["under_load"] = {**summarize(loaded), "background": batch.summary(),
                                              "probes_after_batch_end": sum(1 for r in loaded if not r["batch_running"]),
                                              "rows": loaded}
    finally:
        t = time.monotonic()
        try:
            writer.call("DELETE", f"/api/documents/{root}")
            report["cleanup_s"] = round(time.monotonic() - t, 1)
        except EngineError as e:
            report["cleanup_error"] = str(e)[:300]
    report["refused"] = probe.refused
    timeouts = sum(d["timeouts"] for c in report["conditions"].values() for d in c["delays"].values())
    missed = sum(d["indexed_not_found"] for c in report["conditions"].values() for d in c["delays"].values())
    report["timeouts"] = timeouts
    report["indexed_not_found"] = missed
    # A change that is not searchable in time fails the run. An indexed vector that the approximate search does not
    # return is a recall miss: it is counted, and the search measure reports recall.
    large_timeouts = sum(t[c]["timeouts"] for t in report.get("large", {}).values() for c in ("new", "version"))
    report["large_timeouts"] = large_timeouts
    report["result"] = "FAIL" if timeouts - missed or probe.refused or large_timeouts else "PASS"
    (run / out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report
