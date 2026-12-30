"""Search measures against Hyland OpenArch: permission correctness, search quality and latency, in one pass.

Paths:

- hxql_title: HXQL full-text (`sys_fulltext`) on the title questions (names, titles and descriptions; since the
  loader writes the body text into the ingest property, `sys_fulltext` covers the body too).
- hxql_body: HXQL full-text on the body questions: the words of the question that also occur in its right document
  (stop words left out). Full-text search needs every word and returns no score, so the order of the results means
  little; the measure is whether the right document comes back at all, also when the fact is deep inside a book.
- vector: vector search (`/api/query/embeddings`) with the stored question vectors, on the body questions.
- hybrid: vector search plus keywords on the chunk text (`chunkFTS`). Private: not part of the public report.

Every search runs as the administrator, as users who may read a right document and as users who may read none.

- Leak: a result the user may not read (oracle). Any leak fails the run.
- Miss: the administrator finds a right document in the top results, a user who may read it asks the same, and the
  document is not in that user's top results.
- Quality: for each user who may read a right document, the rank of the first right document the user may read.
"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .deploy import ADMIN_USER, admin_password
from .embed import DEFAULT_MODEL, Vectors, slug
from .engine import REFUSED, Client, EngineError
from .metrics import ranking
from .oracle import Oracle, _rows

TOP = 10
VECTOR_HITS = 50  # chunks asked for, so that TOP distinct documents remain after grouping
PRIVATE_PATHS = {"hybrid"}
STOP_WORDS = frozenset("""a an and are as at be by can did do does for from has have how i in is it its of on or
that the their there this to was were what when where which who whom whose why will with""".split())


def _tokens(text: str) -> list[str]:
    return "".join(c.lower() if c.isalnum() else " " for c in text).split()


def body_queries(data: Path) -> dict[str, str]:
    """Question id -> HXQL words: the words of the question that occur in the latest version of its first right
    document, in question order, once each, without stop words."""
    questions = list(_rows(Path(data) / "golden/questions.jsonl"))
    need = {q["expected_doc_ids"][0] for q in questions}
    words = {}
    for d in _rows(Path(data) / "tree/documents.jsonl"):
        if d["id"] in need:
            words[d["id"]] = set(_tokens(d["versions"][-1]["text"]))
    out = {}
    for q in questions:
        have = words.get(q["expected_doc_ids"][0], set())
        picked = []
        for w in _tokens(q["question"]):
            if w in have and w not in STOP_WORDS and w not in picked:
                picked.append(w)
        if picked:
            out[q["id"]] = " ".join(picked)
    return out


def percentiles(values: list[float]) -> dict:
    if not values:
        return {}
    v = sorted(values)
    pick = lambda p: round(v[min(len(v) - 1, int(p * len(v)))], 1)
    return {"p50_ms": pick(0.50), "p95_ms": pick(0.95), "p99_ms": pick(0.99), "n": len(v)}


class Searcher:
    def __init__(self, data: Path, run: Path, base: str, model: str = DEFAULT_MODEL, vector_hits: int = VECTOR_HITS):
        self.vector_hits = vector_hits
        manifest = json.loads((Path(data) / "manifest.json").read_text())
        self.root = f"/oabench-{manifest['profile']}-{manifest['size']}-s{manifest['seed']}"
        self.base = base
        self.typ = slug(model)
        self.by_node = {r["node"]: r["id"] for r in _rows(Path(run) / "nodes.jsonl")}

    def hxql_title(self, client: Client, query: str) -> list[str]:
        words = query.replace("'", " ")
        hx = f"SELECT * FROM SysFile WHERE sys_fulltext = '{words}' AND sys_path STARTSWITH '{self.root}/'"
        out = client.call("POST", "/api/query", {"query": hx, "limit": TOP})
        return [self.by_node.get(d["sys_id"]) for d in out["documents"]]

    def vector(self, client: Client, vector: list[float], keywords: str | None = None,
               window: list | None = None) -> list[str]:
        body = {"vector": vector, "embeddingType": self.typ, "limit": self.vector_hits,
                "query": f"SELECT * FROM SysContent WHERE sys_path STARTSWITH '{self.root}/'"}
        if keywords:
            body["chunkFTS"] = keywords
        out = client.call("POST", "/api/query/embeddings", body)
        docs: list[str] = []
        per_doc: dict = {}
        for e in out["embeddings"]:
            d = self.by_node.get(e["sysembed_docId"])
            per_doc[d] = per_doc.get(d, 0) + 1
            if d not in docs:
                docs.append(d)
        if window is not None:  # how the chunk window spreads over documents
            window.append((len(out["embeddings"]), len(docs), max(per_doc.values(), default=0)))
        return docs[:TOP]


def auth_overhead(base: str, admin: tuple[str, str], n: int = 20) -> dict:
    """Median time of a public call (no authentication) and of the cheapest authenticated call, one at a time."""
    import urllib.request

    def median(fn):
        ts = []
        for _ in range(n):
            t = time.monotonic()
            fn()
            ts.append((time.monotonic() - t) * 1000)
        return round(sorted(ts)[n // 2], 1)

    public = median(lambda: urllib.request.urlopen(base + "/v", timeout=30).read())
    client = Client(base, *admin)
    authed = median(lambda: client.call("GET", f"/api/user?name={ADMIN_USER}"))
    return {"public_ms": public, "authenticated_ms": authed, "auth_ms": round(authed - public, 1)}


def measure(data: Path, run: Path, base: str, user_password: str, workers: int = 4,
            vector_hits: int = VECTOR_HITS, out: str = "search.json") -> dict:
    data, run = Path(data), Path(run)
    oracle = Oracle(data)
    searcher = Searcher(data, run, base, vector_hits=vector_hits)
    qvec = Vectors(data).question_vectors()
    admin = (ADMIN_USER, admin_password(run))
    acl_kind = {d["id"]: d["acl_kind"] for d in _rows(data / "tree/documents.jsonl")}

    tasks = []
    for q in _rows(data / "golden/title_questions.jsonl"):
        tasks.append(("hxql_title", q, q["query"]))
    body = body_queries(data)
    for q in _rows(data / "golden/questions.jsonl"):
        tasks.append(("vector", q, q["question"]))
        tasks.append(("hybrid", q, q["question"]))
        if q["id"] in body:
            tasks.append(("hxql_body", q, body[q["id"]]))
    calls = []
    for path, q, text in tasks:
        for user, pw in [admin] + [(u, user_password) for u in q["users_with_access"] + q["users_without_access"]]:
            calls.append((path, q, text, user, pw))

    def run_one(c):
        path, q, text, user, pw = c
        client = Client(base, user, pw, retry_refused=False)
        t = time.monotonic()
        window: list = []
        try:
            if path in ("hxql_title", "hxql_body"):
                docs = searcher.hxql_title(client, text)
            else:
                docs = searcher.vector(client, qvec[q["id"]], text if path == "hybrid" else None, window)
        except EngineError as e:
            if e.status not in REFUSED:
                raise
            docs = None  # refused: counted, and left out of quality and latency
            refusals.append({"path": path, "question": q["id"], "user": user, "status": e.status,
                             "at": time.time(), "message": str(e)[:300]})
        if window:
            windows.append((path, window[0]))
        return path, q["id"], user, docs, (time.monotonic() - t) * 1000

    windows: list = []
    refusals: list = []
    started_at = time.time()
    started = time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(run_one, calls))
    elapsed = time.monotonic() - started
    refused = {p: sum(1 for r in results if r[0] == p and r[3] is None) for p in {r[0] for r in results}}
    results = [r for r in results if r[3] is not None]

    by_q = {(p, q["id"]): q for p, q, _ in tasks}
    admin_docs = {(p, qid): docs for p, qid, u, docs, _ in results if u == ADMIN_USER}
    paths = sorted({p for p, *_ in tasks})
    report = {"top": TOP, "vector_hits": vector_hits, "calls": len(calls), "elapsed_s": round(elapsed, 1), "paths": {}, "leaks": [], "misses": []}
    for path in paths:
        rows = [r for r in results if r[0] == path]
        leaks = misses = reader_checks = outside = 0
        ranks = []
        by_group: dict[tuple[str, str], list] = {}
        for _, qid, user, docs, _ in rows:
            if user == ADMIN_USER:
                continue
            q = by_q[(path, qid)]
            for d in docs:
                if d is None:
                    outside += 1
                elif not oracle.may_read(user, d):
                    leaks += 1
                    report["leaks"].append({"path": path, "question": qid, "user": user, "doc": d,
                                            "acl_kind": acl_kind[d]})
            readable = [d for d in q["expected_doc_ids"] if oracle.may_read(user, d)]
            if readable:
                rank = next((i + 1 for i, d in enumerate(docs) if d in readable), None)
                ranks.append(rank)
                # Questions about large documents carry their size tier and fact depth; the others are "short".
                by_group.setdefault(("size_tier", q.get("size_tier", "short")), []).append(rank)
                if "depth" in q:
                    by_group.setdefault(("depth", q["depth"]), []).append(rank)
                for d in readable:
                    if d in admin_docs.get((path, qid), []):
                        reader_checks += 1
                        if d not in docs:
                            misses += 1
                            report["misses"].append({"path": path, "question": qid, "user": user, "doc": d})
        kinds = sorted(set(acl_kind.values()))
        per_kind = {k: {"leaks": 0, "misses": 0} for k in kinds}
        for x in report["leaks"]:
            if x["path"] == path:
                per_kind[x["acl_kind"]]["leaks"] += 1
        for x in report["misses"]:
            if x["path"] == path:
                per_kind[acl_kind[x["doc"]]]["misses"] += 1
        report["paths"][path] = {
            "private": path in PRIVATE_PATHS,
            "searches": len(rows), "refused": refused.get(path, 0), "leaks": leaks, "misses": misses, "reader_checks": reader_checks,
            "results_outside_corpus": outside, "per_acl_kind": per_kind,
            "quality_readers": ranking(ranks, TOP),
            "quality_admin": ranking([next((i + 1 for i, d in enumerate(docs) if d in by_q[(path, qid)]["expected_doc_ids"]),
                                           None) for p, qid, u, docs, _ in rows if u == ADMIN_USER], TOP),
            "latency": percentiles([ms for *_, ms in rows]),
        }
        if any(k == "depth" for k, _ in by_group):
            for key in ("size_tier", "depth"):
                report["paths"][path][f"quality_readers_by_{key}"] = {
                    v: ranking(r, TOP) for (k, v), r in sorted(by_group.items()) if k == key}
        if w := [x for p, x in windows if p == path]:
            distinct = sorted(x[1] for x in w)
            report["paths"][path]["window"] = {
                "searches": len(w), "chunks_asked": vector_hits,
                "distinct_documents_p10": distinct[len(distinct) // 10],
                "distinct_documents_p50": distinct[len(distinct) // 2],
                # fewer than TOP documents came back: some chunks of the window went to the same documents
                "under_top_share": round(sum(1 for x in distinct if x < TOP) / len(w), 4),
                "most_chunks_one_document_max": max(x[2] for x in w),
            }
    manifest = json.loads((data / "manifest.json").read_text())
    report["corpus"] = {k: manifest[k] for k in ("profile", "size", "seed", "generator_version", "source")
                        if k in manifest}
    meta = Vectors(data).meta
    report["embedding"] = {k: meta.get(k) for k in ("model", "model_digest", "dim", "chunk_rule")}
    report["auth_overhead"] = auth_overhead(base, admin)
    report["refused"] = sum(refused.values())
    report["started_at"] = _utc(started_at)
    report["refusals"] = refusal_summary(refusals, started_at)
    report["result"] = "FAIL" if report["leaks"] or report["refused"] else "PASS"
    (run / out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def _utc(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def refusal_summary(refusals: list[dict], started_at: float, samples: int = 20) -> dict:
    """When and how the engine refused: counts per HTTP status and path, per minute from the start (to match the
    engine logs), the first and last refusal, and the first refusals in full."""
    if not refusals:
        return {"count": 0}
    rs = sorted(refusals, key=lambda r: r["at"])

    def count(key: str) -> dict:
        return {str(k): sum(1 for r in rs if r[key] == k) for k in sorted({r[key] for r in rs})}

    per_minute: dict[str, int] = {}
    for r in rs:
        m = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(r["at"]))
        per_minute[m] = per_minute.get(m, 0) + 1
    return {"count": len(rs), "by_status": count("status"), "by_path": count("path"),
            "first_at": _utc(rs[0]["at"]), "last_at": _utc(rs[-1]["at"]),
            "first_after_s": round(rs[0]["at"] - started_at, 1), "per_minute": per_minute,
            "samples": [{**r, "at": _utc(r["at"])} for r in rs[:samples]]}
