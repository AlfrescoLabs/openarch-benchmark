import hashlib
import json
from pathlib import Path

import pytest

from oabench.generate import generate
from oabench.oracle import Oracle, verify


def rows(path: Path):
    return [json.loads(line) for line in path.open()]


@pytest.fixture(scope="module", params=["engine", "full"])
def corpus(request, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("c") / f"{request.param}-1k"
    generate(42, "1k", out, request.param)
    return out


def tree_hash(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def profile(corpus: Path) -> str:
    return json.loads((corpus / "manifest.json").read_text())["profile"]


def test_same_seed_gives_identical_bytes(corpus, tmp_path):
    generate(42, "1k", tmp_path / "again", profile(corpus))
    assert tree_hash(corpus) == tree_hash(tmp_path / "again")


def test_other_seed_differs(corpus, tmp_path):
    generate(7, "1k", tmp_path / "other", profile(corpus))
    assert tree_hash(corpus)["tree/documents.jsonl"] != tree_hash(tmp_path / "other")["tree/documents.jsonl"]


def test_oracle_matches_rule_for_every_pair(corpus):
    assert verify(corpus) == []


def test_permission_world(corpus):
    oracle = Oracle(corpus)
    users = {u["name"]: u for u in rows(corpus / "world/users.jsonl")}
    contractors = {n for n, u in users.items() if u["contractor"]}
    docs = rows(corpus / "tree/documents.jsonl")
    inherited = [d for d in docs if d["acl_kind"] == "inherited"]

    public = [d for d in inherited if "/Public/" in d["path"]]
    assert public and all(oracle.readers_of(d["id"]) == set(users) for d in public)

    contracts = [d for d in inherited if "/Contracts/" in d["path"]]
    assert contracts and all(not (oracle.readers_of(d["id"]) & contractors) for d in contracts)

    company = [d for d in inherited if d["path"].startswith("/Company/")]
    assert company and all(oracle.readers_of(d["id"]) == set(users) - contractors for d in company)

    for d in docs:
        if d["acl_kind"] == "deny_user":
            denied = d["aces"][0]["principal"].removeprefix("user:")
            assert not oracle.may_read(denied, d["id"])


def test_golden_users(corpus):
    oracle = Oracle(corpus)
    questions = rows(corpus / "golden/questions.jsonl")
    assert questions
    for q in questions:
        doc = q["expected_doc_ids"][0]
        assert all(oracle.may_read(u, doc) for u in q["users_with_access"])
        assert not any(oracle.may_read(u, doc) for u in q["users_without_access"])


def test_each_fact_in_latest_version_only_once(corpus):
    docs = {d["id"]: d for d in rows(corpus / "tree/documents.jsonl")}
    for q in rows(corpus / "golden/questions.jsonl"):
        latest = docs[q["expected_doc_ids"][0]]["versions"][-1]["text"]
        assert q["answer"] in latest
        for stale in q["stale_answers"]:
            assert stale in docs[q["expected_doc_ids"][0]]["versions"][0]["text"]


def test_verify_catches_a_wrong_reader(corpus, tmp_path):
    import shutil
    bad = tmp_path / "bad"
    shutil.copytree(corpus, bad)
    path = bad / "oracle/readers.jsonl"
    lines = path.read_text().splitlines()
    first = json.loads(lines[0])
    first["readers"] = first["readers"][1:]
    lines[0] = json.dumps(first)
    path.write_text("\n".join(lines) + "\n")
    problems = verify(bad)
    assert any(p.startswith("checksum mismatch") for p in problems)
    assert any(p.startswith("oracle mismatch") for p in problems)


def test_no_empty_paragraphs(corpus):
    for d in rows(corpus / "tree/documents.jsonl"):
        for v in d["versions"]:
            assert "\n\n\n" not in v["text"] and not v["text"].endswith("\n\n")


def test_engine_profile_has_no_read_deny(tmp_path):
    generate(42, "1k", tmp_path / "e", "engine")
    rows_ = rows(tmp_path / "e/tree/folders.jsonl") + rows(tmp_path / "e/tree/documents.jsonl")
    assert not [r for r in rows_ if any(a["access"] == "deny" for a in r["aces"])]
    kinds = {d["acl_kind"] for d in rows(tmp_path / "e/tree/documents.jsonl")}
    assert "user_list" in kinds and "deny_user" not in kinds


def test_title_questions(corpus):
    oracle = Oracle(corpus)
    docs = {d["id"]: d for d in rows(corpus / "tree/documents.jsonl")}
    qs = rows(corpus / "golden/title_questions.jsonl")
    assert qs
    for q in qs:
        words = set(q["query"].lower().split())
        for d in q["expected_doc_ids"]:
            title = docs[d]["name"].lower().replace("-", " ").replace(".txt", "")
            assert words <= set(title.split())
        assert all(any(oracle.may_read(u, d) for d in q["expected_doc_ids"]) for u in q["users_with_access"])
        assert not any(oracle.may_read(u, d) for u in q["users_without_access"] for d in q["expected_doc_ids"])
