"""Worker names and machine (core/worker_identity.py): the server never registers under the laptop's *-dev name,
and every call record says which machine took the call."""

from __future__ import annotations

import logging
import socket

import pytest

from agent.persistence import call_document
from agent.profile import load_profile
from agent.state import CallState
from config import settings
from core import worker_identity


@pytest.mark.parametrize("name,env,expected", [
    ("receptionist", "staging", None),
    ("receptionist", "production", None),
    ("sales-caller", "staging", None),
    ("receptionist-dev", "staging", "error"),
    ("sales-caller-dev", "production", "error"),
    ("receptionist-dev", "development", None),
    ("receptionist", "development", "warning"),
])
def test_name_problem(name, env, expected):
    problem = worker_identity.name_problem(name, env)
    assert (problem[0] if problem else None) == expected


def test_a_laptop_name_stops_a_server_worker(monkeypatch, caplog):
    monkeypatch.setattr(settings, "APP_ENV", "staging")
    log = logging.getLogger("test.worker")
    with pytest.raises(SystemExit):
        worker_identity.check_or_exit("receptionist-dev", log)
    worker_identity.check_or_exit("receptionist", log)      # the server's own name: fine


def test_a_laptop_without_dev_name_only_warns(monkeypatch, caplog):
    monkeypatch.setattr(settings, "APP_ENV", "development")
    with caplog.at_level(logging.WARNING):
        worker_identity.check_or_exit("receptionist", logging.getLogger("test.worker"))
    assert "live calls" in caplog.text


def test_worker_host(monkeypatch):
    monkeypatch.setattr(settings, "WORKER_HOST", "dev-server")
    assert worker_identity.worker_host() == "dev-server"
    monkeypatch.setattr(settings, "WORKER_HOST", "")
    assert worker_identity.worker_host() == socket.gethostname()


def test_call_records_say_which_machine_took_the_call(monkeypatch):
    monkeypatch.setattr(settings, "WORKER_HOST", "dev-server")
    state = CallState(call_id="call-host", profile=load_profile())
    doc = call_document(state, final=False)
    assert doc["worker_host"] == "dev-server"
    assert doc["worker_env"] == settings.APP_ENV


# ── LiveKit's load figure counts only the worker's own CPUs ───────────────────

def test_a_pinned_worker_tells_livekit_its_own_cpu_count(monkeypatch):
    monkeypatch.setenv("NUM_CPUS", "0")
    monkeypatch.delenv("NUM_CPUS")          # recorded, so whatever the test sets is removed afterwards
    monkeypatch.setattr(worker_identity.os, "sched_getaffinity", lambda pid: {4, 5, 6, 7}, raising=False)
    monkeypatch.setattr(worker_identity.os, "cpu_count", lambda: 8)
    assert worker_identity.count_own_cpus() == 4
    assert worker_identity.os.environ["NUM_CPUS"] == "4"


def test_an_unpinned_worker_or_an_explicit_count_is_left_alone(monkeypatch):
    monkeypatch.setenv("NUM_CPUS", "0")
    monkeypatch.delenv("NUM_CPUS")          # recorded, so whatever the test sets is removed afterwards
    monkeypatch.setattr(worker_identity.os, "sched_getaffinity", lambda pid: set(range(8)), raising=False)
    monkeypatch.setattr(worker_identity.os, "cpu_count", lambda: 8)
    assert worker_identity.count_own_cpus() is None and "NUM_CPUS" not in worker_identity.os.environ
    monkeypatch.setenv("NUM_CPUS", "3")
    monkeypatch.setattr(worker_identity.os, "sched_getaffinity", lambda pid: {0, 1}, raising=False)
    assert worker_identity.count_own_cpus() is None and worker_identity.os.environ["NUM_CPUS"] == "3"
