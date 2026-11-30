"""
The branded LaudLine e-mail layout. One block model renders both the HTML part and the plain-text
part of a message, so the two always say the same thing.

    msg = Message(heading="Reset your password", blocks=[P("…"), Button("Choose a new password", url)])
    await send_email(to, subject, msg.text, msg.html)

Plain bodies that nobody has turned into blocks yet still go out branded: `send_email` wraps them
with `wrap_plain` (paragraphs, bullet lists, links and a primary button are recognised).

The HTML is written for real mail clients (Gmail, Outlook, Apple Mail): table layout, 600px wide,
inline styles, no SVG, web fonts or scripts. The logo is a PNG served by the marketing site at
<EMAIL_ASSET_BASE_URL>/email/laudline-logo.png (landing-page/public/email/).
"""

from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple, Union

from config import settings

# ── Brand (landing-page/src/styles/global.css) ───────────────────────────────
INK = "#05090c"
SLATE = "#4d5f5a"
FAINT = "#7d8f8a"
TEAL = "#087259"
TEAL_WASH = "#e3f1ea"
PAGE = "#f6f8f4"
TILE = "#f3f6f1"
LINE = "#e1e8df"
BORDER = "#d3ddd3"
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'Helvetica Neue',Helvetica,Arial,sans-serif"

TONES = {   # wash, edge, text
    "info": (TEAL_WASH, TEAL, INK),
    "warning": ("#f8f0e1", "#d8b57e", "#5c4319"),
    "urgent": ("#fdeceb", "#b42318", "#7a1710"),
}


# ── Links ────────────────────────────────────────────────────────────────────

def _base(url: str) -> str:
    return (url or "").strip().rstrip("/")


def link(path: str) -> str:
    """A navigation link into the dashboard ('/results'). Uses EMAIL_LINK_BASE_URL, so a dev machine can
    send live links. Not for one-time token links: those use auth_service.dashboard_link, the server whose
    database holds the token. Empty when no base is configured."""
    base = _base(settings.EMAIL_LINK_BASE_URL) or _base(settings.DASHBOARD_URL)
    return f"{base}{path}" if base else ""


def site_base() -> str:
    return _base(settings.EMAIL_ASSET_BASE_URL) or _base(settings.LEGAL_SITE_URL)


def privacy_url() -> str:
    return settings.PRIVACY_URL or (f"{site_base()}/legal/privacy" if site_base() else "")


def logo_url() -> str:
    return f"{site_base()}/email/laudline-logo.png" if site_base() else ""


# ── Blocks ───────────────────────────────────────────────────────────────────

@dataclass
class P:
    text: str


@dataclass
class Fine:
    """Small print under the main content ('This link works for an hour')."""
    text: str


@dataclass
class Bullets:
    items: Sequence[str]


@dataclass
class Stat:
    value: str
    label: str
    note: str = ""
    text: str = ""          # the plain-text line; default "value label (note)"

    def as_text(self) -> str:
        if self.text:
            return self.text
        return f"{self.value} {self.label.lower()}" + (f" ({self.note})" if self.note else "")


@dataclass
class Stats:
    items: Sequence[Stat]


@dataclass
class Callout:
    text: str
    tone: str = "info"      # info | warning | urgent
    title: str = ""


@dataclass
class Button:
    label: str
    url: str


@dataclass
class LinkLine:
    label: str
    url: str


@dataclass
class Section:
    title: str
    blocks: Sequence["Block"]


Block = Union[P, Fine, Bullets, Stats, Callout, Button, LinkLine, Section]


@dataclass
class Message:
    heading: str
    blocks: List[Block] = field(default_factory=list)
    preheader: str = ""     # the grey preview line next to the subject in the inbox
    eyebrow: str = ""       # small label above the heading ("Weekly report")
    reason: str = ""        # footer: why this person gets this e-mail
    manage_label: str = ""  # footer link, e.g. "Notification settings"
    manage_url: str = ""

    @property
    def text(self) -> str:
        return render_text(self)

    @property
    def html(self) -> str:
        return render_html(self)


# ── Plain text ───────────────────────────────────────────────────────────────

def _text_blocks(blocks: Sequence[Block]) -> List[str]:
    out: List[str] = []

    def para(*lines: str) -> None:
        if out:
            out.append("")
        out.extend(lines)

    for b in blocks:
        if isinstance(b, (P, Fine)):
            para(b.text)
        elif isinstance(b, Bullets):
            if b.items:
                para(*[f"• {x}" for x in b.items])
        elif isinstance(b, Stats):
            if b.items:
                para(*[f"• {s.as_text()}" for s in b.items])
        elif isinstance(b, Callout):
            para(*([b.title] if b.title else []), b.text)
        elif isinstance(b, (Button, LinkLine)):
            if b.url:
                para(f"{b.label}: {b.url}")
        elif isinstance(b, Section):
            inner = _text_blocks(b.blocks)
            if inner:
                para(f"{b.title}:", *inner)
    return out


