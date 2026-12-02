"""agent/language_spot.py: hearing that a caller isn't speaking English (Phase 4), without LiveKit."""

import asyncio
import io
import math
import wave
from array import array
from types import SimpleNamespace

import pytest

from agent import language_spot as ls
from agent.language_spot import Heard, LanguageSpotter, TurnAudio, decide, parse_whisper
from config import settings

RATE = 16000


def _pcm(seconds: float, amplitude: int) -> bytes:
    n = int(seconds * RATE)
    return array("h", (int(amplitude * math.sin(2 * math.pi * 220 * i / RATE)) for i in range(n))).tobytes()


def _frames(seconds: float, amplitude: int, frame_s: float = 0.02):
    chunk = _pcm(frame_s, amplitude)
    return [SimpleNamespace(data=memoryview(chunk).cast("h"), sample_rate=RATE, num_channels=1)
            for _ in range(int(round(seconds / frame_s)))]


def _heard(language: str, text: str, seconds: float = 2.5, **kw) -> Heard:
    return Heard(language=language, text=text, seconds=seconds, **kw)


# ── Deciding ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("heard, code", [
    (_heard("bengali", "আমি একটা অ্যাপয়েন্টমেন্ট নিতে চাই"), "bn"),
    (_heard("hindi", "मुझे दांत में दर्द है, डॉक्टर से मिलना है"), "hi"),
    (_heard("arabic", "أريد حجز موعد مع طبيب الأسنان"), "ar"),
    (_heard("chinese", "我想预约看牙医"), "zh"),
    (_heard("spanish", "Quiero pedir una cita para una limpieza dental"), "es"),
    (_heard("bn", "আমার দাঁতে ব্যথা"), "bn"),                       # a code works as well as a name
])
def test_a_clear_non_english_turn_is_offered(heard, code):
    lang = decide(heard)
    assert lang is not None and lang.code == code


@pytest.mark.parametrize("heard", [
    _heard("english", "Hi, I'd like to book a check-up please"),
    # Accented English that the model labels Hindi or Bengali comes back in Latin letters: stays English
    _heard("hindi", "Hello I want to book appointment for my tooth"),
    _heard("bengali", "Ami appointment nite chai"),
    # Latin-script languages need real words that aren't English ones
    _heard("spanish", "Hello yes I want appointment please"),
    _heard("spanish", "Sí, hola"),
    _heard("bengali", "আমি", seconds=0.5),                             # too short to tell
    _heard("bengali", "আমি একটা অ্যাপয়েন্টমেন্ট নিতে চাই", avg_logprob=-1.4),   # unsure of its words
    _heard("bengali", "আমি একটা অ্যাপয়েন্টমেন্ট নিতে চাই", no_speech_prob=0.8),  # mostly silence
    _heard("swahili", "Nataka kuweka miadi na daktari wa meno"),       # not a language the call can switch to
    _heard("cantonese", "我想約睇牙醫"),
    _heard("bengali", "   "),
    None,
])
def test_anything_unclear_stays_english(heard):
    assert decide(heard) is None


def test_whisper_verbose_json_is_read_from_a_dict_or_an_sdk_object():
    payload = {"language": "bengali", "text": " আমার দাঁতে ব্যথা ", "duration": 2.1,
               "segments": [{"avg_logprob": -0.3, "no_speech_prob": 0.1}, {"avg_logprob": -0.5, "no_speech_prob": 0.3}]}
    heard = parse_whisper(payload, 1.9)
    assert (heard.language, heard.text, heard.seconds) == ("bengali", "আমার দাঁতে ব্যথা", 1.9)
    assert heard.avg_logprob == pytest.approx(-0.4) and heard.no_speech_prob == pytest.approx(0.2)
    obj = SimpleNamespace(language="hindi", text="नमस्ते", segments=[SimpleNamespace(avg_logprob=-0.2, no_speech_prob=0.0)])
    assert parse_whisper(obj, 1.0).lang.code == "hi"
    assert parse_whisper({"language": "english", "text": "hi"}, 1.0).is_english


# ── The caller's audio ──────────────────────────────────────────────────

def test_turn_audio_keeps_speech_with_a_little_before_and_after_but_not_long_silence():
    audio = TurnAudio()
    for frame in _frames(2.0, 0) + _frames(1.5, 6000) + _frames(2.0, 0):
        audio.add(bytes(frame.data), frame.sample_rate, frame.num_channels)
    wav, speech = audio.take()
    assert speech == pytest.approx(1.5, abs=0.03)
    with wave.open(io.BytesIO(wav)) as w:
        kept = w.getnframes() / w.getframerate()
        assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2
    assert 1.5 + ls.HANGOVER_S <= kept + 0.03 and kept <= 1.5 + ls.PRE_ROLL_S + ls.HANGOVER_S + 0.05
    assert audio.take() == (b"", 0.0)                           # a new turn starts empty


def test_turn_audio_is_capped_and_silence_alone_is_nothing():
    audio = TurnAudio()
    for frame in _frames(3.0, 0):
        audio.add(bytes(frame.data), RATE, 1)
    assert audio.take() == (b"", 0.0)
    for frame in _frames(ls.MAX_TURN_S + 5, 6000):
        audio.add(bytes(frame.data), RATE, 1)
    wav, _ = audio.take()
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getnframes() / RATE <= ls.MAX_TURN_S + 0.05


