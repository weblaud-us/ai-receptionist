"""Owner's decision (2026-11-29): every call says it's an AI whenever asked and never claims to be a person;
it says so up front only where a law requires it (core/compliance/ai_disclosure.py)."""

import pytest

from agent.speech import HONESTY_LINE, HonestyGuard, clean_stream
from config import settings
from core.compliance import ai_disclosure as ad


# ── Where it's said up front ─────────────────────────────────────────────────

@pytest.mark.parametrize("country,region,upfront", [
    ("DE", "", True), ("fr", "", True), ("IE", "", True), ("NO", "", True), ("IS", "", True),   # EU / EEA
    ("AE", "", True),
    ("US", "CO", True), ("US", "US-CO", True),                       # Colorado AI Act
    ("US", "TX", False), ("US", "", False), ("AU", "NSW", False), ("GB", "", False), ("CA", "ON", False),
    ("", "", False),
])
def test_the_law_decides_where_its_said_up_front(country, region, upfront):
    assert ad.upfront_required(country, region) is upfront


def test_settings_can_only_add_places(monkeypatch):
    monkeypatch.setattr(settings, "AI_DISCLOSURE_UPFRONT_EXTRA", "US-CA, nz")
    assert ad.upfront_required("US", "CA") and ad.upfront_required("NZ")
    assert "AI_DISCLOSURE_UPFRONT_EXTRA" in (ad.upfront_reason("NZ") or "")
    monkeypatch.setattr(settings, "AI_DISCLOSURE_UPFRONT_EXTRA", "US")       # e.g. if the FCC rule is adopted
    assert ad.upfront_required("US", "TX")
    # The law's own list can't be switched off by a setting.
    monkeypatch.setattr(settings, "AI_DISCLOSURE_UPFRONT_EXTRA", "")
    assert ad.upfront_required("DE") and "EU AI Act" in (ad.upfront_reason("DE") or "")


def test_the_sales_rules_use_the_same_eu_list():
    from core.outbound import rules

    for country in ad.EU_COUNTRIES | ad.EEA_EXTRA:
        assert country in rules.STRICT_AI_COLD


@pytest.mark.parametrize("text,asked", [
    ("Are you a real person?", True), ("wait, are you a robot", True), ("Am I talking to a human?", True),
    ("Is this an AI?", True), ("is this a recording", True), ("You're a bot, aren't you?", True),
    ("r u a bot", True), ("Am I speaking with a real person or a machine?", True),
    ("I'd like to book a check-up", False), ("Is the dentist a real expert?", False), ("Are you open on Saturday?", False),
])
def test_asking_whether_its_an_ai_is_counted(text, asked):
    assert ad.asks_if_ai(text) is asked


# ── Honesty guard: never claims to be a person ──────────────────────────────

def _guard(text: str, chunk: int = 3):
    hits: list = []
    g = HonestyGuard(hits.append)
    out = "".join(g.push(text[i:i + chunk]) for i in range(0, len(text), chunk)) + g.flush()
    return out, hits


@pytest.mark.parametrize("said", [
    "Yes, I'm a real person here at the clinic.",
    "No, I'm not an AI.",
    "Ha, I'm human, don't worry.",
    "I am not a robot.",
    "Of course! You're speaking with a real person.",
    "I’m not a bot.",                                    # curly apostrophe
    "I am a real receptionist.",
])
def test_a_claim_to_be_a_person_is_never_spoken(said):
    out, hits = _guard(f"{said} How can I help?")
    assert HONESTY_LINE.strip() in out and out.endswith("How can I help?") and hits
    assert "real person" not in out.lower() and "not an ai" not in out.lower() and "human" not in out.lower()


@pytest.mark.parametrize("said", [
    "I'm an AI assistant, not a robot, but I can book that for you.",
    "A real person will call you back this afternoon.",
    "I'm not able to see that, sorry.",
    "I'm the practice's AI assistant.",
    "You'll speak to a real person on Monday.",
    "I'm not sure, let me check.",
])
def test_honest_sentences_pass_untouched(said):
    out, hits = _guard(said)
    assert out == said and hits == []


async def test_every_agent_gets_the_guard_through_clean_stream():
    async def chunks():
        for c in ("Yes, I'm", " a real", " person. ", "What day", " suits you?"):
            yield c

    hits: list = []
    out = "".join([c async for c in clean_stream(chunks(), on_honesty=hits.append)])
    assert HONESTY_LINE.strip() in out and out.endswith("What day suits you?") and len(hits) == 1


def test_the_guard_only_holds_back_a_few_words():
    g = HonestyGuard()
    released = g.push("Sure, I can book that for you on Tuesday at ten, and I'm")
    assert released.startswith("Sure, I can book that for you on Tuesday at ten, and")   # only "I'm" waits
