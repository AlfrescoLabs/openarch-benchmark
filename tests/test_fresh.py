import math
import random

from oabench import fresh
from oabench.fresh import near_vector, same_vector, summarize, unit_vector, wait_for, word


def test_word_is_unique_and_has_no_vowels():
    rng = random.Random(1)
    words = {word(rng) for _ in range(1000)}
    assert len(words) == 1000
    assert all(w.startswith("fq") and not set(w[2:]) & set("aeiouy") for w in words)


def test_unit_vector():
    v = unit_vector(random.Random(2), 1024)
    assert len(v) == 1024
    assert math.isclose(sum(x * x for x in v), 1.0)


def test_same_vector():
    rng = random.Random(3)
    a, b = unit_vector(rng, 64), unit_vector(rng, 64)
    assert same_vector(a, [2 * x for x in a])
    assert not same_vector(a, b)
    assert not same_vector(a, [0.0] * 64)


def test_wait_for_counts_polls_and_skips_refused(monkeypatch):
    monkeypatch.setattr(fresh, "POLL_S", 0)
    answers = iter([False, None, True])  # None: a refused search
    out = wait_for(lambda: next(answers), True, t0=fresh.time.monotonic())
    assert out["polls"] == 3 and out["ms"] is not None


def test_wait_for_times_out(monkeypatch):
    monkeypatch.setattr(fresh, "POLL_S", 0)
    out = wait_for(lambda: False, True, t0=fresh.time.monotonic(), timeout_s=0.01)
    assert out["ms"] is None


def test_summarize():
    results = [{"delays": {"new/vector": {"ms": 100.0}}, "write_ms": {"new": 1, "version": 2, "delete": 3}},
               {"delays": {"new/vector": {"ms": None}}, "write_ms": {"new": 1, "version": 2, "delete": 3}}]
    s = summarize(results)
    assert s["probes"] == 2
    assert s["delays"]["new/vector"]["timeouts"] == 1
    assert s["delays"]["new/vector"]["p50_ms"] == 100.0
    assert s["write_ms"]["delete"]["n"] == 2


def test_near_vector_is_close_but_not_the_same():
    rng = random.Random(4)
    base = [3 * x for x in unit_vector(rng, 1024)]
    a, b = near_vector(rng, base), near_vector(rng, base)
    cos = lambda u, v: sum(x * y for x, y in zip(u, v)) / math.sqrt(sum(x * x for x in u) * sum(x * x for x in v))
    assert 0.99 < cos(a, base) < 0.9999
    assert not same_vector(a, b) and not same_vector(a, base)
    assert math.isclose(math.sqrt(sum(x * x for x in a)), 3.0)
