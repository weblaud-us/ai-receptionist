"""
Render every branded LaudLine e-mail with sample data, to look at them before customers do.

    uv run python -m scripts.preview_emails                    # writes scratch/emails/*.html, open index.html
    uv run python -m scripts.preview_emails --send me@x.com    # also sends each one through Resend
    uv run python -m scripts.preview_emails --only weekly_report --send me@x.com

Links and the logo follow EMAIL_LINK_BASE_URL / EMAIL_ASSET_BASE_URL from .env (the logo appears once
landing-page/public/email/laudline-logo.png is deployed). Token links are fake. No database needed.
"""

from __future__ import annotations

import argparse
import asyncio
import html
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Tuple

from core.integrations import email_layout as el
from core.integrations import email_templates as mails
from core.integrations.email import configured, send_email
from core.services import insights
from core.tenancy.models import TenantConfig

BUSINESS = "Bilby Dental"
FAKE = "https://app.laudline.weblaud.com/reset-password?token=preview-only"

REPORT = {"calls_answered": 46, "minutes": 138, "would_have_missed": 17, "bookings": 12, "est_booking_value": 3480.0,
          "currency": "AUD", "leads": 4, "messages": 6, "transfers": 3, "transfers_failed": 1,
          "handled_without_human_pct": 87.0, "latency_p50_s": 0.8,
          "dental": {"overflow_calls_answered": 21, "by_window": {"lunch_break": 6, "after_hours": 11, "busy_overflow": 4},
                     "consultations_booked": 3, "cosmetic_leads": 2, "emergency_triages_captured": 1,
                     "missed_call_sms_recoveries": 0, "recall_texts_sent": 0, "reactivation_bookings_attributed": 0,
                     "estimated_pipeline_value_minor": 1_850_000, "currency": "AUD"}}
EMPTY = {**REPORT, "calls_answered": 0, "bookings": 0, "est_booking_value": 0, "dental": None}


def _tenant() -> TenantConfig:
    return TenantConfig(_id="ten_preview", name=BUSINESS, slug="bilby", vertical="dental", timezone="Australia/Sydney")


