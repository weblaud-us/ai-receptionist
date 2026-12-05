"""scripts/latency_report.py --demo: one readable line per freeze, per call and per slow reply (2026-12-04)."""

from scripts import latency_report as lr


def test_what_the_visitor_heard_reads_in_one_line():
    assert lr.describe_listener(None) == "not measured"
    line = lr.describe_listener({"concealed_pct": 6.2, "stretched_pct": 1.1, "loss_pct": 0.0, "jitter_ms_max": 31,
                                 "worst": {"t_s": 13.0, "concealed_pct": 9.5, "stretched_pct": 3.0}})
    assert line.startswith("invented 6.2 %, stretched 1.1 %, lost 0 %") and "worst 2 s at 13.0 s" in line


def test_the_host_line_names_steal_and_the_audio_threads_wait():
    line = lr.describe_host({"cpus": "4-7", "steal_pct": 41.0, "cpu_busy_pct": 22.5, "cpu_pressure_pct": 3.0,
                             "loop_wait_ms": 900, "loop_cpu_ms": 40, "major_faults": 12, "throttled_ms": 0})
    assert line.startswith("CPUs 4-7: stolen 41 %, CPUs busy 22.5 %, waiting for CPU 3 %")
    assert "audio thread waited 900 ms for a CPU, ran 40 ms" in line and "12 pages read back from disk" in line


def test_a_slow_reply_names_its_slowest_step():
    line = lr.describe_turn({"turn": 6, "latency_s": 19.58, "timeline_ms": {
        "llm": 700, "word": 7400, "sentence": 7900, "audio": 11500, "out": 11550, "play": 15200,
        "model": "claude-haiku-5-5", "hedged": True,
        "events": [{"t": 9000, "kind": "freeze", "ms": 1967, "cause": "thread_off_cpu"}]}})
    assert line.startswith("turn 6 19.58 s: llm 700 word 7400")
    assert "slowest: model's first word 6700 ms" in line and "claude-haiku-5-5 (backup started)" in line
    assert "freeze at 9000 ms (1967 ms)" in line