# ── The spotter over a call ─────────────────────────────────────────────

def _spotter(results, **kw):
    sent: list[float] = []

    async def transcribe(wav: bytes, seconds: float):
        sent.append(seconds)
        return results.pop(0) if results else None

    return LanguageSpotter(transcribe=transcribe, **kw), sent


def _speak(spotter, seconds=1.5, amplitude=6000):
    for frame in _frames(seconds, amplitude):
        spotter.feed(frame)


async def test_each_of_the_first_turns_is_checked_then_it_stops_listening():
    spotter, sent = _spotter([_heard("english", "Hi, I'd like a check-up, please"), None, None], turns=3)
    _speak(spotter)
    heard = await spotter.end_turn()
    assert heard.is_english and len(sent) == 1 and spotter.listening
    _speak(spotter)
    await spotter.end_turn()
    _speak(spotter)
    await spotter.end_turn()
    assert not spotter.listening and len(sent) == 3
    _speak(spotter)
    assert spotter.end_turn() is None                           # turn 4: nothing copied, nothing sent


async def test_two_english_turns_stop_it_early():
    spotter, _ = _spotter([_heard("english", "Hello, is that the dentist?"), _heard("english", "I need a clean")])
    for _ in range(2):
        _speak(spotter)
        await spotter.end_turn()
    assert not spotter.listening


async def test_a_turn_without_speech_isnt_sent():
    spotter, sent = _spotter([])
    _speak(spotter, seconds=2.0, amplitude=0)
    assert spotter.end_turn() is None and sent == []
    _speak(spotter, seconds=0.4)                                # "hi?"
    assert spotter.end_turn() is None and sent == []


async def test_after_the_offer_the_next_turn_is_read_then_it_stops():
    spotter, sent = _spotter([_heard("bengali", "হ্যাঁ, বাংলায় বলুন")])
    spotter.offer("bn")
    assert spotter.mode == "verify" and spotter.offered == "bn"
    _speak(spotter)
    heard = await spotter.end_turn()
    assert heard.text == "হ্যাঁ, বাংলায় বলুন" and not spotter.listening


async def test_a_failed_check_is_just_nothing():
    async def broken(wav, seconds):
        return None

    spotter = LanguageSpotter(transcribe=broken)
    _speak(spotter)
    assert await spotter.end_turn() is None and spotter.listening


async def test_whisper_failure_or_timeout_never_raises(monkeypatch):
    class Boom:
        class audio:
            class transcriptions:
                @staticmethod
                async def create(**kw):
                    raise RuntimeError("down")

    import sys
    fake = SimpleNamespace(openai_client=lambda: Boom)
    monkeypatch.setitem(sys.modules, "agent.session_factory", fake)
    assert await ls.whisper_transcribe(b"RIFF", 1.0) is None


async def test_whisper_is_asked_for_the_language(monkeypatch):
    seen = {}

    class Client:
        class audio:
            class transcriptions:
                @staticmethod
                async def create(**kw):
                    seen.update(kw)
                    return {"language": "bengali", "text": "আমার দাঁতে ব্যথা", "segments": []}

    import sys
    monkeypatch.setitem(sys.modules, "agent.session_factory", SimpleNamespace(openai_client=lambda: Client))
    heard = await ls.whisper_transcribe(b"RIFF", 2.0)
    assert seen["model"] == settings.VOICE_LANGUAGE_DETECT_MODEL and seen["response_format"] == "verbose_json"
    assert decide(heard).code == "bn"


def test_it_is_on_only_with_language_switching_and_an_openai_key(monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(settings, "VOICE_LANGUAGE_DETECT", True)
    monkeypatch.setattr(settings, "VOICE_LANGUAGE_SWITCH", True)
    assert ls.enabled()
    monkeypatch.setattr(settings, "VOICE_LANGUAGE_SWITCH", False)
    assert not ls.enabled()
    monkeypatch.setattr(settings, "VOICE_LANGUAGE_SWITCH", True)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    assert not ls.enabled()


def test_checks_run_beside_the_call_not_in_its_way():
    # end_turn returns at once with a task: an English caller's reply never waits for it.
    async def slow(wav, seconds):
        await asyncio.sleep(10)

    async def run():
        spotter = LanguageSpotter(transcribe=slow)
        _speak(spotter)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        task = spotter.end_turn()
        assert loop.time() - t0 < 0.05 and not task.done()
        task.cancel()

    asyncio.run(run())


def test_the_wav_keeps_the_calls_own_sample_rate():
    # Phone audio reaches the agent at 48 kHz: a WAV labelled 16 kHz would play three times too slow.
    audio = TurnAudio()
    loud = array("h", [6000, -6000] * 480).tobytes()            # 20 ms at 48 kHz
    for _ in range(75):
        audio.add(loud, 48000, 1)
    wav, speech = audio.take()
    with wave.open(io.BytesIO(wav)) as w:
        assert w.getframerate() == 48000 and abs(w.getnframes() / 48000 - speech) < 0.05
