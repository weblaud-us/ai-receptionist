"""Book, change or cancel only after the caller's yes (agent/confirm_first.py, owner 2026-12-04)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from agent import confirm_first
from core.services import availability as av

TZ = "Europe/London"


def _state():
    return SimpleNamespace(confirm_pending={}, transcript=[],
                           profile=SimpleNamespace(tenant=SimpleNamespace(timezone=TZ)))


def _slot(days: int = 3, hour: int = 10) -> str:
    start = (datetime.now(timezone.utc) + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return av.encode_slot_id("res_1", start)


def _booking(slot: str) -> dict:
    return {"slot_id": slot, "service": "Check-up", "name": "Sara Ahmed", "notes": "nervous patient"}


def test_the_first_call_reads_back_and_the_same_details_after_a_yes_go_through():
    state, slot = _state(), _slot()
    messages = [("assistant", "Thanks for calling, how can I help?"), ("user", "Book me a check-up, Sara Ahmed")]
    held = confirm_first.check(state, "book_appointment", _booking(slot), messages)
    assert held is not None and held["status"] == "confirm_first" and held["success"] is False
    assert held["read_back"]["name"] == "Sara Ahmed" and " at " in held["read_back"]["when"]
    assert confirm_first.check(state, "book_appointment", _booking(slot), messages) is not None   # same turn: no
    messages += [("assistant", "So that's a check-up for Sara Ahmed, is that right?"), ("user", "Yes please")]
    reworded = {**_booking(slot), "notes": "a bit nervous", "service": "check up"}   # free text may change
    assert confirm_first.check(state, "book_appointment", reworded, messages) is None
    assert state.confirm_pending == {}


def test_changed_details_are_read_back_again():
    state = _state()
    messages = [("user", "Ten please")]
    assert confirm_first.check(state, "book_appointment", _booking(_slot(hour=10)), messages) is not None
    messages += [("assistant", "Ten on Thursday?"), ("user", "Actually eleven")]
    held = confirm_first.check(state, "book_appointment", _booking(_slot(hour=11)), messages)
    assert held is not None and held["status"] == "confirm_first"


def test_no_second_read_back_when_the_agent_already_said_the_day_and_time_and_they_said_yes():
    state, slot = _state(), _slot(days=3, hour=15)
    words = confirm_first.slot_words(slot, TZ)            # e.g. "Thursday the 20th at 3:00 PM"
    day = words.split()[0]
    for said in (f"So that's {words} for a check-up, shall I book it?",
                 f"{day} at three in the afternoon, with Dr Lee. Is that right?"):
        messages = [("assistant", said), ("user", "Yes, that's right")]
        assert confirm_first.check(_state(), "book_appointment", _booking(slot), messages) is None
    messages = [("assistant", f"How about {day}?"), ("user", "Yes")]          # no time named: read back
    assert confirm_first.check(state, "book_appointment", _booking(slot), messages) is not None
    messages = [("assistant", f"So {words}?"), ("user", "Hmm, not sure")]     # not a yes
    assert confirm_first.check(_state(), "book_appointment", _booking(slot), messages) is not None


def test_other_tools_and_hotel_bookings():
    state = _state()
    assert confirm_first.check(state, "check_availability", {"date": "2026-12-10"}, []) is None
    held = confirm_first.check(state, "create_booking", {"room_type": "standard", "check_in_date": "2026-12-10",
                                                         "check_out_date": "2026-12-12", "guest_name": "Sara"},
                               [("user", "Book a standard room")])
    assert held["read_back"] == {"room_type": "standard", "check_in_date": "2026-12-10",
                                 "check_out_date": "2026-12-12", "guest_name": "Sara"}
    cancel = confirm_first.check(state, "cancel_appointment", {"appointment_id": "apt_1"}, [("user", "Cancel it")])
    assert cancel["read_back"] == {"cancel": "the appointment you found for them"}


def test_without_a_history_the_call_transcript_is_used():
    state, slot = _state(), _slot()
    state.transcript = [{"role": "user", "text": "Book it"}]
    assert confirm_first.check(state, "book_appointment", _booking(slot)) is not None
    state.transcript += [{"role": "assistant", "text": "Shall I?"}, {"role": "user", "text": "Yes"}]
    assert confirm_first.check(state, "book_appointment", _booking(slot)) is None
