"""
What the assistant did for a business: the pilot scorecard (Roadmap Task 7.1) and the monthly
"your assistant this month" report (Task 7.3, retention).

    value_report(db, tenant, since, until)   → the numbers below, for any period
    report_text(tenant, report, title)       → the same as a plain-text e-mail

| Metric                       | How it's counted                                                       |
|------------------------------|------------------------------------------------------------------------|
| calls_answered               | inbound phone calls the assistant handled (test calls, busy/unavailable and unassigned excluded) |
| would_have_missed            | overflow / after-hours forwarding: every answered call; otherwise calls while the business was closed |
| bookings, est_booking_value  | appointments made by the assistant (not the dashboard); value from the booked service price |
| leads, messages              | job requests and messages taken                                         |
| handled_without_human_pct    | answered calls not transferred to staff                                 |
| transfers                    | calls handed to staff                                                   |
| latency_p50_s                | median of each call's median response time                              |
| unanswered_questions         | questions it couldn't answer — the to-do list for the knowledge base     |
| satisfaction                 | the owner's latest 1–10 score (POST /t/feedback)                        |

Dental practices also get a `dental` block (the ROI a monthly retainer is sold on):

| Metric                          | How it's counted                                                    |
|---------------------------------|---------------------------------------------------------------------|
| overflow_calls_answered         | answered calls in a lunch break, after hours, or forwarded because reception was busy (`answer_window` / `overflow` on the call; older calls: `after_hours`) |
| by_window                       | the same, split into lunch_break / after_hours / busy_overflow       |
| consultations_booked            | AI-made, not-cancelled appointments for a cosmetic or implant service |
| emergency_triages_captured      | `dental_emergency` leads                                             |
| cosmetic_leads                  | `cosmetic_consult` leads (qualified implant and cosmetic enquiries)  |
| missed_call_sms_recoveries      | missed-call texts sent (`calls.recovery_sent_at`)                    |
| estimated_pipeline_value_minor  | booked consultations × their service's estimated value, plus qualified leads' values, never counting a lead and a booking from the same call twice; minor units of `currency` |
"""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from core.repositories import Repos
from core.tenancy.models import TenantConfig
from core.timeutils import business_now

NOT_ANSWERED = frozenset({"unassigned", "busy", "unavailable"})
MAX_CALLS = 50_000
HIGH_VALUE_CATEGORIES = ("cosmetic", "implant")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(v: Any) -> Any:
    return v.replace(tzinfo=timezone.utc) if isinstance(v, datetime) and v.tzinfo is None else v


def _pct(part: int, whole: int) -> Optional[float]:
    return round(100.0 * part / whole, 1) if whole else None


async def latest_feedback(db: Any, tenant_id: str) -> Optional[Dict[str, Any]]:
    rows = await Repos(db, tenant_id).feedback.find({}, sort=[("at", -1)], limit=1)
    return rows[0] if rows else None


async def value_report(db: Any, tenant: TenantConfig, since: datetime, until: datetime) -> Dict[str, Any]:
    repos = Repos(db, tenant.id)
    q_time = {"$gte": since, "$lt": until}
    calls = await repos.calls.find(
        {"started_at": q_time, "direction": {"$ne": "outbound"}}, limit=MAX_CALLS,
        projection={"outcome": 1, "after_hours": 1, "transfer": 1, "latency": 1, "duration_s": 1, "channel": 1,
                    "started_at": 1, "answer_window": 1, "overflow": 1, "recovery_sent_at": 1})
    answered = [c for c in calls if (c.get("channel") or "phone") == "phone" and c.get("outcome") not in NOT_ANSWERED]
    if tenant.answering_mode in ("overflow", "after_hours"):
        missed = len(answered)
    else:
        missed = sum(1 for c in answered if c.get("after_hours") is True)
    transfers = sum(1 for c in answered if c.get("transfer") == "ok" or c.get("outcome") == "transferred")
    transfers_failed = sum(1 for c in answered if c.get("transfer") == "failed")
    p50s: List[float] = []
    for c in answered:
        p50 = (c.get("latency") or {}).get("p50_s")
        if isinstance(p50, (int, float)):
            p50s.append(float(p50))

    appts = await repos.appointments.find(
        {"created_at": q_time, "source": {"$nin": ["dashboard", "import"]}}, limit=MAX_CALLS,
        projection={"price": 1, "status": 1, "service_id": 1, "call_id": 1})
    value_cents = 0
    for a in appts:
        price = a.get("price") or {}
        if isinstance(price, dict) and isinstance(price.get("amount"), (int, float)) and a.get("status") != "cancelled":
            value_cents += int(price["amount"])

    leads = await repos.leads.count({"created_at": q_time})
    messages = await repos.messages.count({"created_at": q_time})
    unanswered = await repos.unanswered.count({"created_at": q_time})
    minutes = round(sum(float(c.get("duration_s") or 0) for c in answered) / 60)

    by_day: Dict[str, int] = {}
    for c in answered:
        started = _aware(c.get("started_at"))
        if isinstance(started, datetime):
            day = business_now(tenant.timezone, started).date().isoformat()
            by_day[day] = by_day.get(day, 0) + 1

    fb = await latest_feedback(db, tenant.id)
    dental = await _dental_report(repos, tenant, q_time, calls, answered, appts) if tenant.vertical == "dental" else None
    return {
        **({"dental": dental} if dental is not None else {}),
        "since": since, "until": until, "answering_mode": tenant.answering_mode,
        "calls_answered": len(answered), "minutes": minutes,
        "would_have_missed": missed,
        "bookings": len(appts), "est_booking_value": round(value_cents / 100, 2), "currency": tenant.currency,
        "leads": leads, "messages": messages,
        "transfers": transfers, "transfers_failed": transfers_failed,
        "handled_without_human_pct": _pct(len(answered) - transfers, len(answered)),
        "latency_p50_s": round(statistics.median(p50s), 2) if p50s else None,
        "unanswered_questions": unanswered,
        "satisfaction": ({"score": fb.get("score"), "at": fb.get("at"), "comment": fb.get("comment", "")} if fb else None),
        "by_day": [{"day": d, "calls": n} for d, n in sorted(by_day.items())],
    }


