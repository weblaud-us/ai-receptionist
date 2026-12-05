"""
Where each reply's time goes (plan 2026-12-04, 1.4).

A clock per call that the voice pipeline marks as a reply moves through its steps. Each turn's latency row
(agent/telemetry.py) gets them as `timeline_ms`, in ms from the moment the caller stopped speaking:

    llm       the model was asked (a new attempt each time: a preemptive reply LiveKit threw away doesn't count)
    think     Claude started thinking (only when thinking is on)
    word      the first word, or the first tool call; `model` says which model gave it, `hedged` whether the
              backup model had been started too (agent/llm_race.py)
    sentence  the first sentence went to the voice (agent/speechify_stream.py)
    audio     the voice's first audio arrived
    out       the first audio went into the call's output
    play      it started playing to the caller (agent/health.py)

plus events with their time: `pause` / `resume` (the agent stopped for a sound the caller made) and `freeze` (the
call's event loop froze, agent/health.py).

One call per job process, so the clock is module-level: LiveKit's internals mark it without knowing the call.
Nothing here waits, logs or does I/O, so marking is safe anywhere, including on the audio path.

Rules:
- `llm` starts a new attempt: it clears every step after it and counts the attempt.
- every other step keeps its first time within the attempt.
- `play` freezes the clock: what the caller hears first is what counts.
- `end_reply()` (the agent went back to listening) makes the clock stale: the reply's steps stay readable until the
  next `llm` mark starts afresh (LiveKit may record the reply just after it goes back to listening). Other marks
  while stale are ignored; events while stale are kept for the next turn. `snapshot()` reads the steps, stale or
  not, then makes it stale.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

STEPS: tuple[str, ...] = ("llm", "think", "word", "sentence", "audio", "out", "play")
_AFTER_LLM = STEPS[1:]
_ATTEMPT_INFO = ("model", "hedged")
MAX_EVENTS = 12              # per turn: a pathological turn can't grow the call document without bound


class TurnClock:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._now = clock
        self._marks: dict[str, float] = {}
        self._info: dict[str, Any] = {}
        self._events: list[tuple[float, str, dict[str, Any]]] = []
        self._next_events: list[tuple[float, str, dict[str, Any]]] = []     # noted while stale: the next turn's
        self._attempts = 0
        self._first_llm: Optional[float] = None
        self._frozen = False
        self._stale = False
        self._taken = False
        # A reply the next one started over before LiveKit recorded it (an interrupted reply is recorded late).
        self._ended: Optional[tuple[dict[str, float], dict[str, Any], list, int, Optional[float]]] = None

    def _fresh(self) -> None:
        if self._stale:
            if not self._taken and self._marks:
                self._ended = (dict(self._marks), dict(self._info), self._events, self._attempts, self._first_llm)
            self._marks = {}
            self._info = {}
            self._events = self._next_events
            self._next_events = []
            self._attempts = 0
            self._first_llm = None
            self._frozen = False
            self._stale = False
            self._taken = False

    def mark(self, step: str, **info: Any) -> None:
        if step not in STEPS:
            return
        if self._stale:
            if step != "llm":
                return                   # the last reply is over and the next hasn't been asked for yet
            self._fresh()
        if self._frozen:
            return
        now = self._now()
        if step == "llm":
            for later in _AFTER_LLM:
                self._marks.pop(later, None)
            for key in _ATTEMPT_INFO:
                self._info.pop(key, None)
            self._marks["llm"] = now
            self._attempts += 1
            if self._first_llm is None:
                self._first_llm = now    # a tool turn asks the model again after the tool: keep the first ask too
        elif step not in self._marks:
            self._marks[step] = now
            if step == "play":
                self._frozen = True
        else:
            return                       # a later time for a step already marked: the first one counts
        for key, value in info.items():
            if value is not None:
                self._info[key] = value

    def note(self, kind: str, **data: Any) -> None:
        events = self._next_events if self._stale else self._events
        if len(events) < MAX_EVENTS:
            events.append((self._now(), kind, data))

    def end_reply(self) -> None:
        self._stale = True

    def snapshot(self, origin: Optional[float] = None) -> dict[str, Any]:
        """The recorded reply's steps in ms from `origin` (when the caller stopped speaking; else the first step).
        A reply recorded after the next one had already started (interrupted) gets its own steps, not the next's."""
        if self._ended is not None:
            marks, info, events, attempts, first_llm = self._ended
            self._ended = None
        else:
            marks, info, events, attempts, first_llm = (self._marks, self._info, self._events, self._attempts,
                                                        self._first_llm)
            self._taken = True
            self._stale = True
        base = origin if origin is not None else min(marks.values(), default=self._now())
        out: dict[str, Any] = {step: int(round((marks[step] - base) * 1000)) for step in STEPS if step in marks}
        if attempts > 1:
            out["llm_calls"] = attempts
            if first_llm is not None:
                out["llm_first"] = int(round((first_llm - base) * 1000))
        out.update(info)
        if events:
            out["events"] = [{"t": int(round((at - base) * 1000)), "kind": kind, **data} for at, kind, data in events]
        return out


def rebase(timeline: dict[str, Any], e2e_s: Any) -> dict[str, Any]:
    """Shift a timeline so playback starts at LiveKit's own e2e latency (caller stopped → agent audio): LiveKit
    knows when the caller stopped better than we can estimate it."""
    play = timeline.get("play")
    if not isinstance(play, (int, float)) or not isinstance(e2e_s, (int, float)) or e2e_s < 0:
        return timeline
    shift = int(play - round(e2e_s * 1000))
    if not shift or abs(shift) > 30_000:
        return timeline
    out = {k: (v - shift if k in STEPS or k == "llm_first" else v) for k, v in timeline.items()}
    if "events" in out:
        out["events"] = [{**ev, "t": ev["t"] - shift} for ev in out["events"]]
    return out


_clock: Optional[TurnClock] = None


def install(clock: Optional[TurnClock] = None) -> TurnClock:
    """The call's clock (one call per job process)."""
    global _clock
    _clock = clock or TurnClock()
    return _clock


def uninstall() -> None:
    global _clock
    _clock = None


def current() -> Optional[TurnClock]:
    return _clock


def mark(step: str, **info: Any) -> None:
    clock = _clock
    if clock is not None:
        try:
            clock.mark(step, **info)
        except Exception:                # noqa: BLE001 — timing must never cost the caller anything
            pass


def note(kind: str, **data: Any) -> None:
    clock = _clock
    if clock is not None:
        try:
            clock.note(kind, **data)
        except Exception:                # noqa: BLE001
            pass


# For reports (scripts/latency_report.py): what each gap between two steps means to a person.
STEP_LABELS = {
    "llm_first": "turn decided, model asked",
    "llm": "turn decided, model asked",
    "think": "model thinking",
    "word": "model's first word",
    "sentence": "model's first sentence",
    "audio": "voice's first audio",
    "out": "audio into the call",
    "play": "audio held before playing",
}


def biggest_step(timeline: dict[str, Any]) -> Optional[tuple[str, int]]:
    """The slowest step of a turn's timeline: (step, ms it took after the step before it). The first step is
    measured from the moment the caller stopped speaking (0). In a tool turn the first ask is "llm_first" and
    "llm" is the ask after the tool."""
    previous = 0
    worst: Optional[tuple[str, int]] = None
    for step in ("llm_first", *STEPS):
        at = timeline.get(step)
        if not isinstance(at, (int, float)):
            continue
        took = int(at - previous)
        if worst is None or took > worst[1]:
            worst = (step, took)
        previous = int(at)
    return worst