def render_text(m: Message) -> str:
    lines = [m.heading, ""] + _text_blocks(m.blocks)
    foot = []
    if m.reason:
        foot.append(m.reason)
    if m.manage_url:
        foot.append(f"{m.manage_label or 'Manage e-mails'}: {m.manage_url}")
    if foot:
        lines += ["", "—", *foot]
    return "\n".join(lines).strip() + "\n"


# ── HTML ─────────────────────────────────────────────────────────────────────

_URL = re.compile(r"https?://[^\s<>\"')]+[^\s<>\"').,;:!?]")


def _inline(text: str) -> str:
    """Escape, turn URLs into links and newlines into <br>."""
    out, pos = [], 0
    for m in _URL.finditer(text):
        out.append(_html.escape(text[pos:m.start()]))
        url = m.group(0)
        out.append(f'<a href="{_html.escape(url, quote=True)}" style="color:{TEAL};text-decoration:underline;'
                   f'word-break:break-all">{_html.escape(url)}</a>')
        pos = m.end()
    out.append(_html.escape(text[pos:]))
    return "".join(out).replace("\n", "<br>")


def _p(inner: str, *, size: int = 15, color: str = SLATE, margin: str = "0 0 16px", weight: int = 400) -> str:
    return (f'<p style="margin:{margin};font-family:{FONT};font-size:{size}px;line-height:1.6;'
            f'color:{color};font-weight:{weight}">{inner}</p>')


def _button(b: Button) -> str:
    url = _html.escape(b.url, quote=True)
    return (f'<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin:8px 0 24px">'
            f'<tr><td bgcolor="{TEAL}" style="border-radius:8px">'
            f'<a href="{url}" target="_blank" style="display:inline-block;padding:13px 26px;font-family:{FONT};'
            f'font-size:15px;font-weight:600;line-height:20px;color:#ffffff;text-decoration:none;border-radius:8px">'
            f'{_html.escape(b.label)}</a></td></tr></table>')


def _stats(s: Stats) -> str:
    # The tile is the cell itself, so the two tiles in a row are always the same height; gaps are spacer
    # cells and rows (padding or margins on tiles don't survive every client).
    cells = []
    for st in s.items:
        note = (f'<div style="margin-top:4px;font-family:{FONT};font-size:12px;line-height:1.4;color:{FAINT}">'
                f'{_html.escape(st.note)}</div>') if st.note else ""
        cells.append(
            f'<td class="stat" width="49%" valign="top" bgcolor="{TILE}" style="background:{TILE};border-radius:10px;'
            f'padding:16px 18px"><div style="font-family:{FONT};font-size:28px;line-height:1.15;font-weight:700;'
            f'color:{INK};letter-spacing:-0.5px">{_html.escape(st.value)}</div>'
            f'<div style="margin-top:6px;font-family:{FONT};font-size:13px;line-height:1.4;color:{SLATE}">'
            f'{_html.escape(st.label)}</div>{note}</td>')
    if len(cells) % 2:
        cells.append('<td class="stat" width="49%" style="padding:0"></td>')
    gap_col = '<td class="gap" width="12" style="width:12px;font-size:0;line-height:0">&nbsp;</td>'
    gap_row = '<tr><td colspan="3" class="gap" height="12" style="height:12px;font-size:0;line-height:0">&nbsp;</td></tr>'
    rows = gap_row.join(f"<tr>{cells[i]}{gap_col}{cells[i + 1]}</tr>" for i in range(0, len(cells), 2))
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
            f'style="margin:0 0 20px">{rows}</table>')


def _bullets(b: Bullets) -> str:
    rows = "".join(
        f'<tr><td valign="top" width="18" style="padding:3px 0;font-family:{FONT};font-size:15px;line-height:1.6;'
        f'color:{TEAL}">&#8226;</td><td style="padding:3px 0;font-family:{FONT};font-size:15px;line-height:1.6;'
        f'color:{SLATE}">{_inline(x)}</td></tr>' for x in b.items)
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
            f'style="margin:0 0 16px">{rows}</table>')