def call_window(c: Dict[str, Any]) -> Optional[str]:
    """lunch_break | after_hours | busy_overflow for a call the business couldn't have taken, else None."""
    if c.get("overflow") is True:
        return "busy_overflow"
    window = c.get("answer_window")
    if window in ("lunch_break", "after_hours"):
        return str(window)
    if window is None and c.get("after_hours") is True:          # calls from before answer_window existed
        return "after_hours"
    return None


async def _dental_report(repos: Repos, tenant: TenantConfig, q_time: Dict[str, Any], calls: List[Dict[str, Any]],
                         answered: List[Dict[str, Any]], appts: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_window = {"lunch_break": 0, "after_hours": 0, "busy_overflow": 0}
    for c in answered:
        w = call_window(c)
        if w:
            by_window[w] += 1
    services = {s["_id"]: s for s in await repos.services.find(
        {}, limit=1000, projection={"category": 1, "estimated_value_minor": 1})}
    consult_value = 0
    consult_calls = set()
    consultations = 0
    for a in appts:
        svc = services.get(a.get("service_id")) or {}
        if a.get("status") == "cancelled" or svc.get("category") not in HIGH_VALUE_CATEGORIES:
            continue
        consultations += 1
        if a.get("call_id"):
            consult_calls.add(a["call_id"])
        if isinstance(svc.get("estimated_value_minor"), int):
            consult_value += svc["estimated_value_minor"]
    leads = await repos.leads.find({"created_at": q_time, "kind": {"$in": ["dental_emergency", "cosmetic_consult"]}},
                                   limit=MAX_CALLS, projection={"kind": 1, "estimated_value_minor": 1, "call_id": 1})
    cosmetic = [x for x in leads if x.get("kind") == "cosmetic_consult"]
    lead_value = sum(int(x["estimated_value_minor"]) for x in cosmetic
                     if isinstance(x.get("estimated_value_minor"), int)
                     and not (x.get("call_id") and x["call_id"] in consult_calls))   # booked: counted once, above
    return {
        "overflow_calls_answered": sum(by_window.values()),
        "by_window": by_window,
        "consultations_booked": consultations,
        "emergency_triages_captured": sum(1 for x in leads if x.get("kind") == "dental_emergency"),
        "cosmetic_leads": len(cosmetic),
        "missed_call_sms_recoveries": sum(1 for c in calls if c.get("recovery_sent_at")),
        **(await _recall_stats(repos, tenant, q_time)),
        "estimated_pipeline_value_minor": consult_value + lead_value,
        "currency": tenant.currency,
    }


async def _recall_stats(repos: Repos, tenant: TenantConfig, q_time: Dict[str, Any]) -> Dict[str, int]:
    from core.services import reactivation

    return await reactivation.stats(tenant, q_time["$gte"], q_time["$lt"], db=repos.db)


def money_minor(amount_minor: int, currency: str) -> str:
    """12345600, AUD -> "A$123,456" (whole units; for reports, not invoices)."""
    symbol = {"AUD": "A$", "GBP": "£", "USD": "$", "EUR": "€", "NZD": "NZ$", "CAD": "C$"}.get(currency.upper(), "")
    units = f"{amount_minor / 100:,.0f}"
    return f"{symbol}{units}" if symbol else f"{units} {currency}"


def period_for(days: int, now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    now = now or utcnow()
    return now - timedelta(days=days), now


def previous_month(tenant: TenantConfig, now: Optional[datetime] = None) -> tuple[datetime, datetime, str]:
    """[first day of last month, first day of this month) in business-local time, as UTC, plus 'YYYY-MM'."""
    local = business_now(tenant.timezone, now)
    this_month = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_month = (this_month - timedelta(days=1)).replace(day=1)
    return last_month.astimezone(timezone.utc), this_month.astimezone(timezone.utc), last_month.strftime("%Y-%m")


def report_message(tenant: TenantConfig, r: Dict[str, Any], title: str, *, unanswered: Sequence[str] = (),
                   eyebrow: str = "", extra: Sequence[Any] = ()) -> Any:
    """The owner report (weekly, monthly, pilot) as a branded e-mail; `.text` is the plain version.
    `extra`: blocks added after the numbers (the pilot report's reply prompt)."""
    from core.integrations import email_layout as el

    money = f"{r['est_booking_value']:,.0f} {r['currency']}" if r["est_booking_value"] else ""
    blocks: List[Any] = []
    if not r["calls_answered"] and not r["bookings"]:
        preheader = "Your assistant didn't answer any calls in this period."
        blocks += [el.Callout("Your assistant didn't answer any calls in this period. If that's unexpected, check "
                              "that call forwarding is on (Phone numbers in the dashboard).", title="No calls yet"),
                   el.Button("Check call forwarding", el.link("/phone"))]
    else:
        calls, booked = r["calls_answered"], r["bookings"]
        preheader = (f"{calls} call{'s' if calls != 1 else ''} answered, {booked} booking{'s' if booked != 1 else ''}"
                     + (f" worth about {money}" if money else "") + ".")
        after = " (after hours)" if tenant.answering_mode == "all_calls" else ""
        taken = r["leads"] + r["messages"]
        tiles = [
            el.Stat(f"{calls:,}", "Calls answered", f"{r['minutes']} minutes",
                    text=f"{calls} calls answered ({r['minutes']} minutes)"),
            el.Stat(f"{r['would_have_missed']:,}", "Would have been missed", after.strip(" ()"),
                    text=f"{r['would_have_missed']} of them would otherwise have been missed{after}"),
            el.Stat(f"{booked:,}", "Bookings made", f"worth about {money}" if money else "",
                    text=f"{booked} bookings made by your assistant" + (f", worth about {money}" if money else "")),
        ]
        if r["handled_without_human_pct"] is not None:
            tiles.append(el.Stat(f"{r['handled_without_human_pct']:.0f}%", "Handled without your team",
                                 text=f"{r['handled_without_human_pct']:.0f}% handled start to finish without your team"))
        else:
            tiles.append(el.Stat(f"{taken:,}", "Messages and requests", text=f"{taken} messages and job requests taken"))
        details = [f"{r['transfers']} calls passed to your team"]
        if r["handled_without_human_pct"] is not None:
            details.insert(0, f"{taken} messages and job requests taken")
        if r.get("transfers_failed"):
            n = r["transfers_failed"]
            details.append(f"{n} transfer{'s' if n != 1 else ''} nobody picked up: check who answers your staff line")
        if r["latency_p50_s"] is not None:
            details.append(f"Typical response time: {r['latency_p50_s']:.1f} seconds")
        blocks += [el.Stats(tiles), el.Bullets(details), el.Button("See every call", el.link("/results"))]
        d = r.get("dental")
        if d:
            w = d["by_window"]
            lines = [f"{d['overflow_calls_answered']} calls answered while reception couldn't "
                     f"({w['lunch_break']} at lunch, {w['after_hours']} after hours, {w['busy_overflow']} while busy)",
                     f"{d['consultations_booked']} implant and cosmetic consultations booked",
                     f"{d['cosmetic_leads']} treatment enquiries qualified for your coordinator",
                     f"{d['emergency_triages_captured']} dental emergencies triaged"]
            if d.get("missed_call_sms_recoveries"):
                lines.append(f"{d['missed_call_sms_recoveries']} missed callers texted a booking link")
            if d.get("recall_texts_sent"):
                lines.append(f"{d['recall_texts_sent']} overdue patients sent a recall text, "
                             f"{d['reactivation_bookings_attributed']} booked within 14 days")
            if d["estimated_pipeline_value_minor"]:
                lines.append("Estimated treatment pipeline: "
                             + money_minor(d["estimated_pipeline_value_minor"], d["currency"]))
            blocks.append(el.Section("For your practice", [el.Bullets(lines)]))
    if unanswered:
        blocks.append(el.Section("Questions it couldn't answer", [
            el.P("Add the answers in Knowledge and your assistant will know them next time."),
            el.Bullets(list(unanswered[:10])),
            el.LinkLine("Add answers in Knowledge", el.link("/knowledge"))]))
    blocks += list(extra)
    return el.message(title.rstrip(":"), *blocks, preheader=preheader, eyebrow=eyebrow,
                      reason=el.owner_reason(tenant.name) + " Turn it off under Settings → Notifications.",
                      manage=el.notification_settings())


def report_text(tenant: TenantConfig, r: Dict[str, Any], title: str, *, unanswered: Sequence[str] = ()) -> str:
    return report_message(tenant, r, title, unanswered=unanswered).text
