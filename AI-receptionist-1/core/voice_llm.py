"""
How a call asks Claude for a reply (agent/session_factory.py builds the LLM from these; scripts/llm_benchmark.py
uses the same values, so the benchmark measures what a call gets). No LiveKit imports: usable on any machine.
"""

from __future__ import annotations

from config import settings

# Effort for Claude on a call: a receptionist's turns are short, and every second of thinking is silence
# the caller hears. Older models take no `effort` (the API rejects it), so it is only sent from 4.6 on.
CLAUDE_VOICE_EFFORT = "low"
CLAUDE_NO_EFFORT = ("claude-3", "claude-haiku-4", "claude-sonnet-4-5", "claude-sonnet-4-0", "claude-opus-4-0",
                    "claude-opus-4-1")
CLAUDE_MAX_TOKENS = 2048          # thinking counts towards it: room for a short think and a spoken reply
# Models that always think: `thinking: disabled` is a 400 there, so VOICE_LLM_THINKING=off leaves them alone.
CLAUDE_ALWAYS_THINKS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable", "claude-mythos")
THINKING_OFF = {"type": "disabled"}


def thinking_off_for(model: str) -> bool:
    """VOICE_LLM_THINKING=off applies to this model (read per request, so a platform admin change is used at once).
    Claude Haiku 5.5 accepts a disabled thinking at our low effort."""
    return settings.VOICE_LLM_THINKING == "off" and not model.strip().lower().startswith(CLAUDE_ALWAYS_THINKS)


def sends_effort(model: str) -> bool:
    return not model.strip().lower().startswith(CLAUDE_NO_EFFORT)
