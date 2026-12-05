"""
Human sounds (plan 2026-11-29, §2; ladder and Flux backchannels 2026-12-04): what a caller hears while the agent
works out a reply, instead of LiveKit's keyboard loop or dead air, and the "mm-hmm" a person makes while the other
one talks.

    humanizer = await humanize.start(room, session, state)      # after session.start(); never raises

- **Waiting sounds (PauseFiller).** A ladder while a reply is slow, in the agent's own voice:
    VOICE_PAUSE_FILLER_AFTER_S (0.8 s)  "Hmm." / "Mm." / "Okay." / "Right.", on every slow turn, but none if one
                                        played in the last PAUSE_MIN_GAP_S
    VOICE_HOLD_LINE_AFTER_S (3 s)       "One moment." / "Let me see." / "Just a sec."
    VOICE_SORRY_AFTER_S (7 s)           "Sorry, bear with me."
  Each step at most once a turn, never the same clip twice in a row, faded out the moment the reply starts. While a
  tool runs, its own "one sec…" line (agent/fillers.py) covers the start; the later steps follow once that line has
  been followed by TOOL_QUIET_S of silence.
- **Backchannels** (VOICE_BACKCHANNELS). A soft "mm-hmm" in the pauses of a caller who is still talking.
  - English calls use Deepgram Flux, which decides the end of a turn itself, so LiveKit's turn model (the old
    source of these moments) doesn't run there. FluxSignal keeps Flux's newest end-of-turn confidence
    (install_flux_hook patches the Flux stream): when the caller pauses (voice activity stops) and Flux is still
    confident they haven't finished, that's the moment.
  - Other calls: livekit-agents 1.8.6 computes "backchannel opportunities" from its turn model but leaves the hook a
    no-op (`AgentActivity.on_agent_backchannel_opportunity`); install_backchannel_hook() fills it in.
  Tests pin both hooks, so an upgrade that drops one fails loudly instead of quietly going silent.

Every sound is a short clip rendered once per voice with the call's main TTS (never a fallback voice) and
kept in the greeting cache (memory, disk, Redis): trimmed of silence, faded, and converted to the
background track's 48 kHz. Clips play on the background-audio track, so they are never in the transcript
or the model's context. English calls only, like the tool fillers. A clip that isn't rendered yet is
simply not played.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import math
import random
import re
import time
import weakref
from types import SimpleNamespace
from typing import Any, Callable, Optional, Sequence

from agent import greeting
from agent.fillers import speaks_english
from config import settings

logger = logging.getLogger(__name__)

BACKGROUND_RATE = 48_000           # BackgroundAudioPlayer mixes 48 kHz mono and doesn't resample

THINKING: tuple[str, ...] = ("Hmm.", "Mm.", "Okay.", "Right.")
HOLD: tuple[str, ...] = ("One moment.", "Let me see.", "Just a sec.")        # ~3 s into a slow reply
SORRY: tuple[str, ...] = ("Sorry, bear with me.",)                           # ~7 s: still nothing
BACKCHANNEL_SAFE: tuple[str, ...] = ("Mm-hmm.", "Mhm.", "Uh-huh.")    # can't be mistaken for an answer
BACKCHANNEL_OPEN: tuple[str, ...] = ("Yeah.", "Right.", "Okay.", "Aha.")   # only when they're clearly still going
ALL_CLIPS: tuple[str, ...] = tuple(dict.fromkeys(THINKING + HOLD + SORRY + BACKCHANNEL_SAFE + BACKCHANNEL_OPEN))

SILENCE_THRESHOLD = 500            # int16 peak (about -36 dBFS): quieter than this is the clip's silence
PAD_MS = 25
FADE_MS = 20
MAX_CLIP_MS = 900                  # a "hmm" longer than this isn't a hmm
MAX_LINE_MS = 2200                 # "Sorry, bear with me." and the other short lines

PAUSE_VOLUME = 0.9
LINE_VOLUME = 1.0                  # the short lines are Ava speaking: as loud as her voice
BACKCHANNEL_VOLUME = 0.6           # quieter than the agent's voice: a listener, not a speaker
STOP_FADE_S = 0.08
CLIP_QUIET_WAIT_S = 20.0           # render a missing clip anyway after waiting this long for a quiet moment

PAUSE_MIN_GAP_S = 6.0              # no "hmm" if one played less than this ago: a person doesn't hum every turn
TOOL_QUIET_S = 4.0                 # a slow tool's own line, then this much silence, before "One moment."
FLUX_CHECK_DELAY_S = 0.2           # the caller paused: read Flux's newest end-of-turn confidence this much later
FLUX_FRESH_S = 2.0                 # a Flux confidence older than this says nothing about this pause


def max_clip_ms(text: str) -> int:
    return MAX_LINE_MS if text in HOLD or text in SORRY else MAX_CLIP_MS

BACKCHANNEL_MIN_TALK_S = 2.5       # they've been talking at least this long in this turn
BACKCHANNEL_GAP_S = 8.0            # at most one every 8 s: more sounds like impatience
BACKCHANNEL_OPEN_MARGIN = 0.3      # end-of-turn margin above which "yeah" / "right" are safe
BACKCHANNEL_MIN_MARGIN = 0.05      # below this a reply is imminent: stay quiet


# ── Clips ────────────────────────────────────────────────────────────────────

def _resample_int16(samples: Any, src: int, dst: int) -> Any:
    """int16 mono → int16 mono at `dst`. LiveKit's Sox resampler where its runtime is loaded (the
    worker), else linear interpolation (tests, scripts): fine for a half-second "mm"."""
    import numpy as np

    if src == dst or samples.size == 0:
        return samples
    try:
        from livekit import rtc

        resampler = rtc.AudioResampler(src, dst, num_channels=1, quality=rtc.AudioResamplerQuality.HIGH)
        frames = resampler.push(rtc.AudioFrame(samples.tobytes(), src, 1, int(samples.size))) + resampler.flush()
        data = b"".join(bytes(f.data) for f in frames)
        if data:
            return np.frombuffer(data, dtype=np.int16)
    except Exception:
        logger.debug("Sox resampler unavailable; using linear interpolation", exc_info=True)
    n = int(round(samples.size * dst / src))
    x_new = np.arange(n, dtype=np.float64) * (src / dst)
    out = np.interp(x_new, np.arange(samples.size, dtype=np.float64), samples.astype(np.float64))
    return np.clip(np.round(out), -32768, 32767).astype(np.int16)


def trim_clip(pcm: bytes, sample_rate: int, channels: int, max_ms: int = MAX_CLIP_MS) -> tuple[bytes, int, int]:
    """A TTS rendering of "Mm-hmm." as a clip: mono, leading and trailing silence cut (with a little
    padding), at most `max_ms` (MAX_CLIP_MS; the short lines MAX_LINE_MS), 20 ms fades so it never clicks,
    at the background track's rate. Empty when there's nothing audible in it."""
    import numpy as np

    if not pcm or sample_rate <= 0 or channels <= 0:
        return b"", BACKGROUND_RATE, 1
    usable = len(pcm) - len(pcm) % (2 * channels)
    samples = np.frombuffer(pcm[:usable], dtype=np.int16).astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    loud = np.flatnonzero(np.abs(samples) > SILENCE_THRESHOLD)
    if loud.size == 0:
        return b"", BACKGROUND_RATE, 1
    pad = sample_rate * PAD_MS // 1000
    start, end = max(0, int(loud[0]) - pad), min(samples.size, int(loud[-1]) + pad + 1)
    clip = samples[start:end][: sample_rate * max_ms // 1000].copy()
    fade = min(clip.size // 2, sample_rate * FADE_MS // 1000)
    if fade > 0:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        clip[:fade] *= ramp
        clip[-fade:] *= ramp[::-1]
    out = np.clip(np.round(clip), -32768, 32767).astype(np.int16)
    out = _resample_int16(out, sample_rate, BACKGROUND_RATE)
    return out.tobytes(), BACKGROUND_RATE, 1


def clip_key(text: str, tts: Any, voice: str) -> str:
    return greeting.cache_key(f"clip:{text}", tts, voice)


class ClipSet:
    """The call's clips, by text. `pick` never returns the same clip twice in a row."""

    def __init__(self, tts: Any = None, voice: str = "", rng: Optional[random.Random] = None,
                 quiet: Optional[Callable[[], bool]] = None) -> None:
        self._tts, self._voice = tts, voice
        self._rng = rng or random.Random()
        self._quiet = quiet          # True while the call's own voice is not speaking (see start())
        self.entries: dict[str, tuple[bytes, int, int]] = {}
        self._last: Optional[str] = None

    def _keep(self, text: str, entry: Optional[tuple[bytes, int, int]]) -> None:
        if entry is not None and entry[1] == BACKGROUND_RATE and entry[2] == 1 and entry[0]:
            self.entries[text] = entry

    async def _wait_quiet(self) -> None:
        """Render only while the agent is silent: a clip rendered while the greeting or a reply streams is a
        second request to the voice provider at once, and Cartesia answers that with 429 Too Many Requests,
        which delays the greeting by seconds or pushes the call onto the backup voice."""
        if self._quiet is None:
            return
        deadline = time.monotonic() + CLIP_QUIET_WAIT_S
        while not self._quiet() and time.monotonic() < deadline:
            await asyncio.sleep(0.25)

    async def prepare(self, texts: Sequence[str] = ALL_CLIPS) -> None:
        """Load the cached clips at once; render the missing ones one at a time, only while the agent is silent."""
        if self._tts is None:
            return
        missing: list[tuple[str, str]] = []
        for text in texts:
            try:
                key = clip_key(text, self._tts, self._voice)
                entry = await greeting.aload(key) or await greeting.load_shared(key)
                if entry is None:
                    missing.append((text, key))
                self._keep(text, entry)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("Clip %r unavailable", text, exc_info=True)
        for text, key in missing:
            try:
                await self._wait_quiet()
                await greeting.render(key, text, self._tts, label="Sound clip",
                                      post=functools.partial(trim_clip, max_ms=max_clip_ms(text)))
                self._keep(text, greeting.load(key))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("Clip %r unavailable", text, exc_info=True)

    def pick(self, pool: Sequence[str]) -> Optional[str]:
        ready = [t for t in pool if t in self.entries]
        if not ready:
            return None
        fresh = [t for t in ready if t != self._last] or ready
        self._last = self._rng.choice(fresh)
        return self._last


