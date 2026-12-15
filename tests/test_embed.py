import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from oabench import embed
from oabench.generate import generate


def fake_vector(text: str, dim: int = 8) -> list[float]:
    h = hashlib.sha256(text.encode()).digest()
    return [b / 255 for b in h[:dim]]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        out = {"data": [{"index": i, "embedding": fake_vector(t)} for i, t in enumerate(body["input"])]}
        raw = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch):
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(embed, "model_digest", lambda model: "sha256:test")
    yield f"http://127.0.0.1:{httpd.server_port}/v1"
    httpd.shutdown()


def test_chunks_cover_paragraphs_and_respect_size():
    text = "Title\n\nHeader line.\n\n" + "\n\n".join(("Sentence number %d. " % i) * 30 for i in range(5)) + "\n"
    spans = embed.chunks(text)
    assert all(e - s <= embed.MAX_CHARS for s, e in spans)
    joined = "".join(text[s:e] for s, e in spans)
    assert joined.replace("\n", "").replace(" ", "") == text.replace("\n", "").replace(" ", "")


def test_compute_store_and_check(tmp_path, server):
    data = tmp_path / "c"
    generate(42, "1k", data)
    meta = embed.compute(data, "test/model", server, batch=32, log=lambda m: None)
    v = embed.Vectors(data, "test/model")
    assert v.dim == 8 and len(v.rows) == meta["chunks"] > 1000
    docs = {d["id"]: d for d in map(json.loads, (data / "tree/documents.jsonl").open())}
    r = v.rows[5]
    text = next(x["text"] for x in docs[r["doc"]]["versions"] if x["label"] == r["version"])
    assert v.vector(5) == pytest.approx(fake_vector(text[r["start"]:r["end"]]), abs=1e-6)
    assert embed.check(data, "test/model", server)["min_cosine"] > 0.9999
    # Tampered vectors are refused.
    with (data / "embeddings/test-model/vectors.f32").open("r+b") as fh:
        fh.write(b"\x00\x00\x00\x00")
    with pytest.raises(ValueError, match="checksum"):
        embed.Vectors(data, "test/model")
