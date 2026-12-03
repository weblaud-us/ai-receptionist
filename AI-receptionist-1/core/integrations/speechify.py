"""
Speechify voice catalogue, for the dashboard's voice picker. One fetch per hour, shared by every tenant.

GET https://api.speechify.ai/v1/voices (Bearer key), paged with `cursor` / `next_cursor`, filtered to English
with `locale=en` (prefix-matched, so en-AU, en-GB, en-IE and en-US all come back). The accent comes from the
voice's locale. Staff picks (`staff_pick_rank`, Speechify's own ranking per locale) are listed first.
Every catalogue voice works on simba-3.5. Read defensively: a field that is missing just shows less.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

import httpx

from config import settings

logger = logging.getLogger(__name__)

API = "https://api.speechify.ai"
CACHE_TTL_S = 3600
PAGE_SIZE = 200
MAX_PAGES = 5
_cache: Dict[str, Any] = {"at": 0.0, "voices": None}

ACCENTS = {"en-AU": "Australian", "en-GB": "British", "en-IE": "Irish", "en-US": "American",
           "en-CA": "Canadian", "en-NZ": "New Zealand", "en-IN": "Indian", "en-ZA": "South African"}


def configured() -> bool:
    return bool((settings.SPEECHIFY_API_KEY or "").strip())


def reset_cache() -> None:
    _cache.update(at=0.0, voices=None)


def accent_of(locale: str) -> Optional[str]:
    loc = (locale or "").replace("_", "-")
    return next((name for code, name in ACCENTS.items() if loc.lower() == code.lower()), None)


# Speechify's tags are "kind:value" ("age:middle-aged", "style:serene", "use-case:voice-agent"). The picker shows
# the ones that describe how a voice sounds, plus whether it was made for phone agents; gender and accent have
# their own fields, and the rest (label:new-voice, audiobook use cases…) says nothing about a receptionist.
DESCRIBED_KINDS = ("age", "timbre", "style")
AGENT_USE_CASES = frozenset({"voice-agent", "conversational-ai", "customer-service-ivr"})


def describe(tags: List[str]) -> Optional[str]:
    words: List[str] = []
    agent = False
    for tag in tags:
        kind, _, value = tag.partition(":")
        if not value:
            continue
        if kind in DESCRIBED_KINDS:
            word = value.replace("-", " ")
            if word not in words:
                words.append(word)
        elif kind == "use-case" and value in AGENT_USE_CASES:
            agent = True
    if agent:
        words.append("made for voice agents")
    return ", ".join(words)[:120] or None


def _shape(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    voice_id = raw.get("id")
    name = raw.get("display_name") or raw.get("name")
    if not voice_id or not name:
        return None
    locale = str(raw.get("locale") or "")
    if locale and not locale.lower().startswith("en"):
        return None
    tags = [str(t) for t in raw.get("tags") or [] if t]
    rank = raw.get("staff_pick_rank")
    gender = raw.get("gender")
    return {
        "voice_id": str(voice_id),
        "name": str(name)[:80],
        "preview_url": raw.get("preview_audio") or None,
        "gender": gender if gender in ("male", "female") else None,
        "accent": accent_of(locale),
        "description": describe(tags),
        "category": "speechify",
        "staff_pick_rank": rank if isinstance(rank, int) else None,
    }


def _order(v: Dict[str, Any]) -> tuple:
    rank = v.get("staff_pick_rank")
    return (v["accent"] is None, v["accent"] or "", rank is None, rank or 0, v["name"].lower())


async def fetch_voices() -> List[Dict[str, Any]]:
    """English voices the account can use (shared catalogue + its own clones). Raises on HTTP errors."""
    headers = {"Authorization": f"Bearer {settings.SPEECHIFY_API_KEY.strip()}"}
    out: List[Dict[str, Any]] = []
    params: Dict[str, Any] = {"limit": PAGE_SIZE, "locale": "en"}
    async with httpx.AsyncClient(timeout=15) as client:
        for _ in range(MAX_PAGES):
            resp = await client.get(f"{API}/v1/voices", headers=headers, params=params)
            resp.raise_for_status()
            body = resp.json()
            rows = body if isinstance(body, list) else body.get("voices") or []
            out += [v for v in (_shape(r) for r in rows if isinstance(r, dict)) if v]
            cursor = None if isinstance(body, list) else body.get("next_cursor")
            if not cursor or not rows or not body.get("has_more", True):
                break
            params["cursor"] = cursor
    out.sort(key=_order)
    return out


async def list_voices(*, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Cached catalogue; empty when Speechify isn't configured or is unreachable."""
    if not configured():
        return []
    now = now if now is not None else time.time()
    if _cache["voices"] is not None and now - _cache["at"] < CACHE_TTL_S:
        return list(_cache["voices"])
    try:
        voices = await fetch_voices()
    except Exception:
        logger.warning("Speechify voice list failed", exc_info=True)
        return list(_cache["voices"] or [])
    _cache.update(at=now, voices=voices)
    return list(voices)
