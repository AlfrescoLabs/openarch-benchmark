from oabench.generate import generate
from oabench.oracle import Oracle
from oabench.alfresco import _rows
from oabench.permissions import allow_union


def test_allow_union_is_oracle_without_deny(tmp_path):
    data = tmp_path / "c"
    generate(42, "1k", data)
    oracle = Oracle(data)
    union = allow_union(data)
    docs = list(_rows(data / "tree/documents.jsonl"))
    for d in docs:
        assert oracle.readers_of(d["id"]) <= union[d["id"]]
    # Deny entries are the only reason the two differ.
    differ = [d for d in docs if oracle.readers_of(d["id"]) != union[d["id"]]]
    assert differ
    assert all(d["acl_kind"] == "deny_user" or "/Contracts/" in d["path"] for d in differ)
