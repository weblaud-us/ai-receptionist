"""
The landing demo's greeting, for the browser's instant opening (2026-12-04).

The worker keeps every greeting it plays as raw PCM in Redis (agent/greeting.py: `greeting:<key>`, the key covering
text, voice and model). For the demo practices it also keeps an alias, `web_demo:greeting:<tenant>` → {key, text}, so
the API can give the browser the very same audio before the call starts (GET /public/web-demo/greeting/<key>.wav):
the visitor taps and Ava's opening plays at once, while the live call connects behind it.

The alias is dropped when a demo practice or a voice setting is saved (it would point at the old words or voice) and
written again by the next demo call, or by scripts/warm_greetings.py after a deploy. No alias = the browser lets
Ava greet from the live call, as before. No LiveKit imports: the API uses this module.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import struct
from typing import Any, Dict, Iterable, Optional

from config import settings
from core import redis as redis_store

logger = logging.getLogger(__name__)

SHARED_PREFIX = "greeting:"               # agent/greeting.py stores the PCM under this prefix
ALIAS_PREFIX = "web_demo:greeting:"
ALIAS_TTL_S = 7 * 24 * 3600
KEY_RE = re.compile(r"^[0-9a-f]{24}$")
MAX_PCM_BYTES = 2_000_000                 # ~40 s of 24 kHz mono: anything bigger isn't a greeting
REGIONS = ("au", "uk", "ie")
# A save of any of these can change the voice the greeting was rendered in.
VOICE_SETTING_PREFIXES = ("VOICE_TTS", "SPEECHIFY_", "DEEPGRAM_TTS", "CARTESIA_", "ELEVENLABS_", "KOKORO_",
                          "OPENAI_TTS")


def demo_tenants() -> Dict[str, str]:
    """{region: tenant id} for the demo practices that are set up."""
    return {r: t for r in REGIONS if (t := settings.web_demo_tenant(r))}


def touches_voice(keys: Iterable[str]) -> bool:
    return any(k.startswith(VOICE_SETTING_PREFIXES) for k in keys)


def _alias(tenant_id: str) -> str:
    return f"{ALIAS_PREFIX}{tenant_id}"


async def remember(tenant_id: str, key: str, text: str) -> None:
    """The worker: this demo practice's greeting is cached under `key` (best effort, never raises)."""
    r = redis_store.get_redis()
    if r is None or not KEY_RE.match(key or ""):
        return
    try:
        await r.set(_alias(tenant_id), json.dumps({"key": key, "text": text}), ex=ALIAS_TTL_S)
    except Exception:
        redis_store.warn_unavailable("demo greeting")


async def current(tenant_id: str) -> Optional[Dict[str, str]]:
    """{key, text} of this demo practice's greeting, or None."""
    r = redis_store.get_redis()
    if r is None or not tenant_id:
        return None
    try:
        raw = await r.get(_alias(tenant_id))
        data = json.loads(raw) if raw else None
    except Exception:
        return None
    if not isinstance(data, dict) or not KEY_RE.match(str(data.get("key", ""))):
        return None
    return {"key": str(data["key"]), "text": str(data.get("text", ""))}


async def forget(tenant_id: Optional[str] = None) -> None:
    """Drop the alias of one demo practice, or of all of them (tenant_id None). Best effort."""
    r = redis_store.get_redis()
    if r is None:
        return
    ids = [tenant_id] if tenant_id else list(demo_tenants().values())
    ids = [t for t in ids if t in demo_tenants().values()]
    if not ids:
        return
    try:
        await r.delete(*[_alias(t) for t in ids])
    except Exception:
        redis_store.warn_unavailable("demo greeting")


def to_wav(pcm: bytes, sample_rate: int, channels: int) -> bytes:
    """16-bit PCM in a WAV container (what the browser's decodeAudioData takes)."""
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, channels,
                         sample_rate, sample_rate * channels * 2, channels * 2, 16, b"data", len(pcm))
    return header + pcm


async def wav(key: str) -> Optional[bytes]:
    """The cached greeting `key` as a WAV, or None. Only a key some demo practice's alias points at is served."""
    if not KEY_RE.match(key or ""):
        return None
    aliases = [await current(t) for t in demo_tenants().values()]
    if not any(a and a["key"] == key for a in aliases):
        return None
    r = redis_store.get_redis()
    if r is None:
        return None
    try:
        raw: Any = await r.get(f"{SHARED_PREFIX}{key}")
        meta = json.loads(raw) if raw else None
        if not meta:
            return None
        pcm = base64.b64decode(meta["pcm"])
        if not pcm or len(pcm) > MAX_PCM_BYTES:
            return None
        return to_wav(pcm, int(meta["sample_rate"]), int(meta["channels"]))
    except Exception:
        logger.debug("Demo greeting %s unreadable", key, exc_info=True)
        return None
