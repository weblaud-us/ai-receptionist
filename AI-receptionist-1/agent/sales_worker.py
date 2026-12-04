"""
The sales worker — a second LiveKit worker, only for outbound sales calls (Roadmap Task 4.4).

    python -m agent.sales_worker dev      # local development
    python -m agent.sales_worker start    # production (the `sales-worker` container)

It registers under SALES_AGENT_NAME and is only ever started by an explicit dispatch from the
dialer (core/outbound/dialer.py); it never answers an inbound call. It is a separate process from
the receptionist worker on purpose: a LiveKit worker serves one agent name, and a runaway or
suspended dialer must not be able to take capacity from customers' inbound calls.
"""

from __future__ import annotations

import logging
import math
import os

from config import settings
from core.log import configure_logging, job_process_logging, single_handler_for_livekit
from core.observability import init_sentry

configure_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)
init_sentry("sales-agent")

from livekit.agents import AgentServer, JobProcess, cli  # noqa: E402
from livekit.agents.worker import ServerEnvOption  # noqa: E402
from livekit.plugins import silero  # noqa: E402

from agent import forkserver  # noqa: E402
from agent.sales import sales_caller  # noqa: E402
from core import worker_identity  # noqa: E402
from core.outbound import dialer  # noqa: E402

logger = logging.getLogger("agent.sales_worker")


def prewarm(proc: JobProcess) -> None:
    job_process_logging()                     # each line printed once, here, with its call id
    proc.userdata["vad"] = silero.VAD.load()


server = AgentServer(
    ws_url=settings.LIVEKIT_URL or None,
    api_key=settings.LIVEKIT_API_KEY or None,
    api_secret=settings.LIVEKIT_API_SECRET or None,
    num_idle_processes=settings.SALES_NUM_IDLE_PROCESSES,
    initialize_process_timeout=settings.LIVEKIT_INITIALIZE_PROCESS_TIMEOUT,
    port=settings.LIVEKIT_WORKER_PORT,
    setup_fnc=prewarm,
    drain_timeout=settings.SALES_MAX_CALL_MINUTES * 60 + 60,     # a sales call is capped, so a short drain is enough
    load_threshold=ServerEnvOption(dev_default=math.inf, prod_default=settings.LIVEKIT_LOAD_THRESHOLD),
    job_memory_warn_mb=settings.LIVEKIT_JOB_MEMORY_WARN_MB,
    job_memory_limit_mb=settings.LIVEKIT_JOB_MEMORY_LIMIT_MB,
)
server.rtc_session(sales_caller, agent_name=settings.SALES_AGENT_NAME)


def main() -> None:
    missing = [v for v in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "OPENAI_API_KEY")
               if not getattr(settings, v)]
    if missing:
        raise SystemExit(f"Missing settings for the sales agent: {', '.join(missing)}")
    worker_identity.check_or_exit(settings.SALES_AGENT_NAME, logger)   # the laptop's name never on the server
    problems = dialer.readiness()
    logger.info("Sales agent '%s' on %s (env=%s, dialer %s)", settings.SALES_AGENT_NAME,
                worker_identity.worker_host(), settings.APP_ENV,
                "ready" if not problems else "NOT ready: " + " ".join(problems))
    os.environ.setdefault("LIVEKIT_AGENTS_PRELOAD_LOCAL_INFERENCE", "0")   # see agent/worker._skip_local_models
    worker_identity.count_own_cpus()                                       # LiveKit's load on its own CPUs only
    if forkserver.register("agent.preload_sales"):
        logger.info("Shared module on: call processes start with agent.preload_sales already imported")
    single_handler_for_livekit(settings.LOG_LEVEL)
    cli.run_app(server)


if __name__ == "__main__":
    main()
