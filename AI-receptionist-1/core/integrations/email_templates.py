"""
The account and billing e-mails, as branded messages (email_layout). Kept here, apart from the routers
and jobs that send them, so scripts/preview_emails.py and the tests can render every one.

Token links (reset, verify, invite, set-password) are passed in by the caller, built with
auth_service.dashboard_link: they must open the server that issued the token. Other links use
email_layout.link (EMAIL_LINK_BASE_URL).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from core.integrations import email_layout as el


# ── Account ──────────────────────────────────────────────────────────────────

def password_reset(link: str) -> el.Message:
    return el.message(
        "Reset your password",
        el.P("We got a request to reset the password for your LaudLine account. Use the button below to choose "
             "a new one."),
        el.Button("Choose a new password", link),
        el.Fine("This link works for one hour. If you didn't ask for this, ignore this e-mail: your password "
                "stays the same."),
        preheader="Use this link within an hour to choose a new password.", reason=el.account_reason())


def password_changed(email: str) -> el.Message:
    return el.message(
        "Your password was changed",
        el.P(f"The password for your LaudLine account ({email}) was just changed, and any other devices were "
             "signed out."),
        el.Callout("If this wasn't you, reset your password now and tell your administrator.", tone="warning",
                   title="Didn't do this?"),
        el.Button("Reset password", el.link("/forgot-password")),
        preheader="Your LaudLine password was just changed.", reason=el.account_reason())


def confirm_new_email(new_email: str, link: str) -> el.Message:
    return el.message(
        "Confirm your new e-mail",
        el.P(f"Confirm that you want to sign in to LaudLine with {new_email}."),
        el.Button("Confirm e-mail address", link),
        el.Fine("This link works for 24 hours. If you didn't ask for this, ignore this e-mail."),
        preheader="Confirm this address for your LaudLine account.", reason=el.account_reason())


def email_changed(new_email: str) -> el.Message:
    return el.message(
        "Your sign-in e-mail was changed",
        el.P(f"Your LaudLine account now signs in with {new_email}. This address won't get account e-mails "
             "any more."),
        el.Callout("If this wasn't you, contact your administrator straight away.", tone="warning",
                   title="Didn't do this?"),
        preheader=f"Your LaudLine account now signs in with {new_email}.", reason=el.account_reason())


def verify_signup(link: str) -> el.Message:
    return el.message(
        "Confirm your e-mail address",
        el.P("Welcome to LaudLine! Confirm your e-mail address to finish setting up your AI receptionist."),
        el.Button("Confirm e-mail address", link),
        el.Fine("The link works for 3 days. If you didn't sign up, ignore this e-mail."),
        preheader="One click to finish setting up your AI receptionist.",
        reason="You're getting this e-mail because this address was used to sign up for LaudLine.")


def team_invite(inviter: str, business: str, link: str) -> el.Message:
    return el.message(
        f"Join {business} on LaudLine",
        el.P(f"{inviter} invited you to manage {business}'s AI receptionist: see every call, change what the "
             "assistant says and keep the diary in order."),
        el.Button("Accept invitation", link),
        el.Fine("The invitation works for 7 days. If you weren't expecting it, ignore this e-mail."),
        preheader=f"{inviter} invited you to {business}'s AI receptionist.",
        reason=f"You're getting this e-mail because {inviter} invited you to {business}.")


def welcome_owner(business: str, set_password_link: Optional[str]) -> el.Message:
    what = el.P("From the dashboard you can see every call, change what your assistant says, and manage bookings.")
    if set_password_link:
        return el.message(
            f"Your AI receptionist for {business} is ready",
            el.P(f"Your AI receptionist for {business} is set up. Choose a password to sign in."),
            el.Button("Choose your password", set_password_link), what,
            el.Fine("The link works for 7 days."),
            preheader="Choose your password to sign in.", reason=el.owner_reason(business))
    return el.message(
        f"You now have access to {business}",
        el.P(f"You now have access to {business}'s AI receptionist. Sign in with your existing account."),
        el.Button("Sign in", el.link("/login")), what,
        preheader=f"Sign in to see {business}'s calls.", reason=el.owner_reason(business))


# ── Billing (to every owner; always sent, so no opt-out link) ────────────────

def billing(business: str, heading: str, *blocks: Any, preheader: str = "") -> el.Message:
    return el.message(heading, *blocks, preheader=preheader, eyebrow="Billing",
                      reason=f"You're getting this e-mail because you're an owner of {business} on LaudLine.")


def checkout_welcome(business: str) -> el.Message:
    return billing(business, "You're in. Let's set up LaudLine",
                   el.P(f"Thanks for signing up. Finish setting up {business}; most practices are answering calls "
                        "within days."),
                   el.Button("Finish setup", el.link("/onboarding")),
                   preheader=f"Finish setting up {business}.")


def payment_failed(business: str, suspend_days: int) -> el.Message:
    return billing(business, "Your payment didn't go through",
                   el.P(f"We couldn't charge your card for {business}'s AI receptionist. We'll retry automatically "
                        "over the next few days. To avoid any interruption, update your card."),
                   el.Button("Update card", el.link("/billing")),
                   el.Callout(f"If it isn't fixed within {suspend_days} days, calls will be forwarded to your "
                              "transfer number instead of being answered by the assistant.", tone="warning"),
                   preheader="Update your card to avoid any interruption.")


def payment_received(business: str) -> el.Message:
    return billing(business, "Payment received. You're back on",
                   el.P(f"Thanks, your payment went through and {business}'s receptionist is answering calls again."),
                   el.LinkLine("See your invoices", el.link("/billing")),
                   preheader=f"{business}'s receptionist is answering calls again.")


def paused(business: str) -> el.Message:
    return billing(business, f"{business}'s assistant is paused",
                   el.Callout(f"We still haven't been able to charge your card, so {business}'s assistant has "
                              "stopped answering. Calls are being forwarded to your transfer number (or callers are "
                              "asked to call back), so nobody hears silence.", tone="urgent"),
                   el.P("Update your card to switch it back on immediately."),
                   el.Button("Update card", el.link("/billing")),
                   preheader="Update your card to switch your assistant back on.")


def cancelled(business: str, kept_until: str) -> el.Message:
    return billing(business, "Your subscription has ended",
                   el.P("Calls to your number are now forwarded to your transfer number (or callers are asked to "
                        "call back)."),
                   el.Callout(f"Your data is kept until {kept_until}. Download it any time before then (Billing → "
                              "Export all data). After that date your calls, transcripts, contacts, appointments and "
                              "recordings are deleted and your AI number is released.", tone="warning",
                              title=f"Kept until {kept_until}"),
                   el.Button("Open billing", el.link("/billing")),
                   el.P(f"Changed your mind? Re-subscribe from the same page before {kept_until} and everything "
                        "comes back as it was."),
                   preheader=f"Your data is kept until {kept_until}.")


def final_notice(business: str, delete_after: datetime) -> el.Message:
    day = f"{delete_after:%d %B %Y}"
    return billing(business, "Final notice: your data will be deleted",
                   el.Callout(f"{business}'s calls, transcripts, contacts, appointments and recordings will be "
                              f"permanently deleted on {day}, and your AI phone number released.", tone="urgent",
                              title=f"Deleted on {day}"),
                   el.P("Download a copy or re-subscribe before then."),
                   el.Button("Open billing", el.link("/billing")),
                   preheader=f"Download a copy before {day}.")


def data_deleted(business: str) -> el.Message:
    return billing(business, "Your data has been deleted",
                   el.P(f"As promised when you cancelled, all of {business}'s data has now been deleted and its AI "
                        "phone number released."),
                   el.P("Thanks for having tried LaudLine."),
                   preheader=f"All of {business}'s data has been deleted.")


def usage_alert(business: str, *, percent: int, used: int, included: int, what: str, capped: bool, trial: bool,
                extra: str) -> el.Message:
    """`percent`: the highest threshold just crossed (e.g. 80, 100). Subject: usage_alert_subject."""
    usage = el.Stats([el.Stat(f"{used:,}", "Minutes used", text=f"{used} minutes used"),
                      el.Stat(f"{included:,}", what.capitalize(), text=f"{included} {what}")])
    heading = usage_alert_subject(percent, what)
    if percent >= 100 and capped:
        return billing(business, heading, usage,
                       el.Callout(f"{business} has used all {included} {what}. New calls are now forwarded to your "
                                  "transfer number, or callers are asked to call back.", tone="warning"),
                       el.P("Subscribe to a plan to keep the assistant answering." if trial else
                            "Turn off the hard cap or upgrade to keep the assistant answering."),
                       el.Button("Subscribe" if trial else "Open billing", el.link("/billing")),
                       preheader="New calls are being forwarded instead of answered.")
    if percent >= 100:
        return billing(business, heading, usage,
                       el.P(f"{business} has used all {included} {what} this period. The assistant keeps answering; "
                            f"extra minutes are billed at {extra} each on your next invoice."),
                       el.Button("Upgrade or set a hard cap", el.link("/billing")),
                       preheader=f"The assistant keeps answering; extra minutes are {extra} each.")
    return billing(business, heading, usage,
                   el.P(f"{business} has used {used} of {included} {what} this period. "
                        + ("At 100% new calls will be forwarded instead of answered." if capped
                           else f"Nothing changes at 100%: extra minutes are {extra} each.")),
                   el.Button("See usage", el.link("/billing")),
                   preheader=f"{used} of {included} {what} used this period.")


def usage_alert_subject(percent: int, what: str) -> str:
    return f"You've used all your {what}" if percent >= 100 else f"You've used {percent}% of your {what}"
