"""The sales ticks do nothing while the sales side is idle (core/outbound/activity.py), except one full pass per
tick every IDLE_FULL_PASS so scheduled work still happens."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.outbound import activity
from core.outbound import models as m
from core.repositories.base import utcnow


@pytest.fixture(autouse=True)
def _fresh():
    activity.reset()
    yield
    activity.reset()


async def test_idle_ticks_run_once_per_full_pass(db):
    assert await activity.should_run(db, "dialer", monotonic=1000.0)        # the first pass
    assert not await activity.should_run(db, "dialer", monotonic=1030.0)    # idle: skipped
    assert await activity.should_run(db, "learning", monotonic=1031.0)      # each tick has its own pass
    later = 1000.0 + activity.IDLE_FULL_PASS.total_seconds()
    assert await activity.should_run(db, "dialer", monotonic=later)         # the next full pass


@pytest.mark.parametrize("collection,doc", [
    (m.CAMPAIGNS, {"_id": "cmp1", "status": "running"}),
    (m.ATTEMPTS, {"_id": "att1", "status": "in_progress", "created_at": utcnow() - timedelta(days=3)}),
    (m.ATTEMPTS, {"_id": "att2", "status": "completed", "created_at": utcnow() - timedelta(minutes=30)}),
    (m.LEADS, {"_id": "lead1", "research": {"status": "pending"}}),
    (activity.SIMULATIONS, {"_id": "sim1", "status": "queued"}),
])
async def test_sales_work_keeps_every_tick_running(db, collection, doc):
    await db[collection].insert_one(doc)
    for t in (1000.0, 1030.0, 1060.0):
        assert await activity.should_run(db, "dialer", monotonic=t)


async def test_old_finished_calls_and_paused_campaigns_are_idle(db):
    await db[m.CAMPAIGNS].insert_one({"_id": "cmp1", "status": "paused"})
    await db[m.ATTEMPTS].insert_one({"_id": "att1", "status": "completed",
                                     "created_at": utcnow() - activity.RECENT - timedelta(minutes=5)})
    await db[m.LEADS].insert_one({"_id": "lead1", "research": {"status": "done"}})
    assert not await activity.busy(db)


async def test_the_answer_is_cached_between_ticks(db):
    assert await activity.should_run(db, "dialer", monotonic=1000.0)
    await db[m.CAMPAIGNS].insert_one({"_id": "cmp1", "status": "running"})
    assert not await activity.should_run(db, "dialer", monotonic=1005.0)    # still the cached "idle"
    assert await activity.should_run(db, "dialer", monotonic=1000.0 + activity.BUSY_CACHE_S)
