"""Answers "may user U read document D" from a generated corpus, without calling any source."""

import hashlib
import json
from pathlib import Path

from .acl import Ace, Directory, may_read


def _rows(path: Path):
    with path.open(encoding="ascii") as fh:
        for line in fh:
            yield json.loads(line)


class Oracle:
    def __init__(self, data: Path):
        self.data = Path(data)
        self.readers = {r["acl"]: frozenset(r["readers"]) for r in _rows(self.data / "oracle/readers.jsonl")}
        self.doc_acl = {d["id"]: d["acl"] for d in _rows(self.data / "tree/documents.jsonl")}

    def may_read(self, user: str, doc_id: str) -> bool:
        return user in self.readers[self.doc_acl[doc_id]]

    def readers_of(self, doc_id: str) -> frozenset[str]:
        return self.readers[self.doc_acl[doc_id]]


def verify(data: Path) -> list[str]:
    """Checks a corpus folder: file checksums, and the stored readers against the permission rule applied directly
    to every user and document. Returns a list of problems (empty when all is well)."""
    data = Path(data)
    manifest = json.loads((data / "manifest.json").read_text())
    problems = [f"checksum mismatch: {rel}" for rel, sha in manifest["sha256"].items()
                if hashlib.sha256((data / rel).read_bytes()).hexdigest() != sha]
    users = [u["name"] for u in _rows(data / "world/users.jsonl")]
    groups = {g["name"]: g["members"] for g in _rows(data / "world/groups.jsonl")}
    directory = Directory(users, groups)
    principals = {u: directory.principals_of(u) for u in users}
    nodes = {}
    for row in _rows(data / "tree/folders.jsonl"):
        nodes[row["id"]] = row
    oracle = Oracle(data)

    def chain(node):
        out = []
        while node is not None:
            out.append(([Ace(a["principal"], a["access"]) for a in node["aces"]], node["inherit"]))
            node = nodes.get(node["parent"]) if node["parent"] else None
        return out

    for doc in _rows(data / "tree/documents.jsonl"):
        c = chain(doc)
        stored = oracle.readers[doc["acl"]]
        for u in users:
            if may_read(c, principals[u]) != (u in stored):
                problems.append(f"oracle mismatch: {u} on {doc['id']}")
    return problems
