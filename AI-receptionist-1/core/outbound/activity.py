"""
Is the sales side doing anything? (2026-12-04)

The jobs worker runs four sales ticks: the dialer every 20 s, research, safety and learning every minute. Each did
a round of database work even when no campaign, call, research or test call was under way, all day long, on a
small shared server. Now each tick first asks `should_run(db, name)`:

    yes   while there is sales work: a running campaign, a call in flight or in the last RECENT, research waiting,
          or a test call queued (one cached check, BUSY_CACHE_S, shared by all ticks of this process)
    else  once per IDLE_FULL_PASS per tick, so anything that runs on its own schedule (daily digests, clean-up of
          a call whose agent died, number health) still happens, at most that much later.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from core.outbound import models as m
from core.repositories.base import utcnow

RECENT = timedelta(hours=2)
IDLE_FULL_PASS = timedelta(minutes=15)
BUSY_CACHE_S = 20.0
SIMULATIONS = "sales_offer_simulations"        # core/outbound/simulate.SIMULATIONS (not imported: it's heavy)

_busy_cache: Tuple[float, bool] = (-1e9, False)
_last_full_pass: Dict[str, float] = {}


def reset() -> None:
    """Forget the cached answer and the idle passes (tests)."""
    global _busy_cache
    _busy_cache = (-1e9, False)
    _last_full_pass.clear()


async def busy(db: Any, now: Optional[datetime] = None) -> bool:
    """Any sales work under way? A few indexed one-document reads; the collections are small."""
    now = now or utcnow()
    checks = (
        (m.CAMPAIGNS, {"status": "running"}),
        (m.ATTEMPTS, {"$or": [{"status": {"$in": list(m.ACTIVE_ATTEMPT_STATUSES)}},
                              {"created_at": {"$gte": now - RECENT}}]}),
        (m.LEADS, {"research.status": {"$in": ["pending", "running"]}}),
        (SIMULATIONS, {"status": {"$in": ["queued", "running"]}}),
    )
    for collection, query in checks:
        # cross-tenant: the platform's own sales collections listed just above, no business's data
        if await db[collection].find_one(query, {"_id": 1}):
            return True
    return False


async def should_run(db: Any, tick: str, *, now: Optional[datetime] = None,
                     monotonic: Optional[float] = None) -> bool:
    """True when `tick` should do its work now (see the module docstring)."""
    global _busy_cache
    mono = time.monotonic() if monotonic is None else monotonic
    checked_at, value = _busy_cache
    if mono - checked_at >= BUSY_CACHE_S:
        value = await busy(db, now)
        _busy_cache = (mono, value)
    if value:
        return True
    last = _last_full_pass.get(tick)
    if last is None or mono - last >= IDLE_FULL_PASS.total_seconds():
        _last_full_pass[tick] = mono
        return True
    return False
