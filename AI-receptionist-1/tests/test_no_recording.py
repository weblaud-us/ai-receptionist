"""Calls are never recorded (owner, 2026-11-23). livekit-agents 1.8 records a session (audio, transcript, traces,
logs, uploaded to LiveKit Cloud) whenever the project's switch is on and `record` isn't passed, so every
`session.start(...)` in the code must say `record=False`."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCANNED = ("agent", "core", "scripts", "voice")


def _session_starts() -> list[tuple[str, int, ast.Call]]:
    found = []
    for folder in SCANNED:
        for path in (ROOT / folder).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "start"
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "session"):
                    found.append((str(path.relative_to(ROOT)), node.lineno, node))
    return found


def test_there_are_session_starts_to_check():
    assert len(_session_starts()) >= 8          # worker (4), confirmation call, sales (2), simulator


def test_every_session_start_turns_recording_off():
    missing = []
    for where, line, call in _session_starts():
        record = next((k.value for k in call.keywords if k.arg == "record"), None)
        if not (isinstance(record, ast.Constant) and record.value is False):
            missing.append(f"{where}:{line}")
    assert not missing, f"session.start without record=False: {missing}"