def _bump(state: Any, kind: str) -> None:
    sounds = getattr(state, "sounds", None)
    if isinstance(sounds, dict):
        sounds[kind] = sounds.get(kind, 0) + 1


Play = Callable[[str, float], Any]         # (clip text, volume) → a handle with .stop()


def _stop(handle: Any) -> None:
    if handle is None:
        return
    try:
        if not handle.done():
            handle.stop()
    except Exception:
        logger.debug("Stopping a clip failed", exc_info=True)


# ── Sounds while the reply is slow ───────────────────────────────────────────

class PauseFiller:
    """The waiting ladder (see the module docstring). `fire(step)` is what each step's timer calls; a step whose time
    comes while a tool's own line was said too recently is tried again once TOOL_QUIET_S has passed."""

    def __init__(self, session: Any, clips: ClipSet, state: Any, play: Play, *, after_s: float,
                 hold_after_s: float = 0.0, sorry_after_s: float = 0.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._session, self._clips, self._state, self._play = session, clips, state, play
        self._clock = clock
        # (seconds into the wait, clips, the name it's counted under on the call). 0 s = that step is off.
        self.steps: list[tuple[float, tuple[str, ...], str]] = [
            (after_s, THINKING, "pause"), (hold_after_s, HOLD, "hold"), (sorry_after_s, SORRY, "sorry")]
        self._timers: list[asyncio.TimerHandle] = []
        self._handle: Any = None
        self._last_pause_at = -math.inf
        self._done: set[str] = set()                 # steps played this turn
        session.on("agent_state_changed", self.on_state)

    def on_state(self, ev: Any) -> None:
        new = getattr(ev, "new_state", "")
        if new == "thinking":
            if not self._timers:
                loop = asyncio.get_running_loop()
                self._timers = [loop.call_later(delay, self.fire, i)
                                for i, (delay, _, _) in enumerate(self.steps) if delay > 0]
            return
        self._cancel()
        if new == "speaking":
            _stop(self._handle)
        elif new == "listening":
            self._done.clear()                       # the reply is over: the next turn starts afresh

    def _cancel(self) -> None:
        for timer in self._timers:
            timer.cancel()
        self._timers = []

    def fire(self, step: int = 0) -> None:
        if not 0 <= step < len(self.steps):
            return
        _, pool, kind = self.steps[step]
        if getattr(self._session, "agent_state", "") != "thinking" or kind in self._done:
            return
        if getattr(self._state, "human_in_control", False):      # a person took the call over
            return
        if not speaks_english(self._state):           # the clips are English; the call switched language
            return
        now = self._clock()
        if getattr(self._state, "tool_running", False):
            if kind == "pause":                       # the tool's own "one sec…" line covers the start
                return
            said = getattr(self._state, "filler_said_at", None)
            if isinstance(said, (int, float)) and now - said < TOOL_QUIET_S:
                with contextlib.suppress(RuntimeError):     # too soon after that line: try again when it's time
                    self._timers.append(asyncio.get_running_loop().call_later(
                        TOOL_QUIET_S - (now - said), self.fire, step))
                return
        if kind == "pause" and now - self._last_pause_at < PAUSE_MIN_GAP_S:
            return
        text = self._clips.pick(pool)
        if text is None:
            return
        self._done.add(kind)
        if kind == "pause":
            self._last_pause_at = now
        _stop(self._handle)                           # never two of our sounds at once
        self._handle = self._play(text, PAUSE_VOLUME if kind == "pause" else LINE_VOLUME)
        _bump(self._state, kind)


# ── "Mm-hmm" while the caller talks ──────────────────────────────────────────

class FluxSignal:
    """Deepgram Flux's newest end-of-turn confidence on this call: how sure Flux is that the caller has finished
    (0 = mid-sentence, 1 = done). Fed by the patched Flux stream (install_flux_hook); one call per process."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.confidence: Optional[float] = None
        self.event = ""
        self.at: Optional[float] = None

    def feed(self, data: dict[str, Any]) -> None:
        if data.get("type") != "TurnInfo":
            return
        try:
            self.confidence = float(data.get("end_of_turn_confidence") or 0.0)
        except (TypeError, ValueError):
            return
        self.event = str(data.get("event") or "")
        self.at = self._clock()

    def fresh(self, max_age_s: float = FLUX_FRESH_S) -> Optional[float]:
        """The confidence, if it's recent and the caller's turn is still open; else None."""
        if self.confidence is None or self.at is None or self._clock() - self.at > max_age_s:
            return None
        if self.event in ("EndOfTurn", "EagerEndOfTurn"):
            return None
        return self.confidence


def flux_reply_threshold() -> float:
    """The end-of-turn confidence at which Flux starts a reply: the early ("eager") one when it's on."""
    eager = float(settings.VOICE_FLUX_EAGER_EOT or 0)
    return eager if eager > 0 else float(settings.VOICE_FLUX_EOT_THRESHOLD)


_flux: Optional[FluxSignal] = None
_flux_hook_installed = False


def install_flux_hook() -> bool:
    """Hand every Flux TurnInfo message to this call's FluxSignal (livekit-plugins-deepgram 1.8.6,
    SpeechStreamv2._process_stream_event, which keeps the transcript but drops the confidence). Idempotent."""
    global _flux_hook_installed
    if _flux_hook_installed:
        return True
    try:
        from livekit.plugins.deepgram import stt_v2

        cls = stt_v2.SpeechStreamv2
        original = cls._process_stream_event
    except Exception:
        logger.warning("Deepgram Flux's stream is unavailable: no mm-hmm on Flux calls", exc_info=True)
        return False

    def _process_stream_event(self: Any, data: dict) -> None:
        signal = _flux
        if signal is not None and isinstance(data, dict):
            try:
                signal.feed(data)
            except Exception:                    # noqa: BLE001 — the transcript matters more than the mm-hmm
                logger.debug("Flux signal skipped", exc_info=True)
        return original(self, data)

    cls._process_stream_event = _process_stream_event  # type: ignore[method-assign]
    _flux_hook_installed = True
    return True


class Backchanneler:
    def __init__(self, session: Any, clips: ClipSet, state: Any, play: Play, *,
                 clock: Callable[[], float] = time.monotonic, flux: Optional[FluxSignal] = None) -> None:
        self._session, self._clips, self._state, self._play = session, clips, state, play
        self._clock = clock
        self._flux = flux
        self._talk_started: Optional[float] = None
        self._last = -math.inf
        self._handle: Any = None
        session.on("user_state_changed", self.on_user_state)
        session.on("agent_state_changed", self.on_agent_state)

    def on_user_state(self, ev: Any) -> None:
        new = getattr(ev, "new_state", "")
        listening = getattr(self._session, "agent_state", "") == "listening"
        if new == "speaking" and self._talk_started is None and listening:
            self._talk_started = self._clock()
        elif new == "listening" and listening and self._flux is not None and self._talk_started is not None:
            # A pause in their talk (voice activity stopped). Flux's confidence a moment later says whether
            # they're mid-thought or done.
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_later(FLUX_CHECK_DELAY_S, self.on_pause)

    def on_pause(self) -> None:
        """The caller paused while the agent listens: an "mm-hmm" if Flux is sure they haven't finished."""
        if self._flux is None or getattr(self._session, "user_state", "") != "listening":
            return
        confidence = self._flux.fresh()
        if confidence is None:
            return
        self.on_opportunity(SimpleNamespace(end_of_turn_probability=confidence,
                                            end_of_turn_threshold=flux_reply_threshold(), language="en"))

    def on_agent_state(self, ev: Any) -> None:
        new = getattr(ev, "new_state", "")
        if new in ("thinking", "speaking"):
            self._talk_started = None              # their turn is over
            _stop(self._handle)
        elif new == "listening" and getattr(self._session, "user_state", "") == "speaking":
            self._talk_started = self._clock()     # they talked over the agent and are still going

    def on_opportunity(self, ev: Any) -> None:
        now = self._clock()
        if getattr(self._session, "agent_state", "") != "listening":
            return
        if getattr(self._state, "human_in_control", False):      # a person is talking to them now
            return
        language = str(getattr(ev, "language", "") or "")
        if (language and not language.lower().startswith("en")) or not speaks_english(self._state):
            return
        if self._talk_started is None or now - self._talk_started < BACKCHANNEL_MIN_TALK_S:
            return
        if now - self._last < BACKCHANNEL_GAP_S:
            return
        try:
            margin = float(ev.end_of_turn_threshold) - float(ev.end_of_turn_probability)
        except (AttributeError, TypeError, ValueError):
            return
        if margin < BACKCHANNEL_MIN_MARGIN:          # they're about to stop: a reply is coming
            return
        pool = BACKCHANNEL_SAFE + (BACKCHANNEL_OPEN if margin >= BACKCHANNEL_OPEN_MARGIN else ())
        text = self._clips.pick(pool)
        if text is None:
            return
        self._last = now
        self._handle = self._play(text, BACKCHANNEL_VOLUME)
        _bump(self._state, "backchannel")


_listeners: "weakref.WeakKeyDictionary[Any, Callable[[Any], None]]" = weakref.WeakKeyDictionary()
_hook_installed = False


def install_backchannel_hook() -> bool:
    """Route livekit-agents' backchannel opportunities to the call's Backchanneler. Idempotent."""
    global _hook_installed
    if _hook_installed:
        return True
    try:
        from livekit.agents.voice.agent_activity import AgentActivity
    except Exception:
        logger.warning("livekit-agents' AgentActivity is unavailable: backchannels are off", exc_info=True)
        return False
    original = getattr(AgentActivity, "on_agent_backchannel_opportunity", None)
    if original is None:
        logger.warning("This livekit-agents has no backchannel hook: backchannels are off")
        return False

    def on_agent_backchannel_opportunity(self: Any, ev: Any) -> None:
        try:
            listener = _listeners.get(getattr(self, "_session", None))
            if listener is not None:
                listener(ev)
        except Exception:
            logger.debug("Backchannel listener failed", exc_info=True)
        return original(self, ev)

    AgentActivity.on_agent_backchannel_opportunity = on_agent_backchannel_opportunity  # type: ignore[method-assign]
    _hook_installed = True
    return True


def backchannels_enabled(channel: str) -> bool:
    mode = settings.VOICE_BACKCHANNELS
    return mode == "all" or (mode == "browser" and channel == "browser")


# ── Tone and pace (VOICE_EXPRESSIVE, plan §6) ────────────────────────────────

_DISTRESS_RE = re.compile(
    r"\b(pain|painful|hurts?|hurting|sore|ache|aching|toothache|swollen|swelling|bleed(?:s|ing)?|emergency|"
    r"broke|broken|chipped|cracked|knocked|worried|anxious|nervous|scared|terrified|panick(?:ing|ed)|upset)\b", re.I)
CALM = ["Calm", "Sympathetic"]            # Cartesia sonic-3 emotions (livekit-plugins-cartesia models.py)
SLOW_TALKER_WPS, FAST_TALKER_WPS = 1.9, 3.3
SLOW_SPEED, NORMAL_SPEED, FAST_SPEED = 0.92, 1.0, 1.05
CALM_TURNS = 3                            # stay gentle for a few replies after they mention pain or worry


class ExpressiveVoice:
    """Sonic-3 only: calm and sympathetic for a few replies after the caller mentions pain, worry or an
    emergency; a touch slower for a slow talker and a touch quicker for a fast one. The voice's own
    settings otherwise. Off by default (VOICE_EXPRESSIVE) until the listening test shows it sounds better."""

    def __init__(self, session: Any, tts: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._tts, self._clock = tts, clock
        self._calm_left = 0
        self._emotion: Optional[list[str]] = None
        self._speed = NORMAL_SPEED
        self._talk_started: Optional[float] = None
        self._talk_s = 0.0
        session.on("user_state_changed", self.on_user_state)
        session.on("user_input_transcribed", self.on_transcript)

    def on_user_state(self, ev: Any) -> None:
        new = getattr(ev, "new_state", "")
        if new == "speaking":
            self._talk_started = self._clock()
        elif self._talk_started is not None:
            self._talk_s += self._clock() - self._talk_started
            self._talk_started = None

    def on_transcript(self, ev: Any) -> None:
        if not getattr(ev, "is_final", False):
            return
        text = str(getattr(ev, "transcript", "") or "")
        words = len(text.split())
        if _DISTRESS_RE.search(text):
            self._calm_left = CALM_TURNS
        elif self._calm_left:
            self._calm_left -= 1
        speed = self._speed
        if words >= 6 and self._talk_s > 1.0:
            wps = words / self._talk_s
            speed = SLOW_SPEED if wps < SLOW_TALKER_WPS else FAST_SPEED if wps > FAST_TALKER_WPS else NORMAL_SPEED
        self._talk_s = 0.0
        self._apply(CALM if self._calm_left else [], speed)

    def _apply(self, emotion: list[str], speed: float) -> None:
        if emotion == (self._emotion or []) and speed == self._speed:
            return
        try:
            self._tts.update_options(emotion=emotion, speed=speed)
            self._emotion, self._speed = emotion, speed
        except Exception:
            logger.debug("Couldn't change the voice's tone", exc_info=True)


def cartesia_engine(tts: Any) -> Optional[Any]:
    """The Cartesia sonic-3 engine behind the session's voice (directly, or first in its fallback chain)."""
    for engine in [tts, *(getattr(tts, "_tts_instances", None) or [])][:2]:
        if type(engine).__module__.startswith("livekit.plugins.cartesia") and str(getattr(engine, "model", "")).startswith("sonic-3"):
            return engine
    return None


# ── Wiring ───────────────────────────────────────────────────────────────────

def _start_backchannels(session: Any, clips: ClipSet, state: Any, play: Play) -> Optional[Backchanneler]:
    """The "mm-hmm" for this call: from Flux's signal on a Flux call, from LiveKit's turn model otherwise."""
    global _flux
    from agent.session_factory import uses_flux

    flux = None
    if uses_flux(getattr(state, "language", "") or None) and install_flux_hook():
        flux = _flux = FluxSignal()
    hooked = install_backchannel_hook()
    if flux is None and not hooked:
        return None
    backchanneler = Backchanneler(session, clips, state, play, flux=flux)
    if hooked:
        _listeners[session] = backchanneler.on_opportunity
    return backchanneler


class Humanizer:
    def __init__(self, player: Any, clips: ClipSet, pause: Optional[PauseFiller],
                 backchannels: Optional[Backchanneler]) -> None:
        self.player, self.clips, self.pause, self.backchannels = player, clips, pause, backchannels


async def start(room: Any, session: Any, state: Any, *, ambience: bool = False) -> Optional[Humanizer]:
    """Start the background track for this call: the agent's "hmm" and "mm-hmm" (or the old keyboard
    loop if VOICE_THINKING_SOUND=keyboard), and the office ambience if asked. Never raises: a call
    without these sounds is still a call."""
    if settings.VOICE_EXPRESSIVE:
        engine = cartesia_engine(getattr(session, "tts", None))
        if engine is not None:
            ExpressiveVoice(session, engine)
    try:
        from livekit.agents import AudioConfig, BackgroundAudioPlayer, BuiltinAudioClip

        from agent.session_factory import primary_tts, spoken_voice

        mode = settings.VOICE_THINKING_SOUND
        english = speaks_english(state)
        pause_on = mode == "voice" and english
        backchannel_on = english and backchannels_enabled(getattr(state, "channel", "phone"))
        if not (pause_on or backchannel_on or mode == "keyboard" or ambience):
            return None
        player = BackgroundAudioPlayer(
            thinking_sound=[AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING, volume=0.5, fade_out=0.15),
                            AudioConfig(BuiltinAudioClip.KEYBOARD_TYPING2, volume=0.4, fade_out=0.15)]
            if mode == "keyboard" else None,
            ambient_sound=AudioConfig(BuiltinAudioClip.OFFICE_AMBIENCE, volume=0.15) if ambience else None,
        )
        await player.start(room=room, agent_session=session)
        clips = ClipSet()
        pause = backchanneler = None
        if pause_on or backchannel_on:
            profile = state.profile
            def quiet() -> bool:          # the greeting has started and the agent isn't speaking now
                return (getattr(state, "greeting_latency_s", None) is not None
                        and getattr(session, "agent_state", "") in ("listening", "idle"))

            clips = ClipSet(primary_tts(profile), spoken_voice(profile), quiet=quiet)
            asyncio.create_task(clips.prepare(), name=f"clips-{getattr(state, 'call_id', '')}")

            def play(text: str, volume: float) -> Any:
                entry = clips.entries.get(text)
                if entry is None:
                    return None
                return player.play(AudioConfig(greeting.frames(entry), volume=volume, fade_out=STOP_FADE_S))

            if pause_on:
                pause = PauseFiller(session, clips, state, play, after_s=settings.VOICE_PAUSE_FILLER_AFTER_S,
                                    hold_after_s=settings.VOICE_HOLD_LINE_AFTER_S,
                                    sorry_after_s=settings.VOICE_SORRY_AFTER_S)
            if backchannel_on:
                backchanneler = _start_backchannels(session, clips, state, play)
        return Humanizer(player, clips, pause, backchanneler)
    except Exception:
        logger.warning("Background sounds unavailable for this call", exc_info=True)
        return None
