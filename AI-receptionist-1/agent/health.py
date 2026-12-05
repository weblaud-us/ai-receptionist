"""
Call health: audio stalls, provider health, and the agent's voice output (Roadmap Tasks 3.5 and 3.7).

- **Audio stalls**: every freeze of the call's event loop, with its kind and the host's signals at the time
  (agent/hostwatch.py), on the call's state (`audio_stalls`, `audio_stall_kinds`, `audio_stall_details`).
- **Provider health**: every provider error the session reports and every time a FallbackAdapter gives up on a
  provider and moves to the next one:

      state.provider_errors = {"tts": 2}       state.fallbacks = {"tts": 1}

  Both are saved on the call document; the API turns them into the `receptionist_provider_*` metrics that the
  "provider error rate" and "fallback active" alerts watch.
- **Voice output**: a 1 s queue for the agent's voice, and no words lost when it pauses (install_output_buffer).

Handlers only touch memory — nothing here runs between the caller speaking and the agent answering.
"""

from __future__ import annotations

import collections
import logging
import re
import time
from collections import Counter
from typing import Any, Callable, Optional

from agent import hostwatch, turnclock
from agent.state import CallState

logger = logging.getLogger(__name__)

# ── Audio stalls ──────────────────────────────────────────────────────────────
# While the call's event loop is frozen no audio frame goes out, so the caller hears the voice stutter, stop or
# turn robotic (their browser fills the gap with invented sound). livekit-agents' loop monitor reports each freeze
# with its length, the loop thread's CPU time, the GC time inside it, how late its own watchdog thread woke, and a
# sampled stack.
#
# Counted from the monitor's reports themselves (install_freeze_hook), not its log line: LiveKit logs at most 5 a
# minute and never one where the whole process stopped running, so the log showed only part of what callers heard
# (2026-12-04). The log stays as a fallback for a livekit-agents without the hook.
#
# Each freeze gets a kind:
#   process_stopped  the whole process wasn't running (its watchdog thread woke late too): host CPU contention,
#                    CPU stolen by the hosting provider, a CPU quota
#   thread_off_cpu   the process ran (the watchdog woke on time) but the audio loop's thread got under 20 % of
#                    the time: kept off a busy or stolen CPU, or waiting behind other threads
#   gc               a garbage-collection pass on the loop
#   import           a module imported on the loop
#   busy_code        the loop was busy with work (ours or a library's)
# and the host signals of its last 2 s (agent/hostwatch.py): steal, CPU busy, CPU/disk/memory pressure.

LIVEKIT_LOGGER = "livekit.agents"
STARVED_CPU_SHARE = 0.2          # used under 20 % of the stall on the CPU: something else had the machine
MAX_STALL_DETAILS = 10           # per call, on the call document (`audio_stall_details`)
STALL_STACK_FRAMES = 4           # innermost frames kept per stall: the 0.3-0.5 s ones all end in LiveKit's FFI
HOST_WINDOW_S = 2.0              # host signals per stall: over its last 2 s
_FRAME_RE = re.compile(r'File "([^"]+)", line (\d+), in ([^\s]+)')
_OUR_CODE = ("agent", "core", "routers", "database", "jobs", "utils")
STALL_KINDS = ("process_stopped", "thread_off_cpu", "gc", "import", "busy_code")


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
    ours = next((f for f in reversed(frames)
                 if "site-packages" not in f[0] and any(f"/{d}/" in f[0].replace("\\", "/") for d in _OUR_CODE)), None)
    return _fmt_frame(frames[-1]), _fmt_frame(ours) if ours else ""


def stall_kind(duration: float, cpu_time: Any, gc_time: Any, *, descheduled: bool = False,
               importing: Any = None) -> str:
    if descheduled:
        return "process_stopped"
    if isinstance(gc_time, (int, float)) and gc_time >= 0.5 * duration:
        return "gc"
    if isinstance(cpu_time, (int, float)) and cpu_time < STARVED_CPU_SHARE * duration:
        return "thread_off_cpu"
    if importing:
        return "import"
    return "busy_code"


