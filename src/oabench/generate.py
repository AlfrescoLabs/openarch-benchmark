"""Writes a generated corpus to disk.

Layout of the output folder:

    manifest.json            seed, size, generator version, counts, SHA-256 of every other file
    world/users.jsonl        users (name, display name, department, contractor)
    world/groups.jsonl       groups and their members ("user:x" or "group:y")
    tree/folders.jsonl       folders with their access entries and inherit flag
    tree/documents.jsonl     documents with their access entries, inherit flag and the text of each version
    oracle/readers.jsonl     effective readers per access list id; folders and documents point to one
    golden/questions.jsonl   questions with one right document and users with and without access
    golden/title_questions.jsonl   title queries for full-text search, their right documents and users

With `long_docs`, a seeded set of documents grows to size tiers up to a whole book (see long.py); documents.jsonl
then has `size_tier` on those documents, golden questions about them have `size_tier` and `depth`, and the manifest
has a `long` section. Without it, the output is the same as before.

Every file is sorted and written with fixed JSON settings, so the same seed gives byte-identical output.
"""

import hashlib
import json
from pathlib import Path

from . import GENERATOR_VERSION
from .text import GOLDEN_USERS, golden, title_golden, write_texts
from .world import World, build


def _dump(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="ascii", newline="\n") as fh:
        for row in rows:
            fh.write(_dump(row) + "\n")


def generate(seed: int, size: str, out: Path, profile: str = "engine", long_docs: bool = False) -> dict:
    world = build(seed, size, profile)
    texts, facts = write_texts(world)
    questions = golden(world, facts)
    grown = {}
    if long_docs:
        from . import long
        grown = long.grow(world, texts, facts)
        questions = long.tag_questions(world, questions, facts, grown, GOLDEN_USERS)
    title_questions = title_golden(world)
    out.mkdir(parents=True, exist_ok=True)

    acl_ids: dict[frozenset[int], str] = {}

    def acl_id(readers: frozenset[int]) -> str:
        if readers not in acl_ids:
            acl_ids[readers] = f"a{len(acl_ids):06d}"
        return acl_ids[readers]

    folder_rows = [{
        "id": f.id, "parent": f.parent, "path": f.path, "inherit": f.inherit,
        "aces": [a.to_json() for a in f.aces], "acl": acl_id(f.readers),
    } for f in world.folders]
    doc_rows = [{
        "id": d.node.id, "parent": d.node.parent, "path": d.node.path, "name": d.name,
        "inherit": d.node.inherit, "aces": [a.to_json() for a in d.node.aces], "acl": acl_id(d.node.readers),
        "acl_kind": d.acl_kind, "project": d.project, "department": d.department, "doc_type": d.doc_type,
        "author": d.author, "versions": [{"label": f"{i + 1}.0", "text": t} for i, t in enumerate(texts[d.node.id])],
        **({"size_tier": grown[d.node.id]["tier"]} if d.node.id in grown else {}),
    } for d in world.documents]

    users = world.directory.users
    files = {
        "world/users.jsonl": [{"name": u.name, "display": u.display, "department": u.department,
                               "contractor": u.contractor} for u in world.users],
        "world/groups.jsonl": [{"name": g, "members": m} for g, m in sorted(world.groups.items())],
        "tree/folders.jsonl": folder_rows,
        "tree/documents.jsonl": doc_rows,
        "oracle/readers.jsonl": [{"acl": a, "readers": sorted(users[i] for i in r)}
                                 for r, a in sorted(acl_ids.items(), key=lambda kv: kv[1])],
        "golden/questions.jsonl": questions,
        "golden/title_questions.jsonl": title_questions,
    }
    for rel, rows in files.items():
        _write_jsonl(out / rel, rows)

    manifest = {
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "size": size,
        "profile": profile,
        "counts": {
            "users": len(world.users), "groups": len(world.groups), "folders": len(world.folders),
            "documents": len(world.documents), "versions": sum(len(v) for v in texts.values()),
            "projects": len(world.projects), "access_lists": len(acl_ids), "questions": len(questions), "title_questions": len(title_questions),
            "acl_kinds": _count(d.acl_kind for d in world.documents),
        },
        "sha256": {rel: hashlib.sha256((out / rel).read_bytes()).hexdigest() for rel in sorted(files)},
    }
    if long_docs:
        from . import long
        manifest["long"] = {
            "tiers": {t: {"chars": [lo, hi], "share": share, "at_least": least}
                      for t, (lo, hi, share, least) in long.TIERS.items()},
            "depths": long.DEPTHS,
            "documents": _count(g["tier"] for g in grown.values()),
            "chars": {t: sum(g["chars"] for g in grown.values() if g["tier"] == t) for t in long.TIERS},
            "largest_chars": max((g["chars"] for g in grown.values()), default=0),
        }
    (out / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="ascii")
    return manifest


def _count(items) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        out[i] = out.get(i, 0) + 1
    return dict(sorted(out.items()))


__all__ = ["generate", "World"]
