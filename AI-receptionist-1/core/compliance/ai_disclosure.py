"""
When a call has to say it's an AI in its first sentence (owner's decision, 2026-11-29).

Every call says it's an AI **whenever the caller asks**, and never claims to be a person: the prompts
say so, and the honesty guard (agent/speech.py) replaces a denial before it is spoken. A call says it
**up front**, unasked, only where a law requires it:

    EU-27, IS, LI, NO   EU AI Act Art. 50(1) and (5): people must be told they are interacting with an
                        AI system "at the latest at the time of the first interaction" (from 2 Aug 2026).
    AE                  UAE: the TDRA's rules on disclosing AI in telecoms (cited since the greeting was
                        first built, core/tenancy/models.py).
    US-CO               Colorado AI Act, C.R.S. 6-1-1704: a consumer must be told they are interacting
                        with an AI system.

⚖ NOT LEGAL ADVICE. ⚠ VERIFY with counsel: each entry and its scope (business calls, a practice's
service calls), the EU AI Act's start date, and whether the FCC has adopted its proposed AI-call
disclosure rule (if so, add "US" with AI_DISCLOSURE_UPFRONT_EXTRA). The table lives in code on purpose:
settings can only add places, and nobody can override it on a call review (it's a legal rule, not ours).
"""

from __future__ import annotations

import re
from typing import Optional

from config import settings

EU_COUNTRIES = frozenset("AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split())
EEA_EXTRA = frozenset({"IS", "LI", "NO"})

# place → why (shown on the single-call review and in the logs)
UPFRONT: dict[str, str] = {
    **{c: "EU AI Act (Art. 50): say it's an AI at the start of the call" for c in EU_COUNTRIES | EEA_EXTRA},
    "AE": "UAE (TDRA): say it's an AI at the start of the call",
    "US-CO": "Colorado AI Act: say it's an AI at the start of the call",
}

# The sentence added after the opener's (or greeting's) first sentence where the law requires it.
UPFRONT_SENTENCE = "I'm an AI assistant."


def _place(country: str, region: str = "") -> tuple[str, str]:
    c = (country or "").strip().upper()
    r = (region or "").strip().upper()
    if r and "-" not in r and c:
        r = f"{c}-{r}"
    return c, r


def upfront_reason(country: str, region: str = "") -> Optional[str]:
    """Why this call must say it's an AI up front, or None when it only says so if asked.
    `country` is ISO 3166-1 alpha-2; `region` a US state ("CO" or "US-CO")."""
    c, r = _place(country, region)
    if not c:
        return None
    extra = settings.ai_disclosure_upfront_extra
    for place in (r, c):
        if not place:
            continue
        if place in UPFRONT:
            return UPFRONT[place]
        if place in extra:
            return f"Set for {place} (AI_DISCLOSURE_UPFRONT_EXTRA): say it's an AI at the start of the call"
    return None


def upfront_required(country: str, region: str = "") -> bool:
    return upfront_reason(country, region) is not None


# What a caller says when they want to know whether they're talking to a person. Counted on the call
# record (how often callers wonder is the best single measure of how human the agent sounds).
_ASKED_RE = re.compile(
    r"\b(are|r)\s+(you|u)\s+(a\s+|an\s+|the\s+)?(real|actual|live)?\s*(person|human|robot|bot|machine|computer|"
    r"ai|a\.i\.|recording|automated|artificial)\b"
    r"|\b(am\s+i|is\s+this)\s+(talking|speaking|chatting)\s+(to|with)\s+(a\s+|an\s+)?(real\s+)?(person|human|robot|"
    r"bot|machine|computer|ai|a\.i\.)\b"
    r"|\bis\s+this\s+(a\s+|an\s+)?(robot|bot|machine|recording|computer|ai|a\.i\.|real person|human)\b"
    r"|\byou('re|\s+are)\s+(a\s+|an\s+)?(robot|bot|machine|computer|ai|a\.i\.)\b",
    re.IGNORECASE)


def asks_if_ai(text: str) -> bool:
    return bool(_ASKED_RE.search(" ".join((text or "").replace("’", "'").split())))
