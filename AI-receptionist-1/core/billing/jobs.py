"""
The billing tick (Roadmap Tasks 5.3 and 5.5) — every 15 minutes in the jobs worker
(`billing_tick`), or in the API process when there is no Redis.

Per business, each step independent and idempotent:
0. calls a crashed worker left without a usage event get one (core/billing/reconcile.py, BACK-06)
1. refresh this period's usage from `usage_events` (the cached `billing.period_seconds`)
2. usage alerts at 80 % and 100 % of included minutes — each claimed once per period
3. overage → Stripe meter events (core/billing/metering.py)
4. past_due for more than PAST_DUE_SUSPEND_DAYS → suspended (calls forwarded, never silence)
5. cancelled: final warning 3 days before deletion → release numbers → delete the data
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from config import settings
from core.billing import metering, plans
from core.billing.reconcile import reconcile_usage
from core.billing.lifecycle import apply, email_owners, owner_emails
from core.integrations import email_templates as mails
from core.integrations.email import send_email
from core.billing.usage import (
    ALERT_PERCENTS, aware, included_minutes, on_trial, period_key, period_window, refresh_period_usage, utcnow,
)
from core.repositories.repos import PhoneNumbersStore
from core.services import numbers as number_service
from core.services import offboarding
from core.tenancy.models import LEGACY_TENANT_ID, TenantConfig

logger = logging.getLogger(__name__)


def money(amount: float, currency: str) -> str:
    """0.39, AUD -> "A$0.39" (per-minute prices in e-mails)."""
    symbol = {"AUD": "A$", "GBP": "£", "USD": "$", "EUR": "€"}.get(currency.upper(), "")
    return f"{symbol}{amount:.2f}" if symbol else f"{amount:.2f} {currency}"


FINAL_WARNING_BEFORE = timedelta(days=3)
LIVE = ("trial", "active", "past_due")


async def usage_alerts(db: Any, tenant: TenantConfig, seconds: float, now: datetime) -> int:
    included = included_minutes(tenant)
    if not included:
        return 0
    pct = seconds / 60 / included * 100
    start, _ = period_window(tenant, now)
    key = f"billing.alerts_sent.{period_key(start)}"
    newest: Optional[int] = None
    for threshold in sorted(ALERT_PERCENTS, reverse=True):
        if pct < threshold:
            continue
        res = await db.tenants.update_one({"_id": tenant.id, key: {"$ne": threshold}},
                                          {"$addToSet": {key: threshold}})
        if res.modified_count and newest is None:
            newest = threshold                   # e-mail only the highest newly crossed threshold
    if newest is None:
        return 0
    used = round(seconds / 60)
    trial, capped = on_trial(tenant), tenant.billing.hard_cap or on_trial(tenant)
    what = "pilot minutes" if trial else "included minutes"
    cur = plans.billing_currency(tenant.currency)
    extra = money(plans.OVERAGE_PER_MIN.get(cur, plans.OVERAGE_USD_PER_MIN), cur)
    subject = mails.usage_alert_subject(newest, what)
    body = mails.usage_alert(tenant.name, percent=newest, used=used, included=included, what=what,
                             capped=capped, trial=trial, extra=extra)
    await email_owners(db, tenant, subject, body)
    return 1


async def suspend_overdue(db: Any, tenant: TenantConfig, now: datetime) -> bool:
    since = aware(tenant.billing.past_due_since)
    if tenant.status != "past_due" or since is None or now - since < timedelta(days=settings.PAST_DUE_SUSPEND_DAYS):
        return False
    await apply(db, tenant, {}, status="suspended", audit="billing.suspended", actor="billing-job")
    await email_owners(db, tenant, "LaudLine is paused", mails.paused(tenant.name))
    return True


async def offboard(db: Any, tenant: TenantConfig, now: datetime) -> Dict[str, int]:
    b, out = tenant.billing, {"warned": 0, "released": 0, "deleted": 0}
    delete_after, release_after = aware(b.delete_after), aware(b.number_release_after)
    if tenant.status != "cancelled" or b.deleted_at or delete_after is None:
        return out
    if now >= delete_after - FINAL_WARNING_BEFORE and now < delete_after:
        res = await db.tenants.update_one({"_id": tenant.id, "billing.final_warning_at": None},
                                          {"$set": {"billing.final_warning_at": now}})
        if res.modified_count:
            await email_owners(db, tenant, "Final notice: your data will be deleted", mails.final_notice(tenant.name, delete_after))
            out["warned"] = 1
    if release_after and now >= release_after:
        for n in await PhoneNumbersStore(db).for_tenant(tenant.id):
            if n.get("status") == "released" or n.get("purpose") == "outbound_sales":
                continue
            try:
                await number_service.release(db, n["e164"])
                out["released"] += 1
            except Exception:
                logger.warning("Releasing a number for %s failed; retrying next tick", tenant.id, exc_info=True)
    if now >= delete_after:
        remaining = [n for n in await PhoneNumbersStore(db).for_tenant(tenant.id) if n.get("status") != "released"
                     and n.get("purpose") != "outbound_sales"]
        if remaining:
            return out                            # never delete while a number could still route calls here
        emails = await owner_emails(db, tenant)
        await offboarding.delete_tenant_data(db, tenant)
        msg = mails.data_deleted(tenant.name)
        for to in emails:
            await send_email(to, "Your data has been deleted", msg.text, msg.html)
        out["deleted"] = 1
    return out


async def run_once(db: Any, now: Optional[datetime] = None) -> Dict[str, int]:
    now = now or utcnow()
    stats = {"tenants": 0, "alerts": 0, "reported_minutes": 0, "suspended": 0, "warned": 0, "released": 0,
             "deleted": 0, "errors": 0, "reconciled": 0}
    async for doc in db.tenants.find({"_id": {"$ne": LEGACY_TENANT_ID}, "billing.deleted_at": None}):
        try:
            tenant = TenantConfig.from_doc(doc)
        except Exception:
            continue
        stats["tenants"] += 1
        try:
            seconds: Optional[float] = None
            stats["reconciled"] += await reconcile_usage(db, tenant, now)     # before usage is summed
            if tenant.status in LIVE:
                seconds = await refresh_period_usage(db, tenant, now)
                stats["alerts"] += await usage_alerts(db, tenant, seconds, now)
            if tenant.billing.overage_pending or tenant.status in metering.BILLED_STATUSES:
                stats["reported_minutes"] += await metering.report_overage(db, tenant, now, seconds)
            stats["suspended"] += int(await suspend_overdue(db, tenant, now))
            for k, v in (await offboard(db, tenant, now)).items():
                stats[k] += v
        except Exception:
            stats["errors"] += 1
            logger.error("Billing tick failed for %s", tenant.id, exc_info=True)
    return stats
