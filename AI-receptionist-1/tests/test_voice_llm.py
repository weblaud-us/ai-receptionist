"""How a call asks Claude for a reply (core/voice_llm.py): effort only where the model takes it, and thinking off
only where VOICE_LLM_THINKING=off and the model allows it (2026-12-04)."""

from __future__ import annotations

import pytest

from config import settings
from core import voice_llm


@pytest.mark.parametrize("model,off", [
    ("claude-haiku-5-5", True),
    ("claude-haiku-4-5", True),
    ("claude-sonnet-5", True),
    ("claude-opus-5-5", False),          # always thinks: a disabled thinking is a 400
    ("claude-sonnet-5-5", False),
    ("claude-fable-5-2", False),
])
def test_thinking_off_only_where_the_model_allows_it(monkeypatch, model, off):
    monkeypatch.setattr(settings, "VOICE_LLM_THINKING", "off")
    assert voice_llm.thinking_off_for(model) is off
    monkeypatch.setattr(settings, "VOICE_LLM_THINKING", "model_default")
    assert voice_llm.thinking_off_for(model) is False


def test_effort_is_sent_from_the_4_6_models_on():
    assert voice_llm.sends_effort("claude-haiku-5-5")
    assert not voice_llm.sends_effort("claude-haiku-4-5")
    assert not voice_llm.sends_effort("claude-sonnet-4-5")
