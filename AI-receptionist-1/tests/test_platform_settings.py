"""
core/platform_settings.py + /platform/settings: product settings managed in the platform admin instead of .env.
Order of precedence: admin value → .env → code default; stored per APP_ENV; secrets never shown.
"""

import re

import pytest

from config import Settings, settings
from core import platform_settings as ps
from core.auth import service as auth_service
from core.tenancy import invalidate

PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(settings, "COOKIE_SECURE", False)
    auth_service.reset_rate_limits()
    invalidate()
    yield
    ps.reset_for_tests()


@pytest.fixture
async def admin_headers(db, client):
    await auth_service.create_user(email="root@platform.io", password=PASSWORD, platform_admin=True)
    token = client.post("/auth/login", json={"email": "root@platform.io", "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _item(view, key):
    return next(i for g in view["groups"] for i in g["items"] if i["key"] == key)


async def _save(db, changes, **kw):
    kw.setdefault("rev", ps._state["rev"])
    return await ps.save(db, changes, by="platform:u1", by_email="root@platform.io", **kw)


def test_the_registry_holds_only_real_non_secret_settings():
    assert all(k in Settings.model_fields for k in ps.EDITABLE)
    infra = re.compile(r"(^|_)(KEY|SECRET|TOKEN|PASSWORD|DSN|URI)(_|$)|^(MONGODB|REDIS|LIVEKIT_URL|CORS|COOKIE_|VERIFY_)|MFA")
    assert not [k for k in ps.EDITABLE if infra.search(k)]
    assert "OPENAI_API_KEY" in ps.SECRETS and "ACCESS_TOKEN_TTL_MIN" not in ps.SECRETS


async def test_an_admin_value_wins_and_reset_goes_back_to_env(db):
    before = settings.VOICE_LLM_HEDGE_AFTER_S
    view = await _save(db, {"VOICE_LLM_HEDGE_AFTER_S": "2.5"})
    assert settings.VOICE_LLM_HEDGE_AFTER_S == 2.5 and _item(view, "VOICE_LLM_HEDGE_AFTER_S")["source"] == "admin"
    view = await _save(db, {"VOICE_LLM_HEDGE_AFTER_S": None})
    assert settings.VOICE_LLM_HEDGE_AFTER_S == before and _item(view, "VOICE_LLM_HEDGE_AFTER_S")["source"] != "admin"
    rows = await ps.history(db, "VOICE_LLM_HEDGE_AFTER_S")
    assert [r["new"] for r in rows] == [before, 2.5] and rows[0]["reset"] is True


@pytest.mark.parametrize("changes, message", [
    ({"VOICE_FLUX_EOT_THRESHOLD": 2}, "less than or equal to 0.9"),
    ({"VOICE_TTS_PROVIDER": "nobody"}, "VOICE_TTS_PROVIDER"),
    ({"VOICE_TTS_FALLBACKS": "deepgram,nobody"}, "unknown voice"),
    ({"SPEECHIFY_MODEL": "simba-9"}, "SPEECHIFY_MODEL"),
    ({"MONGODB_URI": "mongodb://elsewhere"}, "Not editable"),
])
async def test_values_the_app_would_refuse_are_not_saved(db, changes, message):
    with pytest.raises(ps.SettingsError, match=message):
        await _save(db, changes)
    assert await db[ps.COLLECTION].count_documents({}) == 0


async def test_production_guard_runs_on_a_save(db, monkeypatch):
    """The real validator builds a whole Settings object, so `_production_guard` runs in production."""
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(ps.SettingsError, match="Unsafe production config"):
        ps.validate({"SIGNUP_ENABLED": True})


async def test_legal_settings_need_a_confirmation_and_a_reason(db):
    with pytest.raises(ps.LegalConfirmationRequired):
        await _save(db, {"SALES_BLOCKED_US_STATES": "FL,OK"})
    with pytest.raises(ps.LegalConfirmationRequired):
        await _save(db, {"SALES_BLOCKED_US_STATES": "FL,OK"}, confirm_legal=True, reason="ok")
    await _save(db, {"SALES_BLOCKED_US_STATES": "FL,OK"}, confirm_legal=True, reason="Counsel cleared MD and WA")
    assert settings.sales_blocked_us_states == frozenset({"FL", "OK"})
    [row] = await ps.history(db, "SALES_BLOCKED_US_STATES")
    assert row["legal"] and row["reason"] == "Counsel cleared MD and WA"


async def test_each_environment_keeps_its_own_settings(db, monkeypatch):
    await db[ps.COLLECTION].insert_one({"_id": "production", "rev": 1, "values": {"TRIAL_DAYS": 30}})
    before = settings.TRIAL_DAYS
    assert settings.APP_ENV == "development"
    await ps.refresh(0, db=db)
    assert settings.TRIAL_DAYS == before                   # the production doc never reaches development


async def test_refresh_picks_up_another_processs_save_and_survives_a_dead_database(db):
    await db[ps.COLLECTION].insert_one({"_id": "development", "rev": 3, "values": {"TRIAL_DAYS": 21}})
    assert await ps.refresh(0, db=db) and settings.TRIAL_DAYS == 21 and ps._state["rev"] == 3

    class Dead:
        def __getitem__(self, _name):
            raise RuntimeError("no database")
    assert await ps.refresh(0, db=Dead()) is False and settings.TRIAL_DAYS == 21


async def test_a_stale_page_cannot_overwrite_a_newer_save(db):
    await _save(db, {"TRIAL_DAYS": 10}, rev=0)
    with pytest.raises(ps.Conflict):
        await _save(db, {"TRIAL_DAYS": 12}, rev=0)


async def test_settings_tests_monkeypatch_are_left_alone(db, monkeypatch):
    monkeypatch.setattr(settings, "DAILY_DIGEST_HOUR", 7)
    await ps.refresh(0, db=db)                             # nothing stored: nothing touched
    assert settings.DAILY_DIGEST_HOUR == 7


async def test_the_api_is_for_platform_admins_and_never_shows_secrets(db, client, admin_headers):
    r = client.get("/platform/settings", headers=admin_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["env"] == "development" and {g["name"] for g in body["groups"]} == set(ps.GROUPS)
    assert {s["key"]: s["set"] for s in body["secrets"]}["OPENAI_API_KEY"] is True
    assert settings.OPENAI_API_KEY not in r.text and settings.SECRET_KEY not in r.text

    r = client.patch("/platform/settings", headers=admin_headers,
                     json={"changes": {"SALES_PERSONA_NAME": "Ava"}, "rev": body["rev"]})
    assert r.status_code == 200 and _item(r.json(), "SALES_PERSONA_NAME")["value"] == "Ava"
    assert client.patch("/platform/settings", headers=admin_headers,
                        json={"changes": {"SALES_PERSONA_NAME": "Max"}, "rev": body["rev"]}).status_code == 409
    assert client.patch("/platform/settings", headers=admin_headers,
                        json={"changes": {"OUTBOUND_DIALER_ENABLED": True}, "rev": r.json()["rev"]}).status_code == 422
    history = client.get("/platform/settings/history", headers=admin_headers).json()["history"]
    assert history[0]["key"] == "SALES_PERSONA_NAME" and history[0]["by_email"] == "root@platform.io"


async def test_a_business_user_cannot_see_platform_settings(db, client):
    from core.services.tenant_admin import create_tenant

    await create_tenant(name="Harbour Dental", vertical="dental", timezone="Australia/Sydney", tenant_id="ten_hd")
    await auth_service.create_user(email="owner@hd.test", password=PASSWORD, tenant_id="ten_hd", role="owner")
    token = client.post("/auth/login", json={"email": "owner@hd.test", "password": PASSWORD}).json()["access_token"]
    assert client.get("/platform/settings", headers={"Authorization": f"Bearer {token}"}).status_code == 403


class _SlowDb:
    """A database whose read takes `delay` seconds (a cold Atlas connection)."""

    def __init__(self, delay: float, doc=None):
        self.delay, self.doc = delay, doc

    def __getitem__(self, _name):
        return self

    async def find_one(self, _q):
        import asyncio

        await asyncio.sleep(self.delay)
        return self.doc


async def test_the_first_read_may_take_as_long_as_opening_the_connection(monkeypatch, caplog):
    monkeypatch.setattr(ps, "FIRST_READ_TIMEOUT_S", 0.5)
    monkeypatch.setattr(ps, "READ_TIMEOUT_S", 0.05)
    doc = {"_id": "development", "rev": 2, "values": {"TRIAL_DAYS": 9}}
    assert await ps.refresh(0, db=_SlowDb(0.2, doc))          # slow, but within the first-read limit
    assert settings.TRIAL_DAYS == 9
    with caplog.at_level("WARNING", logger="core.platform_settings"):
        assert not await ps.refresh(0, db=_SlowDb(0.2, {**doc, "values": {"TRIAL_DAYS": 3}}))   # later: short limit
    assert settings.TRIAL_DAYS == 9 and "not read within" in caplog.text


async def test_a_failed_first_read_says_the_process_is_on_env_values(monkeypatch, caplog):
    monkeypatch.setattr(ps, "FIRST_READ_TIMEOUT_S", 0.05)
    with caplog.at_level("WARNING", logger="core.platform_settings"):
        assert not await ps.refresh(0, db=_SlowDb(0.2))
    assert "runs on its .env values" in caplog.text


async def test_automatic_number_buying_is_switched_from_the_admin(db, monkeypatch):
    from core.services import numbers

    monkeypatch.setattr(settings, "NUMBER_PROVISIONING_ENABLED", False)
    assert numbers.mode() == "off"
    view = await _save(db, {"NUMBER_PROVISIONING_ENABLED": True})
    assert settings.NUMBER_PROVISIONING_ENABLED and numbers.mode() != "off"
    assert _item(view, "NUMBER_PROVISIONING_ENABLED")["source"] == "admin"
    await _save(db, {"NUMBER_PROVISIONING_ENABLED": False})
    assert numbers.mode() == "off"


def test_numbers_cant_be_switched_on_in_production_without_twilio(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("TWILIO_SIP_TRUNK_SID", "")
    with pytest.raises(ps.SettingsError, match="NUMBER_PROVISIONING_ENABLED needs"):
        ps.validate({"NUMBER_PROVISIONING_ENABLED": True})


async def test_the_speechify_model_is_a_choice_with_readable_labels(db):
    item = _item(ps.view(), "SPEECHIFY_MODEL")
    assert item["type"] == "choice" and item["choices"] == ["simba-3.5", "simba-3.2", "simba-3.0"]
    assert item["choice_labels"]["simba-3.5"].startswith("Simba 3.5 (recommended)")
    view = await _save(db, {"SPEECHIFY_MODEL": "simba-3.2"})
    assert settings.SPEECHIFY_MODEL == "simba-3.2" and _item(view, "SPEECHIFY_MODEL")["source"] == "admin"


async def test_speechify_voices_are_picked_from_the_catalogue(db, monkeypatch):
    from core.integrations import speechify

    async def voices():
        return [{"voice_id": "harper_32", "name": "Harper", "gender": "female", "accent": "American",
                 "staff_pick_rank": 1},
                {"voice_id": "beatrice_32", "name": "Beatrice", "gender": "female", "accent": "British",
                 "staff_pick_rank": 1},
                {"voice_id": "zed", "name": "Zed", "gender": None, "accent": None, "staff_pick_rank": None}]

    monkeypatch.setattr(speechify, "list_voices", voices)
    monkeypatch.setattr(settings, "SPEECHIFY_VOICE_ID", "old_voice")      # e.g. pasted into .env, since retired
    # Without the list (no key, Speechify down) the voices stay plain text fields.
    assert _item(ps.view(), "SPEECHIFY_VOICE_ID")["type"] == "text"
    await ps.load_options()
    main = _item(ps.view(), "SPEECHIFY_VOICE_ID")
    assert main["type"] == "choice" and main["choices"][:3] == ["harper_32", "beatrice_32", "zed"]
    assert main["choice_labels"]["harper_32"] == "Harper (female, American) · Speechify pick"
    assert main["choice_labels"]["zed"] == "Zed"
    assert main["choice_labels"]["old_voice"] == "old_voice (not in the list)"    # the current value stays offered
    assert "" not in main["choices"]
    gb = _item(ps.view(), "SPEECHIFY_VOICE_ID_GB")
    assert gb["choices"][0] == "" and gb["choice_labels"][""] == "Same as the default voice"
    await _save(db, {"SPEECHIFY_VOICE_ID_GB": "beatrice_32"})
    assert settings.SPEECHIFY_VOICE_ID_GB == "beatrice_32"


async def test_a_failing_voice_list_keeps_the_page_working(monkeypatch, caplog):
    from core.integrations import speechify

    async def down():
        raise RuntimeError("speechify down")

    monkeypatch.setattr(speechify, "list_voices", down)
    await ps.load_options()
    assert _item(ps.view(), "SPEECHIFY_VOICE_ID")["type"] == "text"
    assert "speechify_voices failed" in caplog.text
