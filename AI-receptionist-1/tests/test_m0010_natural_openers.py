"""Migration 0010: the seeded openers stop saying "an AI assistant", in the draft only (owner, 2026-11-29)."""

from core.outbound import offers as of
from migrations import m0010_natural_openers as mig


def _pair(fragment: str) -> tuple[str, str]:
    return next((old, new) for old, new in mig.PAIRS.items() if fragment in old)


async def test_seeded_openers_move_to_the_new_wording_in_the_draft_only(db):
    old_cold, new_cold = _pair("Am I speaking with the owner or manager of {business}")
    old_vm, new_vm = _pair("returning your request for a call about our AI receptionist")
    mine = "Hi, it's {persona} from {company}, in my own words. If you'd rather not, just say so."
    await db[of.OFFERS].insert_one({"_id": "off_a", "voicemail": old_vm, "consented_opener": mine,
                                    "variants": [{"id": "v1", "cold_opener": old_cold},
                                                 {"id": "v2", "cold_opener": mine}]})
    await db[of.OFFER_VERSIONS].insert_one({"_id": "off_a@1", "settings": {"variants": [{"id": "v1", "cold_opener": old_cold}]}})

    dry = await mig.run(db, apply=False)
    assert dry == {"offers_updated": 1, "texts_updated": 2, "offers_unchanged": 0}
    assert (await db[of.OFFERS].find_one({"_id": "off_a"}))["voicemail"] == old_vm      # a dry run writes nothing

    assert await mig.run(db, apply=True) == dry
    doc = await db[of.OFFERS].find_one({"_id": "off_a"})
    assert doc["voicemail"] == new_vm and doc["variants"][0]["cold_opener"] == new_cold
    assert doc["variants"][1]["cold_opener"] == mine and doc["consented_opener"] == mine   # a person's words: untouched
    assert doc["updated_by"] == "migration:m0010" and doc["updated_at"]
    published = await db[of.OFFER_VERSIONS].find_one({"_id": "off_a@1"})
    assert published["settings"]["variants"][0]["cold_opener"] == old_cold                 # published versions never change
    assert await mig.run(db, apply=True) == {"offers_updated": 0, "texts_updated": 0, "offers_unchanged": 1}


def test_every_new_wording_passes_the_opener_checks_and_says_no_ai():
    values = {"persona": "Max", "company": "Acme", "business": "Joe's Plumbing", "contact": ""}
    assert len(mig.PAIRS) >= 10
    for old, new in mig.PAIRS.items():
        assert "AI assistant" in old and "AI assistant" not in new
        if "{callback}" in new:                    # a voicemail: names the company and the number to call back
            assert "{company}" in new
            continue
        assert of.check_opener(of.render(new, values), company="Acme") == [], new
