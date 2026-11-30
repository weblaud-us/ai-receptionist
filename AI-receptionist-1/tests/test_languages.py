"""
Owner's decisions of 2026-11-30, the parts that don't need the LiveKit runtime:
- calls can switch language (core/languages.py), and the speech clean-up follows the call's language;
- a voice that refuses with a credit / key error is skipped for later calls (agent/voice_health.py);
- audio stalls say where they happened (agent/health.py);
- Flux gets more patient for one turn when the agent asks for digits (agent/turn_tuning.py);
- the staff summary names the caller's language (agent/summary.py).
"""

import asyncio
import logging
from types import SimpleNamespace

import pytest

from agent import voice_health
from agent.health import StallCounter, top_stall_location
from agent.speech import clean_stream
from agent.summary import with_language_note
from agent.turn_tuning import PATIENT_ENDPOINTING, PATIENT_FLUX, TurnTuner
from config import settings
from core import languages


# ── The language table ───────────────────────────────────────────────────────

# Cartesia sonic-3's languages (all transcribed by Deepgram Nova-3), checked 2026-11-30. Changing this list
# means checking both providers again.
SONIC_3_CODES = {"ar", "bg", "bn", "cs", "da", "de", "el", "es", "fi", "fr", "gu", "he", "hi", "hr", "hu", "id",
                 "it", "ja", "ka", "kn", "ko", "ml", "mr", "ms", "nl", "no", "pa", "pl", "pt", "ro", "ru", "sk",
                 "sv", "ta", "te", "th", "tl", "tr", "uk", "vi", "zh"}


def test_the_table_is_the_two_providers_overlap(monkeypatch):
    assert {lang.code for lang in languages.supported()} == SONIC_3_CODES
    monkeypatch.setattr(settings, "CARTESIA_MODEL", "sonic-3.6")          # Sonic 3.6 adds Urdu
    assert {lang.code for lang in languages.supported()} == SONIC_3_CODES | {"ur"}


@pytest.mark.parametrize("asked, code", [
    ("Bengali", "bn"), ("bangla", "bn"), ("BN", "bn"), ("Mandarin", "zh"), ("Chinese", "zh"),
    ("Mandarin Chinese", "zh"), ("Filipino", "tl"), ("Punjabi", "pa"), ("Arabic", "ar"), ("Vietnamese", "vi"),
    ("English", "en"), ("en", "en"),
])
def test_find_takes_names_aliases_and_codes(asked, code):
    assert languages.find(asked).code == code


@pytest.mark.parametrize("asked", ["Cantonese", "Urdu", "Klingon", "", "  "])
def test_languages_we_cant_speak_are_not_found(asked):
    assert languages.find(asked) is None


def test_names_for_the_prompt():
    names = languages.names_for_prompt()
    assert "Bengali" in names and "Mandarin Chinese" in names and "English" not in names


# ── Speech clean-up follows the call's language ─────────────────────────────

async def _spoken(text: str, **kw) -> str:
    async def chunks():
        for word in text.split(" "):
            yield word + " "
    return "".join([c async for c in clean_stream(chunks(), **kw)]).strip()


async def test_english_reads_numbers_as_words_and_other_languages_keep_digits():
    assert "ten thirty in the morning" in await _spoken("Shall I book 10:30am?")
    bengali = await _spoken("আপনার অ্যাপয়েন্টমেন্ট 10:30 এ, $95.", english=False)
    assert "10:30" in bengali and "$95" in bengali and "thirty" not in bengali and "dollars" not in bengali


async def test_guards_still_run_in_other_languages():
    hits = []
    out = await _spoken("Take ibuprofen 400mg for the pain.", english=False, on_guard=hits.append)
    assert hits and "ibuprofen" not in out.lower()


# ── A voice out of credits is skipped for a while ────────────────────────────

class _Boom(Exception):
    def __init__(self, message: str, status_code=None):
        super().__init__(message)
        self.message, self.status_code = message, status_code


@pytest.mark.parametrize("error, refused", [
    (_Boom("Payment Required", 402), True),
    (_Boom("Unauthorized", 401), True),
    (_Boom("Cartesia returned error: {'type': 'error', 'error': 'Model credits limit reached'}"), True),
    (_Boom("Service Unavailable", 503), False),
    (TimeoutError("read timed out"), False),
    (None, False),
])
def test_only_credit_and_key_errors_count_as_refusals(error, refused):
    assert bool(voice_health.refusal(error)) is refused


class _Engine:
    def __init__(self):
        self.handlers = {}

    def on(self, event, fn):
        self.handlers[event] = fn


