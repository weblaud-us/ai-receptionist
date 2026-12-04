"""The transcription notice in the greeting (2026-12-04): the platform's standard notice follows the legal switch
CALL_NOTICE_IN_GREETING, a practice's own notice is always spoken, and the landing demo's practices never say one
(their page tells visitors before the call). The EU AI disclosure is a separate legal rule and stays."""

from __future__ import annotations

from agent.profile import VoiceProfile
from config import settings
from core.prompts.builder import build_voice_prompt
from core.tenancy.models import DENTAL_CALL_NOTICE, TenantConfig

ALWAYS_OPEN = [{"dow": d, "open": "00:00", "close": "24:00"} for d in range(7)]


def _dental(**kw) -> TenantConfig:
    base = dict(_id="ten_dent", name="Harbour Smiles", slug="harbour", vertical="dental", country="AU",
                timezone="Australia/Sydney", hours=ALWAYS_OPEN, agent={"name": "Ava"})
    base.update(kw)
    return TenantConfig(**base)


def test_a_practice_says_the_notice_while_the_switch_is_on(monkeypatch):
    monkeypatch.setattr(settings, "CALL_NOTICE_IN_GREETING", True)
    greeting = _dental().greeting_text()
    assert greeting == f"Thanks for calling Harbour Smiles, this is Ava. {DENTAL_CALL_NOTICE} How can I help?"


def test_switched_off_the_greeting_is_short(monkeypatch):
    monkeypatch.setattr(settings, "CALL_NOTICE_IN_GREETING", False)
    assert _dental().greeting_text() == "Thanks for calling Harbour Smiles, this is Ava. How can I help?"
    assert _dental().standard_call_notice() == ""


def test_a_practices_own_notice_is_always_spoken(monkeypatch):
    monkeypatch.setattr(settings, "CALL_NOTICE_IN_GREETING", False)
    t = _dental()
    t.agent.call_notice = "We keep a written note of every call."
    assert "We keep a written note of every call." in t.greeting_text()


def test_the_landing_demo_never_says_it(monkeypatch):
    monkeypatch.setattr(settings, "CALL_NOTICE_IN_GREETING", True)
    monkeypatch.setattr(settings, "WEB_DEMO_TENANT_AU", "ten_demo_au")
    demo = VoiceProfile(tenant=_dental(_id="ten_demo_au", name="Harbourline Dental"))
    assert not demo.says_call_notice
    assert demo.greeting_text == "Thanks for calling Harbourline Dental, this is Ava. How can I help?"
    assert demo.greeting_for() == "Thanks for calling Harbourline Dental, this is Ava. How can I help?"
    real = VoiceProfile(tenant=_dental())
    assert DENTAL_CALL_NOTICE in real.greeting_for()


def test_the_irish_demo_keeps_the_ai_disclosure(monkeypatch):
    monkeypatch.setattr(settings, "WEB_DEMO_TENANT_IE", "ten_demo_ie")
    demo = VoiceProfile(tenant=_dental(_id="ten_demo_ie", name="Ashgrove Dental", country="IE",
                                       timezone="Europe/Dublin"))
    greeting = demo.greeting_for()
    assert "virtual assistant" in greeting and "transcribed" not in greeting


def test_asked_about_recording_ava_says_transcribed_not_recorded():
    prompt = build_voice_prompt(_dental())
    assert "Asked whether the call is recorded: it isn't; it's transcribed" in prompt
