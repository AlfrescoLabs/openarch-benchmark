from oabench.speed import THREADS_PER_PROCESS, _size, _split, summarize


def test_size():
    assert _size("512MiB") == 512 * 2**20
    assert _size("1.5GiB") == 1.5 * 2**30
    assert _size("10kB") == 10_000


def test_summarize():
    s = [{"t": 1, "name": "openarch", "cpu": 10.0, "mem": 2**20}, {"t": 2, "name": "openarch", "cpu": 30.0, "mem": 3 * 2**20}]
    assert summarize(s) == {"openarch": {"cpu_avg_pct": 20.0, "cpu_max_pct": 30.0, "mem_max_mb": 3}}


def test_split_spreads_threads_over_processes():
    assert _split(1) == [1]
    assert _split(8) == [4, 4]
    assert _split(32) == [4] * 8
    assert _split(10) == [4, 3, 3]
    for level in range(1, 65):
        split = _split(level)
        assert sum(split) == level and max(split) <= THREADS_PER_PROCESS


def test_refusal_summary_counts_status_path_and_minute():
    from oabench.search import refusal_summary
    t0 = 1_798_600_000.0  # 2026-12-30T03:06:40Z
    rs = [{"path": "vector", "question": "q1", "user": "u", "status": 503, "at": t0 + 70, "message": "m"},
          {"path": "hybrid", "question": "q1", "user": "u", "status": 503, "at": t0 + 75, "message": "m"},
          {"path": "vector", "question": "q2", "user": "u", "status": 504, "at": t0 + 200, "message": "m"}]
    s = refusal_summary(rs, t0)
    assert s["count"] == 3 and s["by_status"] == {"503": 2, "504": 1} and s["by_path"] == {"hybrid": 1, "vector": 2}
    assert s["first_after_s"] == 70.0 and sum(s["per_minute"].values()) == 3
    assert s["first_at"].endswith("Z") and s["samples"][0]["at"] == s["first_at"]
    assert refusal_summary([], t0) == {"count": 0}
