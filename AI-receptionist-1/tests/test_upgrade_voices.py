"""scripts/upgrade_voices.py: AU / UK practices that never picked a voice move to the platform's main voice
(Speechify since 2026-12-03, Deepgram from 2026-12-01, Cartesia before); a practice that chose its own voice
(or ElevenLabs) is left alone."""

from scripts.upgrade_voices import needs_upgrade, upgrade


def _tenant(_id, country, provider, voice_id, **extra):
    return {"_id": _id, "name": _id, "slug": _id, "country": country,
            "agent": {"voice_provider": provider, "voice_id": voice_id}, **extra}


def test_needs_upgrade_only_when_nobody_picked_a_voice():
    # To Deepgram (the platform's main voice now): Cartesia with no voice of its own moves.
    assert needs_upgrade(_tenant("a", "AU", "cartesia", ""))
    assert needs_upgrade(_tenant("b", "GB", "cartesia", ""))
    assert not needs_upgrade(_tenant("c", "AU", "cartesia", "86faee7e-voice"))       # picked by the practice
    assert not needs_upgrade(_tenant("d", "AU", "elevenlabs", ""))
    assert not needs_upgrade(_tenant("e", "US", "cartesia", ""))                     # no local default
    assert not needs_upgrade(_tenant("f", "AU", "deepgram", ""))                     # already there
    # The other way, for a platform on Cartesia: the stock Aura voice counts as never picked.
    assert needs_upgrade(_tenant("g", "AU", "deepgram", "aura-2-theia-en"), "cartesia")
    assert not needs_upgrade(_tenant("h", "AU", "deepgram", "aura-2-hyperion-en"), "cartesia")


async def test_dry_run_changes_nothing_and_apply_moves_only_unpicked_voices(db):
    await db.tenants.insert_many([
        _tenant("ten_default_au", "AU", "cartesia", ""),
        _tenant("ten_default_gb", "GB", "cartesia", ""),
        _tenant("ten_chosen", "AU", "cartesia", "86faee7e-voice"),
        _tenant("ten_deleted", "AU", "cartesia", "", billing={"deleted_at": "2026-01-01"}),
    ])
    planned = await upgrade(db, apply=False, provider="deepgram")
    assert {m["id"] for m in planned} == {"ten_default_au", "ten_default_gb"}
    assert (await db.tenants.find_one({"_id": "ten_default_au"}))["agent"]["voice_provider"] == "cartesia"

    await upgrade(db, apply=True, provider="deepgram")
    au = await db.tenants.find_one({"_id": "ten_default_au"})
    assert au["agent"] == {"voice_provider": "deepgram", "voice_id": ""}
    assert (await db.tenants.find_one({"_id": "ten_chosen"}))["agent"]["voice_id"] == "86faee7e-voice"
    assert (await db.tenants.find_one({"_id": "ten_deleted"}))["agent"]["voice_provider"] == "cartesia"
    assert await upgrade(db, apply=False, provider="deepgram") == []          # idempotent


async def test_moving_to_speechify_takes_both_older_platform_voices(db):
    """2026-12-03: Speechify Simba 3.5 is the main voice. Practices left on stock Deepgram or Cartesia move to it;
    a voice a practice chose stays."""
    assert needs_upgrade(_tenant("a", "AU", "deepgram", "aura-2-theia-en"), "speechify")
    assert needs_upgrade(_tenant("b", "IE", "deepgram", ""), "speechify")
    assert needs_upgrade(_tenant("c", "GB", "cartesia", ""), "speechify")
    assert not needs_upgrade(_tenant("d", "GB", "deepgram", "aura-2-draco-en"), "speechify")      # chosen
    assert not needs_upgrade(_tenant("e", "GB", "speechify", ""), "speechify")                    # already there
    await db.tenants.insert_many([_tenant("ten_dg", "AU", "deepgram", "aura-2-theia-en"),
                                  _tenant("ten_ca", "GB", "cartesia", ""),
                                  _tenant("ten_own", "GB", "deepgram", "aura-2-draco-en")])
    moved = await upgrade(db, apply=True, provider="speechify")
    assert {m["id"] for m in moved} == {"ten_dg", "ten_ca"}
    assert (await db.tenants.find_one({"_id": "ten_dg"}))["agent"] == {"voice_provider": "speechify", "voice_id": ""}
    assert (await db.tenants.find_one({"_id": "ten_own"}))["agent"]["voice_provider"] == "deepgram"
