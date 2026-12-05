"""Is the host starving the call? (agent/hostwatch.py, plan 2026-12-04 1.2)"""

import threading

from agent import hostwatch
from agent.hostwatch import HostWatch, Sample

PROC_STAT = """cpu  100 0 50 1000 10 0 0 40 0 0
cpu0 10 0 5 500 5 0 0 0 0 0
cpu4 50 0 20 200 0 0 0 30 0 0
cpu5 40 0 25 300 5 0 0 10 0 0
intr 12345
"""
PSI = "some avg10=1.50 avg60=0.80 avg300=0.20 total=123456\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=789\n"
CG_STAT = "usage_usec 9000\nuser_usec 6000\nsystem_usec 3000\nnr_periods 10\nnr_throttled 2\nthrottled_usec 45000\n"


def test_the_counters_are_read_from_the_kernel_files():
    assert hostwatch.parse_cpu(PROC_STAT, {4, 5}) == (50 + 20 + 200 + 30 + 40 + 25 + 300 + 5 + 10, 200 + 300 + 5, 40)
    assert hostwatch.parse_cpu(PROC_STAT, None)[2] == 40                   # every CPU line, not the total
    assert hostwatch.parse_cpu(PROC_STAT, {9}) is None and hostwatch.parse_cpu(None, None) is None
    assert hostwatch.parse_psi(PSI) == 123456 and hostwatch.parse_psi("") is None
    assert hostwatch.parse_cg_throttled(CG_STAT) == 45000
    assert hostwatch.parse_schedstat("2000000 7000000 42\n") == (2_000_000, 7_000_000)
    assert hostwatch.parse_schedstat("x") is None
    # the process name may contain spaces and brackets; major faults is the 10th field after the last ")"
    assert hostwatch.parse_major_faults("1234 (python (job 1)) S 1 2 3 4 5 6 7 8 77 9 10 11") == 77


def _sample(at, *, cpu, cpu_wait=0, steal=0, idle=0, psi_cpu=0, loop=(0, 0), faults=0, throttled=0):
    return Sample(at=at, cpu=(cpu, idle, steal), psi={"cpu": psi_cpu, "io": 0, "memory": 0},
                  cg_pressure=psi_cpu, cg_throttled=throttled, loop=loop, faults=faults)


def test_steal_busy_pressure_and_the_audio_threads_wait_between_two_samples():
    a = _sample(10.0, cpu=1000)
    b = _sample(12.0, cpu=2000, idle=200, steal=400, psi_cpu=600_000, loop=(150_000_000, 900_000_000), faults=3,
                throttled=20_000)
    out = hostwatch.between(a, b)
    assert out["steal_pct"] == 40.0 and out["cpu_busy_pct"] == 40.0
    assert out["cpu_pressure_pct"] == 30.0 and out["container_cpu_pressure_pct"] == 30.0
    assert out["loop_cpu_ms"] == 150 and out["loop_wait_ms"] == 900 and out["major_faults"] == 3
    assert out["throttled_ms"] == 20


def test_recent_and_totals_pick_the_right_samples():
    watch = HostWatch(cpus={4, 5, 6, 7})
    for i in range(6):
        watch.add(_sample(float(i), cpu=1000 * i, steal=100 * i if i < 4 else 400 + 500 * (i - 3)))
    recent = watch.recent(2.0)                          # samples 3 → 5
    assert recent["steal_pct"] == round(100 * (1400 - 300) / 2000, 1)
    totals = watch.totals()
    assert totals["cpus"] == "4-7" and totals["steal_pct"] == round(100 * 1400 / 5000, 1)


def test_cpu_lists_read_like_a_cpuset():
    assert hostwatch._cpu_list({4, 5, 6, 7}) == "4-7"
    assert hostwatch._cpu_list({0, 2, 3}) == "0,2-3"


def test_no_kernel_files_means_no_watching(monkeypatch):
    monkeypatch.setattr(hostwatch, "available", lambda: False)
    watch = hostwatch.start()
    assert watch is None and hostwatch.recent() == {} and hostwatch.stop(None) == {}


def test_the_watch_thread_starts_and_stops_with_the_call(monkeypatch):
    calls = []

    def fake_sample(cpus, now=None, loop_tid=None):
        calls.append(loop_tid)
        return _sample(float(len(calls)), cpu=1000 * len(calls), steal=10 * len(calls))

    monkeypatch.setattr(hostwatch, "available", lambda: True)
    monkeypatch.setattr(hostwatch, "take_sample", fake_sample)
    watch = hostwatch.start()
    assert watch is not None and watch.loop_tid == threading.get_native_id()
    totals = hostwatch.stop(watch)
    assert totals["steal_pct"] == 1.0 and calls[0] == threading.get_native_id()
    assert not any(t.name == "laudline-hostwatch" and t.is_alive() for t in threading.enumerate())
