"""Loads a generated corpus into Alfresco with the REST API, and checks a sample against the oracle.

Mapping of the permission world:

- user:<name>   -> Alfresco person <name>
- group:<name>  -> Alfresco group GROUP_<name> (nested groups as group members)
- EVERYONE      -> GROUP_EVERYONE
- allow / deny  -> role Consumer, accessStatus ALLOWED / DENIED
- inherit       -> isInheritanceEnabled

The corpus root "/" becomes one folder under Company Home, named after the corpus, with the cl:indexed aspect so
App for OpenArch ingests everything below it.
"""

import base64
import json
import random
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .acl import Directory
from .oracle import Oracle

API = "/alfresco/api/-default-/public/alfresco/versions/1"
READ_ROLE = "Consumer"
INDEX_ASPECT = "cl:indexed"


class AlfrescoError(RuntimeError):
    pass


@dataclass
class Client:
    base: str
    user: str
    password: str

    def call(self, method: str, path: str, body=None, *, ok=(200, 201), content_type="application/json",
             raw: bytes | None = None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + API + path, data=data, method=method)
        token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
        if data is not None:
            req.add_header("Content-Type", content_type)
        for attempt in range(5):
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    text = resp.read()
                    return resp.status, json.loads(text) if text else None
            except urllib.error.HTTPError as e:
                if e.code in ok:
                    return e.code, None
                if e.code in (502, 503, 504) and attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise AlfrescoError(f"{method} {path}: HTTP {e.code} {e.read()[:300]!r}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < 4:
                    time.sleep(2 ** attempt)
                    continue
                raise AlfrescoError(f"{method} {path}: {e}") from None
        raise AssertionError("unreachable")

    def status(self, method: str, path: str) -> int:
        try:
            code, _ = self.call(method, path, ok=())
            return code
        except AlfrescoError as e:
            msg = str(e)
            for code in (401, 403, 404):
                if f"HTTP {code}" in msg:
                    return code
            raise


def admin_from_setup(setup: Path) -> tuple[str, str]:
    """Reads the Alfresco admin login from the settings file of an openarch-app setup. Never prints it."""
    values = {}
    for line in (setup / ".env.local").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values.get("ALFRESCO_ADMIN_USER", "admin"), values.get("ALFRESCO_ADMIN_PASSWORD", "admin")


def authority(principal: str) -> str:
    if principal == "EVERYONE":
        return "GROUP_EVERYONE"
    kind, name = principal.split(":", 1)
    return name if kind == "user" else f"GROUP_{name}"


def permissions(row: dict) -> dict:
    return {
        "isInheritanceEnabled": row["inherit"],
        "locallySet": [{"authorityId": authority(a["principal"]), "name": READ_ROLE,
                        "accessStatus": "DENIED" if a["access"] == "deny" else "ALLOWED"} for a in row["aces"]],
    }


def _rows(path: Path):
    with path.open(encoding="ascii") as fh:
        for line in fh:
            yield json.loads(line)


def _multipart(fields: dict[str, str], filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="filedata"; filename="{filename}"\r\n'
                 f"Content-Type: text/plain\r\n\r\n".encode() + content + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def load(data: Path, state: Path, client: Client, user_password: str, workers: int = 8) -> dict:
    data, state = Path(data), Path(state)
    state.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((data / "manifest.json").read_text())
    root_name = f"oabench-{manifest['size']}-s{manifest['seed']}"
    timings = {}

    t = time.monotonic()
    users = list(_rows(data / "world/users.jsonl"))

    def person(u):
        first, last = u["display"].split(" ", 1)
        client.call("POST", "/people", {"id": u["name"], "firstName": first, "lastName": last,
                                        "email": f"{u['name']}@example.com", "password": user_password},
                    ok=(201, 409))

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(person, users))
    groups = list(_rows(data / "world/groups.jsonl"))
    for g in groups:
        client.call("POST", "/groups", {"id": g["name"], "displayName": g["name"]}, ok=(201, 409))

    def members(g):
        for m in g["members"]:
            kind, name = m.split(":", 1)
            client.call("POST", f"/groups/GROUP_{quote(g['name'])}/members",
                        {"id": name if kind == "user" else f"GROUP_{name}",
                         "memberType": "PERSON" if kind == "user" else "GROUP"}, ok=(201, 409))

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(members, groups))
    timings["users_and_groups_s"] = round(time.monotonic() - t, 1)

    t = time.monotonic()
    code, existing = client.call("GET", f"/nodes/-root-/children?where=(isFolder=true)&maxItems=1000")
    if any(e["entry"]["name"] == root_name for e in existing["list"]["entries"]):
        raise AlfrescoError(f"folder {root_name} already exists under Company Home; remove it first")
    ids: dict[str, str] = {}
    folders = list(_rows(data / "tree/folders.jsonl"))
    by_depth: dict[int, list[dict]] = {}
    for f in folders:
        by_depth.setdefault(0 if f["path"] == "/" else f["path"].count("/"), []).append(f)

    def make_folder(f):
        parent = "-root-" if f["parent"] is None else ids[f["parent"]]
        name = root_name if f["parent"] is None else f["path"].rsplit("/", 1)[1]
        body = {"name": name, "nodeType": "cm:folder", "permissions": permissions(f)}
        if f["parent"] is None:
            body["aspectNames"] = [INDEX_ASPECT]
        _, resp = client.call("POST", f"/nodes/{parent}/children", body, ok=(201,))
        return f["id"], resp["entry"]["id"]

    for depth in sorted(by_depth):  # parents before children
        with ThreadPoolExecutor(workers) as pool:
            ids.update(pool.map(make_folder, by_depth[depth]))
    timings["folders_s"] = round(time.monotonic() - t, 1)

    t = time.monotonic()
    docs = list(_rows(data / "tree/documents.jsonl"))

    def make_doc(d):
        parent = ids[d["parent"]]
        first = d["versions"][0]["text"].encode("ascii")
        if d["aces"] or not d["inherit"]:
            _, resp = client.call("POST", f"/nodes/{parent}/children",
                                  {"name": d["name"], "nodeType": "cm:content", "permissions": permissions(d)})
            node = resp["entry"]["id"]
            client.call("PUT", f"/nodes/{node}/content?majorVersion=true", raw=first, content_type="text/plain")
        else:
            raw, ctype = _multipart({"name": d["name"], "nodeType": "cm:content", "majorVersion": "true"},
                                    d["name"], first)
            _, resp = client.call("POST", f"/nodes/{parent}/children", raw=raw, content_type=ctype)
            node = resp["entry"]["id"]
        for v in d["versions"][1:]:
            client.call("PUT", f"/nodes/{node}/content?majorVersion=true", raw=v["text"].encode("ascii"),
                        content_type="text/plain")
        return d["id"], node

    with ThreadPoolExecutor(workers) as pool:
        doc_ids = dict(pool.map(make_doc, docs))
    timings["documents_s"] = round(time.monotonic() - t, 1)
    ids.update(doc_ids)

    with (state / "nodes.jsonl").open("w", encoding="ascii") as fh:
        for k in sorted(ids):
            fh.write(json.dumps({"id": k, "node": ids[k]}, sort_keys=True) + "\n")
    report = {
        "corpus": {"size": manifest["size"], "seed": manifest["seed"], "sha256": manifest["sha256"]},
        "root": root_name, "root_node": ids[folders[0]["id"]],
        "counts": {"users": len(users), "groups": len(groups), "folders": len(folders), "documents": len(docs)},
        "timings": timings,
        "documents_per_s": round(len(docs) / max(timings["documents_s"], 0.1), 1),
    }
    (state / "load.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def check(data: Path, state: Path, base: str, user_password: str, per_kind: int = 40, seed: int = 1,
          workers: int = 8) -> dict:
    """As each test user, opens a sample of documents in Alfresco and compares the answer with the oracle.
    The sample covers every kind of access list, with users who may read and users who may not."""
    data, state = Path(data), Path(state)
    oracle = Oracle(data)
    nodes = {r["id"]: r["node"] for r in _rows(state / "nodes.jsonl")}
    users = [u["name"] for u in _rows(data / "world/users.jsonl")]
    docs = list(_rows(data / "tree/documents.jsonl"))
    rng = random.Random(seed)
    groups = {g["name"]: g["members"] for g in _rows(data / "world/groups.jsonl")}
    directory = Directory(users, groups)
    folders = {f["id"]: f for f in _rows(data / "tree/folders.jsonl")}
    by_kind: dict[str, list[dict]] = {}
    for d in docs:
        by_kind.setdefault(d["acl_kind"], []).append(d)
    # Documents below a folder that denies a group: probe the members of that group who would read without it.
    denied_below = []
    for d in docs:
        node = folders.get(d["parent"])
        while node is not None:
            if any(a["access"] == "deny" for a in node["aces"]):
                denied_below.append((d, node))
                break
            node = folders.get(node["parent"]) if node["parent"] else None
    if denied_below:
        by_kind["folder_deny"] = []
        for d, node in rng.sample(denied_below, min(per_kind * 5, len(denied_below))):
            denied = set()
            for a in node["aces"]:
                if a["access"] == "deny":
                    denied |= {users[i] for i in directory.principal_users(a["principal"])}
            # Prefer users who would read the document without the deny: the readers of the folder's parent.
            would_read = sorted(denied & oracle.readers[folders[node["parent"]]["acl"]])
            pool = would_read or sorted(denied)
            by_kind["folder_deny"].append({**d, "_probe": rng.sample(pool, min(3, len(pool)))})
    pairs = []
    for kind in sorted(by_kind):
        for d in rng.sample(by_kind[kind], min(per_kind, len(by_kind[kind]))):
            readers = sorted(oracle.readers_of(d["id"]))
            others = sorted(set(users) - set(readers))
            chosen = rng.sample(readers, min(2, len(readers))) + rng.sample(others, min(2, len(others)))
            chosen += [a["principal"].removeprefix("user:") for a in d["aces"] if a["access"] == "deny"]
            chosen += d.get("_probe", [])
            pairs += [(kind, d["id"], u) for u in dict.fromkeys(chosen)]

    def probe(p):
        kind, doc, user = p
        code = Client(base, user, user_password).status("GET", f"/nodes/{nodes[doc]}")
        if code not in (200, 403):
            raise AlfrescoError(f"unexpected HTTP {code} for {user} on {doc}")
        return kind, doc, user, code == 200, oracle.may_read(user, doc)

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(probe, pairs))
    mismatches = [{"kind": k, "doc": d, "user": u, "alfresco": a, "oracle": o} for k, d, u, a, o in results if a != o]
    report = {"pairs": len(results), "mismatches": mismatches,
              "per_kind": {k: sum(1 for r in results if r[0] == k) for k in sorted(by_kind)}}
    (state / "check.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report