async def test_a_refusal_marks_the_voice_down_here_and_for_the_next_calls(redis, caplog):
    voice_health.reset()
    engine = _Engine()
    voice_health.watch(engine, "cartesia")
    with caplog.at_level(logging.ERROR, logger="agent.voice_health"):
        engine.handlers["error"](SimpleNamespace(error=_Boom("Model credits limit reached", 402)))
        engine.handlers["error"](SimpleNamespace(error=_Boom("Model credits limit reached", 402)))
    assert voice_health.is_down("cartesia")
    assert len([r for r in caplog.records if "refused" in r.getMessage()]) == 1     # one alert, not one per failure
    for _ in range(50):                                  # the Redis write runs in the background
        if await redis.get("voice:down:cartesia"):
            break
        await asyncio.sleep(0.01)
    assert await redis.get("voice:down:cartesia")
    assert 0 < await redis.ttl("voice:down:cartesia") <= voice_health.DOWN_TTL_S
    # A new call (a new process) reads the mark; a blip on another voice doesn't mark it.
    voice_health.reset()
    await voice_health.load()
    assert voice_health.is_down("cartesia") and not voice_health.is_down("deepgram")
    engine2 = _Engine()
    voice_health.watch(engine2, "deepgram")
    engine2.handlers["error"](SimpleNamespace(error=_Boom("Bad Gateway", 502)))
    assert not voice_health.is_down("deepgram")
    voice_health.reset()


async def test_without_redis_nothing_is_skipped():
    voice_health.reset()
    await voice_health.load()
    assert not voice_health.is_down("cartesia")


# ── Stalls say where they happened ───────────────────────────────────────────

def _stall(ms: int, cpu_s: float, **extra) -> logging.LogRecord:
    record = logging.LogRecord("livekit.agents", logging.WARNING, __file__, 1, "event loop blocked for %.0fms",
                               (ms,), None)
    record.duration, record.cpu_time, record.gc_time = ms / 1000, cpu_s, 0.012
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_stall_details_name_the_import_and_our_own_line():
    import time

    state = SimpleNamespace(audio_stalls=0, audio_stall_max_ms=0, audio_stalls_starved=0, audio_stall_details=[],
                            started_monotonic=time.monotonic() - 12.0)
    counter = StallCounter(state, 250)
    stack = ('  File "/opt/venv/lib/python3.12/site-packages/livekit/agents/job.py", line 10, in run\n'
             '  File "/app/agent/humanize.py", line 112, in trim_clip\n'
             '  File "/opt/venv/lib/python3.12/site-packages/numpy/core/fromnumeric.py", line 88, in clip\n')
    counter.emit(_stall(700, 0.65, stack=stack, task="clips-call-1"))
    counter.emit(_stall(820, 0.70, **{"import": "livekit.plugins.anthropic"}))
    counter.emit(_stall(300, 0.01))                                  # the machine was busy elsewhere
    counter.emit(_stall(100, 0.10))                                  # under the threshold: not a stall
    assert state.audio_stalls == 3 and state.audio_stall_max_ms == 820 and state.audio_stalls_starved == 1
    first, second, third = state.audio_stall_details
    assert first["ours"] == "agent/humanize.py:112 trim_clip" and first["at"].startswith("core/fromnumeric.py:88")
    assert first["task"] == "clips-call-1" and first["gc_ms"] == 12 and 11 <= first["t_s"] <= 14
    assert second["import"] == "livekit.plugins.anthropic" and not second["starved"]
    assert third["starved"]
    assert top_stall_location(state.audio_stall_details) in ("agent/humanize.py:112 trim_clip",
                                                             "importing livekit.plugins.anthropic")


def test_stall_details_are_capped():
    state = SimpleNamespace(audio_stalls=0, audio_stall_max_ms=0, audio_stalls_starved=0, audio_stall_details=[],
                            started_monotonic=0.0)
    counter = StallCounter(state, 250)
    for _ in range(25):
        counter.emit(_stall(400, 0.3))
    assert state.audio_stalls == 25 and len(state.audio_stall_details) == 10


# ── Flux is more patient while digits are read out ───────────────────────────

def test_turn_tuner_makes_flux_patient_for_one_turn():
    applied, flux = [], []
    normal_stt = {"eot_threshold": 0.8, "eot_timeout_ms": 3000}
    window = {"mode": "dynamic", "min_delay": 0.0, "max_delay": 2.5}
    tuner = TurnTuner(applied.append, lambda: window, flux.append, normal_stt)
    tuner.on_assistant_message("Sure. What's the best mobile number for you?")
    assert applied[-1] == PATIENT_ENDPOINTING and flux[-1] == PATIENT_FLUX
    window = {"mode": "dynamic", "min_delay": 0.5, "max_delay": 2.5}          # the call switched language meanwhile
    tuner.on_user_message()
    assert applied[-1]["min_delay"] == 0.5 and flux[-1] == normal_stt


def test_turn_tuner_without_flux_only_changes_the_window():
    applied = []
    tuner = TurnTuner(applied.append, {"mode": "dynamic", "min_delay": 0.3, "max_delay": 2.5})
    tuner.on_assistant_message("Could you spell your surname for me?")
    tuner.on_user_message()
    assert applied == [PATIENT_ENDPOINTING, {"mode": "dynamic", "min_delay": 0.3, "max_delay": 2.5}]


# ── The staff summary names the language ─────────────────────────────────────

def test_summary_names_the_callers_language():
    summary = "The caller booked a check-up and clean for Tuesday at 10:30am."
    assert with_language_note(summary, ["en", "bn"]) == summary + " The caller spoke Bengali."
    assert with_language_note(summary, ["en"]) == summary
    assert with_language_note("Booked a clean; the caller spoke Bengali.", ["en", "bn"]).count("Bengali") == 1
    assert with_language_note(None, ["bn"]) is None
    assert with_language_note(summary, ["en", "bn", "en", "ar"]).endswith("The caller spoke Bengali and Arabic.")
