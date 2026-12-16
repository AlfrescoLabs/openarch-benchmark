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