def _callout(c: Callout) -> str:
    wash, edge, ink = TONES.get(c.tone, TONES["info"])
    title = (f'<div style="font-family:{FONT};font-size:15px;font-weight:700;line-height:1.5;color:{ink};'
             f'margin-bottom:4px">{_html.escape(c.title)}</div>') if c.title else ""
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
            f'style="margin:0 0 20px"><tr><td style="background:{wash};border-left:4px solid {edge};'
            f'border-radius:8px;padding:14px 18px">{title}<div style="font-family:{FONT};font-size:15px;'
            f'line-height:1.6;color:{ink}">{_inline(c.text)}</div></td></tr></table>')


def _html_blocks(blocks: Sequence[Block]) -> str:
    out = []
    for b in blocks:
        if isinstance(b, P):
            out.append(_p(_inline(b.text)))
        elif isinstance(b, Fine):
            out.append(_p(_inline(b.text), size=13, color=FAINT, margin="0 0 12px"))
        elif isinstance(b, Bullets):
            if b.items:
                out.append(_bullets(b))
        elif isinstance(b, Stats):
            if b.items:
                out.append(_stats(b))
        elif isinstance(b, Callout):
            out.append(_callout(b))
        elif isinstance(b, Button):
            if b.url:
                out.append(_button(b))
        elif isinstance(b, LinkLine):
            if b.url:
                out.append(_p(f'<a href="{_html.escape(b.url, quote=True)}" style="color:{TEAL};font-weight:600;'
                              f'text-decoration:none">{_html.escape(b.label)} &rarr;</a>'))
        elif isinstance(b, Section):
            inner = _html_blocks(b.blocks)
            if inner:
                out.append(f'<div style="border-top:1px solid {LINE};margin:8px 0 0;padding-top:24px">'
                           + _p(_html.escape(b.title), size=16, color=INK, weight=700, margin="0 0 12px")
                           + inner + "</div>")
    return "".join(out)


def _header() -> str:
    site = site_base()
    if logo_url():
        # brand/build-email-logo.mjs renders it at 3x this size
        mark = (f'<img src="{_html.escape(logo_url(), quote=True)}" width="137" height="28" alt="LaudLine" '
                f'style="display:block;border:0;outline:none;width:137px;height:28px">')
    else:
        mark = (f'<span style="font-family:{FONT};font-size:22px;font-weight:800;letter-spacing:-0.5px;'
                f'color:{INK}">LaudLine</span>')
    if site:
        mark = f'<a href="{_html.escape(site, quote=True)}" target="_blank" style="text-decoration:none">{mark}</a>'
    return mark


def _footer(m: Message) -> str:
    small = f"margin:0 0 8px;font-family:{FONT};font-size:12px;line-height:1.6;color:{FAINT}"
    a = f"color:{SLATE};text-decoration:underline"
    parts = []
    if m.reason:
        parts.append(f'<p style="{small}">{_html.escape(m.reason)}</p>')
    links = []
    if m.manage_url:
        links.append(f'<a href="{_html.escape(m.manage_url, quote=True)}" style="{a}">'
                     f'{_html.escape(m.manage_label or "Manage e-mails")}</a>')
    if privacy_url():
        links.append(f'<a href="{_html.escape(privacy_url(), quote=True)}" style="{a}">Privacy</a>')
    help_url = link("/help")
    if help_url:
        links.append(f'<a href="{_html.escape(help_url, quote=True)}" style="{a}">Help</a>')
    if links:
        parts.append(f'<p style="{small}">' + " &nbsp;&middot;&nbsp; ".join(links) + "</p>")
    entity = settings.LEGAL_ENTITY_NAME or "WEBLAUD LLC"
    year = datetime.now(timezone.utc).year
    parts.append(f'<p style="{small}">&copy; {year} {_html.escape(entity)} &middot; LaudLine</p>')
    if settings.EMAIL_FOOTER_ADDRESS:
        parts.append(f'<p style="{small}">{_html.escape(settings.EMAIL_FOOTER_ADDRESS)}</p>')
    return "".join(parts)


