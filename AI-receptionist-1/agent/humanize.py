"""
Human sounds (plan 2026-11-29, §2): what a caller hears while the agent works out a reply, instead of
LiveKit's keyboard loop, and the "mm-hmm" a person makes while the other one talks.

    humanizer = await humanize.start(room, session, state)      # after session.start(); never raises

- **PauseFiller.** When a reply is slow (VOICE_PAUSE_FILLER_AFTER_S), one short "hmm" / "okay" in the
  agent's own voice. At most once a turn and never two turns in a row, not while a tool runs (the tool's
  own "one sec…" line covers that, agent/fillers.py), and faded out the moment the reply starts.
- **Backchannels** (VOICE_BACKCHANNELS). A soft "mm-hmm" in the pauses of a caller who is still talking,
  at the moments LiveKit's turn model predicts a listener would make one. livekit-agents 1.8.6 computes
  these "backchannel opportunities" but leaves its hook a no-op
  (`AgentActivity.on_agent_backchannel_opportunity`, "TODO: consume the backchannel opportunity
  internally"); `install_backchannel_hook()` fills it in. A test pins the hook, so an upgrade that drops
  it fails loudly instead of quietly going silent.

Every sound is a short clip rendered once per voice with the call's main TTS (never a fallback voice) and
kept in the greeting cache (memory, disk, Redis): trimmed of silence, faded, and converted to the
background track's 48 kHz. Clips play on the background-audio track, so they are never in the transcript
or the model's context. English calls only, like the tool fillers. A clip that isn't rendered yet is
simply not played.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import time
import weakref
from typing import Any, Callable, Optional, Sequence

from agent import greeting
from agent.fillers import speaks_english
from config import settings

logger = logging.getLogger(__name__)

BACKGROUND_RATE = 48_000           # BackgroundAudioPlayer mixes 48 kHz mono and doesn't resample

THINKING: tuple[str, ...] = ("Hmm.", "Mm.", "Okay.", "Right.")
BACKCHANNEL_SAFE: tuple[str, ...] = ("Mm-hmm.", "Mhm.", "Uh-huh.")    # can't be mistaken for an answer
BACKCHANNEL_OPEN: tuple[str, ...] = ("Yeah.", "Right.", "Okay.")      # only when they're clearly still going
ALL_CLIPS: tuple[str, ...] = tuple(dict.fromkeys(THINKING + BACKCHANNEL_SAFE + BACKCHANNEL_OPEN))

SILENCE_THRESHOLD = 500            # int16 peak (about -36 dBFS): quieter than this is the clip's silence
PAD_MS = 25
FADE_MS = 20
MAX_CLIP_MS = 900                  # a "hmm" longer than this isn't a hmm

PAUSE_VOLUME = 0.9
BACKCHANNEL_VOLUME = 0.6           # quieter than the agent's voice: a listener, not a speaker
STOP_FADE_S = 0.08
CLIP_QUIET_WAIT_S = 20.0           # render a missing clip anyway after waiting this long for a quiet moment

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


def trim_clip(pcm: bytes, sample_rate: int, channels: int) -> tuple[bytes, int, int]:
    """A TTS rendering of "Mm-hmm." as a clip: mono, leading and trailing silence cut (with a little
    padding), at most MAX_CLIP_MS, 20 ms fades so it never clicks, at the background track's rate.
    Empty when there's nothing audible in it."""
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
    clip = samples[start:end][: sample_rate * MAX_CLIP_MS // 1000].copy()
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
                await greeting.render(key, text, self._tts, post=trim_clip, label="Sound clip")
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


# ── A "hmm" when the reply is slow ───────────────────────────────────────────

class PauseFiller:
    def __init__(self, session: Any, clips: ClipSet, state: Any, play: Play, *, after_s: float) -> None:
        self._session, self._clips, self._state, self._play = session, clips, state, play
        self._after_s = after_s
        self._timer: Optional[asyncio.TimerHandle] = None
        self._handle: Any = None
        self._turn = 0                  # agent turns finished (each return to "listening")
        self._fired_turn = -10
        session.on("agent_state_changed", self.on_state)

    def on_state(self, ev: Any) -> None:
        new = getattr(ev, "new_state", "")
        if new == "thinking":
            if self._timer is None:
                self._timer = asyncio.get_running_loop().call_later(self._after_s, self.fire)
            return
        self._cancel()
        if new == "speaking":
            _stop(self._handle)
        elif new == "listening":
            self._turn += 1

    def _cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def fire(self) -> None:
        self._timer = None
        if getattr(self._session, "agent_state", "") != "thinking" or getattr(self._state, "tool_running", False):
            return
        if getattr(self._state, "human_in_control", False):      # a person took the call over
            return
        if not speaks_english(self._state):           # the clips are English; the call switched language
            return
        if self._turn - self._fired_turn < 2:         # once a turn, and never two turns in a row
            return
        text = self._clips.pick(THINKING)
        if text is None:
            return
        self._fired_turn = self._turn
        self._handle = self._play(text, PAUSE_VOLUME)
        _bump(self._state, "pause")


# ── "Mm-hmm" while the caller talks ──────────────────────────────────────────

class Backchanneler:
    def __init__(self, session: Any, clips: ClipSet, state: Any, play: Play, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._session, self._clips, self._state, self._play = session, clips, state, play
        self._clock = clock
        self._talk_started: Optional[float] = None
        self._last = -math.inf
        self._handle: Any = None
        session.on("user_state_changed", self.on_user_state)
        session.on("agent_state_changed", self.on_agent_state)

    def on_user_state(self, ev: Any) -> None:
        if (getattr(ev, "new_state", "") == "speaking" and self._talk_started is None
                and getattr(self._session, "agent_state", "") == "listening"):
            self._talk_started = self._clock()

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
                pause = PauseFiller(session, clips, state, play, after_s=settings.VOICE_PAUSE_FILLER_AFTER_S)
            if backchannel_on and install_backchannel_hook():
                backchanneler = Backchanneler(session, clips, state, play)
                _listeners[session] = backchanneler.on_opportunity
        return Humanizer(player, clips, pause, backchanneler)
    except Exception:
        logger.warning("Background sounds unavailable for this call", exc_info=True)
        return None
