"""scripts/seed_web_demo.py: three fictional, always-open demo practices with no alerts; re-runs reset them."""

from config import settings
from core.repositories import Repos
from core.tenancy import resolve_by_id
from scripts.seed_web_demo import seed


async def test_seed_creates_the_demo_practices(db):
    assert await seed(db, max_concurrent=4) == ["ten_demo_au", "ten_demo_gb", "ten_demo_ie"]
    au, gb, ie = [await resolve_by_id(t) for t in ("ten_demo_au", "ten_demo_gb", "ten_demo_ie")]
    assert (au.name, au.country, au.currency, au.vertical) == ("Harbourline Dental", "AU", "AUD", "dental")
    assert (gb.name, gb.country, gb.timezone) == ("Wimpole Dental Rooms", "GB", "Europe/London")
    assert (ie.name, ie.country, ie.currency, ie.timezone) == ("Ashgrove Dental", "IE", "EUR", "Europe/Dublin")
    assert ie.dental.practice_type == "mixed_ie" and ie.dental.accepts_prsi and not ie.dental.accepts_medical_card
    assert "virtual assistant" in ie.greeting_text()                       # EU AI Act, up front
    for t in (au, gb, ie):
        assert t.status == "active" and len(t.hours) == 7 and t.limits.max_concurrent_calls == 4
        assert t.agent.name == "Ava" and t.agent.max_call_minutes * 60 >= settings.WEB_DEMO_MAX_SECONDS
        assert not t.notifications.owner_email and not t.notifications.daily_digest
        assert not t.missed_call_recovery.enabled and not t.escalation.enabled
        assert "demo" in t.agent.custom_instructions.lower()
    assert au.agent.language == "en-AU" and gb.agent.stt_language == "en-GB"
    assert {r["name"] for r in await Repos(db, "ten_demo_au").resources.find({})} == {"Dr Priya Patel", "Dr Tom Lee"}
    assert await Repos(db, "ten_demo_au").services.count({}) > 0           # the dental template


async def test_the_demo_practices_have_fees_so_a_price_question_gets_an_answer(db):
    # The landing page's "How much is a clean?" chip: with no fees the agent could only offer a booking.
    from core.prompts.builder import BusinessSnapshot, build_voice_prompt

    await seed(db)
    for tenant_id, clean in (("ten_demo_au", "from $220"), ("ten_demo_gb", "from £95"), ("ten_demo_ie", "from €110")):
        services = await Repos(db, tenant_id).services.find({})
        by_name = {s["name"]: s for s in services}
        assert by_name["Check-up and clean"]["price"]["display"] == clean
        prompt = build_voice_prompt(await resolve_by_id(tenant_id), BusinessSnapshot(services=services))
        assert f"Check-up and clean (45 min, {clean})" in prompt
    await db.services.update_many({}, {"$unset": {"price": ""}})
    await seed(db)                                                          # a re-run puts them back
    assert all((s.get("price") or {}).get("display") for s in await Repos(db, "ten_demo_au").services.find({}))


async def test_a_rerun_resets_demo_settings_but_keeps_a_chosen_voice(db):
    await seed(db)
    await db.tenants.update_one({"_id": "ten_demo_au"}, {"$set": {"agent.voice_id": "el-chosen", "hours": [],
                                                                  "agent.name": "Zed"}})
    await seed(db)
    au = await db.tenants.find_one({"_id": "ten_demo_au"})
    assert au["agent"]["voice_id"] == "el-chosen" and au["agent"]["name"] == "Ava" and len(au["hours"]) == 7
    assert await Repos(db, "ten_demo_au").resources.count({}) == 2                # not duplicated
