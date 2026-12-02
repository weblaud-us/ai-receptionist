"""
Recognise a caller who isn't speaking English (PILOT_LAUNCH_PLAN.md, Phase 4, 2026-12-02).

Every call starts on Deepgram Flux, which only understands English: a caller speaking Bangla or Hindi
is written down as wrong English words, so the agent can't tell until they ask in English. For the
caller's first few turns, a copy of their speech (not silence, not the agent's own voice) goes to a
speech model that also names the language (OpenAI whisper-1, verbose output), in the background: an
English caller waits for nothing.

Only a clear result changes anything (`decide`): a language the call can switch to (core/languages.py),
enough speech, a confident transcript, and, for languages with their own script, text written in it.
Accented English (Bangladeshi, Indian, Nigerian…) comes back as English, or as Latin letters, and
stays English. On a clear result the receptionist asks, in that language, whether to carry on in it
(agent/receptionist.py, `offer_language`); the caller's reply to that question is read by the same
model (`verify` turn), so "No, English please" is understood whichever recogniser is listening.

Framework-free (no LiveKit import), so the rules are tested anywhere; frames are duck-typed
(`data`, `sample_rate`, `num_channels`).
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import wave
from array import array
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from config import settings
from core import languages

_np: Any
try:
    import numpy as _np
except ImportError:                     # pragma: no cover — LiveKit brings numpy along
    _np = None

logger = logging.getLogger(__name__)

MIN_SPEECH_S = 0.8          # shorter than this ("hello?") says nothing reliable about the language
MAX_TURN_S = 12.0           # one turn's audio sent at most
PRE_ROLL_S = 0.3            # speech starts a little before it gets loud
HANGOVER_S = 0.4            # and pauses inside a sentence are kept
SPEECH_RMS = 500            # int16 RMS above which a frame counts as speech (≈ -36 dBFS)
ENGLISH_TURNS_TO_STOP = 2   # two clearly English turns: stop listening in
MAX_NO_SPEECH = 0.5         # whisper's own "this is silence" probability, averaged over segments
MIN_AVG_LOGPROB = -1.0      # whisper's confidence in its words, averaged over segments
MIN_NATIVE_SCRIPT = 0.6     # share of the letters written in the language's own script

# Languages written in Latin letters: they can't be told from English by their script, so they need
# real words that aren't English ones.
LATIN_SCRIPT = frozenset({"cs", "da", "de", "es", "fi", "fr", "hr", "hu", "id", "it", "ms", "nl", "no", "pl", "pt",
                          "ro", "sk", "sv", "tl", "tr", "vi"})
_ENGLISH_WORDS = frozenset(
    "a an and are am at be but can could do for from have hello hi how i i'm is it it's me my no not of "
    "okay ok on or please so that the this to want was we what when where yes you your appointment book "
    "booking tooth teeth dentist check up clean pain tomorrow today thanks thank".split())
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)


@dataclass(frozen=True)
class Heard:
    """What the language model heard in one turn."""
    language: str           # its language name or code ("bengali", "hindi", "english"), as returned
    text: str
    seconds: float          # speech we sent
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0

    @property
    def lang(self) -> Optional[languages.Language]:
        return languages.find(self.language)

    @property
    def is_english(self) -> bool:
        lang = self.lang
        return lang is not None and languages.is_english(lang.code)


def _native_share(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if ord(c) > 0x24F) / len(letters)     # beyond Latin Extended-B


def decide(heard: Optional[Heard]) -> Optional[languages.Language]:
    """The language to offer the caller, or None (English, unclear, too short, or one we can't speak)."""
    if heard is None or heard.seconds < MIN_SPEECH_S or not heard.text.strip():
        return None
    lang = heard.lang
    if lang is None or languages.is_english(lang.code):
        return None
    if heard.no_speech_prob > MAX_NO_SPEECH or heard.avg_logprob < MIN_AVG_LOGPROB:
        return None
    if lang.code in LATIN_SCRIPT:
        words = [w.lower() for w in _WORD.findall(heard.text)]
        if len(words) < 3 or sum(w in _ENGLISH_WORDS for w in words) / len(words) >= 0.4:
            return None
    elif _native_share(heard.text) < MIN_NATIVE_SCRIPT:
        return None                     # "Hindi" written in Latin letters: most likely accented English
    return lang


def parse_whisper(payload: Any, seconds: float) -> Heard:
    """A whisper-1 `verbose_json` response (dict or SDK object) → Heard."""
    get = (lambda o, k, d=None: o.get(k, d)) if isinstance(payload, dict) else (lambda o, k, d=None: getattr(o, k, d))
    segments = get(payload, "segments") or []
    probs = [(float(get(s, "avg_logprob", 0.0) or 0.0), float(get(s, "no_speech_prob", 0.0) or 0.0)) for s in segments]
    avg = sum(p for p, _ in probs) / len(probs) if probs else 0.0
    silent = sum(n for _, n in probs) / len(probs) if probs else 0.0
    return Heard(language=str(get(payload, "language", "") or ""), text=str(get(payload, "text", "") or "").strip(),
                 seconds=seconds, avg_logprob=avg, no_speech_prob=silent)


def wav_bytes(pcm: bytes, rate: int, channels: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _rms(pcm: bytes) -> float:
    if _np is not None:                 # ~50 frames a second on the call's event loop: keep it cheap
        samples = _np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], dtype=_np.int16).astype(_np.float32)
        return float(_np.sqrt(_np.mean(samples * samples))) if samples.size else 0.0
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    return (sum(s * s for s in samples) / len(samples)) ** 0.5


