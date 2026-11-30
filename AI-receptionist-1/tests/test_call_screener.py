"""
Sales calls: a call screener ("state your name and why you're calling") is answered with who we are, then the
detector listens again, instead of hanging up on it as a phone menu.
"""

from types import SimpleNamespace

import pytest

from core.outbound import outcomes, persona

OFFER = {"persona_name": "Ava", "company_name": "WebLaud"}
LEAD = {"business_name": "Harbour Dental", "contact_name": "Dr Lee", "country": "AU"}


@pytest.mark.parametrize("heard", [
    "Hi, the person you're calling is using a screening service. Please state your name and the reason for your call.",
    "Go ahead and say your name and why you're calling, and I'll see if this person is available.",
    "Hi, this is Google Assistant. Who's calling?",
    "Please stay on the line while I try to get you connected.",
])
def test_screeners_are_recognised(heard):
    assert outcomes.is_call_screener("machine-ivr", heard)


@pytest.mark.parametrize("category, heard", [
    ("machine-ivr", "Thank you for calling. For sales press 1, for accounts press 2."),
    ("machine-vm", "Please leave your name and the reason for your call after the tone."),   # voicemail stays voicemail
    ("human", "Hello, who's calling?"),
])
def test_menus_voicemail_and_people_are_not_screeners(category, heard):
    assert not outcomes.is_call_screener(category, heard)


def test_the_screener_line_says_who_is_calling_and_why(monkeypatch):
    monkeypatch.setattr(persona, "must_disclose", lambda lead: False)
    cold = persona.screener_line(OFFER, LEAD, "ai_cold_b2b_us")
    assert cold == "Hi, this is Ava from WebLaud, calling Dr Lee at Harbour Dental with a quick business question."
    assert "request" in persona.screener_line(OFFER, LEAD, "ai_consented")
    monkeypatch.setattr(persona, "must_disclose", lambda lead: True)
    assert "AI" in persona.screener_line(OFFER, LEAD, "ai_cold_b2b_us")


async def test_after_the_screener_the_detector_listens_again(monkeypatch):
    from tests.conftest import livekit_agents_importable

    if not livekit_agents_importable():
        pytest.skip("livekit-agents can't be imported on this machine")
    from agent import sales

    said, runs = [], []

    class Handle:
        async def wait_for_playout(self):
            return None

    class Session:
        def say(self, text, **kw):
            said.append(text)
            return Handle()

    class FakeAMD:
        def __init__(self, session, **kw):
            runs.append(kw.get("detection_options"))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def execute(self):
            return SimpleNamespace(category=SimpleNamespace(value="human"), transcript="Hello?")

    monkeypatch.setattr(sales, "AMD", FakeAMD)
    monkeypatch.setattr(persona, "must_disclose", lambda lead: False)
    state = SimpleNamespace(call_id="c1", screened=False)
    result = await sales._past_the_screener(Session(), state, OFFER, LEAD, "ai_cold_b2b_us", amd_llm=None)
    assert result.category.value == "human" and state.screened
    assert said == [persona.screener_line(OFFER, LEAD, "ai_cold_b2b_us")]
    assert runs[0]["no_speech_threshold"] == sales.SCREENER_WAIT_S      # time for the person to pick up
