"""Plan 2026-11-29 §9: the platform's voice-quality report, from what each call already stores."""

from datetime import datetime, timedelta, timezone

from config import settings
from core.services import voice_quality as vq

NOW = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc)
ADMIN_KEY = "admin-key-0123456789abcdef0123456789abcdef"


def _call(tenant_id, n, **kw):
    return {"call_id": f"{tenant_id}-{n}", "tenant_id": tenant_id, "status": "completed", "direction": "inbound",
            "started_at": NOW - timedelta(hours=n + 1), "duration_s": 95.0, "outcome": "booked",
            "latency": {"turns": 6, "p50_s": 0.7, "p95_s": 1.2}, "fallbacks": {}, "audio_stalls": 0,
            "ai_asked": 0, "sounds": {"pause": 1}, **kw}


async def _seed(db):
    await db.tenants.insert_many([{"_id": "ten_a", "slug": "harbour", "name": "Harbour Smiles"},
                                  {"_id": "ten_b", "slug": "kensington", "name": "Kensington Dental"}])
    await db.calls.insert_many([
        _call("ten_a", 1), _call("ten_a", 2, latency={"turns": 4, "p50_s": 0.9, "p95_s": 2.0}),
        _call("ten_a", 3, audio_stalls=3, audio_stalls_starved=3, fallbacks={"tts": 1}),
        _call("ten_a", 4, ai_asked=1, honesty_guard_hits=1, sounds={"pause": 2, "backchannel": 4}),
        _call("ten_b", 5, duration_s=8.0, outcome="completed"),                        # gone in 8 s
        _call("ten_b", 6, outcome="transferred"),
        _call("ten_b", 7, started_at=NOW - timedelta(days=30)),                        # outside the window
        {**_call("ten_b", 8), "status": "in_progress"},                                # still live: not counted
    ])


async def test_the_report_adds_up_what_each_call_stored(db):
    await _seed(db)
    out = await vq.report(db, days=7, now=NOW)
    o = out["overall"]
    assert o["calls"] == 6 and out["days"] == 7 and not out["capped"]
    assert o["response_p50_s"] == 0.7 and o["response_p95_s"] >= 1.2
    assert (o["fallback_calls"], o["stall_calls"], o["audio_stalls"], o["audio_stalls_starved"]) == (1, 1, 3, 3)
    assert o["asked_if_ai_calls"] == 1 and o["honesty_guard_hits"] == 1
    assert o["early_hang_ups"] == 1 and o["transferred"] == 1
    assert o["pause_sounds"] == 7 and o["backchannels"] == 4
    assert o["fallback_rate"] == round(1 / 6, 4)
    practices = {p["name"]: p for p in out["practices"]}
    assert practices["Harbour Smiles"]["calls"] == 4 and practices["Kensington Dental"]["calls"] == 2
    assert out["practices"][0]["name"] == "Harbour Smiles"                         # busiest first
    assert out["targets"]["response_p50_s"] == 0.8


async def test_an_empty_window_is_not_an_error(db):
    out = await vq.report(db, days=7, now=NOW)
    assert out["overall"]["calls"] == 0 and out["overall"]["response_p50_s"] is None and out["practices"] == []


async def test_the_page_is_for_platform_admins_only(db, client, monkeypatch):
    assert client.get("/platform/voice-quality").status_code == 401
    monkeypatch.setattr(settings, "ADMIN_SECRET_KEY", ADMIN_KEY)
    await _seed(db)
    r = client.get("/platform/voice-quality?days=30", headers={"X-Admin-Key": ADMIN_KEY})
    assert r.status_code == 200, r.text
    assert r.json()["overall"]["calls"] >= 6 and "region" in r.json()
    assert client.get("/platform/voice-quality?days=0", headers={"X-Admin-Key": ADMIN_KEY}).status_code == 422