class StallCounter(logging.Handler):
    """Counts this call's audio stalls on its state. Fed by the loop monitor's reports (on_report) or, as a
    fallback, by LiveKit's log line (emit)."""

    def __init__(self, state: CallState, min_ms: int) -> None:
        super().__init__(level=logging.WARNING)
        self.state = state
        self.min_ms = min_ms

    def emit(self, record: logging.LogRecord) -> None:
        duration = getattr(record, "duration", None)
        if not isinstance(duration, (int, float)) or not str(record.msg).startswith("event loop blocked"):
            return
        self.count(duration=duration, cpu_time=getattr(record, "cpu_time", None),
                   gc_time=getattr(record, "gc_time", None), stack=getattr(record, "stack", None),
                   task=getattr(record, "task", None), importing=getattr(record, "import", None))

    def on_report(self, report: Any) -> None:
        """One livekit.agents.telemetry.loop_monitor.BlockedReport: every freeze, logged or not."""
        duration = getattr(report, "duration", None)
        if not isinstance(duration, (int, float)):
            return
        stacks = getattr(report, "stacks", None) or []
        self.count(duration=duration, cpu_time=getattr(report, "cpu_time", None),
                   gc_time=getattr(report, "gc_time", None), stack=stacks[-1] if stacks else None,
                   task=getattr(report, "task_name", None), importing=getattr(report, "importing", None),
                   watchdog_gap=getattr(report, "watchdog_gap", None),
                   descheduled=bool(getattr(report, "process_descheduled", False)))

    def count(self, *, duration: float, cpu_time: Any = None, gc_time: Any = None, stack: Any = None,
              task: Any = None, importing: Any = None, watchdog_gap: Any = None, descheduled: bool = False) -> None:
        ms = int(duration * 1000)
        if ms < self.min_ms:
            return
        s = self.state
        s.audio_stalls += 1
        s.audio_stall_max_ms = max(s.audio_stall_max_ms, ms)
        kind = stall_kind(duration, cpu_time, gc_time, descheduled=descheduled, importing=importing)
        starved = kind in ("process_stopped", "thread_off_cpu")
        if starved:
            s.audio_stalls_starved += 1
        kinds = getattr(s, "audio_stall_kinds", None)
        if isinstance(kinds, dict):
            kinds[kind] = kinds.get(kind, 0) + 1
        turnclock.note("freeze", ms=ms, cause=kind)
        details = getattr(s, "audio_stall_details", None)
        if not isinstance(details, list) or len(details) >= MAX_STALL_DETAILS:
            return
        at, ours = _where(stack)
        started = getattr(s, "started_monotonic", None)
        detail: dict[str, Any] = {
            # seconds into the call
            "t_s": round(time.monotonic() - started, 1) if isinstance(started, (int, float)) else None,
            "ms": ms,
            "kind": kind,
            "cpu_ms": int(cpu_time * 1000) if isinstance(cpu_time, (int, float)) else None,
            "gc_ms": int(gc_time * 1000) if isinstance(gc_time, (int, float)) else None,
            "starved": starved,
        }
        if isinstance(watchdog_gap, (int, float)):
            detail["watchdog_ms"] = int(watchdog_gap * 1000)
        for key, value in (("import", importing), ("task", task), ("at", at), ("ours", ours)):
            if value:
                detail[key] = str(value)[:160]
        tail = stack_tail(stack)
        if tail:
            detail["stack"] = tail
        host = hostwatch.recent(HOST_WINDOW_S)
        if host:
            detail["host"] = host
        details.append(detail)


def top_stall_location(details: list[dict[str, Any]]) -> str:
    """The most common place the loop was stuck (an import, our own line, or the innermost frame)."""
    places = [d.get("import") and f"importing {d['import']}" or d.get("ours") or d.get("at") or ""
              for d in details]
    places = [p for p in places if p]
    return Counter(places).most_common(1)[0][0] if places else ""


_freeze_listener: Optional[Callable[[Any], None]] = None
_freeze_hook_installed = False


def install_freeze_hook() -> bool:
    """Hand every report of livekit-agents' loop monitor to the call's StallCounter, before LiveKit's own rate
    limits (EventLoopMonitor._report). Once per process, idempotent; False if this livekit-agents has no monitor."""
    global _freeze_hook_installed
    if _freeze_hook_installed:
        return True
    try:
        from livekit.agents.telemetry import loop_monitor

        cls = loop_monitor.EventLoopMonitor
        original = cls._report
    except Exception:
        logger.warning("livekit-agents' loop monitor is unavailable: stalls are counted from its log", exc_info=True)
        return False

    def _report(self: Any, report: Any) -> None:
        listener = _freeze_listener
        if listener is not None:
            try:
                listener(report)
            except Exception:                    # noqa: BLE001 — counting must never break the monitor
                logger.debug("Stall listener failed", exc_info=True)
        return original(self, report)

    cls._report = _report  # type: ignore[method-assign]
    _freeze_hook_installed = True
    return True


