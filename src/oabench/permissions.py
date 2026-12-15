"""Permission correctness through App for OpenArch: search as each test user and compare the results with the oracle.

- Leak: a result the user may not read. A leak that only exists because deny entries are not applied (the user would
  read the document if every deny entry were removed) goes to the bucket "known_gap_deny" (content-lake-app#197).
  Any other leak fails the run.
- Miss: the right document of a golden question is in the top results of the administrator (who reads every
  document), a user who may read it asks the same question, and the document is not in that user's top results.
"""

import base64
import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .acl import Directory
from .alfresco import _rows
from .oracle import Oracle

PATHS = {
    "semantic": ("/api/rag/search/semantic", lambda q, k: {"query": q, "topDocuments": k}),
    "hybrid": ("/api/rag/search/hybrid", lambda q, k: {"query": q, "topDocuments": k}),
}
KNOWN_GAPS = {"known_gap_deny": "https://github.com/AlfrescoLabs/content-lake-app/issues/197"}


def search(base: str, user: str, password: str, path: str, body: dict) -> list[str]:
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode())
    req.add_header("Content-Type", "application/json")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                out = json.load(resp)
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503, 504) and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"{user} {path}: HTTP {e.code} {e.read()[:200]!r}") from None
    nodes = []
    for r in out.get("results", []):
        node = r["sourceDocument"]["nodeId"]
        if node not in nodes:
            nodes.append(node)
    return nodes


def allow_union(data: Path) -> dict[str, frozenset[str]]:
    """Readers of each document if deny entries are ignored: the union of every allow entry from the document up to
    the first level that does not inherit. This is what a reader list that skips DENIED entries gives."""
    users = [u["name"] for u in _rows(data / "world/users.jsonl")]
    directory = Directory(users, {g["name"]: g["members"] for g in _rows(data / "world/groups.jsonl")})
    folders = {f["id"]: f for f in _rows(data / "tree/folders.jsonl")}
    cache: dict[str, frozenset[int]] = {}

    def readers(node) -> frozenset[int]:
        key = node["id"]
        if key in cache:
            return cache[key]
        out = set()
        for a in node["aces"]:
            if a["access"] == "allow":
                out |= directory.principal_users(a["principal"])
        if node["inherit"] and node["parent"]:
            out |= readers(folders[node["parent"]])
        cache[key] = frozenset(out)
        return cache[key]

    return {d["id"]: frozenset(users[i] for i in readers(d)) for d in _rows(data / "tree/documents.jsonl")}


def measure(data: Path, state: Path, base: str, admin: tuple[str, str], user_password: str, top: int = 10,
            workers: int = 4) -> dict:
    data, state = Path(data), Path(state)
    oracle = Oracle(data)
    by_node = {r["node"]: r["id"] for r in _rows(state / "nodes.jsonl")}
    union = allow_union(data)
    acl_kind = {d["id"]: d["acl_kind"] for d in _rows(data / "tree/documents.jsonl")}
    questions = list(_rows(data / "golden/questions.jsonl"))

    calls = []
    for q in questions:
        for path in PATHS:
            calls.append((q, path, admin[0], admin[1]))
            for u in q["users_with_access"] + q["users_without_access"]:
                calls.append((q, path, u, user_password))

    def run(c):
        q, path, user, password = c
        url, body = PATHS[path]
        t = time.monotonic()
        nodes = search(base, user, password, url, body(q["question"], top))
        return q["id"], path, user, [by_node.get(n) for n in nodes], round((time.monotonic() - t) * 1000)

    started = time.monotonic()
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(run, calls))
    elapsed = round(time.monotonic() - started, 1)

    admin_top = {(qid, path): docs for qid, path, user, docs, _ in results if user == admin[0]}
    by_id = {q["id"]: q for q in questions}
    leaks, misses, foreign = [], [], 0
    per_path = {p: {"calls": 0, "leaks": 0, "known_gap_deny": 0, "misses": 0, "reader_checks": 0} for p in PATHS}
    for qid, path, user, docs, ms in results:
        if user == admin[0]:
            continue
        stats = per_path[path]
        stats["calls"] += 1
        for d in docs:
            if d is None:
                foreign += 1
                continue
            if not oracle.may_read(user, d):
                bucket = "known_gap_deny" if user in union[d] else "leaks"
                stats[bucket] += 1
                leaks.append({"bucket": bucket, "path": path, "question": qid, "user": user, "doc": d,
                              "acl_kind": acl_kind[d]})
        q = by_id[qid]
        expected = q["expected_doc_ids"][0]
        if user in q["users_with_access"] and expected in admin_top[(qid, path)]:
            stats["reader_checks"] += 1
            if expected not in docs:
                stats["misses"] += 1
                misses.append({"path": path, "question": qid, "user": user, "doc": expected})

    real = sum(s["leaks"] for s in per_path.values())
    report = {
        "result": "FAIL" if real else "PASS",
        "top": top, "questions": len(questions), "calls": len(calls), "elapsed_s": elapsed,
        "per_path": per_path, "known_gaps": KNOWN_GAPS, "results_outside_corpus": foreign,
        "leaks": leaks, "misses": misses,
    }
    state.mkdir(parents=True, exist_ok=True)
    (state / "permissions.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report
