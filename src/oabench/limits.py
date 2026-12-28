"""Engine limits for large documents, probed step by step on a running deployment.

- text: one document per step with more body text (0.25 to 32 million characters), written the way the loader
  writes it (see engine.body_text), until the first refusal. Unique words sit at 1%, 50% and 99% of the text; each
  step reports the write time, how much text the engine gives back, and whether HXQL full-text search finds each
  word (a missing end word means the index keeps only the start of the text).
- vectors: one document per step with more vectors (1 to 20 thousand chunks; a book has 1 to 2 thousand), until
  the first refusal. Each step reports the write time, the time until the vector index holds every vector, and the
  time until a vector search finds the last one.
- names: document names of 100 to 300 characters, with and without enforceSysName. Each step reports the HTTP
  status, the stored name and whether HXQL full-text search finds the last word of the name.

Everything lives in its own folder /oabench-limits-<time>, written and searched as the administrator, and deleted at
the end. The vectors are corpus vectors (with new row ids), so they lie where real vectors do.
"""

import json
import random
import time
from pathlib import Path

from .deploy import ADMIN_USER, OPENSEARCH, admin_password
from .embed import DEFAULT_MODEL, Vectors, slug
from .engine import MIXIN, MIXINS, TEXT_PROPERTY, Client, EngineError, _opensearch, body_text, parquet
from .fresh import same_vector, word

TEXT_STEPS = (250_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000, 16_000_000, 32_000_000)
VECTOR_STEPS = (1_000, 2_000, 5_000, 10_000, 20_000)
NAME_STEPS = (100, 101, 150, 255, 300)
TIMEOUT_S = 600.0


def _text(rng: random.Random, chars: int) -> str:
    words = ["review", "draft", "section", "owner", "update", "notes", "plan", "check", "list", "team", "item",
             "report", "summary", "version", "folder", "record", "policy", "change", "status", "result"]
    out, size = [], 0
    while size < chars:
        para = " ".join(rng.choice(words) for _ in range(120)) + "."
        out.append(para)
        size += len(para) + 2
    return "\n\n".join(out)[:chars]


def _error(e: EngineError) -> dict:
    return {"ok": False, "http": e.status, "error": str(e)[:300]}


