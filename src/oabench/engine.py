"""Loads a corpus into Hyland OpenArch through its REST API, and checks a sample against the oracle.

Mapping of the permission world:

- user:<name>   -> {"user": {"id": <id>}}, the id of the users file (deploy.principal_id)
- group:<name>  -> {"group": {"id": <id>}}; the users file holds the groups flat
- EVERYONE      -> {"user": {"id": "__Everyone__"}}
- allow         -> {"permission": "Read", "granted": true}
- inherit false -> one last entry {"user": {"id": "__Everyone__"}, "permission": "Everything", "granted": false}

The corpus root "/" becomes the folder /oabench-<profile>-<size>-s<seed>. Each document is a SysFile: the text of its
first version as the file and as the full text, and its vectors as the Parquet child _e_<embedding type>. A later
version replaces the file, the full text and the vectors.
"""

import base64
import io
import json
import random
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import pyarrow as pa
import pyarrow.parquet as pq

from .deploy import ADMIN_USER, admin_password, principal_id
from .embed import DEFAULT_MODEL, Vectors, slug
from .oracle import Oracle, _rows

EVERYONE_ID = "__Everyone__"
MIXIN = "SysHasEmbeddings"
PARQUET_SCHEMA = pa.schema([
    ("id", pa.string()), ("type", pa.string()), ("vector", pa.list_(pa.float64())),
    ("text", pa.string()), ("location", pa.string()), ("blobref", pa.string()),
])


