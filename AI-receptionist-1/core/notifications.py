"""
Owner and caller notifications (Roadmap Task 2.9), fire-and-forget.

    notify_owner(tenant, "on_message", text)       → channels from tenant.notifications.on_message
    notify_contact(tenant, phone, text)            → WhatsApp (with consent) / SMS

Each channel is optional and failures are logged, never raised: a caller must never wait on, or
hear about, a notification problem. An owner alert that fails on a channel that is set up is kept and
retried by the jobs tick (core/services/notification_outbox.py), so a provider's bad minute loses nothing.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional, Set

from config import settings
from core.integrations import email as email_api
from core.integrations import sms as sms_api
from core.integrations import whatsapp as wa_api
from core.tenancy.models import TenantConfig

logger = logging.getLogger(__name__)

_tasks: Set["asyncio.Task[Any]"] = set()


def fire(coro: Any) -> "asyncio.Task[Any]":
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


async def drain() -> None:
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


def _owner_whatsapp_numbers(t: TenantConfig) -> List[str]:
    raw = t.notifications.owner_whatsapp or (settings.OWNER_NOTIFY_WHATSAPP if t.is_legacy else "")
    return [n.strip() for n in raw.split(",") if n.strip()]


def channel_ready(t: TenantConfig, channel: str) -> bool:
    """The channel is set up, so a failed send is worth retrying (an unset one would fail forever)."""
    if channel == "whatsapp":
        return wa_api.configured(t.integrations.whatsapp.phone_number_id or None)
    if channel == "sms":
        return settings.SMS_ENABLED and sms_api.configured()
    if channel == "email":
        return email_api.configured()
    return False


async def send_on_channel(t: TenantConfig, channel: str, to: str, subject: str, text: str) -> bool:
    """One owner alert to one address. `text` is final (prefix included); `subject` is e-mail only."""
    if channel == "whatsapp":
        return await wa_api.send_text(to, text, t.integrations.whatsapp.phone_number_id or None)
    if channel == "sms":
        return await sms_api.send_sms(to, text)
    if channel == "email":
        return await email_api.send_email(to, subject, text)
    return False


async def _deliver(t: TenantConfig, event: str, channel: str, to: str, text: str, *, subject: str = "",
                   urgent: bool = False) -> bool:
    """Send now; if a channel that is set up fails, keep the alert for the jobs tick to retry
    (core/services/notification_outbox.py). Returns whether it got through now."""
    try:
        ok = await send_on_channel(t, channel, to, subject, text)
    except Exception:
        logger.warning("Owner alert %s for %s by %s raised", event, t.id, channel, exc_info=True)
        ok = False
    if not ok and channel_ready(t, channel):
        from core.services import notification_outbox

        await notification_outbox.queue(t, event=event, channel=channel, to=to, text=text, subject=subject,
                                        urgent=urgent)
    return ok


async def notify_owner(t: TenantConfig, event: str, text: str, *, subject: Optional[str] = None,
                       urgent: bool = False) -> Dict[str, bool]:
    """Send `text` to the owner over every channel configured for `event`. Returns per-channel result.
    A send that fails on a channel that is set up is retried later by the jobs tick."""
    channels = set(getattr(t.notifications, event, None) or [])
    if urgent:
        channels |= set(t.notifications.on_urgent or [])
    if not settings.SMS_ENABLED and channels & {"sms", "call"}:
        channels.add("email")          # no SMS on this platform: an "SMS" alert goes by e-mail (and WhatsApp below)
    results: Dict[str, bool] = {}
    prefix = f"{t.name}: "

    async def whatsapp_all(body: str) -> bool:
        ok = True
        for n in wa_numbers:
            ok = await _deliver(t, event, "whatsapp", n, body, urgent=urgent) and ok
        return ok

    wa_numbers = _owner_whatsapp_numbers(t)
    if wa_numbers and ("whatsapp" in channels or "sms" in channels or t.is_legacy):
        results["whatsapp"] = await whatsapp_all(prefix + text)

    if "sms" in channels and t.notifications.owner_phone and settings.SMS_ENABLED:
        results["sms"] = await _deliver(t, event, "sms", t.notifications.owner_phone, prefix + text, urgent=urgent)

    if "email" in channels and t.notifications.owner_email:
        title = subject or f"{t.name} — {event.replace('on_', '').replace('_', ' ')}"
        results["email"] = await _deliver(t, event, "email", t.notifications.owner_email, text,
                                          subject=("URGENT: " + title) if urgent else title, urgent=urgent)

    if "call" in channels and urgent and t.notifications.owner_phone and settings.SMS_ENABLED:
        # Phase 3/4: place an outbound call through the LiveKit outbound trunk. For now, SMS again.
        if "sms" not in results:
            results["sms"] = await _deliver(t, event, "sms", t.notifications.owner_phone,
                                            "URGENT — " + prefix + text, urgent=urgent)

    if urgent and not any(results.values()):
        # An urgent alert (a dental emergency) must reach someone. Without SMS, fall back to every
        # owner channel there is, whatever the event's own settings say.
        if wa_numbers and "whatsapp" not in results:
            results["whatsapp"] = await whatsapp_all("URGENT — " + prefix + text)
        if t.notifications.owner_email and "email" not in results:
            results["email"] = await _deliver(t, event, "email", t.notifications.owner_email, text,
                                              subject="URGENT: " + (subject or f"{t.name} — urgent call"),
                                              urgent=urgent)
        if not any(results.values()):
            logger.error("Urgent alert for %s reached nobody now (failed sends are retried): set an owner e-mail "
                         "or WhatsApp number", t.id)

    if not results:
        logger.info("No owner notification channel configured for %s (%s)", t.id, event)
    return results


async def _opted_out(t: TenantConfig, phone: str) -> bool:
    """Phase 6: someone who replied STOP (or was marked do-not-contact) gets nothing. Fails closed."""
    from core.compliance.optout import is_opted_out
    from database.mongodb import get_db

    try:
        db = get_db()
    except RuntimeError:              # no database (scripts, unit tests): nothing to check against
        return False
    try:
        return await is_opted_out(db, t.id, phone)
    except Exception:
        logger.warning("Opt-out check failed for %s; not sending", t.id, exc_info=True)
        return True


async def notify_contact(t: TenantConfig, phone: str, text: str, *, prefer: str = "whatsapp",
                         requested: bool = False) -> bool:
    """A confirmation or reminder to a caller. WhatsApp first when configured, else SMS (only when the
    platform sends SMS at all: settings.SMS_ENABLED).
    `requested=True`: the caller asked for this text on the call just now (e.g. "text me the link"),
    which is their consent for that one message even after an earlier STOP."""
    if not requested and await _opted_out(t, phone):
        logger.info("Not texting an opted-out contact of %s", t.id)
        return False
    pnid = t.integrations.whatsapp.phone_number_id or None
    if (prefer == "whatsapp" or not settings.SMS_ENABLED) and wa_api.configured(pnid):
        if await wa_api.send_text(phone, text, pnid):
            return True
    if not settings.SMS_ENABLED:
        logger.info("Not texting a contact of %s: WhatsApp didn't deliver and SMS is off", t.id)
        return False
    return await sms_api.send_sms(phone, text)
