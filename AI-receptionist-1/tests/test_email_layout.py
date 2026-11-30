"""The branded e-mail layout: live links, the logo, escaping, and plain text that matches the HTML."""

import re

import pytest

from config import settings
from core.integrations import email as email_api
from core.integrations import email_layout as el
from core.integrations import email_templates as mails
from core.services import insights
from core.tenancy.models import TenantConfig

REPORT = {"calls_answered": 46, "minutes": 138, "would_have_missed": 17, "bookings": 12, "est_booking_value": 3480.0,
          "currency": "AUD", "leads": 4, "messages": 6, "transfers": 3, "transfers_failed": 1,
          "handled_without_human_pct": 87.0, "latency_p50_s": 0.8}


@pytest.fixture(autouse=True)
def _urls(monkeypatch):
    monkeypatch.setattr(settings, "DASHBOARD_URL", "http://localhost:5173")
    monkeypatch.setattr(settings, "EMAIL_LINK_BASE_URL", "https://app.laudline.example/")
    monkeypatch.setattr(settings, "EMAIL_ASSET_BASE_URL", "https://laudline.example")
    monkeypatch.setattr(settings, "LEGAL_SITE_URL", "")
    monkeypatch.setattr(settings, "PRIVACY_URL", "")


def _hrefs(html: str) -> list:
    return re.findall(r'href="([^"]+)"', html)


def test_navigation_links_use_the_email_base_and_fall_back_to_the_dashboard(monkeypatch):
    assert el.link("/results") == "https://app.laudline.example/results"
    monkeypatch.setattr(settings, "EMAIL_LINK_BASE_URL", "")
    assert el.link("/results") == "http://localhost:5173/results"
    monkeypatch.setattr(settings, "DASHBOARD_URL", "")
    assert el.link("/results") == ""


def test_the_weekly_report_has_its_numbers_and_a_live_results_button():
    t = TenantConfig(_id="ten_A", name="Bilby Dental", slug="bilby")
    msg = insights.report_message(t, REPORT, "Last week at Bilby Dental", eyebrow="Weekly report")
    assert "https://app.laudline.example/results" in _hrefs(msg.html)
    assert not any("localhost" in h for h in _hrefs(msg.html))
    assert "See every call</a>" in msg.html and ">46<" in msg.html and ">87%<" in msg.html
    assert "See every call: https://app.laudline.example/results" in msg.text
    for line in ("46 calls answered (138 minutes)", "17 of them would otherwise have been missed",
                 "12 bookings made by your assistant, worth about 3,480 AUD", "87% handled",
                 "1 transfer nobody picked up"):
        assert line in msg.text
    assert "https://app.laudline.example/settings?tab=notifications" in _hrefs(msg.html)


def test_a_week_without_calls_points_at_call_forwarding():
    t = TenantConfig(_id="ten_A", name="Bilby Dental", slug="bilby")
    empty = {**REPORT, "calls_answered": 0, "bookings": 0, "est_booking_value": 0}
    msg = insights.report_message(t, empty, "Last week at Bilby Dental")
    assert "didn't answer any calls" in msg.text
    assert "https://app.laudline.example/phone" in _hrefs(msg.html)
    assert "/results" not in msg.html


def test_token_links_are_passed_through_unchanged():
    """Reset / invite links must open the server whose database holds the token, not EMAIL_LINK_BASE_URL."""
    token_link = "http://localhost:5173/reset-password?token=abc"
    msg = mails.password_reset(token_link)
    assert token_link in _hrefs(msg.html) and token_link in msg.text


def test_business_names_are_escaped():
    msg = mails.team_invite("Eve <script>alert(1)</script>", "Bad & Co", "https://x.example/a?b=1&c=2")
    assert "<script>" not in msg.html and "&lt;script&gt;" in msg.html
    assert "Bad &amp; Co" in msg.html
    assert 'href="https://x.example/a?b=1&amp;c=2"' in msg.html


def test_logo_only_when_the_site_is_known(monkeypatch):
    html = mails.payment_received("Bilby Dental").html
    assert 'src="https://laudline.example/email/laudline-logo.png"' in html
    monkeypatch.setattr(settings, "EMAIL_ASSET_BASE_URL", "")
    html = mails.payment_received("Bilby Dental").html
    assert "<img" not in html and ">LaudLine</span>" in html
    monkeypatch.setattr(settings, "LEGAL_SITE_URL", "https://site.example")
    assert 'src="https://site.example/email/laudline-logo.png"' in mails.payment_received("Bilby Dental").html


def test_plain_bodies_are_wrapped_with_a_button_and_an_urgent_callout():
    html = el.wrap_plain("URGENT: Dental emergency — Jamie",
                         "Swelling since this morning.\n\nTap to say you're handling it: https://api.example/ack?s=1")
    assert "Needs attention now" in html and "Swelling since this morning." in html
    assert re.search(r'href="https://api.example/ack\?s=1"[^>]*>Tap to say you&#x27;re handling it</a>', html)
    assert "<h1" in html and "Dental emergency — Jamie</h1>" in html
    lists = el.wrap_plain("New lead", "Alex asked about Invisalign.\n\n• Budget: A$6,000\n• Mornings")
    assert "Budget: A$6,000" in lists and "&#8226;" in lists


async def test_send_email_adds_the_branded_html_unless_told_not_to(monkeypatch):
    sent = []

    class Resp:
        status_code = 200
        text = ""

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json, headers):
            sent.append(json)
            return Resp()

    monkeypatch.setattr(settings, "RESEND_API_KEY", "re_test")
    monkeypatch.setattr(settings, "EMAIL_FROM", "LaudLine <noreply@example.com>")
    monkeypatch.setattr(email_api.httpx, "AsyncClient", Client)
    assert await email_api.send_email("a@b.com", "Hello", "Body: https://x.example/y")
    assert sent[-1]["text"] == "Body: https://x.example/y" and "<!DOCTYPE html>" in sent[-1]["html"]
    assert await email_api.send_email("a@b.com", "Quick question", "Hi Sam", brand=False)
    assert "html" not in sent[-1]
    assert await email_api.send_email("a@b.com", "Own", "t", html="<p>own</p>")
    assert sent[-1]["html"] == "<p>own</p>"


def test_every_template_renders():
    from datetime import datetime, timezone

    built = [mails.password_reset("https://x/r"), mails.password_changed("a@b.com"),
             mails.confirm_new_email("n@b.com", "https://x/c"), mails.email_changed("n@b.com"),
             mails.verify_signup("https://x/v"), mails.team_invite("Sam", "Bilby", "https://x/i"),
             mails.welcome_owner("Bilby", "https://x/p"), mails.welcome_owner("Bilby", None),
             mails.checkout_welcome("Bilby"), mails.payment_failed("Bilby", 7), mails.payment_received("Bilby"),
             mails.paused("Bilby"), mails.cancelled("Bilby", "30 December 2026"),
             mails.final_notice("Bilby", datetime(2026, 12, 30, tzinfo=timezone.utc)), mails.data_deleted("Bilby"),
             mails.usage_alert("Bilby", percent=80, used=400, included=500, what="included minutes", capped=False,
                               trial=False, extra="A$0.45"),
             mails.usage_alert("Bilby", percent=100, used=50, included=50, what="pilot minutes", capped=True,
                               trial=True, extra="A$0.45")]
    for m in built:
        assert m.html.startswith("<!DOCTYPE html>") and m.heading in m.text
        assert not any("localhost" in h for h in _hrefs(m.html) if "/x/" not in h)
