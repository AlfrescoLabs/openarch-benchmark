"""Computes the embeddings of a corpus once, with a pinned local model, and stores them next to the corpus.

Chunking rule (fixed, version CHUNK_RULE): split the text of each document version at blank lines into paragraphs,
then pack whole paragraphs into chunks of at most MAX_CHARS characters, in order, with no overlap. A paragraph
longer than MAX_CHARS is split at sentence ends (". "). A chunk the model refuses as longer than its token limit
(dense code or data can pass 512 tokens in 1000 characters) is split in two at the space nearest its middle, again
until each part fits; chunks are then numbered in order. Every version of every document is embedded. Version v1
of the rule had no such split; it gives the same chunks whenever no chunk is too long.

Output in <corpus>/embeddings/<model slug>/:

    chunks.jsonl   one line per chunk: document id, version label, chunk number, start and end offsets in the text
    vectors.f32    the vectors, float32 little-endian, one row of `dim` values per line of chunks.jsonl
    meta.json      model name and digest, server, dimension, chunk rule, counts, compute time, SHA-256 of the
                   two files above and of the corpus documents file
"""

import array
import hashlib
import json
import math
import mmap
import random
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .oracle import _rows

CHUNK_RULE = "paragraphs-1000-v2"
MAX_CHARS = 1000
DEFAULT_MODEL = "ai/mxbai-embed-large"
DEFAULT_URL = "http://localhost:12434/engines/v1"


def slug(model: str) -> str:
    """Embedding type name for a model: lowercase, characters other than letters, digits, ".", "_" and "-" become "-"
    (ai/mxbai-embed-large -> ai-mxbai-embed-large), as the CLI for OpenArch writes it."""
    return "".join(c if c.isalnum() or c in "._-" else "-" for c in model.lower())


def chunks(text: str) -> list[tuple[int, int]]:
    """Start and end offsets of each chunk of `text`."""
    spans, pos = [], 0
    for para in text.split("\n\n"):
        start = text.index(para, pos)
        end = start + len(para)
        pos = end
        if not para.strip():
            continue
        while end - start > MAX_CHARS:  # split a long paragraph at the last sentence end that fits
            cut = text.rfind(". ", start, start + MAX_CHARS)
            cut = cut + 1 if cut > start else start + MAX_CHARS
            spans.append((start, cut))
            start = cut + 1 if text[cut:cut + 1] == " " else cut
        spans.append((start, end))
    out: list[list[int]] = []
    for s, e in spans:  # pack whole pieces up to MAX_CHARS
        if out and e - out[-1][0] <= MAX_CHARS:
            out[-1][1] = e
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def model_digest(model: str) -> str | None:
    try:
        out = subprocess.run(["docker", "model", "inspect", model], capture_output=True, text=True, timeout=30)
        return json.loads(out.stdout)["id"] if out.returncode == 0 else None
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return None


class TooLong(RuntimeError):
    """The model server refused an input as longer than its token limit."""


