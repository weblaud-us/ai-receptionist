"""Where each reply's time goes (agent/turnclock.py, plan 2026-12-04 1.4)."""

from types import SimpleNamespace

from agent import turnclock
from agent.telemetry import TurnTracker
from agent.turnclock import TurnClock, biggest_step


def _clock(start: float = 100.0):
    now = [start]
    return now, TurnClock(clock=lambda: now[0])


def test_a_reply_is_timed_from_the_moment_the_caller_stopped():
    now, clock = _clock()
    origin = now[0]
    for step, gap in (("llm", 0.2), ("word", 0.6), ("sentence", 0.3), ("audio", 0.4), ("out", 0.05), ("play", 3.7)):
        now[0] += gap
        clock.mark(step, **({"model": "claude-haiku-5-5", "hedged": False} if step == "word" else {}))
    tl = clock.snapshot(origin)
    assert tl == {"llm": 200, "word": 800, "sentence": 1100, "audio": 1500, "out": 1550, "play": 5250,
                  "model": "claude-haiku-5-5", "hedged": False}
    assert biggest_step(tl) == ("play", 3700)          # the 4 Dec 19.6 s reply: audio held before playing


def test_a_new_attempt_clears_the_steps_of_a_reply_that_was_thrown_away():
    now, clock = _clock()
    clock.mark("llm")
    now[0] += 0.5
    clock.mark("word", model="claude-haiku-5-5")      # a preemptive reply LiveKit then discarded
    now[0] += 1.0
    clock.mark("llm")
    now[0] += 0.4
    clock.mark("word", model="gpt-4.1-mini", hedged=True)
    now[0] += 0.4
    clock.mark("word")                                 # a later word doesn't move the first one
    tl = clock.snapshot(100.0)
    assert tl["llm"] == 1500 and tl["word"] == 1900 and tl["llm_calls"] == 2
    assert tl["model"] == "gpt-4.1-mini" and tl["hedged"] is True


def test_playback_freezes_the_clock_and_the_next_reply_starts_afresh():
    now, clock = _clock()
    clock.mark("llm")
    now[0] += 1
    clock.mark("play")
    now[0] += 1
    clock.mark("llm")                                  # a tool step after the caller already hears something
    assert clock.snapshot(100.0) == {"llm": 0, "play": 1000}
    clock.end_reply()
    now[0] += 5
    clock.note("freeze", ms=600, cause="thread_off_cpu")
    clock.mark("llm")
    tl = clock.snapshot(106.0)
    assert tl["llm"] == 1000 and "play" not in tl
    assert tl["events"] == [{"t": 1000, "kind": "freeze", "ms": 600, "cause": "thread_off_cpu"}]


def test_the_reply_survives_until_it_is_recorded():
    # LiveKit can switch the agent back to listening just before it records the reply: a freeze or a stray audio
    # mark in that gap must not wipe the reply's timeline.
    now, clock = _clock()
    clock.mark("llm")
    now[0] += 1
    clock.mark("play")
    clock.end_reply()
    clock.note("freeze", ms=300, cause="gc")
    clock.mark("out")
    assert clock.snapshot(100.0) == {"llm": 0, "play": 1000}
    now[0] += 2
    clock.mark("llm")
    assert clock.snapshot(100.0)["events"] == [{"t": 1000, "kind": "freeze", "ms": 300, "cause": "gc"}]


def test_an_interrupted_reply_recorded_late_keeps_its_own_steps():
    # 5 Dec: interrupted replies showed only "llm": LiveKit recorded them after the next request had started.
    now, clock = _clock()
    clock.mark("llm")
    now[0] += 1
    clock.mark("play")
    clock.end_reply()                                  # the caller talked over it
    now[0] += 2
    clock.mark("llm")                                  # the next reply is asked for first...
    assert clock.snapshot(100.0) == {"llm": 0, "play": 1000}           # ...then the interrupted one is recorded
    now[0] += 1
    clock.mark("play")
    assert clock.snapshot(100.0) == {"llm": 3000, "play": 4000}


def test_a_tool_turn_keeps_its_first_ask_and_lines_up_with_livekits_latency():
    now, clock = _clock()
    clock.mark("llm")
    now[0] += 0.8
    clock.mark("word")                                 # a tool call
    now[0] += 1.5
    clock.mark("llm")                                  # asked again with the tool's result
    now[0] += 0.7
    clock.mark("word")
    now[0] += 0.5
    clock.mark("play")
    tl = clock.snapshot(100.0)
    assert tl["llm_first"] == 0 and tl["llm"] == 2300 and tl["llm_calls"] == 2
    assert biggest_step(tl) == ("llm", 2300)           # the tool and the second ask
    moved = turnclock.rebase({**tl, "events": [{"t": 100, "kind": "freeze"}], "hedged": True}, 3.9)
    assert moved["play"] == 3900 and moved["llm_first"] == 400 and moved["events"][0]["t"] == 500
    assert moved["hedged"] is True and turnclock.rebase({"llm": 5}, 1.0) == {"llm": 5}


def test_a_reply_that_isnt_a_turn_doesnt_lend_its_steps():
    clock = turnclock.install()
    try:
        state = SimpleNamespace(turns=[], tools_used=[], greeting_latency_s=None)
        tracker = TurnTracker(state)
        clock.mark("llm")
        clock.mark("play")
        tracker.on_assistant_message({})               # the greeting: no row, but its steps are used up
        clock.end_reply()
        tracker.on_user_message({"end_of_turn_delay": 0.2})
        clock.mark("llm")
        tracker.on_assistant_message({"e2e_latency": 1.0})
        assert "play" not in state.turns[0]["timeline_ms"]
    finally:
        turnclock.uninstall()


def test_marks_without_a_call_do_nothing():
    turnclock.uninstall()
    turnclock.mark("llm")
    turnclock.note("pause")
    clock = turnclock.install()
    turnclock.mark("llm")
    assert turnclock.current() is clock and "llm" in clock.snapshot()
    turnclock.uninstall()
    assert turnclock.current() is None


def test_each_turn_row_gets_its_timeline():
    clock = turnclock.install()
    try:
        state = SimpleNamespace(turns=[], tools_used=[], greeting_latency_s=0.5)
        tracker = TurnTracker(state)
        tracker.on_user_message({"end_of_turn_delay": 0.4})
        clock.mark("llm")
        clock.mark("play")
        tracker.on_assistant_message({"e2e_latency": 1.1})
        tl = state.turns[0]["timeline_ms"]
        assert tl["play"] == 1100 and 0 <= tl["play"] - tl["llm"] <= 200   # playback at LiveKit's own e2e latency
    finally:
        turnclock.uninstall()


def test_the_slowest_step_counts_from_the_caller_stopping():
    assert biggest_step({"llm": 2500, "word": 3000}) == ("llm", 2500)
    assert biggest_step({}) is None