class TurnAudio:
    """The caller's speech in the current turn: loud frames, with a little before and after."""

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self.rate = 0
        self.channels = 1
        self._pcm = bytearray()
        self._pre: deque[bytes] = deque()
        self._pre_s = 0.0
        self._quiet_s = HANGOVER_S          # no speech yet: nothing to carry on
        self.speech_s = 0.0

    def add(self, pcm: bytes, rate: int, channels: int) -> None:
        if not pcm or rate <= 0:
            return
        self.rate, self.channels = rate, max(1, channels)
        seconds = len(pcm) / (2 * self.channels * rate)
        if _rms(pcm) >= SPEECH_RMS:
            if self._quiet_s >= HANGOVER_S:             # speech starts: bring the pre-roll along
                for chunk in self._pre:
                    self._append(chunk)
            self._pre.clear()
            self._pre_s = 0.0
            self._quiet_s = 0.0
            self._append(pcm)
            self.speech_s += seconds
        elif self._quiet_s < HANGOVER_S:                # a pause inside the sentence
            self._quiet_s += seconds
            self._append(pcm)
        else:                                           # silence: keep only the last moment, for the pre-roll
            self._pre.append(pcm)
            self._pre_s += seconds
            while self._pre and self._pre_s > PRE_ROLL_S:
                self._pre_s -= len(self._pre.popleft()) / (2 * self.channels * rate)

    def _append(self, pcm: bytes) -> None:
        if self.rate and len(self._pcm) / (2 * self.channels * self.rate) < MAX_TURN_S:
            self._pcm.extend(pcm)

    def take(self) -> tuple[bytes, float]:
        """This turn's audio as WAV (b"" when there was no speech) and its speech seconds; starts a new turn."""
        pcm, speech, rate, channels = bytes(self._pcm), self.speech_s, self.rate, self.channels
        self._reset()
        if not pcm or speech <= 0:
            return b"", 0.0
        return wav_bytes(pcm, rate or 16000, channels), speech


Transcriber = Callable[[bytes, float], Awaitable[Optional[Heard]]]


async def whisper_transcribe(wav: bytes, seconds: float) -> Optional[Heard]:
    """whisper-1 with the language it heard. None when it fails or takes too long (the call carries on)."""
    from agent.session_factory import openai_client       # imports LiveKit: only inside a call

    try:
        result = await asyncio.wait_for(openai_client().audio.transcriptions.create(
            model=settings.VOICE_LANGUAGE_DETECT_MODEL, file=("turn.wav", wav, "audio/wav"),
            response_format="verbose_json"), timeout=8.0)
    except Exception as e:      # noqa: BLE001 — never let this break a call
        logger.info("Language check failed: %s", type(e).__name__)
        return None
    return parse_whisper(result, seconds)


def enabled() -> bool:
    return bool(settings.VOICE_LANGUAGE_DETECT and settings.VOICE_LANGUAGE_SWITCH and settings.OPENAI_API_KEY)


class LanguageSpotter:
    """One per call (CallState.spotter), shared by the agents of that call.

    mode "spot": the English agent's first turns, checked in the background.
    mode "verify": the one turn after the agent asked "shall we carry on in Bengali?", which the agent
    waits for, so the reply is read in whatever language it was said in.
    mode "off": done; the audio is no longer copied.
    """

    def __init__(self, *, turns: int = 0, transcribe: Optional[Transcriber] = None) -> None:
        self.turns_left = turns or settings.VOICE_LANGUAGE_DETECT_TURNS
        self.mode = "spot"
        self._transcribe = transcribe or whisper_transcribe
        self._audio = TurnAudio()
        self._english = 0
        self.offered = ""                                   # the language code offered, if any
        self.tasks: set[asyncio.Task[Any]] = set()

    @property
    def listening(self) -> bool:
        return self.mode != "off"

    def feed(self, frame: Any) -> None:
        """A frame of the caller's audio (rtc.AudioFrame or anything with data/sample_rate/num_channels)."""
        if not self.listening:
            return
        data = getattr(frame, "data", b"")
        self._audio.add(bytes(data.cast("B") if isinstance(data, memoryview) else data),
                        int(getattr(frame, "sample_rate", 0) or 0), int(getattr(frame, "num_channels", 1) or 1))

    def skip(self) -> None:
        """Drop what was copied (the agent was speaking: it's the agent's own voice or crosstalk)."""
        self._audio.take()

    def end_turn(self) -> Optional[asyncio.Task[Optional[Heard]]]:
        """The caller finished a turn: check its audio. None when there's nothing worth sending."""
        if not self.listening:
            return None
        wav, seconds = self._audio.take()
        if self.mode == "spot":
            self.turns_left -= 1
            if self.turns_left <= 0:
                self.mode = "off"
        elif self.mode == "verify":
            self.mode = "off"
        if not wav or seconds < MIN_SPEECH_S:
            return None
        task = asyncio.ensure_future(self._run(wav, seconds))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def _run(self, wav: bytes, seconds: float) -> Optional[Heard]:
        heard = await self._transcribe(wav, seconds)
        if heard is not None and heard.is_english and heard.seconds >= MIN_SPEECH_S and self.mode == "spot":
            self._english += 1
            if self._english >= ENGLISH_TURNS_TO_STOP:
                self.mode = "off"           # an English caller: stop copying their audio
        return heard

    def offer(self, code: str) -> None:
        """The agent is asking whether to carry on in `code`: read the caller's next turn too."""
        self.offered = code
        self.mode = "verify"
        self._audio.take()

    def stop(self) -> None:
        self.mode = "off"
        self._audio.take()
