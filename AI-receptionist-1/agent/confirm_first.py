"""
Book, change or cancel only after the caller's yes (owner, 2026-12-04).

With Claude's thinking off (for quicker replies), the model sometimes booked straight away, without reading the
details back (voice evals, 4 Dec). This makes the read-back part of the tool itself, on calls (agent/tools.py;
WhatsApp is unchanged):

1. The first call to one of these tools with a given set of details doesn't act. It returns `confirm_first` with the
   details in words to read back, and the call remembers a fingerprint of them (CallState.confirm_pending).
2. A call with the same details after the caller has spoken again (their yes) goes through.
3. Different details are a new read-back; the same details twice in one caller turn are still not a yes.

If the agent already read the time back in its last line and the caller's answer is a clear yes, step 1 is skipped:
the caller never hears the same details twice.
"""

from __future__ import annotations

import re
from typing import Any, Optional

# The tools, and the details that make two calls "the same booking" (free text like notes is left out: the model
# rewords it between calls).
CONFIRM_FIRST: dict[str, tuple[str, ...]] = {
    "book_appointment": ("slot_id", "service", "name", "date_of_birth"),
    "reschedule_appointment": ("appointment_id", "new_slot_id"),
    "cancel_appointment": ("appointment_id",),
    "create_booking": ("room_type", "check_in_date", "check_out_date", "guest_name"),
    "cancel_booking": ("booking_id",),
}

_YES = re.compile(
    r"^\W*(yes|yeah|yep|yup|ya|correct|right|sure|perfect|great|lovely|please|ok|okay|alright|absolutely|definitely|"
    r"that'?s (right|correct|it|fine|perfect|great|good)|go ahead|book it|sounds (good|great|perfect|fine))\b", re.I)
_NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight",
                 9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value if value is not None else "").lower())


def fingerprint(name: str, args: dict[str, Any]) -> str:
    return "|".join(f"{key}={_norm(args.get(key))}" for key in CONFIRM_FIRST[name])


def slot_words(slot_id: Any, timezone: str) -> Optional[str]:
    """'Thursday the 20th at 3:30 PM' for a slot_id from check_availability (None if it isn't one)."""
    from core.services import availability as av
    from core.timeutils import business_now

    decoded = av.decode_slot_id(str(slot_id or ""))
    if not decoded:
        return None
    try:
        return av.spoken(decoded[1], timezone, today=business_now(timezone).date())
    except Exception:                          # noqa: BLE001 — an odd timezone: no words, the tool still checks
        return None


def read_back(name: str, args: dict[str, Any], timezone: str) -> dict[str, Any]:
    if name == "book_appointment":
        out = {"service": args.get("service"), "when": slot_words(args.get("slot_id"), timezone),
               "name": args.get("name")}
    elif name == "reschedule_appointment":
        out = {"new_time": slot_words(args.get("new_slot_id"), timezone)}
    elif name == "create_booking":
        out = {key: args.get(key) for key in ("room_type", "check_in_date", "check_out_date", "guest_name")}
    elif name in ("cancel_appointment", "cancel_booking"):
        out = {"cancel": "the appointment you found for them" if name == "cancel_appointment" else args.get("booking_id")}
    else:
        out = {}
    return {k: v for k, v in out.items() if v}


Messages = list[tuple[str, str]]          # (role, text), oldest first: the session's own chat history


def _last_exchange(messages: Messages) -> tuple[str, str]:
    """(the agent's last line before the caller's latest one, the caller's latest line)."""
    caller = agent = ""
    for role, text in reversed(messages or []):
        if not caller:
            if role == "user":
                caller = text
            continue
        if role == "assistant":
            agent = text
            break
    return agent, caller


def already_read_back(name: str, args: dict[str, Any], messages: Messages, timezone: str) -> bool:
    """The agent's last line named the slot's day and hour, and the caller's answer is a clear yes."""
    if name not in ("book_appointment", "reschedule_appointment"):
        return False
    words = slot_words(args.get("slot_id") or args.get("new_slot_id"), timezone)
    if not words or " at " not in words:
        return False
    agent, caller = _last_exchange(messages)
    if not agent or not caller or not _YES.search(caller):
        return False
    day_part, time_part = words.rsplit(" at ", 1)
    day = day_part.split()[0].lower()                     # "thursday" / "today" / "tomorrow"
    try:
        hour = int(time_part.split(":")[0])
    except ValueError:
        return False
    said = agent.lower()
    hour_said = re.search(rf"\b{hour}\b", said) is not None or re.search(rf"\b{_NUMBER_WORDS.get(hour, '-')}\b",
                                                                          said) is not None
    return hour_said and re.search(rf"\b{re.escape(day)}\b", said) is not None


def check(state: Any, name: str, args: dict[str, Any], messages: Optional[Messages] = None) -> Optional[dict[str, Any]]:
    """None = go ahead and run the tool. Otherwise the `confirm_first` result to give the model instead.
    `messages`: the session's chat history (agent/tools.py); without it, the call's transcript."""
    if name not in CONFIRM_FIRST:
        return None
    pending = getattr(state, "confirm_pending", None)
    if not isinstance(pending, dict):
        return None
    if messages is None:
        messages = [(str(r.get("role")), str(r.get("text") or "")) for r in getattr(state, "transcript", None) or []]
    timezone = getattr(getattr(getattr(state, "profile", None), "tenant", None), "timezone", "") or "UTC"
    fp = fingerprint(name, args)
    turn = sum(1 for role, _ in messages if role == "user")       # caller turns so far, this one included
    held = pending.get(name)
    if held is not None and held[0] == fp and turn > held[1]:
        pending.pop(name, None)                           # read back, and the caller has answered since
        return None
    if (held is None or held[0] != fp) and already_read_back(name, args, messages, timezone):
        pending.pop(name, None)
        return None
    pending[name] = (fp, turn)
    return {
        "status": "confirm_first",
        "success": False,
        "read_back": read_back(name, args, timezone),
        "message": (f"Not done yet. Read these details back to the caller in one short sentence and ask if that's "
                    f"right. When they say yes, call {name} again with exactly the same details."),
    }