class EngineError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass
class Client:
    base: str
    user: str
    password: str

    def call(self, method: str, path: str, body=None, *, raw: bytes | None = None,
             content_type: str = "application/json", retries: int = 4):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode())
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", content_type)
        for attempt in range(retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    text = resp.read()
                    return json.loads(text) if text else None
            except urllib.error.HTTPError as e:
                if e.code in (502, 503, 504) and attempt < retries:
                    time.sleep(2 ** attempt)
                    continue
                raise EngineError(f"{method} {path}: HTTP {e.code} {e.read()[:300]!r}", e.code) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < retries:
                    time.sleep(2 ** attempt)
                    continue
                raise EngineError(f"{method} {path}: {e}") from None
        raise AssertionError("unreachable")

    def status(self, method: str, path: str, body=None) -> int:
        try:
            self.call(method, path, body, retries=0)
            return 200
        except EngineError as e:
            if e.status is None:
                raise
            return e.status

    def upload(self, name: str, mime: str, data: bytes) -> str:
        out = self.call("POST", f"/api/upload?fileName={quote(name)}&mimeType={quote(mime)}", raw=data,
                        content_type="application/octet-stream")
        return out["id"]

    def create(self, parent_id: str, body: dict) -> dict:
        return self.call("POST", f"/api/documents/{parent_id}?enforceSysName=true", body)

    def update(self, doc_id: str, body: dict) -> dict:
        return self.call("PUT", f"/api/documents/{doc_id}", body)


def ace(principal: str) -> dict:
    if principal == "EVERYONE":
        who = {"user": {"id": EVERYONE_ID}}
    else:
        kind, name = principal.split(":", 1)
        who = {kind: {"id": principal_id(kind, name)}}
    return {**who, "permission": "Read", "granted": True}


def acl(row: dict) -> list[dict] | None:
    """sys_acl of a folder or document row; None when it only inherits."""
    if any(a["access"] != "allow" for a in row["aces"]):
        raise ValueError(f"{row['id']}: Hyland OpenArch stores no Read deny; use the engine profile")
    out = [ace(a["principal"]) for a in row["aces"]]
    if not row["inherit"]:
        out.append({"user": {"id": EVERYONE_ID}, "permission": "Everything", "granted": False})
    return out or None


def parquet(typ: str, rows: list[dict]) -> bytes:
    table = pa.table({
        "id": [r["id"] for r in rows], "type": [typ] * len(rows), "vector": [r["vector"] for r in rows],
        "text": [r["text"] for r in rows], "location": [r["location"] for r in rows], "blobref": [None] * len(rows),
    }, schema=PARQUET_SCHEMA)
    buf = io.BytesIO()
    pq.write_table(table, buf, compression="snappy")
    return buf.getvalue()


def load(data: Path, run: Path, base: str, workers: int = 8, model: str = DEFAULT_MODEL) -> dict:
    data, run = Path(data), Path(run)
    manifest = json.loads((data / "manifest.json").read_text())
    vectors = Vectors(data, model)  # refuses vectors of another corpus or model, or with a bad checksum
    by_version = vectors.by_version()
    typ = slug(model)
    client = Client(base, ADMIN_USER, admin_password(run))
    root_name = f"oabench-{manifest['profile']}-{manifest['size']}-s{manifest['seed']}"
    timings: dict[str, float] = {}

    repo_root = client.call("GET", "/api/documents/path/")
    if client.status("GET", f"/api/documents/path/{quote(root_name)}") == 200:
        raise EngineError(f"/{root_name} already exists; start from a wiped deployment")

    t = time.monotonic()
    ids: dict[str, str] = {}
    folders = list(_rows(data / "tree/folders.jsonl"))
    by_depth: dict[int, list[dict]] = {}
    for f in folders:
        by_depth.setdefault(0 if f["path"] == "/" else f["path"].count("/"), []).append(f)

    def make_folder(f):
        parent = repo_root["sys_id"] if f["parent"] is None else ids[f["parent"]]
        name = root_name if f["parent"] is None else f["path"].rsplit("/", 1)[1]
        body = {"sys_primaryType": "SysFolder", "sys_name": name, "sys_title": name}
        if (entries := acl(f)) is not None:
            body["sys_acl"] = entries
        return f["id"], client.create(parent, body)["sys_id"]

    for depth in sorted(by_depth):
        with ThreadPoolExecutor(workers) as pool:
            ids.update(pool.map(make_folder, by_depth[depth]))
    timings["folders_s"] = round(time.monotonic() - t, 1)

    def rows_for(doc_id: str, label: str, text: str) -> list[dict]:
        out = []
        for i in by_version[(doc_id, label)]:
            r = vectors.rows[i]
            out.append({"id": f"{doc_id}/{label}/{r['chunk']}", "vector": vectors.vector(i),
                        "text": text[r["start"]:r["end"]],
                        "location": json.dumps({"start": r["start"], "end": r["end"]})})
        return out

    def make_doc(d):
        first = d["versions"][0]
        blob = client.upload(d["name"], "text/plain", first["text"].encode("ascii"))
        body = {"sys_primaryType": "SysFile", "sys_name": d["name"], "sys_title": d["name"].removesuffix(".txt"),
                "sysfile_blob": {"uploadId": blob}, "sys_fulltextBinary": first["text"], "sys_mixinTypes": [MIXIN]}
        if (entries := acl(d)) is not None:
            body["sys_acl"] = entries
        doc = client.create(ids[d["parent"]], body)
        emb = client.upload("embeddings.parquet", "application/x-parquet",
                            parquet(typ, rows_for(d["id"], first["label"], first["text"])))
        child = client.create(doc["sys_id"], {"sys_primaryType": "SysEmbeddings", "sys_name": f"_e_{typ}",
                                              "sys_title": "Embeddings", "sysemb_embeddings": {"uploadId": emb}})
        for v in d["versions"][1:]:
            blob = client.upload(d["name"], "text/plain", v["text"].encode("ascii"))
            client.update(doc["sys_id"], {"sysfile_blob": {"uploadId": blob}, "sys_fulltextBinary": v["text"]})
            emb = client.upload("embeddings.parquet", "application/x-parquet",
                                parquet(typ, rows_for(d["id"], v["label"], v["text"])))
            client.update(child["sys_id"], {"sysemb_embeddings": {"uploadId": emb}})
        return d["id"], doc["sys_id"], len(d["versions"])

    t = time.monotonic()
    docs = list(_rows(data / "tree/documents.jsonl"))
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(make_doc, docs))
    timings["documents_s"] = round(time.monotonic() - t, 1)
    ids.update((k, v) for k, v, _ in results)
    versions = sum(n for _, _, n in results)

    t = time.monotonic()
    client.call("GET", "/api/query/waitForFullTextSearchIndexing")
    timings["index_wait_s"] = round(time.monotonic() - t, 1)

    with (run / "nodes.jsonl").open("w", encoding="ascii") as fh:
        for k in sorted(ids):
            fh.write(json.dumps({"id": k, "node": ids[k]}, sort_keys=True) + "\n")
    report = {
        "root": f"/{root_name}", "workers": workers, "embedding_type": typ,
        "counts": {"folders": len(folders), "documents": len(docs), "versions": versions, "chunks": len(vectors.rows)},
        "timings": timings,
        "documents_per_s": round(len(docs) / max(timings["documents_s"], 0.1), 1),
        "versions_per_s": round(versions / max(timings["documents_s"], 0.1), 1),
    }
    (run / "load.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def check(data: Path, run: Path, base: str, user_password: str, per_kind: int = 40, seed: int = 1,
          workers: int = 8) -> dict:
    """As each test user, reads a sample of documents and compares the answer with the oracle; the administrator
    must read every sampled document."""
    data, run = Path(data), Path(run)
    oracle = Oracle(data)
    nodes = {r["id"]: r["node"] for r in _rows(run / "nodes.jsonl")}
    users = [u["name"] for u in _rows(data / "world/users.jsonl")]
    rng = random.Random(seed)
    by_kind: dict[str, list[dict]] = {}
    for d in _rows(data / "tree/documents.jsonl"):
        by_kind.setdefault(d["acl_kind"], []).append(d)
    pairs = []
    for kind in sorted(by_kind):
        for d in rng.sample(by_kind[kind], min(per_kind, len(by_kind[kind]))):
            readers = sorted(oracle.readers_of(d["id"]))
            others = sorted(set(users) - set(readers))
            chosen = rng.sample(readers, min(2, len(readers))) + rng.sample(others, min(2, len(others)))
            pairs += [(kind, d["id"], u, user_password) for u in chosen]
            pairs.append((kind, d["id"], ADMIN_USER, admin_password(run)))

    def probe(p):
        kind, doc, user, password = p
        code = Client(base, user, password).status("GET", f"/api/documents/{nodes[doc]}")
        if code not in (200, 403, 404):
            raise EngineError(f"unexpected HTTP {code} for {user} on {doc}")
        expected = True if user == ADMIN_USER else oracle.may_read(user, doc)
        return kind, doc, user, code == 200, expected, code

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(probe, pairs))
    mismatches = [{"kind": k, "doc": d, "user": u, "engine": a, "oracle": o, "http": c}
                  for k, d, u, a, o, c in results if a != o]
    report = {"pairs": len(results), "mismatches": mismatches,
              "denied_status": sorted({c for *_, a, o, c in results if not a}),
              "per_kind": {k: sum(1 for r in results if r[0] == k) for k in sorted(by_kind)}}
    (run / "check.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report
