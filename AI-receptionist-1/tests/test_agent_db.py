"""The database connection is opened in a spare call process before the call (agent/db.prewarm_db), and the call
adopts it instead of connecting again (agent/db.ensure_db)."""

from __future__ import annotations

import asyncio

import pytest

from agent import db as agent_db
from core import platform_settings
from database import mongodb


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(agent_db, "_db_loop", None)
    monkeypatch.setattr(agent_db, "_prewarmed", False)


async def test_a_call_adopts_the_prewarmed_connection(db, monkeypatch):
    async def must_not_reconnect(*a, **kw):
        raise AssertionError("connect_db called: the prewarmed client should have been adopted")

    monkeypatch.setattr(mongodb, "connect_db", must_not_reconnect)
    monkeypatch.setattr(agent_db, "_prewarmed", True)          # prewarm_db opened it (the db fixture installed it)
    refreshed = []

    async def refresh(max_age_s=30.0, **kw):
        refreshed.append(kw.get("timeout"))
        return True

    monkeypatch.setattr(platform_settings, "refresh", refresh)
    await agent_db.ensure_db()
    assert agent_db._db_loop is asyncio.get_running_loop() and not agent_db._prewarmed
    assert refreshed == [None]                                  # the normal 1 s cap, not the 8 s first-read one


def test_a_failed_warm_up_leaves_nothing_behind(monkeypatch):
    def unreachable():
        raise RuntimeError("Atlas unreachable")

    monkeypatch.setattr(mongodb, "create_client", unreachable)
    monkeypatch.setattr(mongodb, "_client", None)
    monkeypatch.setattr(mongodb, "_db", None)
    assert agent_db.prewarm_db() is False
    assert not mongodb.is_connected() and not agent_db._prewarmed


def test_prewarmed_settings_count_as_a_successful_read(monkeypatch):
    monkeypatch.setitem(platform_settings._state, "read_ok", False)
    monkeypatch.setitem(platform_settings._state, "loaded_at", 0.0)
    platform_settings.apply_prewarmed({"values": {}, "rev": 3})
    assert platform_settings._state["read_ok"] and platform_settings._state["rev"] == 3
