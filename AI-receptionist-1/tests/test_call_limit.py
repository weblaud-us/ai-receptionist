"""
agent/receptionist.py CallTimeLimit: an inbound call is wrapped up a minute before the practice's
max_call_minutes and ended at it, unless a person already has the call.
"""

import asyncio

import pytest

from tests.conftest import livekit_agents_importable

if not livekit_agents_importable():
    pytest.skip("livekit-agents can't be imported on this machine", allow_module_level=True)

from agent import receptionist  # noqa: E402
from agent.profile import load_profile  # noqa: E402
from agent.state import CallState  # noqa: E402


class _Handle:
    async def wait_for_playout(self) -> None:
        return None


class _Session:
    def __init__(self) -> None:
        self.instructions: list[str] = []

    def generate_reply(self, *, instructions: str, **_kw):
        self.instructions.append(instructions)
        return _Handle()


@pytest.fixture
def hung_up(monkeypatch):
    reasons: list[str] = []

    async def _hang_up(reason: str) -> None:
        reasons.append(reason)

    monkeypatch.setattr(receptionist, "hang_up", _hang_up)
    monkeypatch.setattr(receptionist, "CALL_LIMIT_WRAP_UP_BEFORE_S", 0.1)
    return reasons


async def test_a_long_call_is_wrapped_up_then_ended(hung_up):
    session, state = _Session(), CallState(call_id="call-limit", profile=load_profile())
    receptionist.CallTimeLimit(session, state, max_seconds=0.3)
    await asyncio.sleep(0.25)
    assert session.instructions == [receptionist.CALL_LIMIT_WRAP_UP]
    await asyncio.sleep(0.15)
    assert session.instructions[-1] == receptionist.CALL_LIMIT_GOODBYE
    assert hung_up == ["time_limit"] and state.ended_reason == "time_limit"


async def test_a_call_with_a_person_is_never_cut_off(hung_up):
    session, state = _Session(), CallState(call_id="call-limit", profile=load_profile())
    state.transfer = "ok"
    receptionist.CallTimeLimit(session, state, max_seconds=0.2)
    await asyncio.sleep(0.35)
    assert session.instructions == [] and hung_up == []


async def test_a_call_that_ends_sooner_cancels_the_timers(hung_up):
    session, state = _Session(), CallState(call_id="call-limit", profile=load_profile())
    limit = receptionist.CallTimeLimit(session, state, max_seconds=0.2)
    limit.cancel()
    await asyncio.sleep(0.3)
    assert session.instructions == [] and hung_up == []
