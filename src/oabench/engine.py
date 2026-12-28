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

Load in two phases: every document with its first version, a wait until the vector index holds all of them, then
the later versions, and a second wait. With `body`, the text of each version also goes into the CinRemote ingest
property that the engine folds into `sys_fulltext`, so HXQL full-text search covers the body (see body_text). The journal in the run folder records each finished item, so a stopped load
continues with `--resume`. `check` then compares the vectors of each document in the index with the
chunks of its latest version.
"""

import base64
import io
import json
import random
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import pyarrow as pa
import pyarrow.parquet as pq

from .deploy import ADMIN_USER, OPENSEARCH, admin_password, principal_id
from .embed import DEFAULT_MODEL, Vectors, slug
from .oracle import Oracle, _rows

EVERYONE_ID = "__Everyone__"
MIXIN = "SysHasEmbeddings"
TEXT_PROPERTY = "contentLake_extractedText"


def body_text(text: str) -> dict:
    """Fields that make the body searchable by HXQL full-text, the way App for OpenArch writes them: the engine folds
    the ingest properties of the CinRemote mixin into its analysed `sys_fulltext` index. `sys_fulltextBinary` is
    sent too, as App does, but the engine does not expose it to HXQL."""
    return {"sys_fulltextBinary": text, "cin_ingestProperties": {TEXT_PROPERTY: text},
            "cin_ingestPropertyNames": [TEXT_PROPERTY]}


MIXINS = [MIXIN, "CinRemote"]


def text_mode(body: bool):
    """(fields for a version's text, mixins) for the chosen mode: title-only by default, or body text."""
    if body:
        return body_text, MIXINS
    return (lambda text: {"sys_fulltextBinary": text}), [MIXIN]
PARQUET_SCHEMA = pa.schema([
    ("id", pa.string()), ("type", pa.string()), ("vector", pa.list_(pa.float64())),
    ("text", pa.string()), ("location", pa.string()), ("blobref", pa.string()),
])


REFUSED = (502, 503, 504)  # the engine or its proxy refused the request (for example "Too many connections")


class EngineError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass
class Client:
    base: str
    user: str
    password: str
    # The loader retries refused requests; the measures do not, and count them instead.
    retry_refused: bool = True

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
                if e.code in REFUSED and self.retry_refused and attempt < retries:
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


JOURNAL = "load-journal.jsonl"
GAP_S = 120  # a pause longer than this between two journal lines is a stop, not load time


class Journal:
    """Append-only record of the load: one "start" and one "done" line per folder, document and set of later
    versions, each with a wall-clock time. A stopped load resumes from it, and the rates come from its times."""

    def __init__(self, path: Path, totals: dict[str, int], log=None, every_s: float = 60.0):
        self.path, self.totals, self.log, self.every_s = path, totals, log, every_s
        self.lock = threading.Lock()
        self.done: dict[str, dict[str, dict]] = {"folder": {}, "doc": {}, "versions": {}}
        self.started: dict[str, set[str]] = {"folder": set(), "doc": set(), "versions": set()}
        self.start_t: dict[str, dict[str, float]] = {"folder": {}, "doc": {}, "versions": {}}
        self.marks: dict[str, dict] = {}
        self.times: dict[str, list[float]] = {"folder": [], "doc": [], "versions": []}
        if path.exists():
            for line in path.read_text(encoding="ascii").splitlines():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:  # a line cut by a hard stop
                    continue
                self._apply(r)
        self.fh = path.open("a", encoding="ascii")
        self.last_log = time.monotonic()

    def _apply(self, r: dict) -> None:
        if r["e"] == "mark":
            self.marks[r["name"]] = r
        elif r["e"] == "start":
            self.started[r["k"]].add(r["id"])
            self.start_t[r["k"]][r["id"]] = r["t"]
        else:
            self.done[r["k"]][r["id"]] = r
            self.times[r["k"]].append(r["t"])

    def write(self, **r) -> None:
        r["t"] = round(time.time(), 3)
        line = json.dumps(r, sort_keys=True) + "\n"
        with self.lock:
            self.fh.write(line)
            self.fh.flush()
            self._apply(r)
            if self.log and r["e"] == "done" and time.monotonic() - self.last_log >= self.every_s:
                self.last_log = time.monotonic()
                self.log(self.progress(r["k"]))

    def in_flight(self, kind: str) -> set[str]:
        return self.started[kind] - set(self.done[kind])

    def active_s(self, kind: str) -> float:
        return active_seconds(self.times[kind])

    def progress(self, kind: str) -> str:
        n, total = len(self.done[kind]), self.totals[kind]
        recent = [x for x in self.times[kind] if x >= time.time() - 600]
        rate = (len(recent) - 1) / (recent[-1] - recent[0]) if len(recent) > 1 and recent[-1] > recent[0] else 0.0
        eta = f"{(total - n) / rate / 3600:.1f} h" if rate else "?"
        return f"load {kind}: {n}/{total} ({100 * n / max(total, 1):.1f}%), {rate:.1f}/s over 10 min, ETA {eta}"

    def close(self) -> None:
        self.fh.close()


def active_seconds(times: list[float], gap_s: float = GAP_S) -> float:
    """Time spent on a phase: the sum of the gaps between consecutive done lines, without gaps longer than gap_s."""
    ts = sorted(times)
    return round(sum(b - a for a, b in zip(ts, ts[1:]) if b - a <= gap_s), 1)


def load(data: Path, run: Path, base: str, workers: int = 16, model: str = DEFAULT_MODEL, resume: bool = False,
         log=None, body: bool = False) -> dict:
    """By default the text of each version goes only into sys_fulltextBinary, which the engine does not expose to
    HXQL, so full-text search sees names and titles (as up to version 0.2). With body, it is also written the way App
    for OpenArch writes it (see body_text), so HXQL full-text search covers the body."""
    data, run = Path(data), Path(run)
    text_fields, mixins = text_mode(body)
    manifest = json.loads((data / "manifest.json").read_text())
    vectors = Vectors(data, model)  # refuses vectors of another corpus or model, or with a bad checksum
    by_version = vectors.by_version()
    typ = slug(model)
    client = Client(base, ADMIN_USER, admin_password(run))
    root_name = f"oabench-{manifest['profile']}-{manifest['size']}-s{manifest['seed']}"
    timings: dict[str, float] = {}
    folders = list(_rows(data / "tree/folders.jsonl"))
    docs = list(_rows(data / "tree/documents.jsonl"))
    later = [d for d in docs if len(d["versions"]) > 1]

    journal_path = run / JOURNAL
    if journal_path.exists() and not resume:
        raise EngineError(f"{journal_path} exists: a load ran here already; use --resume to continue it")
    repo_root = client.call("GET", "/api/documents/path/")
    root_exists = client.status("GET", f"/api/documents/path/{quote(root_name)}") == 200
    if root_exists and not (resume and journal_path.exists()):
        raise EngineError(f"/{root_name} already exists; start from a wiped deployment")
    journal = Journal(journal_path, {"folder": len(folders), "doc": len(docs), "versions": len(later)}, log)
    resumed = bool(journal.done["folder"] or journal.started["folder"])
    mode = "body_text" if body else "title_only"
    if "mode" in journal.marks and journal.marks["mode"]["value"] != mode:
        raise EngineError(f"this load ran as {journal.marks['mode']['value']}; resume it the same way")
    if "mode" not in journal.marks:
        journal.write(e="mark", name="mode", value=mode)
    ids: dict[str, str] = {k: r["node"] for k, r in journal.done["folder"].items()}
    children: dict[str, str] = {}
    for k, r in journal.done["doc"].items():
        ids[k], children[k] = r["node"], r["child"]
    folder_path = {f["id"]: f"/{root_name}" + ("" if f["path"] == "/" else f["path"]) for f in folders}

    def node_at(path: str) -> str | None:
        try:
            return client.call("GET", f"/api/documents/path/{quote(path.lstrip('/'), safe='/')}", retries=2)["sys_id"]
        except EngineError as e:
            if e.status == 404:
                return None
            raise

    def make_folder(f):
        journal.write(e="start", k="folder", id=f["id"])
        node = node_at(folder_path[f["id"]]) if f["id"] in in_flight["folder"] else None
        if node is None:
            parent = repo_root["sys_id"] if f["parent"] is None else ids[f["parent"]]
            name = root_name if f["parent"] is None else f["path"].rsplit("/", 1)[1]
            body = {"sys_primaryType": "SysFolder", "sys_name": name, "sys_title": name}
            if (entries := acl(f)) is not None:
                body["sys_acl"] = entries
            node = client.create(parent, body)["sys_id"]
        journal.write(e="done", k="folder", id=f["id"], node=node)
        return f["id"], node

    def rows_for(doc_id: str, label: str, text: str) -> list[dict]:
        out = []
        for i in by_version[(doc_id, label)]:
            r = vectors.rows[i]
            out.append({"id": f"{doc_id}/{label}/{r['chunk']}", "vector": vectors.vector(i),
                        "text": text[r["start"]:r["end"]],
                        "location": json.dumps({"start": r["start"], "end": r["end"]})})
        return out

    def make_doc(d):
        journal.write(e="start", k="doc", id=d["id"])
        first = d["versions"][0]
        path = f"{folder_path[d['parent']]}/{d['name']}"
        # A document in flight when the load stopped may exist already, with or without its vectors child.
        doc_id = node_at(path) if d["id"] in in_flight["doc"] else None
        child_id = node_at(f"{path}/_e_{typ}") if doc_id else None
        if doc_id is None:
            blob = client.upload(d["name"], "text/plain", first["text"].encode("ascii"))
            # The corpus title when it has one (EnterpriseRAG-Bench), else the name without ".txt".
            title = d.get("title") or d["name"].removesuffix(".txt")
            body = {"sys_primaryType": "SysFile", "sys_name": d["name"], "sys_title": title,
                    "sysfile_blob": {"uploadId": blob}, **text_fields(first["text"]), "sys_mixinTypes": mixins}
            if (entries := acl(d)) is not None:
                body["sys_acl"] = entries
            doc_id = client.create(ids[d["parent"]], body)["sys_id"]
        if child_id is None:
            emb = client.upload("embeddings.parquet", "application/x-parquet",
                                parquet(typ, rows_for(d["id"], first["label"], first["text"])))
            child_id = client.create(doc_id, {"sys_primaryType": "SysEmbeddings", "sys_name": f"_e_{typ}",
                                              "sys_title": "Embeddings", "sysemb_embeddings": {"uploadId": emb}})["sys_id"]
        journal.write(e="done", k="doc", id=d["id"], node=doc_id, child=child_id)
        return d["id"], doc_id, child_id

    def new_versions(d):
        # Repeating the versions of a document that was in flight gives the same final state.
        journal.write(e="start", k="versions", id=d["id"])
        for v in d["versions"][1:]:
            blob = client.upload(d["name"], "text/plain", v["text"].encode("ascii"))
            client.update(ids[d["id"]], {"sysfile_blob": {"uploadId": blob}, **text_fields(v["text"])})
            emb = client.upload("embeddings.parquet", "application/x-parquet",
                                parquet(typ, rows_for(d["id"], v["label"], v["text"])))
            client.update(children[d["id"]], {"sysemb_embeddings": {"uploadId": emb}})
        journal.write(e="done", k="versions", id=d["id"])
        return len(d["versions"]) - 1

    in_flight = {k: journal.in_flight(k) for k in ("folder", "doc", "versions")}
    try:
        by_depth: dict[int, list[dict]] = {}
        for f in folders:
            if f["id"] not in journal.done["folder"]:
                by_depth.setdefault(0 if f["path"] == "/" else f["path"].count("/"), []).append(f)
        for depth in sorted(by_depth):
            with ThreadPoolExecutor(workers) as pool:
                ids.update(pool.map(make_folder, by_depth[depth]))
        timings["folders_s"] = journal.active_s("folder")

        todo = [d for d in docs if d["id"] not in journal.done["doc"]]
        with ThreadPoolExecutor(workers) as pool:
            for k, doc_id, child_id in pool.map(make_doc, todo):
                ids[k], children[k] = doc_id, child_id
        timings["documents_s"] = journal.active_s("doc")
        # Wait until the first vectors are indexed before the later versions replace them (once, also on resume).
        if "first_settled" in journal.marks:
            settle_first = {"wait_s": journal.marks["first_settled"]["wait_s"], "note": "settled before the resume"}
        else:
            settle_first = wait_vectors(data, run, "first", ids, by_version)
            journal.write(e="mark", name="first_settled", wait_s=settle_first["wait_s"])

        todo = [d for d in later if d["id"] not in journal.done["versions"]]
        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(new_versions, todo))
        timings["new_versions_s"] = journal.active_s("versions")
        settle_latest = wait_vectors(data, run, "latest", ids, by_version)
        tiers = _by_size_tier(docs, journal, by_version)
    finally:
        journal.close()
    updates = sum(len(d["versions"]) - 1 for d in later)
    versions = len(docs) + updates

    t = time.monotonic()
    client.call("GET", "/api/query/waitForFullTextSearchIndexing")
    timings["index_wait_s"] = round(time.monotonic() - t, 1)

    with (run / "nodes.jsonl").open("w", encoding="ascii") as fh:
        for k in sorted(ids):
            fh.write(json.dumps({"id": k, "node": ids[k]}, sort_keys=True) + "\n")
    report = {
        "root": f"/{root_name}", "workers": workers, "embedding_type": typ, "resumed": resumed, "text_mode": mode,
        "counts": {"folders": len(folders), "documents": len(docs), "versions": versions, "chunks": len(vectors.rows)},
        "timings": timings,
        "vectors_settle": {"after_first_versions": settle_first, "after_new_versions": settle_latest},
        "documents_per_s": round(len(docs) / max(timings["documents_s"], 0.1), 1),
        "new_versions_per_s": round(updates / max(timings["new_versions_s"], 0.1), 1),
        # Every chunk of every version is written once, in the first-version or the new-version phase.
        "vectors_per_s": round(len(vectors.rows) / max(timings["documents_s"] + timings["new_versions_s"], 0.1), 1),
        # Load time without stops: the write phases, the two vector waits and the full-text index wait.
        "total_s": round(sum(timings.values()) + settle_first["wait_s"] + settle_latest["wait_s"], 1),
        # Until every first-version vector is searchable: the write time plus the indexing lag after it.
        "documents_per_s_searchable": round(len(docs) / max(timings["documents_s"] + settle_first["wait_s"], 0.1), 1),
    }
    if tiers:
        report["by_size_tier"] = tiers
    (run / "load.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def _by_size_tier(docs: list[dict], journal: "Journal", by_version: dict) -> dict:
    """Write time of the first version per document, by size tier (large documents of `generate --long`; the others
    are "short"), from the start and done times in the journal. Empty when the corpus has no large documents."""
    if not any("size_tier" in d for d in docs):
        return {}
    groups: dict[str, list[tuple[float, int, int]]] = {}
    for d in docs:
        start, done = journal.start_t["doc"].get(d["id"]), journal.done["doc"].get(d["id"])
        if start is None or done is None:
            continue
        first = d["versions"][0]
        groups.setdefault(d.get("size_tier", "short"), []).append(
            (done["t"] - start, len(first["text"]), len(by_version[(d["id"], first["label"])])))
    out = {}
    for tier, rows in sorted(groups.items()):
        secs = sorted(r[0] for r in rows)
        total = sum(secs)
        out[tier] = {"documents": len(rows), "chars": sum(r[1] for r in rows), "vectors": sum(r[2] for r in rows),
                     "seconds_p50": round(secs[len(secs) // 2], 2), "seconds_max": round(secs[-1], 2),
                     "chars_per_s": round(sum(r[1] for r in rows) / max(total, 0.001)),
                     "vectors_per_s": round(sum(r[2] for r in rows) / max(total, 0.001), 1)}
    return out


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
    report = {"pairs": len(results), "mismatches": mismatches, "vector_index": vector_index(data, run),
              "denied_status": sorted({c for *_, a, o, c in results if not a}),
              "per_kind": {k: sum(1 for r in results if r[0] == k) for k in sorted(by_kind)}}
    (run / "check.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def _opensearch(opensearch: str, path: str, body: dict | None = None, retries: int = 8) -> dict:
    """A request to OpenSearch; retries 429 and 503, which a busy node answers under load."""
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(retries + 1):
        req = urllib.request.Request(opensearch + path, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < retries:
                time.sleep(min(30, 2 ** attempt))
                continue
            raise


def _vector_counts(opensearch: str) -> dict[str, int]:
    """Vectors per parent document, read page by page (composite aggregation), so a large index needs no huge reply."""
    have, after = {}, None
    while True:
        comp = {"size": 10_000, "sources": [{"d": {"terms": {"field": "sysembed_docId"}}}]}
        if after:
            comp["after"] = after
        out = _opensearch(opensearch, "/nuxeo_embeddings/_search", {"size": 0, "aggs": {"d": {"composite": comp}}})
        agg = out["aggregations"]["d"]
        have.update((b["key"]["d"], b["doc_count"]) for b in agg["buckets"])
        after = agg.get("after_key")
        if not agg["buckets"] or not after:
            return have


def vector_index(data: Path, run: Path, opensearch: str = OPENSEARCH, model: str = DEFAULT_MODEL,
                 version: str = "latest", nodes: dict | None = None, by_version: dict | None = None) -> dict:
    """Compares the vectors per document in the OpenSearch index with the chunks of its latest (or first) version.
    Reads OpenSearch directly, as an integrity check of the index (not a search result)."""
    data, run = Path(data), Path(run)
    nodes = nodes or {r["id"]: r["node"] for r in _rows(run / "nodes.jsonl")}
    by_version = by_version or Vectors(data, model).by_version()
    pick = -1 if version == "latest" else 0
    have = _vector_counts(opensearch)
    extra, missing = [], []
    for d in _rows(data / "tree/documents.jsonl"):
        want = len(by_version[(d["id"], d["versions"][pick]["label"])])
        got = have.get(nodes[d["id"]], 0)
        if got > want:
            extra.append({"doc": d["id"], "vectors": got, "expected": want, "versions": len(d["versions"])})
        elif got < want:
            missing.append({"doc": d["id"], "vectors": got, "expected": want})
    return {"documents_with_extra_vectors": len(extra), "documents_with_missing_vectors": len(missing),
            "extra": extra[:50], "missing": missing[:50]}


def wait_vectors(data: Path, run: Path, version: str, nodes: dict, by_version: dict, timeout_s: int = 3600,
                 every_s: float = 2.0, opensearch: str = OPENSEARCH) -> dict:
    """Waits until the vector index holds the expected number of vectors of the given version and the count stays
    the same between two polls (a cheap _count), then checks every document once. Returns the wait and the final
    state; documents with extra vectors are reported, not waited for."""
    pick = -1 if version == "latest" else 0
    expected = sum(len(by_version[(d["id"], d["versions"][pick]["label"])])
                   for d in _rows(Path(data) / "tree/documents.jsonl"))
    started, last = time.monotonic(), None
    while time.monotonic() - started < timeout_s:
        count = _opensearch(opensearch, "/nuxeo_embeddings/_count")["count"]
        if count >= expected and count == last:
            state = vector_index(data, run, version=version, nodes=nodes, by_version=by_version, opensearch=opensearch)
            if not state["documents_with_missing_vectors"]:
                break
        last = count
        time.sleep(every_s)
    else:
        state = vector_index(data, run, version=version, nodes=nodes, by_version=by_version, opensearch=opensearch)
    return {"wait_s": round(time.monotonic() - started, 1), "expected_vectors": expected,
            "missing": state["documents_with_missing_vectors"], "extra": state["documents_with_extra_vectors"]}