"""
Provider health during a call (Roadmap Tasks 3.5 and 3.7).

Counts, on the call's state, every provider error the session reports and every time a
FallbackAdapter gives up on a provider and moves to the next one:

    state.provider_errors = {"tts": 2}       state.fallbacks = {"tts": 1}

Both are saved on the call document; the API turns them into the `receptionist_provider_*`
metrics that the "provider error rate" and "fallback active" alerts watch. Handlers only touch
memory — nothing here runs between the caller speaking and the agent answering.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from typing import Any, Callable

from agent.state import CallState

logger = logging.getLogger(__name__)

# ── Audio stalls ──────────────────────────────────────────────────────────────
# livekit-agents' loop monitor warns "event loop blocked for 652ms…" (logger "livekit.agents", with
# `duration` and `cpu_time` in the record). While the loop is blocked no audio frame goes out, so the
# caller hears the voice stutter or stop. Counting them per call tells "the machine was overloaded"
# (cpu_time ≈ 0: the process wasn't even scheduled) apart from slow code of our own.

LIVEKIT_LOGGER = "livekit.agents"
STARVED_CPU_SHARE = 0.2          # used under 20 % of the stall on the CPU: something else had the machine
MAX_STALL_DETAILS = 10           # per call, on the call document (`audio_stall_details`)
STALL_STACK_FRAMES = 4           # innermost frames kept per stall: the 0.3-0.5 s ones all end in LiveKit's FFI
_FRAME_RE = re.compile(r'File "([^"]+)", line (\d+), in ([^\s]+)')
_OUR_CODE = ("agent", "core", "routers", "database", "jobs", "utils")


def _fmt_frame(frame: tuple[str, str, str]) -> str:
    path = frame[0].replace("\\", "/")
    parts = path.split("/")
    short = "/".join(parts[-2:]) if len(parts) > 1 else path
    return f"{short}:{frame[1]} {frame[2]}"


def stack_tail(stack: Any, n: int = STALL_STACK_FRAMES) -> list[str]:
    """The `n` innermost frames of LiveKit's sampled stack, innermost last: which call into the FFI it was."""
    frames = _FRAME_RE.findall(stack) if isinstance(stack, str) else []
    return [_fmt_frame(f) for f in frames[-n:]]


def _where(stack: Any) -> tuple[str, str]:
    """(innermost frame, innermost frame in our own code) from LiveKit's sampled stack, as "file.py:12 fn"."""
    frames = _FRAME_RE.findall(stack) if isinstance(stack, str) else []
    if not frames:
        return "", ""

    def fmt(frame: tuple[str, str, str]) -> str:
        path = frame[0].replace("\\", "/")
        parts = path.split("/")
        short = "/".join(parts[-2:]) if len(parts) > 1 else path
        return f"{short}:{frame[1]} {frame[2]}"

    ours = next((f for f in reversed(frames)
                 if "site-packages" not in f[0] and any(f"/{d}/" in f[0].replace("\\", "/") for d in _OUR_CODE)), None)
    return fmt(frames[-1]), fmt(ours) if ours else ""


class StallCounter(logging.Handler):
    def __init__(self, state: CallState, min_ms: int) -> None:
        super().__init__(level=logging.WARNING)
        self.state = state
        self.min_ms = min_ms

    def emit(self, record: logging.LogRecord) -> None:
        duration = getattr(record, "duration", None)
        if not isinstance(duration, (int, float)) or not str(record.msg).startswith("event loop blocked"):
            return
        ms = int(duration * 1000)
        if ms < self.min_ms:
            return
        s = self.state
        s.audio_stalls += 1
        s.audio_stall_max_ms = max(s.audio_stall_max_ms, ms)
        cpu = getattr(record, "cpu_time", None)
        starved = isinstance(cpu, (int, float)) and cpu < STARVED_CPU_SHARE * duration
        if starved:
            s.audio_stalls_starved += 1
        details = getattr(s, "audio_stall_details", None)
        if isinstance(details, list) and len(details) < MAX_STALL_DETAILS:
            at, ours = _where(getattr(record, "stack", None))
            gc_time = getattr(record, "gc_time", None)
            started = getattr(s, "started_monotonic", None)
            detail: dict[str, Any] = {
                # seconds into the call
                "t_s": round(time.monotonic() - started, 1) if isinstance(started, (int, float)) else None,
                "ms": ms,
                "cpu_ms": int(cpu * 1000) if isinstance(cpu, (int, float)) else None,
                "gc_ms": int(gc_time * 1000) if isinstance(gc_time, (int, float)) else None,
                "starved": starved,
            }
            for key, value in (("import", getattr(record, "import", None)), ("task", getattr(record, "task", None)),
                               ("at", at), ("ours", ours)):
                if value:
                    detail[key] = str(value)[:160]
            tail = stack_tail(getattr(record, "stack", None))
            if tail:
                detail["stack"] = tail
            details.append(detail)


