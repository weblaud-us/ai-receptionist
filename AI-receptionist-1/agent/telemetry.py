"""
Per-turn latency — the numbers Phase 1 is accepted on (Roadmap Tasks 1.1 and 1.12.c).

livekit-agents 1.8 attaches a MetricsReport to each ChatMessage. The user-side and assistant-side
keys live on DIFFERENT messages, so a turn row joins the caller's message with the reply to it:
    user message:
        end_of_turn_delay    end of speech → turn declared over
        transcription_delay  end of speech → final transcript
    assistant message:
        e2e_latency          caller stopped speaking → agent audio starts   ← "response latency"
        llm_node_ttft        LLM time to first token
        llm_node_ttfs        LLM start → first sentence handed to the TTS
        tts_node_ttfb        TTS time to first audio
        playback_latency     first frame forwarded → playback started
(`metrics_collected` still fires but is deprecated in favour of these.)

A "turn" is the caller's utterance plus the first agent reply to it. Its latency is that first
reply's e2e_latency; it counts as a tool turn if any tool ran before the next caller utterance.
Each row also gets `timeline_ms` (agent/turnclock.py): when the model was asked, its first word, the
voice's first audio, playback, and the pauses and freezes in between, in ms from the moment the caller
stopped speaking. Rows are stored on the call document; scripts/latency_report.py aggregates them.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Iterable, Optional

from agent import turnclock
from agent.state import CallState

logger = logging.getLogger(__name__)

USER_METRIC_KEYS = ("end_of_turn_delay", "transcription_delay")
ASSISTANT_METRIC_KEYS = ("e2e_latency", "llm_node_ttft", "llm_node_ttfs", "tts_node_ttfb", "playback_latency")
STAGE_KEYS = ("end_of_turn_delay", "transcription_delay", "llm_node_ttft", "llm_node_ttfs", "tts_node_ttfb")


def _numbers(metrics: dict[str, Any], keys: Iterable[str]) -> dict[str, float]:
    return {k: round(float(v), 3) for k in keys
            if isinstance((v := metrics.get(k)), (int, float)) and not isinstance(v, bool) and v >= 0}


def percentile(values: Iterable[float], pct: float) -> Optional[float]:
    """Nearest-rank percentile; None for no data."""
    data = sorted(v for v in values if v is not None)
    if not data:
        return None
    k = max(0, min(len(data) - 1, math.ceil(pct / 100 * len(data)) - 1))
    return round(data[k], 3)


def turn_latency(metrics: dict[str, Any]) -> Optional[float]:
    e2e = metrics.get("e2e_latency")
    if isinstance(e2e, (int, float)) and e2e >= 0:
        return float(e2e)
    parts = [metrics.get(k) for k in ("end_of_turn_delay", "llm_node_ttft", "tts_node_ttfb")]
    if all(isinstance(p, (int, float)) and p >= 0 for p in parts):
        return float(sum(parts))  # type: ignore[arg-type]
    return None


def summarise(turns: list[dict[str, Any]]) -> dict[str, Any]:
    plain = [t["latency_s"] for t in turns if t.get("latency_s") is not None and not t.get("tool_turn")]
    tool = [t["latency_s"] for t in turns if t.get("latency_s") is not None and t.get("tool_turn")]
    return {
        "turns": len(turns),
        "p50_s": percentile(plain, 50),
        "p95_s": percentile(plain, 95),
        "max_s": max(plain) if plain else None,
        "tool_turns": len(tool),
        "tool_p50_s": percentile(tool, 50),
        "tool_p95_s": percentile(tool, 95),
    }


class TurnTracker:
    """Turns conversation events into latency rows on `state.turns`. Framework-free (testable)."""

    def __init__(self, state: CallState) -> None:
        self.state = state
        self._awaiting_reply = False
        self._tool_before_reply = False
        self._current: Optional[dict[str, Any]] = None
        self._user_metrics: dict[str, float] = {}
        self._origin: Optional[float] = None        # when the caller stopped speaking (time.monotonic)

    def on_user_message(self, metrics: Optional[dict[str, Any]] = None) -> None:
        self._awaiting_reply = True
        self._tool_before_reply = False
        self._current = None
        self._user_metrics = _numbers(metrics or {}, USER_METRIC_KEYS)
        # The turn was decided now; the caller stopped speaking end_of_turn_delay before that.
        self._origin = time.monotonic() - self._user_metrics.get("end_of_turn_delay", 0.0)

    def on_assistant_message(self, metrics: dict[str, Any], interrupted: bool = False) -> None:
        if not self._awaiting_reply:
            clock = turnclock.current()
            if clock is not None:
                clock.snapshot()       # its steps aren't a turn's; read them so the next turn doesn't get them
            return  # the greeting, or a second message in the same turn (e.g. after a tool)
        self._awaiting_reply = False
        row: dict[str, Any] = {"turn": len(self.state.turns) + 1, "tool_turn": self._tool_before_reply,
                               "interrupted": bool(interrupted)}
        joined = {**self._user_metrics, **_numbers(metrics, ASSISTANT_METRIC_KEYS)}
        row.update(joined)
        latency = turn_latency(joined)
        row["latency_s"] = round(latency, 3) if latency is not None else None
        clock = turnclock.current()
        if clock is not None:
            timeline = turnclock.rebase(clock.snapshot(self._origin), joined.get("e2e_latency"))
            if timeline:
                row["timeline_ms"] = timeline
        self.state.turns.append(row)
        self._current = row

    def on_tools_executed(self, names: list[str]) -> None:
        self.state.tools_used.extend(names)
        if self._current is not None:
            self._current["tool_turn"] = True
            self._current["tools"] = [*self._current.get("tools", []), *names]
        elif self._awaiting_reply:
            self._tool_before_reply = True   # the model called a tool before saying anything

    def on_agent_speaking(self) -> None:
        mark = getattr(self.state, "mark", None)   # the start timeline (agent/worker.py); absent on test doubles
        if callable(mark):
            mark("first_audio")
        if self.state.greeting_latency_s is None:
            self.state.greeting_latency_s = round(time.monotonic() - self.state.started_monotonic, 3)


def attach_telemetry(session: Any, state: CallState) -> TurnTracker:
    """Subscribe to the session's events. Handlers only touch memory."""
    tracker = TurnTracker(state)

    @session.on("conversation_item_added")
    def _on_item(ev: Any) -> None:
        item = ev.item
        role = getattr(item, "role", None)
        if role == "user":
            tracker.on_user_message(dict(getattr(item, "metrics", None) or {}))
        elif role == "assistant":
            tracker.on_assistant_message(dict(getattr(item, "metrics", None) or {}),
                                         bool(getattr(item, "interrupted", False)))

    @session.on("function_tools_executed")
    def _on_tools(ev: Any) -> None:
        tracker.on_tools_executed([getattr(c, "name", "?") for c in getattr(ev, "function_calls", [])])

    @session.on("agent_state_changed")
    def _on_agent_state(ev: Any) -> None:
        new_state = getattr(ev, "new_state", None)
        if new_state == "speaking":
            tracker.on_agent_speaking()
        elif new_state == "listening":           # the reply is over: the next marks belong to the next turn
            clock = turnclock.current()
            if clock is not None:
                clock.end_reply()

    @session.on("agent_false_interruption")
    def _on_false_interruption(ev: Any) -> None:
        # The agent paused for what wasn't the caller (their echo on laptop speakers, a cough), then went
        # on: a few per call sound like a stutter.
        state.false_interruptions += 1

    return tracker
