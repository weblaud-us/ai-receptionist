"""The shared module (agent/preload.py) is imported once in LiveKit's forkserver and inherited by every call
process, so importing it must be fork-safe: no threads, no clients, nothing touching LiveKit's native runtime."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import livekit_agents_importable

if not livekit_agents_importable():
    pytest.skip("livekit-agents can't be imported on this machine", allow_module_level=True)

from livekit.agents import Plugin  # noqa: E402

from agent import forkserver, preload, preload_sales  # noqa: E402
from config import settings  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

# Run in a fresh interpreter, the way the forkserver does: import the shared module, then look at the process.
_PROBE = """
import gc, json, sys, threading
import agent.{module} as shared
from livekit.rtc._ffi_client import FfiClient
import httpx, motor.motor_asyncio, pymongo, redis.asyncio
client_types = (httpx.AsyncClient, httpx.Client, motor.motor_asyncio.AsyncIOMotorClient, pymongo.MongoClient,
                redis.asyncio.Redis)
clients = sorted({{type(o).__name__ for o in gc.get_objects() if isinstance(o, client_types)}})
print(json.dumps({{"threads": [t.name for t in threading.enumerate()], "ffi_started": FfiClient._instance is not None,
                   "clients": clients, "failed": list(shared.FAILED)}}))
"""


def _probe(module: str) -> dict:
    out = subprocess.run([sys.executable, "-c", _PROBE.format(module=module)], cwd=ROOT, capture_output=True,
                         text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("module", ["preload", "preload_sales"])
def test_importing_the_shared_module_is_fork_safe(module):
    seen = _probe(module)
    assert seen["threads"] == ["MainThread"], f"threads started on import: {seen['threads']}"
    assert not seen["ffi_started"], "LiveKit's native runtime started on import (it starts threads)"
    assert not seen["clients"], f"clients built on import: {seen['clients']}"
    assert not seen["failed"], f"modules that failed to import: {seen['failed']}"


def test_never_preloaded():
    for name in preload.NEVER:
        assert name not in preload.MODULES
        assert name not in preload_sales.SALES_MODULES
    assert "agent.worker" in preload.NEVER and "livekit.plugins.noise_cancellation" in preload.NEVER


def test_the_sales_module_adds_the_sales_agent():
    assert "agent.sales" in preload_sales.SALES_MODULES


@pytest.fixture
def clean_plugins():
    before = list(Plugin.registered_plugins)
    yield
    Plugin.registered_plugins[:] = before


def test_register_puts_the_module_in_the_forkserver_once(clean_plugins, monkeypatch):
    monkeypatch.setattr(settings, "LIVEKIT_SHARED_PRELOAD", True)
    assert forkserver.register("agent.preload")
    assert forkserver.register("agent.preload")
    ours = [p for p in Plugin.registered_plugins if p.package == "agent.preload"]
    assert len(ours) == 1 and ours[0].title == forkserver.TITLE


def test_register_can_be_switched_off(clean_plugins, monkeypatch):
    monkeypatch.setattr(settings, "LIVEKIT_SHARED_PRELOAD", False)
    assert not forkserver.register("agent.preload")
    assert not any(p.package == "agent.preload" for p in Plugin.registered_plugins)
