"""
What the agent says while a slow tool runs (plan A2.1), so the caller never sits in dead silence
while the practice diary answers.

    async with context.with_filler(source_for(name, state), delay=DELAY_S, max_steps=1):
        result = await run_tool(...)

livekit-agents' RunContext.with_filler only speaks once the session has been idle for DELAY_S
while the tool is still running: a lookup answered from the cache (core/services/pms_cache.py)
finishes first and the caller hears no filler at all. Phrases rotate so one call never hears the
same line twice in a row, and they are English only: a caller speaking another language hears
nothing rather than an English aside.

The lines are short and never start with "Sure": the model's own reply usually does, and "Sure, let
me look… Sure, we've got…" is the kind of echo that gives an AI away. While any tool runs,
`state.tool_running` is set, so agent/humanize.py doesn't add its "hmm" on top.
"""

from __future__ import annotations

import contextlib
import random
import time
from typing import Any, AsyncIterator, Callable, Dict, Optional, Tuple

DELAY_S = 0.7          # past this, silence starts to feel like a dropped line

PHRASES: Dict[str, Tuple[str, ...]] = {
    "check_availability": (
        "Let me have a look.",
        "Okay, one sec, I'll check the diary.",
        "Let's see what we've got.",
    ),
    "book_appointment": (
        "Okay, popping that in now.",
        "Lovely, just booking that in.",
    ),
    "reschedule_appointment": (
        "No problem, moving that now.",
        "Okay, one sec while I change that.",
    ),
    "cancel_appointment": (
        "Okay, cancelling that now.",
        "One sec, I'll sort that out.",
    ),
    "find_my_appointments": (
        "One sec, just pulling that up.",
        "Let me find that.",
    ),
    # Hotel vertical
    "check_room_availability": (
        "Let me see what rooms we've got.",
        "One sec, checking availability.",
    ),
    "create_booking": ("Okay, booking that in now.",),
    # Sales agent (agent/sales.py)
    "check_meeting_slots": (
        "Let me look at the calendar.",
        "One sec, checking what's free.",
    ),
    "book_meeting": (
        "Okay, putting that in the calendar now.",
        "One sec, booking that in.",
    ),
}


def pick(name: str, used: list[str], rng: Optional[random.Random] = None) -> Optional[str]:
    """A phrase for this tool that this call hasn't heard yet; once all have been used, any but the
    last one. None when the tool has no filler."""
    pool = PHRASES.get(name)
    if not pool:
        return None
    r = rng or random
    fresh = [p for p in pool if p not in used]
    if not fresh:
        fresh = [p for p in pool if not used or p != used[-1]] or list(pool)
    choice = r.choice(fresh)
    used.append(choice)
    return choice


def speaks_english(state: Any) -> bool:
    """True while the call is in English: the language it switched to (CallState.language), else the
    practice's own. Checked when a sound or line is about to play, so a switch mid-call takes effect."""
    switched = getattr(state, "language", "")
    if isinstance(switched, str) and switched:
        return switched.lower().startswith("en")
    profile = getattr(state, "profile", None)
    lang = str(getattr(profile, "tts_language", "") or getattr(profile, "language", "") or "en")
    return lang.lower().startswith("en")


def source_for(name: str, state: Any) -> Optional[Callable[[int], Optional[str]]]:
    """The `source` for RunContext.with_filler, or None when this tool shouldn't get a filler."""
    if name not in PHRASES or not speaks_english(state):
        return None
    found = getattr(state, "fillers_used", None)
    used: list[str] = found if isinstance(found, list) else []
    if found is None:
        try:
            state.fillers_used = used
        except AttributeError:
            pass

    def source(step: int) -> Optional[str]:
        phrase = pick(name, used) if speaks_english(state) else None
        if phrase is not None:
            try:              # the waiting sounds (agent/humanize.py) leave a pause after this line
                state.filler_said_at = time.monotonic()
            except AttributeError:
                pass
        return phrase

    return source


@contextlib.asynccontextmanager
async def while_running(context: Any, name: str, state: Any) -> AsyncIterator[None]:
    """Run a tool: marks `state.tool_running` (no pause "hmm" meanwhile) and, for a slow one, lets
    LiveKit speak its filler if the caller would otherwise sit in silence (RunContext.with_filler)."""
    try:
        state.tool_running = True
    except AttributeError:
        pass
    try:
        filler = source_for(name, state)
        with_filler = getattr(context, "with_filler", None)
        if filler is not None and with_filler is not None:
            async with with_filler(filler, delay=DELAY_S, max_steps=1):
                yield
        else:
            yield
    finally:
        try:
            state.tool_running = False
        except AttributeError:
            pass
