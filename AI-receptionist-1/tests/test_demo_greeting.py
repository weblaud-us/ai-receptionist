"""The landing demo's instant opening (core/demo_greeting.py): the worker's cached greeting PCM, handed to the browser
as a WAV through an alias per demo practice; the alias goes when a demo practice or a voice setting changes."""

from __future__ import annotations

import base64
import json
import struct

import pytest

from config import settings
from core import demo_greeting
from core.services.tenant_admin import create_tenant
from core.tenancy import resolver

KEY = "0123456789abcdef01234567"
PCM = b"\x01\x02" * 2400                       # 0.1 s of 24 kHz mono


@pytest.fixture
async def demo(db, redis, monkeypatch):
    await create_tenant(name="Harbourline Dental", vertical="dental", country="AU", timezone="Australia/Sydney",
                        currency="AUD", status="active", tenant_id="ten_demo_au", seed_template=False)
    monkeypatch.setattr(settings, "WEB_DEMO_ENABLED", True)
    monkeypatch.setattr(settings, "WEB_DEMO_TENANT_AU", "ten_demo_au")
    monkeypatch.setattr(settings, "WEB_DEMO_TENANT_GB", "")
    monkeypatch.setattr(settings, "WEB_DEMO_TENANT_IE", "")
    monkeypatch.setattr(settings, "GOOGLE_SIGNIN_CLIENT_ID", "client.apps.googleusercontent.com")
    await redis.set(f"{demo_greeting.SHARED_PREFIX}{KEY}",
                    json.dumps({"pcm": base64.b64encode(PCM).decode(), "sample_rate": 24000, "channels": 1}))
    return redis


async def test_remember_current_forget(demo):
    assert await demo_greeting.current("ten_demo_au") is None
    await demo_greeting.remember("ten_demo_au", KEY, "Thanks for calling Harbourline Dental, this is Ava.")
    assert await demo_greeting.current("ten_demo_au") == {"key": KEY,
                                                          "text": "Thanks for calling Harbourline Dental, this is Ava."}
    await demo_greeting.forget("ten_demo_au")
    assert await demo_greeting.current("ten_demo_au") is None


async def test_only_a_demo_practices_current_greeting_is_served_as_wav(demo):
    assert await demo_greeting.wav(KEY) is None                       # no alias points at it yet
    await demo_greeting.remember("ten_demo_au", KEY, "Hello")
    audio = await demo_greeting.wav(KEY)
    assert audio[:4] == b"RIFF" and audio[8:12] == b"WAVE" and audio.endswith(PCM)
    assert struct.unpack("<I", audio[24:28])[0] == 24000            # the sample rate in the header
    assert await demo_greeting.wav("not-a-key") is None


async def test_forget_ignores_practices_that_are_not_demos(demo):
    await demo_greeting.remember("ten_demo_au", KEY, "Hello")
    await demo_greeting.forget("ten_somebody_else")
    assert await demo_greeting.current("ten_demo_au") is not None
    await demo_greeting.forget()                                      # all demo practices
    assert await demo_greeting.current("ten_demo_au") is None


async def test_saving_a_demo_practice_drops_its_greeting(demo):
    await demo_greeting.remember("ten_demo_au", KEY, "Hello")
    resolver.invalidate("ten_demo_au")
    await resolver.drain_pending()
    assert await demo_greeting.current("ten_demo_au") is None


def test_voice_settings_are_recognised():
    assert demo_greeting.touches_voice(["SPEECHIFY_VOICE_ID"])
    assert demo_greeting.touches_voice(["VOICE_TTS_PROVIDER", "WEB_DEMO_MAX_SECONDS"])
    assert not demo_greeting.touches_voice(["WEB_DEMO_MAX_SECONDS", "VOICE_LLM_MODEL"])


async def test_config_and_audio_endpoints(demo):
    # Called directly: the in-memory Redis lives on the test's event loop, and TestClient runs the app on another.
    from fastapi import HTTPException

    from routers.web_demo import demo_config, demo_greeting_audio

    assert (await demo_config())["greetings"] == {}                   # nothing rendered yet: Ava greets live
    await demo_greeting.remember("ten_demo_au", KEY, "Thanks for calling Harbourline Dental, this is Ava.")
    cfg = await demo_config()
    assert cfg["greetings"]["au"] == {"key": KEY, "text": "Thanks for calling Harbourline Dental, this is Ava.",
                                      "url": f"/public/web-demo/greeting/{KEY}.wav"}
    assert "livekit_url" in cfg
    r = await demo_greeting_audio(KEY)
    assert r.media_type == "audio/wav" and r.body.endswith(PCM) and "immutable" in r.headers["cache-control"]
    with pytest.raises(HTTPException):
        await demo_greeting_audio("ffffffffffffffffffffffff")
