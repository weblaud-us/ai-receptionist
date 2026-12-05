"""
What the caller actually heard (plan 2026-12-04, 1.3).

The server's own numbers can't hear the call: a freeze on the server, packet loss or jitter on the way, and the
browser fills the gap with sound it invents (concealment) or speeds up and slows down the voice to catch up
(time-stretching). Both sound "distorted" or "robotic". The landing demo's page (landing-page live-demo.ts) reads
the WebRTC stats of Ava's voice track every 2 s and sends a running summary on the text stream TOPIC every 30 s
and at hang-up; the call document keeps the latest as `listener_audio`:

    {"concealed_pct": 0.4, "stretched_pct": 1.1, "loss_pct": 0.0, "jitter_ms_max": 21, "buffer_ms_avg": 60,
     "concealment_events": 3, "listened_s": 92.0, "bad_windows": [[13.1, 6.2, 3.0], ...],
     "worst": {"t_s": 13.1, "concealed_pct": 6.2, "stretched_pct": 3.0}}

`bad_windows` are the 2-s windows where more than 2 % of the audio was invented or stretched, as [seconds into
the call, concealed %, stretched %], so they line up with the call's freezes (`audio_stall_details[].t_s`).
Only numbers are accepted; anything else is dropped. Nothing about the caller is in it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import datetime
from typing import Any, Optional

logger = logging.getLogger(__name__)

TOPIC = "laudline.listener_stats"
MAX_BYTES = 8_000
MAX_WINDOWS = 20
_NUMBERS = ("concealed_pct", "stretched_pct", "loss_pct", "jitter_ms_max", "buffer_ms_avg", "concealment_events",
            "listened_s")


def _num(value: Any, hi: float = 1e7) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(min(max(float(value), 0.0), hi), 2)


def clean(raw: Any, call_started_epoch: Optional[float] = None) -> Optional[dict[str, Any]]:
    """The summary the browser sent, numbers only. Window times arrive as epoch seconds and are stored as seconds
    into the call when its start is known."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key in _NUMBERS:
        value = _num(raw.get(key))
        if value is not None:
            out[key] = value
    if not out:
        return None

    def when(epoch: Any) -> Optional[float]:
        at = _num(epoch, hi=1e11)
        if at is None:
            return None
        return round(at - call_started_epoch, 1) if call_started_epoch else at

    windows = []
    rows = raw.get("bad_windows")
    for row in rows[:MAX_WINDOWS] if isinstance(rows, list) else []:
        if isinstance(row, list) and len(row) >= 3:
            t, concealed, stretched = when(row[0]), _num(row[1], 100), _num(row[2], 100)
            if t is not None and concealed is not None and stretched is not None:
                windows.append([t, concealed, stretched])
    if windows:
        out["bad_windows"] = windows
    worst = raw.get("worst")
    if isinstance(worst, dict):
        t = when(worst.get("at"))
        concealed, stretched = _num(worst.get("concealed_pct"), 100), _num(worst.get("stretched_pct"), 100)
        if t is not None and concealed is not None and stretched is not None:
            out["worst"] = {"t_s": t, "concealed_pct": concealed, "stretched_pct": stretched}
    if raw.get("final") is True:
        out["final"] = True
    return out


def attach(room: Any, state: Any) -> None:
    """Keep the latest summary the caller's browser sends on `state.listener_audio`. Never raises."""
    started = getattr(state, "started_at", None)
    epoch = started.timestamp() if isinstance(started, datetime) else None

    async def _read(reader: Any) -> None:
        try:
            text = await reader.read_all()
            if len(text) > MAX_BYTES:
                return
            summary = clean(json.loads(text), epoch)
        except Exception as e:                 # noqa: BLE001 — a malformed summary is skipped, never fatal
            logger.warning("Call %s: listener stats skipped (%s)", getattr(state, "call_id", "?"), type(e).__name__)
            return
        if summary:
            if getattr(state, "listener_audio", None) is None:      # once a call: proof the summaries arrive
                logger.info("Call %s: the caller's browser reports invented %s %%, stretched %s %%",
                            getattr(state, "call_id", "?"), summary.get("concealed_pct"), summary.get("stretched_pct"))
            state.listener_audio = summary

    def _on_stream(reader: Any, participant_identity: str) -> None:
        asyncio.ensure_future(_read(reader))

    try:
        room.register_text_stream_handler(TOPIC, _on_stream)
    except Exception:                          # noqa: BLE001 — already registered, or an older SDK
        logger.debug("Listener stats unavailable for this call", exc_info=True)
