"""Voice (TTS) order is controlled from .env: VOICE_TTS_PROVIDER, then VOICE_TTS_FALLBACKS."""

import pytest
from pydantic import ValidationError

from config import Settings


def _s(**o) -> Settings:
    return Settings(_env_file=None, APP_ENV="development", **o)


def test_deepgram_first_then_kokoro_then_openai():
    s = _s(VOICE_TTS_PROVIDER="deepgram", VOICE_TTS_FALLBACKS="kokoro,openai")
    assert s.tts_order("deepgram") == ["deepgram", "kokoro", "openai"]


def test_business_choice_goes_first_then_env_order():
    s = _s(VOICE_TTS_PROVIDER="deepgram", VOICE_TTS_FALLBACKS="kokoro,openai")
    # a business left on the default "elevenlabs" still falls through to the env order
    assert s.tts_order("elevenlabs") == ["elevenlabs", "deepgram", "kokoro", "openai"]


def test_duplicates_and_case_are_handled():
    s = _s(VOICE_TTS_PROVIDER="kokoro", VOICE_TTS_FALLBACKS=" Kokoro , OPENAI,openai ")
    assert s.tts_order("kokoro") == ["kokoro", "openai"]


def test_default_order_is_speechify_then_deepgram_then_cartesia():
    # Speechify Simba 3.5 is the platform's voice (2026-12-03); Deepgram Aura (same key as the STT), then
    # Cartesia back it up.
    fields = Settings.model_fields         # code defaults (tests/conftest.py overrides the env order)
    assert fields["VOICE_TTS_PROVIDER"].default == "speechify"
    assert fields["VOICE_TTS_FALLBACKS"].default == "deepgram,cartesia"
    assert fields["SPEECHIFY_MODEL"].default == "simba-3.5"
    s = _s(VOICE_TTS_PROVIDER="speechify", VOICE_TTS_FALLBACKS=fields["VOICE_TTS_FALLBACKS"].default)
    assert s.tts_order("speechify") == ["speechify", "deepgram", "cartesia"]
    # a practice still stored on Deepgram keeps it first until scripts/upgrade_voices.py moves it
    assert s.tts_order("deepgram") == ["deepgram", "speechify", "cartesia"]
    # a business that picked ElevenLabs still gets the platform chain behind it
    assert s.tts_order("elevenlabs") == ["elevenlabs", "speechify", "deepgram", "cartesia"]


def test_speechify_needs_its_key():
    assert _s(SPEECHIFY_API_KEY="sk").tts_available("speechify")
    assert not _s(SPEECHIFY_API_KEY="").tts_available("speechify")


def test_bad_elevenlabs_encoding_fails_at_startup():
    with pytest.raises(ValidationError, match="ELEVENLABS_ENCODING"):
        _s(ELEVENLABS_ENCODING="wav")
    assert _s(ELEVENLABS_ENCODING="mp3_44100_128").ELEVENLABS_ENCODING == "mp3_44100_128"


def test_typo_in_fallbacks_fails_at_startup():
    with pytest.raises(ValidationError, match="unknown voice"):
        _s(VOICE_TTS_FALLBACKS="kokoro,elevenlab")


def test_availability_follows_keys_and_url():
    s = _s(DEEPGRAM_API_KEY="dg", KOKORO_BASE_URL="http://kokoro:8880/v1", OPENAI_API_KEY="",
           ELEVENLABS_API_KEY="", CARTESIA_API_KEY="")
    assert s.tts_available("deepgram") and s.tts_available("kokoro")
    assert not s.tts_available("elevenlabs") and not s.tts_available("cartesia") and not s.tts_available("openai")
    assert not s.tts_available("nonsense")


def test_kokoro_is_off_without_a_url():
    assert not _s().tts_available("kokoro")