def top_stall_location(details: list[dict[str, Any]]) -> str:
    """The most common place the loop was stuck (an import, our own line, or the innermost frame)."""
    places = [d.get("import") and f"importing {d['import']}" or d.get("ours") or d.get("at") or ""
              for d in details]
    places = [p for p in places if p]
    return Counter(places).most_common(1)[0][0] if places else ""


def attach_stall_counter(state: CallState, min_ms: int) -> Callable[[], None]:
    """Count this call's audio stalls on `state`. Returns the function that stops counting and logs
    one line if there were any. One call per job process, so the handler only sees this call."""
    if min_ms <= 0:
        return lambda: None
    counter = StallCounter(state, min_ms)
    lk_logger = logging.getLogger(LIVEKIT_LOGGER)
    lk_logger.addHandler(counter)

    def detach() -> None:
        lk_logger.removeHandler(counter)
        if state.audio_stalls:
            cause = ("the machine was overloaded" if state.audio_stalls_starved * 2 >= state.audio_stalls
                     else "slow work on the agent's event loop")
            where = top_stall_location(getattr(state, "audio_stall_details", None) or [])
            logger.warning("Call %s had %d audio stall(s), the longest %d ms (%s%s): the caller may have heard "
                           "the voice stutter", state.call_id, state.audio_stalls, state.audio_stall_max_ms, cause,
                           f", mostly at {where}" if where else "")
    return detach

_KIND_BY_ERROR_TYPE = {"llm_error": "llm", "stt_error": "stt", "tts_error": "tts",
                       "realtime_model_error": "llm"}


def _bump(counter: dict[str, int], kind: str) -> None:
    counter[kind] = counter.get(kind, 0) + 1


def record_error(state: CallState, error: Any) -> None:
    kind = _KIND_BY_ERROR_TYPE.get(str(getattr(error, "type", "")))
    if kind is None:
        return
    _bump(state.provider_errors, kind)
    logger.warning("Provider error on call %s: %s (%s, recoverable=%s)", state.call_id, kind,
                   getattr(error, "label", "?"), getattr(error, "recoverable", "?"))


def record_availability(state: CallState, kind: str, provider: Any, available: bool) -> None:
    label = getattr(provider, "label", None) or type(provider).__name__
    if available:
        logger.info("Call %s: %s provider %s is back", state.call_id, kind, label)
        return
    _bump(state.fallbacks, kind)
    logger.warning("Call %s: %s provider %s failed; switching to the next one", state.call_id, kind, label)


def attach_provider_health(session: Any, state: CallState) -> None:
    """Subscribe to the session's error events and to each FallbackAdapter's availability events."""

    @session.on("error")
    def _on_error(ev: Any) -> None:
        record_error(state, getattr(ev, "error", None))

    for kind in ("llm", "stt", "tts"):
        component = getattr(session, kind, None)
        if component is None or not hasattr(component, "on"):
            continue

        def _on_availability(ev: Any, kind: str = kind) -> None:
            record_availability(state, kind, getattr(ev, kind, None), bool(getattr(ev, "available", True)))

        try:
            component.on(f"{kind}_availability_changed", _on_availability)   # FallbackAdapters only emit it
        except Exception:
            logger.debug("No availability events for %s", kind, exc_info=True)


_buffer_ms: int | None = None


def install_output_buffer(ms: int) -> bool:
    """Give the agent's voice `ms` of queued audio instead of livekit-agents' fixed 200 ms (RoomIO's
    _ParticipantAudioOutput). The TTS runs ahead of playback, so the queue is full while the agent talks and a
    stall shorter than it is never heard; with 200 ms, the 100–400 ms stalls the loop monitor logs were gaps in
    the middle of a sentence. Barge-in is unaffected: an interruption or pause clears the queue. Once per
    process (prewarm), idempotent; False (and the stock 200 ms) if this livekit-agents has no such class."""
    global _buffer_ms
    if _buffer_ms is not None:
        _buffer_ms = ms
        return True
    try:
        from livekit import rtc
        from livekit.agents.voice.room_io import _output
        cls = _output._ParticipantAudioOutput
    except Exception:
        logger.warning("livekit-agents' RoomIO audio output is unavailable: the voice keeps a 200 ms buffer",
                       exc_info=True)
        return False
    original = cls.__init__

    def __init__(self: Any, room: Any, *, sample_rate: int, num_channels: int, **kwargs: Any) -> None:
        original(self, room, sample_rate=sample_rate, num_channels=num_channels, **kwargs)
        if _buffer_ms and isinstance(getattr(self, "_audio_source", None), rtc.AudioSource):
            self._audio_source = rtc.AudioSource(sample_rate, num_channels, queue_size_ms=_buffer_ms)

    cls.__init__ = __init__  # type: ignore[method-assign]
    _buffer_ms = ms
    return True
