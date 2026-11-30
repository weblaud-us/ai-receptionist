"""
Owner alerts that didn't go through, kept and retried (comparison report item 2).

core/notifications.notify_owner sends straight away, as before. When a channel that is set up fails (Resend or
Meta down, a timeout, a worker that restarts), the alert is written to `notification_outbox` and the tenant jobs
tick retries it with backoff for up to MAX_AGE. An alert that never gets through is marked `gave_up`; the
dashboard lists those (GET /settings/undelivered-alerts) so the practice knows to look in the dashboard instead.

Delivered rows are deleted at once and given-up rows after KEEP_GAVE_UP: alert texts can name a patient.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.repositories import Repos
from core.tenancy.ids import new_id
from core.tenancy.models import TenantConfig
from database.mongodb import get_db

logger = logging.getLogger(__name__)

BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=30),
           timedelta(hours=1))                    # then every hour
MAX_AGE = timedelta(hours=24)
KEEP_GAVE_UP = timedelta(days=7)                  # long enough to be seen in the dashboard, then gone
BATCH = 20


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def next_delay(attempts: int) -> timedelta:
    return BACKOFF[min(attempts, len(BACKOFF) - 1)]


async def queue(t: TenantConfig, *, event: str, channel: str, to: str, text: str, subject: str = "",
                urgent: bool = False, now: Optional[datetime] = None) -> Optional[str]:
    """Keep one failed alert for retrying. Never raises: a caller must never hear about this."""
    now = now or utcnow()
    try:
        doc_id = new_id("ntf")
        await Repos(get_db(), t.id).notification_outbox.insert_one({
            "_id": doc_id, "event": event, "channel": channel, "to": to, "subject": subject, "text": text,
            "urgent": urgent, "status": "pending", "attempts": 0, "created_at": now, "next_at": now + next_delay(0),
            "last_error": "first send failed"})
        logger.warning("Owner alert %s for %s by %s failed; queued to retry", event, t.id, channel)
        return doc_id
    except Exception:
        logger.error("Owner alert %s for %s by %s failed and could not be queued", event, t.id, channel, exc_info=True)
        return None


async def run_due(t: TenantConfig, now: datetime) -> int:
    """Retry every due alert for one tenant. Returns how many got through."""
    from core.notifications import send_on_channel

    now = _aware(now)
    repos = Repos(get_db(), t.id)
    await repos.notification_outbox.delete_many({"status": "gave_up", "created_at": {"$lt": now - KEEP_GAVE_UP}})
    due = await repos.notification_outbox.find({"status": "pending", "next_at": {"$lte": now}},
                                               sort=[("next_at", 1)], limit=BATCH)
    sent = 0
    for row in due:
        # Claim it, so a second jobs worker doesn't send the same alert in parallel.
        claimed = await repos.notification_outbox.update_one(
            {"_id": row["_id"], "status": "pending", "attempts": row["attempts"]},
            {"$set": {"next_at": now + next_delay(row["attempts"] + 1)}, "$inc": {"attempts": 1}})
        if claimed.modified_count == 0:
            continue
        try:
            ok = await send_on_channel(t, row["channel"], row["to"], row.get("subject") or "", row["text"])
            error = None if ok else "send failed"
        except Exception as e:                          # noqa: BLE001 — keep retrying until MAX_AGE
            ok, error = False, str(e)[:300]
        if ok:
            await repos.notification_outbox.delete_one({"_id": row["_id"]})
            logger.info("Owner alert %s for %s delivered by %s on retry %d", row["event"], t.id, row["channel"],
                        row["attempts"] + 1)
            sent += 1
        elif now - _aware(row["created_at"]) >= MAX_AGE:
            await repos.notification_outbox.update_one({"_id": row["_id"]},
                                                       {"$set": {"status": "gave_up", "last_error": error}})
            logger.error("Gave up on owner alert %s for %s by %s after %d tries", row["event"], t.id,
                         row["channel"], row["attempts"] + 1)
        else:
            await repos.notification_outbox.update_one({"_id": row["_id"]}, {"$set": {"last_error": error}})
    return sent


async def undelivered(repos: Repos, limit: int = 50) -> List[Dict[str, Any]]:
    """Alerts still being retried or given up on, newest first, for the dashboard."""
    rows = await repos.notification_outbox.find({"status": {"$in": ["pending", "gave_up"]}},
                                                sort=[("created_at", -1)], limit=limit)
    return [{"id": r["_id"], "event": r["event"], "channel": r["channel"], "subject": r.get("subject") or "",
             "text": r["text"], "urgent": bool(r.get("urgent")), "status": r["status"],
             "attempts": r.get("attempts", 0), "created_at": r["created_at"]} for r in rows]
