"""
Keypad entry for numbers on phone calls (comparison report item 4).

Speech recognition is weakest exactly where identity checks need it: a date of birth, a mobile number, a
Medicare or NHS number, on a poor line or with a strong accent. After a read-back fails, the agent offers the
keypad ("you can type it on your keypad, then press the hash key") and calls `keypad_entry`, which waits for
the keys and hands the model what was typed, to read back as usual.

    keypad_entry ─► Keypad.collect: open a capture ─► DtmfWatcher sends every key here (so a 0 in a number is a
                    digit, not "press 0 for a person") ─► ends on #, the expected length, a 5 s pause after the
                    last key, 20 s with no key at all, or the caller saying it instead

* clears what was typed. Phone calls only: a browser call has no keypad, so the tool isn't offered there.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Optional

from livekit.agents import RunContext, function_tool

logger = logging.getLogger(__name__)

FIRST_KEY_TIMEOUT_S = 20.0       # from the end of the agent's "you can type it…" to the first key
GAP_TIMEOUT_S = 5.0              # after the last key: they've finished without pressing hash
MAX_DIGITS = 16
EXPECTED = {"date_of_birth": 8, "nhs_number": 10}     # the rest end on # or a pause (Medicare is 10 or 11)
KINDS = ("date_of_birth", "phone_number", "medicare_number", "nhs_number", "other")
_MONTHS = ("January February March April May June July August September October November December").split()


@dataclass
class KeypadCapture:
    """The keys of one entry. Pure state: no LiveKit, no asyncio."""

    expected: Optional[int] = None
    digits: str = ""
    complete: bool = False
    keys: int = 0
    spoken: str = ""                 # set when the caller said it instead of typing
    last_key_at: float = 0.0

    def key(self, key: str, at: float = 0.0) -> None:
        key = (key or "").strip()
        if self.complete or not key:
            return
        self.keys += 1
        self.last_key_at = at
        if key == "#":
            self.complete = True
        elif key == "*":
            self.digits = ""
        elif key.isdigit() and len(self.digits) < MAX_DIGITS:
            self.digits += key
            if self.expected and len(self.digits) >= self.expected:
                self.complete = True


class Keypad:
    """One per phone call. While `collect` runs, DtmfWatcher hands it every key (on_key returns True)."""

    def __init__(self) -> None:
        self.capture: Optional[KeypadCapture] = None
        self._changed = asyncio.Event()

    @property
    def active(self) -> bool:
        return self.capture is not None

    def on_key(self, key: str) -> bool:
        if self.capture is None:
            return False
        self.capture.key(key, asyncio.get_running_loop().time())
        self._changed.set()
        return True

    def heard(self, transcript: str) -> None:
        """The caller spoke while the keypad was open. Before any key, that is their answer."""
        if self.capture is not None and not self.capture.keys and len((transcript or "").split()) >= 2:
            self.capture.spoken = transcript.strip()
            self._changed.set()

    async def collect(self, expected: Optional[int], *, first_timeout: float = FIRST_KEY_TIMEOUT_S,
                      gap_timeout: float = GAP_TIMEOUT_S) -> KeypadCapture:
        loop = asyncio.get_running_loop()
        capture = KeypadCapture(expected=expected)
        self.capture = capture
        started = loop.time()
        try:
            while not capture.complete and not capture.spoken:
                until = (capture.last_key_at + gap_timeout) if capture.keys else (started + first_timeout)
                remaining = until - loop.time()
                if remaining <= 0:
                    break
                self._changed.clear()
                try:
                    await asyncio.wait_for(self._changed.wait(), remaining)
                except asyncio.TimeoutError:
                    pass
            return capture
        finally:
            self.capture = None


def describe(what: str, capture: KeypadCapture) -> str:
    """What the model is told. It always reads the entry back before using it."""
    if capture.spoken:
        return (f"They said it instead of typing: \"{capture.spoken}\". Use that, and read it back to confirm as "
                "usual.")
    digits = capture.digits
    if not digits:
        return ("Nothing was typed. Ask them to say it slowly instead, and read it back to confirm. Don't offer "
                "the keypad again.")
    if what == "date_of_birth":
        if len(digits) == 8:
            try:
                dob = date(int(digits[4:]), int(digits[2:4]), int(digits[:2]))
                return (f"They typed {digits}: date of birth {dob.day} {_MONTHS[dob.month - 1]} {dob.year} "
                        f"(YYYY-MM-DD {dob.isoformat()}). Read the date back to confirm before using it.")
            except ValueError:
                pass
        return (f"They typed {digits}, which isn't a valid day, month and year. Ask them to say their date of "
                "birth instead, and read it back.")
    grouped = " ".join(digits[i:i + 3] for i in range(0, len(digits), 3))
    return (f"They typed {digits}. Read it back in small groups ({grouped}) and get a yes before using it.")


def keypad_tool(state: Any) -> Any:
    """The `keypad_entry` tool for one phone call. `state.keypad` is the call's Keypad (set by DtmfWatcher)."""

    @function_tool()
    async def keypad_entry(context: RunContext, what: str) -> str:
        """Let the caller type a number on their phone keypad. Use it when a number or date of birth didn't come
        through clearly after you read it back, or when they'd rather type it. First tell them they can type it
        on their keypad and press the hash key when done (a date of birth as day, month, year: eight digits,
        like 1 4 0 3 1 9 8 5), then call this. It waits while they type and returns what they typed.

        Args:
            what: One of date_of_birth, phone_number, medicare_number, nhs_number, other.
        """
        keypad: Optional[Keypad] = getattr(state, "keypad", None)
        if keypad is None:
            return "There's no keypad on this call. Ask them to say it slowly instead, and read it back."
        kind = what if what in KINDS else "other"
        await context.wait_for_playout()              # the timer starts once they've heard how
        session = context.session

        def _heard(ev: Any) -> None:
            if getattr(ev, "is_final", False):
                keypad.heard(getattr(ev, "transcript", "") or "")

        session.on("user_input_transcribed", _heard)
        state.tool_running = True                     # no "hmm" while they type (agent/humanize.py)
        try:
            capture = await keypad.collect(EXPECTED.get(kind))
        finally:
            state.tool_running = False
            session.off("user_input_transcribed", _heard)
        state.keypad_entries = getattr(state, "keypad_entries", 0) + 1
        logger.info("Call %s: keypad entry for %s: %s", getattr(state, "call_id", "?"), kind,
                    "spoken instead" if capture.spoken else f"{len(capture.digits)} digit(s)")
        return describe(kind, capture)

    return keypad_entry
