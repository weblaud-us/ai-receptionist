"""
A voice provider that refuses every request (out of credits, a revoked key): later calls skip it, and
someone hears about it (found 2026-11-30: Cartesia answered "402 Model credits limit reached" on every call).

A credit or key error is not a blip. Until someone fixes the account, every call would play the greeting
in the main voice (cached audio), fail on its first reply, pause, and carry on in the backup voice: two
voices and a gap in every call. So the first call that hits it:
- logs one ERROR naming the provider and the reason (Sentry picks it up), and
- marks the provider down in Redis for DOWN_TTL_S. Calls that start meanwhile begin on the backup voice,
  greeting and "hmm" clips included (agent/session_factory.tts_chain), so each call keeps one voice. When
  the mark expires, the next call tries the main voice again.
Timeouts and 5xx errors are left to the per-call fallback (session_factory.StickyFallbackAdapter).

    await voice_health.load()                 # call start, before build_session: one Redis read
    voice_health.is_down("cartesia")          # tts_chain
    voice_health.watch(engine, "cartesia")    # build_tts: listen to the engine's errors
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from typing import Any, Iterable, Optional

from core import redis as redis_store

logger = logging.getLogger(__name__)

DOWN_TTL_S = 600
ALERT_EVERY_S = 600
LOAD_TIMEOUT_S = 0.3
REFUSAL_STATUS = frozenset({401, 402, 403})
# Cartesia reports some refusals inside the WebSocket as text, without a status code.
_REFUSAL_TEXT = re.compile(r"credits? limit|insufficient (?:credits|funds|balance)|payment required|quota exceeded|"
                           r"invalid api key|unauthori[sz]ed|\b40[123]\b", re.I)

_down: set[str] = set()                     # this process (one call per process)
_last_alert: dict[str, float] = {}


def _key(provider: str) -> str:
    return f"voice:down:{provider}"


def refusal(error: Any) -> Optional[str]:
    """A short reason when `error` means the provider will refuse every request until the account is fixed."""
    if error is None:
        return None
    status = getattr(error, "status_code", None)
    text = str(getattr(error, "message", "") or error or "")
    if isinstance(status, int) and status in REFUSAL_STATUS:
        return f"{status} {text}".strip()[:200]
    if _REFUSAL_TEXT.search(text):
        return text[:200]
    return None


def is_down(provider: str) -> bool:
    return provider in _down


async def load(providers: Iterable[str] = ("speechify", "cartesia", "elevenlabs", "deepgram", "openai",
                                           "kokoro")) -> None:
    """Read the shared marks into this process. Never raises; without Redis nothing is ever skipped."""
    r = redis_store.get_redis()
    if r is None:
        return
    names = list(providers)
    try:
        values = await asyncio.wait_for(r.mget([_key(p) for p in names]), LOAD_TIMEOUT_S)
    except Exception:
        logger.debug("Voice health unavailable", exc_info=True)
        return
    for name, value in zip(names, values or []):
        if value:
            _down.add(name)
        else:
            _down.discard(name)


async def _store(provider: str, reason: str) -> None:
    r = redis_store.get_redis()
    if r is None:
        return
    try:
        await r.set(_key(provider), reason[:200] or "down", ex=DOWN_TTL_S)
    except Exception:
        redis_store.warn_unavailable("voice health")


def mark_down(provider: str, reason: str, *, clock: Any = time.monotonic) -> None:
    _down.add(provider)
    now = clock()
    if now - _last_alert.get(provider, -math.inf) >= ALERT_EVERY_S:
        _last_alert[provider] = now
        logger.error("Voice provider %s refused the request (%s). Calls for the next %d minutes start on the "
                     "backup voice; fix the %s account (credits / API key).", provider, reason, DOWN_TTL_S // 60, provider)
    try:
        asyncio.get_running_loop().create_task(_store(provider, reason))
    except RuntimeError:                     # no loop (tests, scripts): this process still knows
        pass


def watch(engine: Any, provider: str) -> None:
    """Mark `provider` down when `engine` reports a credit or key error."""
    def on_error(ev: Any) -> None:
        reason = refusal(getattr(ev, "error", None))
        if reason:
            mark_down(provider, reason)
    try:
        engine.on("error", on_error)
    except Exception:
        logger.debug("Can't watch %s for errors", provider, exc_info=True)


def reset() -> None:
    """Tests."""
    _down.clear()
    _last_alert.clear()
