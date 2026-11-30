"""agent/keypad.py: callers can type a number or date of birth on the keypad during a phone call."""

import asyncio

import pytest

from tests.conftest import livekit_agents_importable

if not livekit_agents_importable():
    pytest.skip("livekit-agents can't be imported on this machine", allow_module_level=True)

from agent.keypad import Keypad, KeypadCapture, describe  # noqa: E402


def _typed(*keys: str, expected=None) -> KeypadCapture:
    c = KeypadCapture(expected=expected)
    for k in keys:
        c.key(k)
    return c


def test_a_date_of_birth_completes_at_eight_digits_and_star_clears():
    c = _typed(*"1403", "*", *"14031985", expected=8)
    assert c.complete and c.digits == "14031985"
    assert "14 March 1985" in describe("date_of_birth", c) and "1985-03-14" in describe("date_of_birth", c)


def test_hash_ends_a_number_and_it_is_read_back_in_groups():
    c = _typed(*"0412345678", "#")
    assert c.complete and "041 234 567 8" in describe("phone_number", c)


def test_an_impossible_date_is_not_used():
    assert "isn't a valid" in describe("date_of_birth", _typed(*"31021985", expected=8))


async def test_collect_waits_for_the_keys_then_stops_after_a_pause():
    keypad = Keypad()
    loop = asyncio.get_running_loop()
    for i, k in enumerate("0412"):
        loop.call_later(0.02 * (i + 1), keypad.on_key, k)
    capture = await keypad.collect(None, first_timeout=1.0, gap_timeout=0.15)
    assert capture.digits == "0412" and not keypad.active


async def test_nothing_typed_falls_back_to_speech():
    capture = await Keypad().collect(None, first_timeout=0.05)
    assert capture.digits == "" and "say it slowly" in describe("phone_number", capture)


async def test_saying_it_instead_ends_the_wait():
    keypad = Keypad()
    asyncio.get_running_loop().call_later(0.02, keypad.heard, "zero four one two three four")
    capture = await keypad.collect(None, first_timeout=1.0)
    assert "said it instead" in describe("phone_number", capture)


async def test_while_typing_zero_is_a_digit_not_a_request_for_a_person():
    from agent.receptionist import DtmfWatcher

    class FakeRoom:
        def on(self, _event):
            return lambda fn: fn

    class FakeSession:
        replies: list = []

        def interrupt(self):
            pass

        def generate_reply(self, instructions):
            self.replies.append(instructions)

    class State:
        call_id, transfer = "c1", None

    session, state = FakeSession(), State()
    watcher = DtmfWatcher(FakeRoom(), session, state)
    task = asyncio.create_task(state.keypad.collect(None, first_timeout=1.0, gap_timeout=0.1))
    await asyncio.sleep(0)
    watcher.on_digit("0")
    watcher.on_digit("4")
    capture = await task
    assert capture.digits == "04" and session.replies == []
    assert watcher.on_digit("0") is True                  # keypad closed: 0 asks for a person again


def test_only_phone_calls_get_the_keypad_tool():
    from agent.profile import load_profile
    from agent.receptionist import ReceptionistAgent
    from agent.state import CallState

    def names(channel):
        agent = ReceptionistAgent(CallState(call_id="c", profile=load_profile(), channel=channel))
        return {t.info.name for t in agent.tools}

    assert "keypad_entry" in names("phone") and "keypad_entry" not in names("browser")
