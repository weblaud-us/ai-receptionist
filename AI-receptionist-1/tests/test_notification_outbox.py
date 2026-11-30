"""
Owner alerts that fail are kept and retried (core/services/notification_outbox.py), and the practice can
see the ones that never got through (GET /t/settings/undelivered-alerts).
"""

from datetime import datetime, timedelta, timezone

import pytest

from config import settings
from core import notifications
from core.auth import service as auth_service
from core.integrations import email as email_api
from core.repositories import Repos
from core.services import notification_outbox as outbox
from core.services.tenant_admin import create_tenant
from core.tenancy import invalidate, resolve_by_id

PASSWORD = "correct horse battery"
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(settings, "COOKIE_SECURE", False)
    auth_service.reset_rate_limits()
    invalidate()
    yield
    invalidate()


@pytest.fixture
def mail(monkeypatch):
    """E-mail that is set up; `mail.ok` decides whether a send gets through. Every send is recorded."""
    class Mail:
        ok = False
        sent: list = []

    m = Mail()
    m.sent = []

    async def _send(to, subject, text, *a, **kw):
        m.sent.append((to, subject, text))
        return m.ok

    monkeypatch.setattr(email_api, "configured", lambda: True)
    monkeypatch.setattr(email_api, "send_email", _send)
    return m


async def _practice(db, tenant_id="ten_alerts", email="owner@practice.test"):
    t = await create_tenant(name="Harbour Dental", vertical="dental", country="AU", timezone="Australia/Sydney",
                            tenant_id=tenant_id, status="active", seed_template=False,
                            extra={"notifications": {"owner_email": email, "on_new_booking": ["email"],
                                                     "on_message": ["email"]}})
    return await resolve_by_id(t.id)


async def test_a_failed_alert_is_kept_and_delivered_on_retry(db, mail):
    t = await _practice(db)
    result = await notifications.notify_owner(t, "on_new_booking", "New booking: check-up Tue 10:00")
    assert result == {"email": False}
    rows = await Repos(db, t.id).notification_outbox.find({})
    assert len(rows) == 1 and rows[0]["status"] == "pending" and rows[0]["channel"] == "email"
    assert rows[0]["to"] == "owner@practice.test" and "check-up" in rows[0]["text"]

    assert await outbox.run_due(t, rows[0]["created_at"]) == 0          # not due yet: backoff first
    mail.ok = True
    assert await outbox.run_due(t, rows[0]["next_at"]) == 1
    assert await Repos(db, t.id).notification_outbox.count({}) == 0     # delivered rows are not kept
    assert mail.sent[-1][0] == "owner@practice.test"


async def test_an_alert_that_never_gets_through_is_given_up_and_shown_to_the_practice(db, client, mail):
    t = await _practice(db)
    await outbox.queue(t, event="on_message", channel="email", to="owner@practice.test", text="Call back Sam",
                       subject="New message", urgent=True, now=NOW)
    for hours in (1, 5, 12, 25):                       # keeps failing past MAX_AGE (24 h)
        await outbox.run_due(t, NOW + timedelta(hours=hours))
    row = (await Repos(db, t.id).notification_outbox.find({}))[0]
    assert row["status"] == "gave_up" and row["attempts"] == 4

    await auth_service.create_user(email="staff@practice.test", password=PASSWORD, tenant_id=t.id, role="staff")
    token = client.post("/auth/login", json={"email": "staff@practice.test", "password": PASSWORD}).json()["access_token"]
    r = client.get("/t/settings/undelivered-alerts", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    [alert] = r.json()["alerts"]
    assert alert["status"] == "gave_up" and alert["urgent"] is True and alert["text"] == "Call back Sam"
    assert "to" not in alert                           # the address isn't needed on screen

    await outbox.run_due(t, NOW + outbox.KEEP_GAVE_UP + timedelta(days=1))
    assert await Repos(db, t.id).notification_outbox.count({}) == 0     # alert texts can name a patient: purged


async def test_one_practice_never_sees_anothers_alerts(db, client, mail):
    a = await _practice(db, "ten_a", "a@practice.test")
    b = await _practice(db, "ten_b", "b@practice.test")
    await outbox.queue(b, event="on_message", channel="email", to="b@practice.test", text="B's patient", now=NOW)
    await auth_service.create_user(email="staff@a.test", password=PASSWORD, tenant_id=a.id, role="staff")
    token = client.post("/auth/login", json={"email": "staff@a.test", "password": PASSWORD}).json()["access_token"]
    r = client.get("/t/settings/undelivered-alerts", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["alerts"] == []


async def test_a_channel_that_isnt_set_up_is_not_queued(db, mail, monkeypatch):
    monkeypatch.setattr(email_api, "configured", lambda: False)
    t = await _practice(db)
    await notifications.notify_owner(t, "on_new_booking", "New booking")
    assert await Repos(db, t.id).notification_outbox.count({}) == 0


async def test_a_delivered_alert_leaves_nothing_behind(db, mail):
    mail.ok = True
    t = await _practice(db)
    assert await notifications.notify_owner(t, "on_message", "New message") == {"email": True}
    assert await Repos(db, t.id).notification_outbox.count({}) == 0
