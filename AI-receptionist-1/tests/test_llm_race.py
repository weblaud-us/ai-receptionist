"""
agent/llm_race.py: the fallback LLM starts alongside a silent first LLM, and the first answer speaks.
Fake LLMs with scripted delays; needs the LiveKit runtime (skipped where it can't be imported).
"""

import asyncio
import time

import pytest

from tests.conftest import livekit_agents_importable

if not livekit_agents_importable():
    pytest.skip("livekit-agents can't be imported on this machine", allow_module_level=True)

from livekit.agents import APIConnectionError  # noqa: E402
from livekit.agents import llm as lk_llm  # noqa: E402

from agent.llm_race import HedgedFallbackAdapter  # noqa: E402

HEDGE = 0.2


class _FakeStream(lk_llm.LLMStream):
    def __init__(self, fake: "FakeLLM", **kw) -> None:
        super().__init__(fake, **kw)
        self._fake = fake

    async def _run(self) -> None:
        fake = self._fake
        fake.calls += 1
        try:
            await asyncio.sleep(fake.delay)
        except asyncio.CancelledError:
            fake.cancelled += 1
            raise
        if fake.fail:
            raise APIConnectionError(f"{fake.name} is down", retryable=False)
        for word in fake.words:
            self._event_ch.send_nowait(lk_llm.ChatChunk(id=fake.name, delta=lk_llm.ChoiceDelta(
                role="assistant", content=word)))


class FakeLLM(lk_llm.LLM):
    def __init__(self, name: str, *, delay: float = 0.0, fail: bool = False, words: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.name = name
        self.delay = delay
        self.fail = fail
        self.words = words or (f"{name} ", "here.")
        self.calls = 0
        self.cancelled = 0

    @property
    def label(self) -> str:
        return self.name

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **_kw):
        return _FakeStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


async def _ask(adapter: HedgedFallbackAdapter) -> tuple[str, float]:
    t0 = time.monotonic()
    async with adapter.chat(chat_ctx=lk_llm.ChatContext.empty()) as stream:
        text = "".join([c.delta.content async for c in stream if c.delta and c.delta.content])
    return text, time.monotonic() - t0


def _adapter(primary: FakeLLM, backup: FakeLLM) -> tuple[HedgedFallbackAdapter, list]:
    adapter = HedgedFallbackAdapter([primary, backup], hedge_after=HEDGE, attempt_timeout=5.0)
    events: list = []
    adapter.on("llm_availability_changed", lambda ev: events.append((ev.llm.label, ev.available)))
    return adapter, events


async def test_a_quick_first_model_answers_alone():
    primary, backup = FakeLLM("openai", delay=0.05), FakeLLM("anthropic")
    adapter, events = _adapter(primary, backup)
    text, _ = await _ask(adapter)
    assert text == "openai here."
    assert backup.calls == 0 and adapter.hedges == 0 and events == []


async def test_a_silent_first_model_starts_the_backup_and_the_quicker_answer_speaks():
    primary, backup = FakeLLM("openai", delay=3.0), FakeLLM("anthropic", delay=0.1)
    adapter, events = _adapter(primary, backup)
    text, took = await _ask(adapter)
    assert text == "anthropic here."
    assert took < 1.0                                  # not the 3 s the first model needed
    assert adapter.hedges == 1 and adapter.backup_wins == 1
    assert primary.cancelled == 1                      # the slower one is stopped, not left running
    assert events == []                                # slow is not down: the next turn asks OpenAI first
    assert all(s.available for s in adapter._status)


async def test_the_first_model_still_wins_if_it_answers_before_the_backup():
    primary, backup = FakeLLM("openai", delay=HEDGE + 0.1), FakeLLM("anthropic", delay=2.0)
    adapter, _ = _adapter(primary, backup)
    text, took = await _ask(adapter)
    assert text == "openai here."
    assert adapter.hedges == 1 and adapter.backup_wins == 0
    assert backup.cancelled == 1 and took < 1.0


async def test_an_error_switches_at_once_and_marks_the_model_down():
    primary, backup = FakeLLM("openai", fail=True), FakeLLM("anthropic", delay=0.0)
    adapter, events = _adapter(primary, backup)
    text, took = await _ask(adapter)
    assert text == "anthropic here."
    assert took < HEDGE                                # no waiting for the hedge delay after a failure
    assert ("openai", False) in events
    assert adapter._status[0].available is False


async def test_both_failing_raises():
    adapter, _ = _adapter(FakeLLM("openai", fail=True), FakeLLM("anthropic", fail=True))
    with pytest.raises(APIConnectionError):
        await _ask(adapter)


async def test_build_llm_hedges_unless_turned_off(monkeypatch):
    from agent import session_factory
    from agent.profile import load_profile
    from config import settings

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr(settings, "VOICE_LLM_HEDGE_AFTER_S", 1.5)
    llm = session_factory.build_llm(load_profile())
    assert isinstance(llm, HedgedFallbackAdapter) and llm.hedge_after == 1.5
    monkeypatch.setattr(settings, "VOICE_LLM_HEDGE_AFTER_S", 0)
    llm = session_factory.build_llm(load_profile())
    assert isinstance(llm, lk_llm.FallbackAdapter) and not isinstance(llm, HedgedFallbackAdapter)
