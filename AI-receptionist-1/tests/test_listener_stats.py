"""What the caller's browser actually played (agent/listener_stats.py, plan 2026-12-04 1.3)."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from agent import listener_stats

STARTED = datetime(2026, 12, 4, 16, 57, 51, tzinfo=timezone.utc)
EPOCH = STARTED.timestamp()


def test_only_numbers_are_kept_and_windows_line_up_with_the_call():
    raw = {"v": 1, "concealed_pct": 6.2, "stretched_pct": 1.1, "loss_pct": 0, "jitter_ms_max": 31,
           "buffer_ms_avg": 64, "concealment_events": 9, "listened_s": 92.4, "name": "Sara",
           "bad_windows": [[EPOCH + 13.04, 9.5, 3.0], ["x", 1, 2], [EPOCH + 60, -5, 500]] + [[EPOCH, 3, 3]] * 30,
           "worst": {"at": EPOCH + 13.04, "concealed_pct": 9.5, "stretched_pct": 3.0}, "final": True}
    out = listener_stats.clean(raw, EPOCH)
    assert out is not None and "name" not in out and "v" not in out
    assert out["concealed_pct"] == 6.2 and out["listened_s"] == 92.4 and out["final"] is True
    assert out["bad_windows"][0] == [13.0, 9.5, 3.0] and out["bad_windows"][1] == [60.0, 0.0, 100.0]
    assert len(out["bad_windows"]) <= listener_stats.MAX_WINDOWS
    assert out["worst"] == {"t_s": 13.0, "concealed_pct": 9.5, "stretched_pct": 3.0}


def test_anything_else_is_ignored():
    assert listener_stats.clean("nope") is None
    assert listener_stats.clean({"concealed_pct": "lots"}) is None
    assert listener_stats.clean({"concealed_pct": float("nan"), "loss_pct": True}) is None


class FakeRoom:
    def __init__(self) -> None:
        self.handlers: dict = {}

    def register_text_stream_handler(self, topic, handler):
        if topic in self.handlers:
            raise ValueError("already set")
        self.handlers[topic] = handler


class Reader:
    def __init__(self, text: str) -> None:
        self.text = text

    async def read_all(self) -> str:
        return self.text


async def test_the_latest_summary_lands_on_the_call():
    room, state = FakeRoom(), SimpleNamespace(started_at=STARTED, listener_audio=None)
    listener_stats.attach(room, state)
    handler = room.handlers[listener_stats.TOPIC]
    handler(Reader(json.dumps({"concealed_pct": 1.0, "stretched_pct": 0.5})), "visitor")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert state.listener_audio == {"concealed_pct": 1.0, "stretched_pct": 0.5}
    handler(Reader("{not json"), "visitor")                         # skipped, never fatal
    handler(Reader("x" * (listener_stats.MAX_BYTES + 1)), "visitor")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert state.listener_audio == {"concealed_pct": 1.0, "stretched_pct": 0.5}
    listener_stats.attach(room, state)                               # a second attach doesn't raise
