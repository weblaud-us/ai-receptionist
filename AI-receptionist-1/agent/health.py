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
        if isinstance(cpu, (int, float)) and cpu < STARVED_CPU_SHARE * duration:
            s.audio_stalls_starved += 1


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
            logger.warning("Call %s had %d audio stall(s), the longest %d ms (%s): the caller may have heard "
                           "the voice stutter", state.call_id, state.audio_stalls, state.audio_stall_max_ms, cause)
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