def _embed(url: str, model: str, inputs: list[str]) -> list[list[float]]:
    req = urllib.request.Request(url + "/embeddings", data=json.dumps({"model": model, "input": inputs}).encode(),
                                 headers={"Content-Type": "application/json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.load(resp)["data"]
            return [d["embedding"] for d in sorted(data, key=lambda d: d["index"])]
        except urllib.error.HTTPError as e:
            body = e.read()
            if e.code == 500 and b"too large" in body:
                raise TooLong(body[:200].decode(errors="replace")) from None
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
        except OSError:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


def _fit(url: str, model: str, part: list[tuple[dict, str]]) -> list[tuple[dict, str, list[float]]]:
    """Embeds a batch. If the server refuses one input as too long, embeds the inputs one by one and splits each
    refused one in two at the space nearest its middle, until every part fits."""
    try:
        return [(r, t, v) for (r, t), v in zip(part, _embed(url, model, [t for _, t in part]))]
    except TooLong:
        if len(part) > 1:
            return [x for item in part for x in _fit(url, model, [item])]
    (row, text), = part
    mid = len(text) // 2
    cut = min((i for i in range(len(text)) if text[i] == " "), key=lambda i: abs(i - mid), default=mid)
    cut = cut if 0 < cut < len(text) else mid
    if cut == 0:
        raise TooLong(f"{row['doc']}: a chunk of {len(text)} characters does not fit")
    left = {**row, "end": row["start"] + cut}
    right = {**row, "start": row["start"] + cut}
    return _fit(url, model, [(left, text[:cut])]) + _fit(url, model, [(right, text[cut:])])


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def compute(data: Path, model: str = DEFAULT_MODEL, url: str = DEFAULT_URL, batch: int = 64, log=None) -> dict:
    data = Path(data)
    out = data / "embeddings" / slug(model)
    out.mkdir(parents=True, exist_ok=True)
    log = log or (lambda m: print(m, file=sys.stderr, flush=True))
    digest = model_digest(model)
    if digest is None:
        raise RuntimeError(f"cannot read the digest of {model} (docker model inspect)")

    pending: list[tuple[dict, str]] = []
    for d in _rows(data / "tree/documents.jsonl"):
        for v in d["versions"]:
            for i, (s, e) in enumerate(chunks(v["text"])):
                pending.append(({"doc": d["id"], "version": v["label"], "chunk": i, "start": s, "end": e},
                                v["text"][s:e]))

    started = time.monotonic()
    dim = None
    written, number = 0, {}
    with (out / "chunks.jsonl").open("w", encoding="ascii") as cf, (out / "vectors.f32").open("wb") as vf:
        for k in range(0, len(pending), batch):
            part = pending[k:k + batch]
            for row, _, vec in _fit(url, model, part):
                key = (row["doc"], row["version"])
                row = {**row, "chunk": number.get(key, 0)}
                number[key] = row["chunk"] + 1
                written += 1
                dim = dim or len(vec)
                if len(vec) != dim:
                    raise RuntimeError(f"vector of {len(vec)} values, expected {dim}")
                cf.write(json.dumps(row, sort_keys=True) + "\n")
                a = array.array("f", vec)
                if sys.byteorder != "little":
                    a.byteswap()
                vf.write(a.tobytes())
            if (k // batch) % 50 == 0:
                log(f"{k + len(part)} of {len(pending)} chunks")
    elapsed = time.monotonic() - started
    meta = {
        "model": model, "model_digest": digest, "server": url, "dim": dim,
        "chunk_rule": CHUNK_RULE, "max_chars": MAX_CHARS, "chunks": written, "chunks_split": written - len(pending),
        "compute_s": round(elapsed, 1), "chunks_per_s": round(written / max(elapsed, 0.001), 1),
        "corpus_documents_sha256": _sha256(data / "tree/documents.jsonl"),
        "sha256": {"chunks.jsonl": _sha256(out / "chunks.jsonl"), "vectors.f32": _sha256(out / "vectors.f32")},
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return meta


class Vectors:
    """Reads the stored embeddings of a corpus, after checking them against the corpus and the model."""

    def __init__(self, data: Path, model: str = DEFAULT_MODEL):
        self.data = Path(data)
        self.dir = self.data / "embeddings" / slug(model)
        self.meta = json.loads((self.dir / "meta.json").read_text())
        problems = []
        if self.meta["model"] != model:
            problems.append(f"model {self.meta['model']}, expected {model}")
        if self.meta["corpus_documents_sha256"] != _sha256(self.data / "tree/documents.jsonl"):
            problems.append("embeddings were computed for another corpus")
        for name, sha in self.meta["sha256"].items():
            if _sha256(self.dir / name) != sha:
                problems.append(f"checksum mismatch: {name}")
        if problems:
            raise ValueError("; ".join(problems))
        self.dim = self.meta["dim"]
        self.rows = list(_rows(self.dir / "chunks.jsonl"))
        self._map = None

    def vector(self, i: int) -> list[float]:
        if self._map is None:
            with (self.dir / "vectors.f32").open("rb") as fh:
                self._map = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        a = array.array("f")
        a.frombytes(self._map[i * self.dim * 4:(i + 1) * self.dim * 4])
        if sys.byteorder != "little":
            a.byteswap()
        return a.tolist()

    def question_vectors(self) -> dict[str, list[float]]:
        """Vectors of the golden questions, by question id."""
        if self.meta.get("golden_sha256") != _sha256(self.data / "golden/questions.jsonl"):
            raise ValueError("question vectors missing or computed for another golden set: run 'oabench embed'")
        ids = [r["id"] for r in _rows(self.dir / "questions.jsonl")]
        raw = (self.dir / "questions.f32").read_bytes()
        out = {}
        for i, qid in enumerate(ids):
            a = array.array("f")
            a.frombytes(raw[i * self.dim * 4:(i + 1) * self.dim * 4])
            if sys.byteorder != "little":
                a.byteswap()
            out[qid] = a.tolist()
        return out

    def by_version(self) -> dict[tuple[str, str], list[int]]:
        out: dict[tuple[str, str], list[int]] = {}
        for i, r in enumerate(self.rows):
            out.setdefault((r["doc"], r["version"]), []).append(i)
        return out


def check(data: Path, model: str = DEFAULT_MODEL, url: str = DEFAULT_URL, sample: int = 50, seed: int = 1) -> dict:
    """Embeds a sample of chunks again and compares them with the stored vectors (cosine similarity)."""
    vec = Vectors(data, model)
    texts = {}
    for d in _rows(Path(data) / "tree/documents.jsonl"):
        for v in d["versions"]:
            texts[(d["id"], v["label"])] = v["text"]
    idx = sorted(random.Random(seed).sample(range(len(vec.rows)), min(sample, len(vec.rows))))
    fresh = _embed(url, model, [texts[(vec.rows[i]["doc"], vec.rows[i]["version"])][vec.rows[i]["start"]:
                                                                                     vec.rows[i]["end"]] for i in idx])
    def cos(a, b):
        return sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))
    sims = [cos(vec.vector(i), f) for i, f in zip(idx, fresh)]
    return {"sample": len(idx), "min_cosine": round(min(sims), 6), "model_digest_now": model_digest(model),
            "model_digest_stored": vec.meta["model_digest"]}


def compute_questions(data: Path, model: str = DEFAULT_MODEL, url: str = DEFAULT_URL) -> dict:
    """Embeds the golden questions once (questions.jsonl ids, questions.f32 vectors) and adds them to meta.json.
    The chunk vectors are not touched."""
    data = Path(data)
    out = data / "embeddings" / slug(model)
    meta = json.loads((out / "meta.json").read_text())
    if model_digest(model) != meta["model_digest"]:
        raise RuntimeError("the model digest changed since the chunks were embedded")
    questions = list(_rows(data / "golden/questions.jsonl"))
    started = time.monotonic()
    vectors = []
    for k in range(0, len(questions), 64):
        vectors += _embed(url, model, [q["question"] for q in questions[k:k + 64]])
    with (out / "questions.jsonl").open("w", encoding="ascii") as qf, (out / "questions.f32").open("wb") as vf:
        for q, vec in zip(questions, vectors):
            qf.write(json.dumps({"id": q["id"]}) + "\n")
            a = array.array("f", vec)
            if sys.byteorder != "little":
                a.byteswap()
            vf.write(a.tobytes())
    meta["questions"] = len(questions)
    meta["questions_compute_s"] = round(time.monotonic() - started, 1)
    meta["golden_sha256"] = _sha256(data / "golden/questions.jsonl")
    meta["sha256"]["questions.jsonl"] = _sha256(out / "questions.jsonl")
    meta["sha256"]["questions.f32"] = _sha256(out / "questions.f32")
    (out / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return meta