def attach_stall_counter(state: CallState, min_ms: int) -> Callable[[], None]:
    """Count this call's audio stalls on `state`, and watch the host (agent/hostwatch.py) for the call. Returns the
    function that stops both, saves the host totals on the state and logs one line if there were stalls. One call
    per job process, so the counter only sees this call."""
    if min_ms <= 0:
        return lambda: None
    global _freeze_listener
    counter = StallCounter(state, min_ms)
    reset_pause_stats()
    watch = hostwatch.start()
    lk_logger = logging.getLogger(LIVEKIT_LOGGER)
    hooked = install_freeze_hook()
    if hooked:
        _freeze_listener = counter.on_report
    else:
        lk_logger.addHandler(counter)

    def detach() -> None:
        global _freeze_listener
        if hooked:
            if _freeze_listener == counter.on_report:
                _freeze_listener = None
        else:
            lk_logger.removeHandler(counter)
        totals = hostwatch.stop(watch)
        for name, value in (("host_signals", totals or None), ("audio_pauses", pause_stats() or None)):
            try:
                setattr(state, name, value)
            except AttributeError:
                pass
        if state.audio_stalls:
            cause = ("the machine was overloaded" if state.audio_stalls_starved * 2 >= state.audio_stalls
                     else "slow work on the agent's event loop")
            where = top_stall_location(getattr(state, "audio_stall_details", None) or [])
            kinds = getattr(state, "audio_stall_kinds", None)
            logger.warning("Call %s had %d audio stall(s), the longest %d ms (%s%s%s): the caller may have heard "
                           "the voice stutter", state.call_id, state.audio_stalls, state.audio_stall_max_ms, cause,
                           f"; {kinds}" if kinds else "", f", mostly at {where}" if where else "")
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

# ── The agent's voice output ─────────────────────────────────────────────────
# livekit-agents' RoomIO plays the agent's voice through _ParticipantAudioOutput. Three changes, made once per
# process (prewarm and the shared preload, agent/preload.py):
#
# 1. A 1 s queue (VOICE_OUTPUT_BUFFER_MS) instead of LiveKit's 200 ms: the TTS runs ahead of playback, so a loop
#    stall shorter than the queue is never heard (2026-12-02).
# 2. No lost words after a pause (2026-12-04). When the caller makes a sound the agent pauses, and LiveKit's
#    forwarding loop drops what is queued; on a false interruption it resumes PAST the dropped audio ("the dropped
#    queue never plays"). With a 1 s queue that skipped up to a second of words, twice a call. Our copy of
#    `_forward_audio` (livekit-agents 1.8.6) keeps the dropped frames and plays them first on resume; if the speech
#    was interrupted meanwhile they are dropped, as before. tests/test_voice_output.py pins the original.
# 3. The turn clock (agent/turnclock.py) learns when the first audio went into the output ("out") and when it
#    started playing ("play").

REPLAY_FADE_S = 0.01             # a 10 ms fade-in where the voice resumes mid-word: no click
REPLAY_MARGIN_S = 0.2            # frames kept beyond the queue's size, so a full queue can always be replayed

_pauses: dict[str, int] = {}


def reset_pause_stats() -> None:
    _pauses.clear()


def pause_stats() -> dict[str, int]:
    """This call's pauses: {"count": 2, "replayed_ms": 1650, "lost_ms": 0, "dropped_interrupted": 1}."""
    return dict(_pauses)


def _bump_pause(key: str, value: int = 1) -> None:
    _pauses[key] = _pauses.get(key, 0) + value


def _slice_frame(frame: Any, drop_samples: int) -> Any:
    """`frame` without its first `drop_samples` samples per channel."""
    from livekit import rtc

    channels = frame.num_channels
    data = bytes(frame.data.cast("B")) if isinstance(frame.data, memoryview) else bytes(frame.data)
    return rtc.AudioFrame(data[drop_samples * 2 * channels:], frame.sample_rate, channels,
                          frame.samples_per_channel - drop_samples)


def _fade_in(frame: Any, seconds: float = REPLAY_FADE_S) -> Any:
    import numpy as np
    from livekit import rtc

    channels = frame.num_channels
    samples = np.frombuffer(bytes(frame.data.cast("B")), dtype=np.int16).astype(np.float32)
    n = min(frame.samples_per_channel, int(frame.sample_rate * seconds))
    if n <= 0:
        return frame
    ramp = np.repeat(np.linspace(0.0, 1.0, n, dtype=np.float32), channels)
    samples[: n * channels] *= ramp
    out = np.clip(np.round(samples), -32768, 32767).astype(np.int16)
    return rtc.AudioFrame(out.tobytes(), frame.sample_rate, channels, frame.samples_per_channel)