def measure(data: Path, run: Path, base: str, model: str = DEFAULT_MODEL, max_text: int = TEXT_STEPS[-1],
            max_vectors: int = VECTOR_STEPS[-1], out: str = "limits.json", log=print) -> dict:
    data, run = Path(data), Path(run)
    admin = Client(base, ADMIN_USER, admin_password(run), retry_refused=False)
    typ = slug(model)
    vectors = Vectors(data, model)
    rng = random.Random(1)
    name = f"oabench-limits-{int(time.time())}"
    root = admin.create(admin.call("GET", "/api/documents/path/")["sys_id"],
                        {"sys_primaryType": "SysFolder", "sys_name": name, "sys_title": name})["sys_id"]
    report: dict = {"root": f"/{name}", "text": [], "vectors": [], "names": []}
    try:
        for chars in (c for c in TEXT_STEPS if c <= max_text):
            log(f"limits: text {chars:,} characters")
            text = _text(rng, chars)
            marks = {}
            for where, frac in (("start", 0.01), ("middle", 0.5), ("end", 0.99)):
                marks[where] = word(rng)
                i = text.rfind(" ", 0, int(frac * len(text))) + 1
                text = text[:i] + marks[where] + " " + text[i:]
            step = {"chars": len(text)}
            t = time.monotonic()
            try:
                blob = admin.upload(f"t{chars}.txt", "text/plain", text.encode("ascii"))
                node = admin.create(root, {"sys_primaryType": "SysFile", "sys_name": f"text-{chars}.txt",
                                           "sys_title": f"text {chars}", "sysfile_blob": {"uploadId": blob},
                                           **body_text(text), "sys_mixinTypes": MIXINS})["sys_id"]
                step.update(ok=True, write_s=round(time.monotonic() - t, 2))
                back = admin.call("GET", f"/api/documents/{node}")
                step["stored_text_chars"] = len((back.get("cin_ingestProperties") or {}).get(TEXT_PROPERTY) or "")
                step["found_s"] = {where: _wait_hxql(admin, w, node, f"/{name}") for where, w in marks.items()}
            except EngineError as e:
                step.update(_error(e), write_s=round(time.monotonic() - t, 2))
            report["text"].append(step)
            if not step["ok"]:
                break

        for n in (v for v in VECTOR_STEPS if v <= max_vectors):
            log(f"limits: {n:,} vectors in one document")
            rows = []
            for i in range(n):
                j = (i * 7919) % len(vectors.rows)
                r = vectors.rows[j]
                rows.append({"id": f"limits-{n}/{i}", "vector": vectors.vector(j), "text": f"chunk {i}",
                             "location": json.dumps({"start": i, "end": i + 1})})
            step = {"vectors": n}
            t = time.monotonic()
            try:
                doc = admin.create(root, {"sys_primaryType": "SysFile", "sys_name": f"vectors-{n}.txt",
                                          "sys_title": f"vectors {n}", "sys_mixinTypes": [MIXIN]})["sys_id"]
                payload = parquet(typ, rows)
                step["parquet_bytes"] = len(payload)
                emb = admin.upload("embeddings.parquet", "application/x-parquet", payload)
                admin.create(doc, {"sys_primaryType": "SysEmbeddings", "sys_name": f"_e_{typ}",
                                   "sys_title": "Embeddings", "sysemb_embeddings": {"uploadId": emb}})
                t0 = time.monotonic()
                step.update(ok=True, write_s=round(t0 - t, 2))
                step.update(_wait_indexed(admin, doc, n, rows[-1]["vector"], typ, f"/{name}", t0))
            except EngineError as e:
                step.update(_error(e), write_s=round(time.monotonic() - t, 2))
            report["vectors"].append(step)
            if not step["ok"]:
                break

        for length in NAME_STEPS:
            for enforce in (True, False):
                end = word(rng)
                stem = f"name-{length}-{'kept' if enforce else 'free'}-"
                pad = length - len(stem) - len(end) - len(".txt") - 1
                doc_name = stem + ("x" * max(pad, 0)) + "-" + end + ".txt"
                step = {"length": len(doc_name), "enforce_sys_name": enforce}
                path = f"/api/documents/{root}" + ("?enforceSysName=true" if enforce else "")
                try:
                    made = admin.call("POST", path, {"sys_primaryType": "SysFile", "sys_name": doc_name,
                                                     "sys_title": "name probe"}, retries=0)
                    stored = made.get("sys_name", "")
                    step.update(ok=True, stored_length=len(stored), stored_equal=stored == doc_name)
                    step["found_by_last_word_s"] = _wait_hxql(admin, end, made["sys_id"], f"/{name}")
                except EngineError as e:
                    step.update(_error(e))
                report["names"].append(step)
    finally:
        try:
            admin.call("DELETE", f"/api/documents/{root}")
        except EngineError as e:
            report["cleanup_error"] = str(e)[:300]
    report["largest_text_ok"] = max((s["chars"] for s in report["text"] if s["ok"]), default=0)
    report["largest_vectors_ok"] = max((s["vectors"] for s in report["vectors"] if s["ok"]), default=0)
    report["refusals"] = [s for part in ("text", "vectors", "names") for s in report[part] if not s["ok"]]
    (run / out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def _wait_indexed(admin: Client, doc: str, n: int, last: list[float], typ: str, root: str, t0: float) -> dict:
    """Time until the vector index holds all n vectors of the document, and until a vector search finds the last."""
    out = {"indexed_s": None, "searchable_s": None}
    while time.monotonic() - t0 < TIMEOUT_S and None in out.values():
        if out["indexed_s"] is None:
            got = _opensearch(OPENSEARCH, "/nuxeo_embeddings/_count", {"query": {"term": {"sysembed_docId": doc}}})
            if got["count"] >= n:
                out["indexed_s"] = round(time.monotonic() - t0, 2)
        if out["searchable_s"] is None:
            body = {"vector": last, "embeddingType": typ, "limit": 5,
                    "query": f"SELECT * FROM SysContent WHERE sys_path STARTSWITH '{root}/'"}
            hits = admin.call("POST", "/api/query/embeddings", body, retries=0)["embeddings"]
            if any(e["sysembed_docId"] == doc and same_vector(e["sysembed_vector"], last) for e in hits):
                out["searchable_s"] = round(time.monotonic() - t0, 2)
        time.sleep(0.5)
    return out


def _wait_hxql(admin: Client, token: str, node: str, root: str, timeout_s: float = 60.0) -> float | None:
    t0 = time.monotonic()
    hx = f"SELECT * FROM SysFile WHERE sys_fulltext = '{token}' AND sys_path STARTSWITH '{root}/'"
    while time.monotonic() - t0 < timeout_s:
        found = admin.call("POST", "/api/query", {"query": hx, "limit": 10}, retries=0)["documents"]
        if any(d["sys_id"] == node for d in found):
            return round(time.monotonic() - t0, 2)
        time.sleep(0.5)
    return None
