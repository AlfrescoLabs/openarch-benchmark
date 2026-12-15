import io

import pyarrow.parquet as pq
import pytest

from oabench.deploy import principal_id
from oabench.engine import acl, parquet


def test_acl_mapping():
    row = {"id": "f1", "inherit": False, "aces": [{"principal": "group:dept-finance", "access": "allow"},
                                                   {"principal": "user:bram.hart", "access": "allow"},
                                                   {"principal": "EVERYONE", "access": "allow"}]}
    assert acl(row) == [
        {"group": {"id": principal_id("group", "dept-finance")}, "permission": "Read", "granted": True},
        {"user": {"id": principal_id("user", "bram.hart")}, "permission": "Read", "granted": True},
        {"user": {"id": "__Everyone__"}, "permission": "Read", "granted": True},
        {"user": {"id": "__Everyone__"}, "permission": "Everything", "granted": False},
    ]
    assert acl({"id": "d1", "inherit": True, "aces": []}) is None


def test_acl_refuses_deny():
    with pytest.raises(ValueError, match="no Read deny"):
        acl({"id": "d1", "inherit": True, "aces": [{"principal": "user:x", "access": "deny"}]})


def test_parquet_has_the_five_columns():
    data = parquet("t", [{"id": "d1/1.0/0", "vector": [0.5, 0.25], "text": "hi", "location": "{}"}])
    table = pq.read_table(io.BytesIO(data))
    assert table.column_names == ["id", "type", "vector", "text", "location", "blobref"]
    assert table.to_pylist()[0]["vector"] == [0.5, 0.25]
