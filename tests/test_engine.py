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


def test_active_seconds_drops_stops():
    from oabench.engine import active_seconds
    assert active_seconds([0, 1, 2, 3]) == 3
    assert active_seconds([0, 1, 1000, 1001]) == 2  # the 999 s stop is not load time
    assert active_seconds([]) == 0


def test_journal_resume_state(tmp_path):
    from oabench.engine import Journal
    j = Journal(tmp_path / "j.jsonl", {"folder": 2, "doc": 3, "versions": 1})
    j.write(e="start", k="folder", id="f1")
    j.write(e="done", k="folder", id="f1", node="n1")
    j.write(e="start", k="doc", id="d1")
    j.write(e="done", k="doc", id="d1", node="n2", child="c2")
    j.write(e="start", k="doc", id="d2")
    j.write(e="mark", name="first_settled", wait_s=4.5)
    j.close()
    with (tmp_path / "j.jsonl").open("a") as fh:
        fh.write('{"e": "done", "k": "doc", "id": "d3"')  # cut by a hard stop
    j = Journal(tmp_path / "j.jsonl", {"folder": 2, "doc": 3, "versions": 1})
    assert set(j.done["doc"]) == {"d1"} and j.done["doc"]["d1"]["child"] == "c2"
    assert j.in_flight("doc") == {"d2"}
    assert j.marks["first_settled"]["wait_s"] == 4.5
    assert "1/3" in j.progress("doc")
    j.close()


def test_measures_do_not_retry_refused_requests():
    import http.server, threading
    from oabench.engine import Client, EngineError

    calls = []

    class Busy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(1)
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b'{"message":"Too many connections"}')

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Busy)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        Client(base, "u", "p", retry_refused=False).call("GET", "/x")
    except EngineError as e:
        assert e.status == 503
    assert len(calls) == 1  # counted once, not hidden in retries
    srv.shutdown()
