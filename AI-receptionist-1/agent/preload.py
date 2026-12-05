"""
Shared module (2026-12-04): what every receptionist call needs, imported ONCE in LiveKit's forkserver.

On Linux, livekit-agents starts each call (and each spare process) as a fork of a "forkserver" parent that has
already imported every registered plugin. Whatever that parent imported is shared memory: the same RAM, counted
once. Our own code and the libraries below were imported again, privately, inside each call process, so every
call and spare carried its own copy and a new spare took seconds to get ready. agent/forkserver.py registers
this module as a LiveKit plugin, so the parent imports it too: call processes start with all of it in place.

Fork-safety rules: importing this module (and everything in MODULES) must not
- start a thread, create or run an event loop, or open a socket;
- build a client (Motor/PyMongo, Redis, httpx, Anthropic, OpenAI): those are made per process, on first use;
- configure logging or Sentry (agent/worker.py does that in each process);
- touch LiveKit's native runtime (rtc.FfiClient): it starts threads. livekit.plugins.noise_cancellation creates
  an rtc.AudioFilter on import, so it is not listed; agent/worker.prewarm loads it per process (phone calls only);
- load model weights that start threads (Silero's onnxruntime session): prewarm loads those per process.
tests/test_shared_preload.py checks the first, second and fourth in a fresh interpreter.

Never add agent.worker: importing it configures logging and Sentry.
"""

from __future__ import annotations

import importlib
import logging

logger = logging.getLogger(__name__)

MODULES: tuple[str, ...] = (
    # Third-party libraries every call uses
    "numpy", "wave", "httpx", "anthropic", "openai", "motor.motor_asyncio", "pymongo", "redis.asyncio",
    "redis.asyncio.connection", "sentry_sdk", "sentry_sdk.tracing_utils",
    # LiveKit's voice pieces and the plugins of the voice chain (they only register themselves on import)
    "livekit.agents.voice.background_audio", "livekit.agents.voice.generation",
    "livekit.plugins.anthropic", "livekit.plugins.deepgram", "livekit.plugins.speechify", "speechify.audio.client",
    "livekit.plugins.cartesia", "livekit.plugins.openai", "livekit.plugins.silero",
    # Our call path
    "config", "core.languages", "core.voices", "core.phone", "core.dedupe", "core.concurrency", "core.redis",
    "core.sensitive", "core.worker_identity", "core.tenancy", "core.prompts.builder", "core.tools.registry",
    "core.services.scheduling", "core.services.recovery", "core.services.web_demo",
    "core.services.confirmation_calls", "database.mongodb",
    "agent.session_factory", "agent.receptionist", "agent.greeting", "agent.humanize", "agent.language_spot",
    "agent.health", "agent.persistence", "agent.telemetry", "agent.turn_tuning", "agent.profile", "agent.tools",
    "agent.speech", "agent.voice_health", "agent.web_demo", "agent.db", "agent.confirm",
    "agent.turnclock", "agent.hostwatch", "agent.listener_stats", "agent.confirm_first",
)

#: Never preloaded, whatever MODULES says (see the rules above). tests/test_shared_preload.py checks it.
NEVER: tuple[str, ...] = ("agent.worker", "agent.sales_worker", "livekit.plugins.noise_cancellation")


def load(names: tuple[str, ...] = MODULES) -> list[str]:
    """Import `names`; returns the ones that failed (each is imported again later, where it is needed)."""
    failed = []
    for name in names:
        if name in NEVER:
            continue
        try:
            importlib.import_module(name)
        except Exception:
            failed.append(name)
            logger.debug("Shared preload: %s failed", name, exc_info=True)
    return failed


def _pure_setup() -> None:
    """The process-wide setup prewarm did in every call process, done once here: class patches (the voice output,
    the loop monitor's freeze reports, Flux's end-of-turn confidence) and the cached TLS context. All plain objects
    (no threads); prewarm calls them again, which is then instant."""
    from agent.health import install_freeze_hook, install_output_buffer
    from agent.humanize import install_flux_hook
    from agent.session_factory import ssl_context
    from config import settings

    install_output_buffer(settings.VOICE_OUTPUT_BUFFER_MS)
    install_freeze_hook()
    install_flux_hook()
    ssl_context()


FAILED = load()
_pure_setup()