def render_html(m: Message) -> str:
    pre = _html.escape(m.preheader or "")
    # Padding after the preheader keeps the first lines of the body out of the inbox preview.
    pad = "&#847;&zwnj;&nbsp;" * 60
    eyebrow = (f'<p style="margin:0 0 10px;font-family:{FONT};font-size:12px;font-weight:700;letter-spacing:0.8px;'
               f'text-transform:uppercase;color:{TEAL}">{_html.escape(m.eyebrow)}</p>') if m.eyebrow else ""
    heading = (f'<h1 style="margin:0 0 20px;font-family:{FONT};font-size:24px;line-height:1.3;font-weight:700;'
               f'letter-spacing:-0.3px;color:{INK}">{_html.escape(m.heading)}</h1>')
    return f"""<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<title>{_html.escape(m.heading)}</title>
<style>
  body {{ margin:0; padding:0; -webkit-text-size-adjust:100%; }}
  @media (max-width: 620px) {{
    .card {{ padding:28px 22px !important; border-radius:0 !important; border-left:0 !important; border-right:0 !important; }}
    .outer {{ padding:20px 0 !important; }}
    .brand, .foot {{ padding-left:22px !important; padding-right:22px !important; }}
    .stat {{ padding:14px 14px !important; }}
  }}
</style>
</head>
<body style="margin:0;padding:0;background:{PAGE}">
<div style="display:none;max-height:0;max-width:0;overflow:hidden;opacity:0;mso-hide:all;font-size:1px;line-height:1px;color:{PAGE}">{pre}{pad}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" bgcolor="{PAGE}" style="background:{PAGE}">
<tr><td class="outer" align="center" style="padding:40px 16px">
<table role="presentation" width="600" cellspacing="0" cellpadding="0" border="0" style="width:100%;max-width:600px">
<tr><td class="brand" style="padding:0 4px 22px">{_header()}</td></tr>
<tr><td class="card" bgcolor="#ffffff" style="background:#ffffff;border:1px solid {BORDER};border-radius:12px;padding:40px 40px 32px">
{eyebrow}{heading}{_html_blocks(m.blocks)}
</td></tr>
<tr><td class="foot" style="padding:24px 8px 0">{_footer(m)}</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


# ── Plain bodies → branded HTML ──────────────────────────────────────────────

_BULLET = re.compile(r"^\s*[•\-–]\s+")
_LABELLED_URL = re.compile(r"^(?P<label>[^\n:]{3,60}):\s*(?P<url>https?://\S+)$")


def _paragraph_blocks(para: str, first_button: List[bool]) -> List[Block]:
    lines = [ln for ln in para.split("\n") if ln.strip()]
    if lines and all(_BULLET.match(ln) for ln in lines):
        return [Bullets([_BULLET.sub("", ln).strip() for ln in lines])]
    out: List[Block] = []
    buf: List[str] = []
    for ln in lines:
        m = _LABELLED_URL.match(ln.strip())
        lone = _URL.fullmatch(ln.strip())
        if m or lone:
            if buf:
                out.append(P("\n".join(buf)))
                buf = []
            label, url = (m.group("label").strip(), m.group("url")) if m else ("Open LaudLine", ln.strip())
            if not first_button[0]:
                first_button[0] = True
                out.append(Button(label, url))
            else:
                out.append(LinkLine(label, url))
        else:
            buf.append(ln)
    if buf:
        out.append(P("\n".join(buf)))
    return out


def wrap_plain(subject: str, text: str) -> str:
    """Any plain-text body in the branded layout: the subject becomes the heading; an URGENT subject
    puts the first paragraph in a red callout."""
    urgent = subject.strip().upper().startswith("URGENT")
    heading = re.sub(r"^\s*URGENT:\s*", "", subject).strip() or "LaudLine"
    paras = [p.strip("\n") for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]
    blocks: List[Block] = []
    first_button = [False]
    for i, para in enumerate(paras):
        if urgent and i == 0:
            body = [ln for ln in para.split("\n") if not _LABELLED_URL.match(ln.strip())]
            rest = [ln for ln in para.split("\n") if _LABELLED_URL.match(ln.strip())]
            blocks.append(Callout("\n".join(body), tone="urgent", title="Needs attention now"))
            if rest:
                blocks += _paragraph_blocks("\n".join(rest), first_button)
            continue
        blocks += _paragraph_blocks(para, first_button)
    first = paras[0].split("\n")[0] if paras else ""
    return Message(heading=heading, blocks=blocks, preheader=first[:140]).html


def message(heading: str, *blocks: Block, preheader: str = "", eyebrow: str = "", reason: str = "",
            manage: Optional[Tuple[str, str]] = None) -> Message:
    """Shorthand for the common case."""
    return Message(heading=heading, blocks=list(blocks), preheader=preheader, eyebrow=eyebrow, reason=reason,
                   manage_label=(manage or ("", ""))[0], manage_url=(manage or ("", ""))[1])


def account_reason() -> str:
    return "You're getting this e-mail because of activity on your LaudLine account."


def owner_reason(business: str) -> str:
    return f"You're getting this e-mail because you're the owner contact for {business} on LaudLine."


def notification_settings() -> Tuple[str, str]:
    return ("Notification settings", link("/settings?tab=notifications"))