def unplayed_tail(recent: Any, queued_s: float) -> list[Any]:
    """The frames that were still queued (newest last), the oldest trimmed so the total is `queued_s`. Shorter than
    `queued_s` only if `recent` doesn't reach back that far."""
    if queued_s <= 0:
        return []
    out: list[Any] = []
    total = 0.0
    for frame in reversed(recent):
        out.append(frame)
        total += frame.duration
        if total >= queued_s - 1e-6:
            break
    out.reverse()
    excess = total - queued_s
    if out and excess > 0:
        first = out[0]
        drop = int(round(excess * first.sample_rate))
        if drop >= first.samples_per_channel:
            out.pop(0)
        elif drop > 0:
            out[0] = _slice_frame(first, drop)
    return out


async def _forward_audio_replaying(self: Any) -> None:
    """livekit-agents 1.8.6's _ParticipantAudioOutput._forward_audio, except that a pause keeps the audio it drops
    from the source's queue and plays it first on resume (see the section comment)."""
    recent: collections.deque[Any] = collections.deque()      # frames given to the source, newest last
    recent_s = 0.0
    keep_s = (_buffer_ms or 200) / 1000 + REPLAY_MARGIN_S
    async for frame in self._audio_buf:
        interruption_generation = self._interruption_generation
        self._forwarding_idle.clear()
        try:
            replay: list[Any] = []
            if not self._playback_enabled.is_set():
                queued = self._audio_source.queued_duration
                replay = unplayed_tail(recent, queued)
                replay_s = sum(f.duration for f in replay)
                lost = max(queued - replay_s, 0.0)
                self._source_discarded_duration += lost
                offset = self._source_pushed_duration - queued
                # The run ends where the voice stopped. The next one starts there: the replay (past anything that
                # couldn't be kept, which never plays, as in LiveKit).
                self._report_run(offset=offset, ended_at=time.time(), resumes_at=offset + lost if lost else None)
                self._source_pushed_duration -= replay_s            # pushed again below
                self._audio_source.clear_queue()
                recent.clear()
                recent_s = 0.0
                turnclock.note("pause", queued_ms=int(queued * 1000))
                await self._playback_enabled.wait()
                turnclock.note("resume")
                # drop a paused frame when its original segment was interrupted.
                if interruption_generation != self._interruption_generation:
                    if replay:
                        _bump_pause("dropped_interrupted")
                    continue
                if queued > 0:
                    _bump_pause("count")
                    _bump_pause("replayed_ms", int(replay_s * 1000))
                    if lost:
                        _bump_pause("lost_ms", int(lost * 1000))
                if replay:
                    replay[0] = _fade_in(replay[0])

            for f in (*replay, frame):
                if self._interrupted_event.is_set() or self._pushed_duration == 0:
                    if self._interrupted_event.is_set() and self._flush_task:
                        await self._flush_task
                    recent.clear()
                    recent_s = 0.0
                    break                               # ignore frames if interrupted

                if not self._first_frame_event.is_set():
                    self._first_frame_event.set()
                    self.on_playback_started(created_at=time.time())
                    turnclock.mark("play")
                if self._dry_at is not None and time.time() >= self._dry_at:
                    # the source ran out before this frame arrived
                    self._report_run(offset=self._source_pushed_duration, ended_at=self._dry_at)

                if self._source_pushed_duration <= 0:   # a new segment: the frames before it have played
                    recent.clear()
                    recent_s = 0.0
                self._source_pushed_duration += f.duration
                await self._audio_source.capture_frame(f)
                self._dry_at = time.time() + self._audio_source.queued_duration
                recent.append(f)
                recent_s += f.duration
                while recent and recent_s - recent[0].duration >= keep_s:
                    recent_s -= recent.popleft().duration
        finally:
            self._forwarding_idle.set()


def install_output_buffer(ms: int) -> bool:
    """Give the agent's voice `ms` of queued audio instead of livekit-agents' fixed 200 ms (RoomIO's
    _ParticipantAudioOutput), keep the words a pause drops, and mark the turn clock. Once per process (prewarm, the
    shared preload), idempotent; False (and the stock output) if this livekit-agents has no such class."""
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
    original_init = cls.__init__
    original_capture = cls.capture_frame

    def __init__(self: Any, room: Any, *, sample_rate: int, num_channels: int, **kwargs: Any) -> None:
        original_init(self, room, sample_rate=sample_rate, num_channels=num_channels, **kwargs)
        if _buffer_ms and isinstance(getattr(self, "_audio_source", None), rtc.AudioSource):
            self._audio_source = rtc.AudioSource(sample_rate, num_channels, queue_size_ms=_buffer_ms)

    async def capture_frame(self: Any, frame: Any) -> None:
        turnclock.mark("out")
        await original_capture(self, frame)

    cls.__init__ = __init__  # type: ignore[method-assign]
    cls.capture_frame = capture_frame  # type: ignore[method-assign]
    cls._forward_audio = _forward_audio_replaying  # type: ignore[method-assign]
    _buffer_ms = ms
    return True