def catalogue() -> Dict[str, Tuple[str, Callable[[], el.Message]]]:
    from services.tenant_jobs import digest_email

    t = _tenant()
    questions = ["Do you take HCF?", "Is there parking near the practice?"]
    return {
        "weekly_report": (f"{BUSINESS}: your assistant last week", lambda: insights.report_message(
            t, REPORT, f"Last week at {BUSINESS}", unanswered=questions, eyebrow="Weekly report · 23 – 29 Nov")),
        "weekly_report_no_calls": (f"{BUSINESS}: your assistant last week", lambda: insights.report_message(
            t, EMPTY, f"Last week at {BUSINESS}", eyebrow="Weekly report · 23 – 29 Nov")),
        "monthly_report": (f"{BUSINESS}: your assistant in November", lambda: insights.report_message(
            t, REPORT, f"Your assistant at {BUSINESS} in November", eyebrow="Monthly report · November")),
        "pilot_report": (f"{BUSINESS}: pilot week report", lambda: insights.report_message(
            t, REPORT, f"Your pilot week at {BUSINESS}", eyebrow="Pilot report · 23 – 29 Nov",
            extra=[el.Callout("On our weekly call we'll go through anything that went wrong. Reply to this e-mail "
                              "with a score from 1 to 10 for how the assistant did this week.",
                              title="How did it do?")])),
        "daily_digest": (f"{BUSINESS}: today's calls", lambda: digest_email(
            BUSINESS, calls=9, minutes=27, booked=3, waiting=2, outcomes={"booked": 3, "message_taken": 4, "faq": 2},
            questions=questions[:1])),
        "password_reset": ("Reset your password", lambda: mails.password_reset(FAKE)),
        "password_changed": ("Your LaudLine password was changed", lambda: mails.password_changed("owner@bilby.au")),
        "confirm_new_email": ("Confirm your new e-mail for LaudLine",
                              lambda: mails.confirm_new_email("new@bilby.au", FAKE)),
        "email_changed": ("Your LaudLine e-mail was changed", lambda: mails.email_changed("new@bilby.au")),
        "verify_signup": ("Confirm your e-mail for LaudLine", lambda: mails.verify_signup(FAKE)),
        "team_invite": (f"You're invited to {BUSINESS}", lambda: mails.team_invite("Dr Sam Lee", BUSINESS, FAKE)),
        "welcome_owner": (f"LaudLine: your AI receptionist for {BUSINESS} is ready",
                          lambda: mails.welcome_owner(BUSINESS, FAKE)),
        "checkout_welcome": ("You're in — let's set up LaudLine", lambda: mails.checkout_welcome(BUSINESS)),
        "usage_80": ("You've used 80% of your included minutes", lambda: mails.usage_alert(
            BUSINESS, percent=80, used=400, included=500, what="included minutes", capped=False, trial=False,
            extra="A$0.45")),
        "usage_100_capped": ("You've used all your pilot minutes", lambda: mails.usage_alert(
            BUSINESS, percent=100, used=50, included=50, what="pilot minutes", capped=True, trial=True,
            extra="A$0.45")),
        "payment_failed": ("Your payment didn't go through", lambda: mails.payment_failed(BUSINESS, 7)),
        "payment_received": ("Payment received — you're back on", lambda: mails.payment_received(BUSINESS)),
        "paused": ("LaudLine is paused", lambda: mails.paused(BUSINESS)),
        "cancelled": (f"LaudLine for {BUSINESS} is cancelled", lambda: mails.cancelled(BUSINESS, "30 December 2026")),
        "final_notice": ("Final notice: your data will be deleted", lambda: mails.final_notice(
            BUSINESS, datetime.now(timezone.utc) + timedelta(days=7))),
        "data_deleted": ("Your data has been deleted", lambda: mails.data_deleted(BUSINESS)),
        # Plain bodies get the layout automatically (send_email → wrap_plain):
        "urgent_alert (plain)": ("URGENT: Dental emergency — Jamie Fox", lambda: _plain(
            "URGENT: Dental emergency — Jamie Fox",
            "Swelling on the left side since this morning, hard to swallow.\nCaller: +61 400 000 000\n\n"
            "Tap to say you're handling it: https://api.laudline.weblaud.com/e/ack?sig=preview")),
        "new_lead (plain)": (f"{BUSINESS} — new lead", lambda: _plain(
            f"{BUSINESS} — new lead", "Alex Chen asked about Invisalign.\n\n• Budget: about A$6,000\n"
            "• Best time: weekday mornings\n\nOpen the dashboard: https://app.laudline.weblaud.com/leads")),
    }


class _Plain(el.Message):
    """A plain body shown the way send_email wraps it."""

    def __init__(self, subject: str, body: str) -> None:
        super().__init__(heading=subject)
        self._subject, self._body = subject, body

    @property
    def text(self) -> str:
        return self._body

    @property
    def html(self) -> str:
        return el.wrap_plain(self._subject, self._body)


def _plain(subject: str, body: str) -> el.Message:
    return _Plain(subject, body)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="scratch/emails")
    ap.add_argument("--send", default="", help="also send every e-mail to this address (needs RESEND_API_KEY)")
    ap.add_argument("--only", default="", help="comma-separated names (see index.html)")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    items = [(k, v) for k, v in catalogue().items() if not only or k in only]
    rows = []
    for name, (subject, build) in items:
        msg = build()
        slug = name.split(" ")[0]
        (out / f"{slug}.html").write_text(msg.html, encoding="utf-8")
        (out / f"{slug}.txt").write_text(msg.text, encoding="utf-8")
        rows.append(f'<li><a href="{slug}.html">{html.escape(name)}</a> — {html.escape(subject)} '
                    f'(<a href="{slug}.txt">text</a>)</li>')
        if args.send:
            if not configured():
                raise SystemExit("RESEND_API_KEY / EMAIL_FROM aren't set: can't send")
            ok = await send_email(args.send, subject, msg.text, html=msg.html)
            print(f"{'sent' if ok else 'FAILED'}: {name}")
    (out / "index.html").write_text(
        "<!DOCTYPE html><meta charset='utf-8'><title>LaudLine e-mails</title>"
        "<body style='font-family:system-ui;padding:32px;line-height:1.8'><h1>LaudLine e-mails</h1><ul>"
        + "".join(rows) + "</ul></body>", encoding="utf-8")
    print(f"Wrote {len(rows)} e-mails to {out.resolve() / 'index.html'}")


if __name__ == "__main__":
    asyncio.run(main())
