"""
Which machine a voice worker is, and which LiveKit name it may register under (2026-12-04).

LiveKit hands a call to any running worker registered under the name the call asks for, on any machine of the
project. The laptop and the server share one LiveKit project (and copy one .env between them), so they must use
different names: the server registers as `receptionist` / `sales-caller` (what the phone dispatch rule and the
dialer ask for; pinned in deploy/docker-compose.dev-server.yml), the laptop as `receptionist-dev` /
`sales-caller-dev`. On 2026-12-03 a copied .env gave the server the laptop's names: a running laptop worker could
take live calls, and phone calls had no worker at all.

    name_problem(name, app_env)   None if fine, else ("error" | "warning", message)
    worker_host()                 this machine's name for call records (WORKER_HOST, else the hostname)
    count_own_cpus()              tell LiveKit how many CPUs this worker may use (its cpuset), for its load figure
"""

from __future__ import annotations

import os
import socket
from typing import Any, Optional

from config import settings

DEV_SUFFIX = "-dev"


def name_problem(name: str, app_env: str) -> Optional[tuple[str, str]]:
    """A `-dev` name is the laptop's: on staging / production the worker must not register under it, or it would
    share the laptop's calls and miss its own. A laptop (development) name without `-dev` is a warning: that
    machine can be handed live calls."""
    is_dev_name = name.strip().endswith(DEV_SUFFIX)
    if app_env != "development" and is_dev_name:
        return ("error", f"Worker name '{name}' is a laptop name (ends in {DEV_SUFFIX}) but APP_ENV={app_env}. "
                         "Set the server's name (deploy/docker-compose.dev-server.yml pins it; check "
                         "SERVER_AGENT_NAME / SERVER_SALES_AGENT_NAME in deploy/dev-server.env).")
    if app_env == "development" and not is_dev_name:
        return ("warning", f"Worker name '{name}' has no {DEV_SUFFIX} suffix on a development machine: LiveKit can "
                           "hand this machine live calls meant for the server. Use e.g. "
                           f"'{name}{DEV_SUFFIX}' in .env.")
    return None


def check_or_exit(name: str, logger: Any) -> None:
    """At worker start-up: log a warning, or refuse to start (SystemExit) on a laptop name in staging/production,
    so a wrongly named server worker fails loudly instead of quietly missing its calls."""
    problem = name_problem(name, settings.APP_ENV)
    if problem is None:
        return
    level, message = problem
    if level == "error":
        logger.error(message)
        raise SystemExit(message)
    logger.warning(message)


def worker_host() -> str:
    """This machine's name on call records: WORKER_HOST when set (the server's compose sets it), else the
    hostname (a Docker container's id, or the laptop's computer name)."""
    return (settings.WORKER_HOST or "").strip() or socket.gethostname()


def count_own_cpus() -> Optional[int]:
    """LiveKit refuses new calls above LIVEKIT_LOAD_THRESHOLD of CPU load, measured against the cgroup's CPU quota or,
    with none, every CPU of the host. The server pins the voice workers to some of the host's CPUs (`cpuset`, no
    quota), so LiveKit would divide by all 8 and keep taking calls with its own 4 CPUs already full. Set NUM_CPUS
    (LiveKit's override) to the CPUs this process may run on. An explicit NUM_CPUS wins; None where the OS can't say
    (Windows, macOS) or nothing is pinned."""
    if "NUM_CPUS" in os.environ or not hasattr(os, "sched_getaffinity"):
        return None
    own = len(os.sched_getaffinity(0))
    if own >= (os.cpu_count() or own):
        return None
    os.environ["NUM_CPUS"] = str(own)
    return own
