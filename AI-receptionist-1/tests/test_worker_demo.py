"""The landing demo's call start (agent/worker.py) and the greeting it plays (agent/greeting.py, agent/receptionist.py):
the agent is sent in before the visitor joins, its clock starts when they do, a visitor who never comes ends the call,
a greeting the browser played is noted but not spoken again, and a greeting not cached yet is played from one
request and cached."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tests.conftest import livekit_agents_importable

if not livekit_agents_importable():
    pytest.skip("livekit-agents can't be imported on this machine", allow_module_level=True)

from livekit import rtc  # noqa: E402

from agent import greeting, worker  # noqa: E402
from agent.profile import load_profile  # noqa: E402
from agent.receptionist import ReceptionistAgent  # noqa: E402
from agent.state import CallState  # noqa: E402
from config import settings  # noqa: E402


class _Ctx:
    """A JobContext whose visitor joins after `delay` seconds (None = never)."""

    def __init__(self, delay):
        self.delay = delay

    async def wait_for_participant(self, *, identity=None):
        if self.delay is None:
            await asyncio.Event().wait()
        await asyncio.sleep(self.delay)
        return SimpleNamespace(identity=identity)


def _state(**kw) -> CallState:
    return CallState(call_id="demo-test", profile=load_profile(), **kw)


async def test_the_visitor_joining_is_on_the_start_timeline():
    state = _state()
    assert await worker._wait_for_visitor(_Ctx(0.01), "guest_1", state)
    assert "joined" in state.start_timeline_ms


async def test_a_visitor_who_never_joins_ends_the_call(monkeypatch):
    monkeypatch.setattr(settings, "WEB_DEMO_JOIN_TIMEOUT_S", 0.05)
    hung: list = []

    async def fake_hang_up(reason):
        hung.append(reason)

    monkeypatch.setattr(worker, "hang_up", fake_hang_up)
    state = _state(web_demo_lead_id="dml_1")
    visitor = asyncio.ensure_future(worker._wait_for_visitor(_Ctx(None), "guest_2", state))
    await worker._when_visitor_joins(visitor, object(), state, [])
    assert hung == ["visitor_never_joined"]
    assert state.outcome == "visitor_never_joined" and state.web_demo_lead_id is None   # no session on their lead


async def test_the_demo_clock_starts_when_the_visitor_joins(monkeypatch):
    started: list = []
    watched: list = []
    monkeypatch.setattr(worker.web_demo_calls, "start_timers", lambda session, seconds: started.append(seconds) or ["h"])
    monkeypatch.setattr(worker, "SilenceWatcher", lambda session, state: watched.append(state))
    state = _state()
    joined = asyncio.get_running_loop().create_future()
    joined.set_result(True)
    timers: list = []
    await worker._when_visitor_joins(joined, object(), state, timers)
    assert started == [settings.WEB_DEMO_MAX_SECONDS] and timers == ["h"] and watched == [state]


def test_steps_before_the_state_go_on_the_timeline():
    state = _state()
    worker._start_timeline(state, 100.0, connected=100.25, db=100.5)
    assert state.start_timeline_ms["connected"] == 250 and state.start_timeline_ms["db"] == 500
    assert "profile" in state.start_timeline_ms


async def test_a_greeting_the_browser_played_is_noted_not_spoken():
    state = _state()
    agent = ReceptionistAgent(state)
    await agent._note_greeting("Thanks for calling Harbourline Dental, this is Ava. How can I help?")
    said = [i for i in agent.chat_ctx.items if getattr(i, "type", None) == "message"]
    assert said[-1].role == "assistant" and "this is Ava" in (said[-1].text_content or "")
    assert state.transcript[-1]["role"] == "assistant" and state.browser_greeting


# ── A greeting not cached yet: one request, played as it arrives, cached ───────

def _frames(n: int) -> list:
    return [rtc.AudioFrame(b"\x01\x00" * 480, 24000, 1, 480) for _ in range(n)]


class _Synth:
    def __init__(self, frames):
        self.frames = frames

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def _events(self):
        for f in self.frames:
            yield SimpleNamespace(frame=f)

    def __aiter__(self):
        return self._events()


class _TTS:
    def __init__(self, frames):
        self.frames, self.calls = frames, 0

    def synthesize(self, text):
        self.calls += 1
        return _Synth(self.frames)


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(greeting, "CACHE_DIR", tmp_path)
    greeting._memory.clear()
    yield
    greeting._memory.clear()


async def test_a_greeting_not_cached_yet_is_played_and_cached(cache, redis):
    tts = _TTS(_frames(5))
    stored: list = []

    async def on_stored():
        stored.append(True)

    played = [f async for f in greeting.tee("k1", "Hello", tts, on_stored=on_stored)]
    assert len(played) == 5 and tts.calls == 1                     # one request for the whole greeting
    assert greeting.load("k1") is not None and await redis.get("greeting:k1") and stored == [True]


async def test_an_interrupted_or_backup_voice_greeting_is_not_cached(cache):
    gen = greeting.tee("k2", "Hello", _TTS(_frames(5)))
    async for _ in gen:
        break                                                      # the caller talked over it
    await gen.aclose()
    assert greeting.load("k2") is None
    played = [f async for f in greeting.tee("k3", "Hello", _TTS(_frames(3)), keep=lambda: False)]
    assert len(played) == 3 and greeting.load("k3") is None       # the backup voice spoke it
