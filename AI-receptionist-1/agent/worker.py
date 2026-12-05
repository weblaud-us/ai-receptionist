"""
LiveKit agent worker — one job per call (Roadmap Task 1.4.c, tenant-aware since Phase 2).

    python -m agent.worker dev      # local development
    python -m agent.worker start    # production (the `worker` container)

Phone calls arrive through the SIP trunk + dispatch rule (telephony/), browser calls through a
signed link or the dashboard's test call; both dispatch to LIVEKIT_AGENT_NAME and run the same
agent for whichever tenant owns the dialled number (or is named in the browser token).

What happens per call, in order — nothing slow sits before the greeting:
    connect → caller attributes → tenant + business snapshot (cached 60 s) → session → greeting
    → in the background: caller history, contact bookkeeping, periodic flush, diary prefetch.

Phase 3 (Task 3.6):
- Deploys don't drop calls: on SIGTERM the worker stops taking new calls and waits up to
  LIVEKIT_DRAIN_TIMEOUT seconds for live ones to finish (the container's stop grace period must
  be at least as long).
- Above LIVEKIT_LOAD_THRESHOLD the worker reports itself full, so LiveKit sends the next call to
  another worker; a call process that passes LIVEKIT_JOB_MEMORY_LIMIT_MB is killed on its own.
- Each business has a concurrent-call limit (`tenant.limits.max_concurrent_calls`, counted in
  Redis). A call over the limit is transferred to the staff line or told the lines are busy.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import math
import os
import time
from typing import Any, Optional

from config import settings
from core.log import call_id_var, configure_logging, job_process_logging, set_tenant, single_handler_for_livekit
from core.observability import init_sentry

configure_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)
init_sentry("agent")

from livekit import rtc  # noqa: E402
from livekit.agents import (  # noqa: E402
    AgentServer,
    JobContext,
    JobProcess,
    cli,
    room_io,
)
from livekit.agents.worker import ServerEnvOption  # noqa: E402
from livekit.plugins import silero  # noqa: E402

from agent import humanize, listener_stats, turnclock, voice_health  # noqa: E402
from agent import forkserver, language_spot  # noqa: E402
from agent.db import ensure_db, prewarm_db  # noqa: E402
from agent.health import (  # noqa: E402
    attach_provider_health, attach_stall_counter, install_freeze_hook, install_output_buffer,
)
from agent.persistence import CallRecorder, load_contact, record_contact_call  # noqa: E402
from agent.profile import VoiceProfile, resolve_profile, unassigned_profile  # noqa: E402
from agent.receptionist import (  # noqa: E402
    BusyLineAgent, CallTimeLimit, DtmfWatcher, ReceptionistAgent, ServiceUnavailableAgent, SilenceWatcher,
    UnassignedNumberAgent, hang_up,
)
from agent.session_factory import audio_input, build_session, endpointing, noise_filter, ssl_context  # noqa: E402
from agent.state import CallState  # noqa: E402
from agent.telemetry import attach_telemetry  # noqa: E402
from agent.turn_tuning import attach_turn_tuning  # noqa: E402
from agent import web_demo as web_demo_calls  # noqa: E402
from core import concurrency, languages, worker_identity  # noqa: E402
from core.billing.usage import gate as billing_gate  # noqa: E402
from core.phone import mask_phone  # noqa: E402
from core.services import confirmation_calls  # noqa: E402
from core.services.scheduling import prefetch_availability  # noqa: E402
from core.services.web_demo import DISPATCH_KIND as WEB_DEMO_KIND, is_demo_tenant  # noqa: E402

logger = logging.getLogger("agent.worker")

CONTACT_LOAD_TIMEOUT_S = 5.0     # background; the caller's first reply waits at most HISTORY_WAIT_S of it
TENANT_RESOLVE_TIMEOUT_S = 3.0


def prewarm(proc: JobProcess) -> None:
    """Once per worker process, before any job: load heavy models here, never per call."""
    job_process_logging()                     # each line printed once, here, with its call id
    _export_livekit_credentials()
    proc.userdata["vad"] = silero.VAD.load()
    _preload_call_modules()
    install_output_buffer(settings.VOICE_OUTPUT_BUFFER_MS)
    install_freeze_hook()                     # every loop freeze reaches the call's stall counter
    humanize.install_flux_hook()              # Flux's end-of-turn confidence, for the "mm-hmm"
    ssl_context()                             # the LLM clients' TLS setup: ~0.4 s of CPU, not on a call
    prewarm_db()                              # open the database connection now, not while a caller waits
    # Everything loaded so far lives for the whole process: keep it out of the garbage collector's full
    # passes, which otherwise scan it all mid-call (a stall the caller hears).
    gc.collect()
    gc.freeze()


def _preload_call_modules() -> None:
    """Modules a call would otherwise import mid-call, on its event loop. LiveKit's loop monitor reported
    those imports as audio stalls ("event loop blocked … importing …"); here they cost nothing."""
    import importlib

    # The rest were logged blocking live calls on first use (2026-12-01): the voices, Redis, Sentry tracing
    # and the end-of-call recovery code.
    names = ["numpy", "livekit.agents.voice.background_audio", "agent.humanize", "core.languages",
             "livekit.agents.voice.generation", "livekit.plugins.deepgram", "livekit.plugins.cartesia",
             "livekit.plugins.speechify", "speechify.audio.client",
             "redis.asyncio.connection", "sentry_sdk.tracing_utils", "core.dedupe", "core.services.recovery",
             "agent.language_spot", "wave"]
    if settings.VOICE_NOISE_CANCELLATION:
        names.append("livekit.plugins.noise_cancellation")
    if settings.ANTHROPIC_API_KEY:
        names += ["anthropic", "livekit.plugins.anthropic"]
    for name in names:
        try:
            importlib.import_module(name)
        except Exception:
            logger.debug("Preloading %s failed", name, exc_info=True)


def _export_livekit_credentials() -> None:
    """livekit-agents builds the adaptive interruption detector itself and only reads
    LIVEKIT_API_KEY / LIVEKIT_API_SECRET from the environment. Without them it quietly falls back to
    VAD barge-in, so copy them from settings (which may come from .env, not os.environ)."""
    for name in ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "LIVEKIT_URL"):
        value = getattr(settings, name, "")
        if value:
            os.environ.setdefault(name, value)


server = AgentServer(
    ws_url=settings.LIVEKIT_URL or None,
    api_key=settings.LIVEKIT_API_KEY or None,
    api_secret=settings.LIVEKIT_API_SECRET or None,
    num_idle_processes=settings.LIVEKIT_NUM_IDLE_PROCESSES,
    initialize_process_timeout=settings.LIVEKIT_INITIALIZE_PROCESS_TIMEOUT,
    port=settings.LIVEKIT_WORKER_PORT,
    setup_fnc=prewarm,
    drain_timeout=settings.LIVEKIT_DRAIN_TIMEOUT,
    # `dev` on a laptop never refuses calls; `start` refuses above the threshold.
    load_threshold=ServerEnvOption(dev_default=math.inf, prod_default=settings.LIVEKIT_LOAD_THRESHOLD),
    job_memory_warn_mb=settings.LIVEKIT_JOB_MEMORY_WARN_MB,
    job_memory_limit_mb=settings.LIVEKIT_JOB_MEMORY_LIMIT_MB,
    prometheus_port=settings.LIVEKIT_PROMETHEUS_PORT or None,
)


def _job_metadata(ctx: JobContext) -> dict[str, Any]:
    """Explicit dispatches carry JSON metadata; inbound calls carry none."""
    import json

    try:
        meta = json.loads(ctx.job.metadata or "{}")
    except (ValueError, AttributeError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _caller_attributes(participant: rtc.RemoteParticipant) -> dict[str, Any]:
    attrs = dict(participant.attributes or {})
    is_sip = participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
    if is_sip:
        # ⚠ Confirm attribute names on the first real SIP call (Roadmap Task 1.2.c). Keys only:
        # values carry phone numbers.
        logger.info("SIP participant attributes: %s", sorted(attrs))
    return {
        "is_sip": is_sip,
        "dialed": attrs.get("sip.trunkPhoneNumber") if is_sip else None,
        "caller": attrs.get("sip.phoneNumber") if is_sip else None,
        "sip_call_id": attrs.get("sip.callID"),
        "sip_trunk_id": attrs.get("sip.trunkID"),
        "tenant_id": None if is_sip else attrs.get("tenant_id"),   # browser calls: from the signed token
        "web_demo_lead": None if is_sip else attrs.get("web_demo_lead"),   # landing-page demo (signed too)
    }


async def _resolve(caller: dict[str, Any]) -> Optional[VoiceProfile]:
    try:
        return await asyncio.wait_for(
            resolve_profile(dialed_number=caller["dialed"], tenant_id=caller["tenant_id"]),
            TENANT_RESOLVE_TIMEOUT_S)
    except Exception:
        logger.error("Tenant resolution failed (dialed %s)", mask_phone(caller["dialed"]), exc_info=True)
        return None


def _call_state(ctx: JobContext, caller: dict[str, Any], profile: VoiceProfile) -> CallState:
    state = CallState(
        call_id=ctx.room.name,
        profile=profile,
        channel="phone" if caller["is_sip"] else "browser",
        caller_phone=caller["caller"],
        dialed_number=caller["dialed"],
        sip_call_id=caller["sip_call_id"],
        sip_trunk_id=caller["sip_trunk_id"],
        # Only on a demo practice: a lead id is never attached to a real practice's call.
        web_demo_lead_id=caller.get("web_demo_lead") if is_demo_tenant(profile.business_id) else None,
    )
    # An English-speaking practice listens in for another language for the caller's first turns.
    if language_spot.enabled() and languages.is_english(state.speaking_language):
        state.spotter = language_spot.LanguageSpotter()
    return state


async def _load_history(agent: ReceptionistAgent, state: CallState) -> None:
    try:
        state.contact = await asyncio.wait_for(load_contact(state), CONTACT_LOAD_TIMEOUT_S)
        if state.contact:
            await agent.refresh_instructions()
    except Exception:
        logger.debug("Caller history unavailable", exc_info=True)


async def _start_background_audio(ctx: JobContext, session: Any, state: CallState) -> None:
    """The agent's "hmm" / "mm-hmm" (agent/humanize.py), and the office ambience if the business wants it."""
    ambience = state.profile.tenant.agent.ambience or settings.VOICE_AMBIENT_SOUND
    await humanize.start(ctx.room, session, state, ambience=ambience)


def _alert_unassigned(caller: dict[str, Any], room: str) -> None:
    logger.warning("Call %s to an unassigned number %s", room, mask_phone(caller["dialed"]) or "(browser)")
    try:
        import sentry_sdk

        sentry_sdk.capture_message("Call to unassigned number", level="warning")
    except Exception:
        pass


async def _line_free(state: CallState) -> bool:
    """Count this call against the business's concurrent-call limit. False = already at the limit."""
    tenant = state.profile.tenant
    if tenant.is_legacy:                      # the pre-Phase-2 .env hotel has no plan limits
        return True
    ttl = tenant.agent.max_call_minutes * 60 + 300      # a crashed call frees its slot after this
    return await concurrency.acquire(tenant.id, state.call_id, tenant.limits.max_concurrent_calls, ttl)


async def _run_busy_line(ctx: JobContext, state: CallState) -> None:
    logger.warning("Call %s refused: %s is at its limit of %d concurrent calls", state.call_id,
                   state.profile.business_id, state.profile.tenant.limits.max_concurrent_calls)
    session = build_session(ctx.proc.userdata, state)
    recorder = CallRecorder(state)
    ctx.add_shutdown_callback(recorder.finish)
    await session.start(agent=BusyLineAgent(state), room=ctx.room,
                        room_options=room_io.RoomOptions(delete_room_on_close=True), record=False)


async def _run_unavailable(ctx: JobContext, state: CallState, gate: str) -> None:
    logger.info("Call %s for %s answered as unavailable (%s)", state.call_id, state.profile.business_id, gate)
    session = build_session(ctx.proc.userdata, state)
    recorder = CallRecorder(state)
    ctx.add_shutdown_callback(recorder.finish)
    await session.start(agent=ServiceUnavailableAgent(state, gate), room=ctx.room,
                        room_options=room_io.RoomOptions(delete_room_on_close=True), record=False)


_noise_filter = noise_filter          # moved to agent/session_factory.py (the sales agent uses it too)


def _tag_sentry(state: CallState) -> None:
    set_tenant(state.profile.business_id)                 # every log line of this call
    try:
        import sentry_sdk

        sentry_sdk.set_tag("tenant_id", state.profile.business_id)     # ids only, never PII
        sentry_sdk.set_tag("call_id", state.call_id)
    except Exception:
        pass


@server.rtc_session(agent_name=settings.LIVEKIT_AGENT_NAME)
async def entrypoint(ctx: JobContext) -> None:
    job_started = time.monotonic()
    call_id_var.set(ctx.room.name)
    meta = _job_metadata(ctx)
    if meta.get("kind") == WEB_DEMO_KIND:     # the landing demo: sent in before the visitor arrives
        await _run_web_demo(ctx, meta, job_started)
        return
    await ctx.connect()                       # no database work before this line
    connected_at = time.monotonic()
    if meta.get("kind") == confirmation_calls.KIND:    # plan 2.5: an outbound confirmation call, not a caller
        await ensure_db()
        from agent.confirm import run_confirmation

        await run_confirmation(ctx, meta)
        return
    db_ready = asyncio.create_task(ensure_db())
    participant = await ctx.wait_for_participant()
    joined_at = time.monotonic()
    caller = _caller_attributes(participant)
    await db_ready                            # the client is lazy; this is near-instant
    db_at = time.monotonic()
    profile = await _resolve(caller)

    if profile is None:                       # unknown number: neutral message, hang up, alert
        _alert_unassigned(caller, ctx.room.name)
        state = _call_state(ctx, caller, unassigned_profile())
        session = build_session(ctx.proc.userdata, state)
        recorder = CallRecorder(state)
        ctx.add_shutdown_callback(recorder.finish)
        await session.start(agent=UnassignedNumberAgent(state), room=ctx.room,
                            room_options=room_io.RoomOptions(delete_room_on_close=True), record=False)
        return

    state = _call_state(ctx, caller, profile)
    _start_timeline(state, job_started, connected=connected_at, joined=joined_at, db=db_at)
    await _run_receptionist(ctx, state, profile)


async def _run_web_demo(ctx: JobContext, meta: dict[str, Any], job_started: float) -> None:
    """The landing demo (core/services/web_demo.py): /start sends the agent in as the visitor's browser starts
    connecting, so connecting, the practice and the session are done by the time the visitor arrives. Everything
    about the visitor comes from the dispatch metadata, which only the API can create (it holds the LiveKit secret):
    the practice, their lead, the identity in their token (the session links to that participant only) and whether
    their browser already played the greeting."""
    identity = str(meta.get("identity") or "")
    caller = {"is_sip": False, "dialed": None, "caller": None, "sip_call_id": None, "sip_trunk_id": None,
              "tenant_id": meta.get("tenant_id"), "web_demo_lead": meta.get("lead_id")}
    marks: dict[str, float] = {}

    async def connect() -> None:
        await ctx.connect()
        marks["connected"] = time.monotonic()

    async def practice() -> Optional[VoiceProfile]:
        await ensure_db()
        marks["db"] = time.monotonic()
        return await _resolve(caller)

    _, profile = await asyncio.gather(connect(), practice())
    if profile is None or not is_demo_tenant(profile.business_id) or not identity:
        logger.error("Web demo %s can't start (practice %s)", ctx.room.name, caller["tenant_id"])
        await hang_up("web_demo_unavailable")
        return
    state = _call_state(ctx, caller, profile)
    _start_timeline(state, job_started, **marks)
    visitor = asyncio.ensure_future(_wait_for_visitor(ctx, identity, state))
    await _run_receptionist(ctx, state, profile, identity=identity, browser_greeting=bool(meta.get("greeted")),
                            visitor=visitor)


async def _wait_for_visitor(ctx: JobContext, identity: str, state: CallState) -> bool:
    """The landing demo's visitor joined within WEB_DEMO_JOIN_TIMEOUT_S (False: they closed the page, or their
    connection failed)."""
    try:
        await asyncio.wait_for(ctx.wait_for_participant(identity=identity), settings.WEB_DEMO_JOIN_TIMEOUT_S)
    except asyncio.TimeoutError:
        return False
    state.mark("joined")
    return True


def _start_timeline(state: CallState, job_started: float, **steps: float) -> None:
    """Steps that happened before the call's state existed, in ms from the job's arrival (CallState.mark)."""
    state.job_started_monotonic = job_started
    for step, at in steps.items():
        state.start_timeline_ms[step] = int((at - job_started) * 1000)
    state.mark("profile")


async def _run_receptionist(ctx: JobContext, state: CallState, profile: VoiceProfile, *, identity: str = "",
                            browser_greeting: bool = False, visitor: Optional[asyncio.Future[bool]] = None) -> None:
    """The receptionist call, once the practice is known. `visitor` (the landing demo): the browser visitor isn't
    in the room yet. The session starts anyway (a greeting it says waits for the visitor to hear it); the demo's
    time cap and silence handling start when they join, and a visitor who never joins ends the call."""
    _tag_sentry(state)
    gate = billing_gate(profile.tenant)
    if gate != "ok":                          # Phase 5: suspended or over a hard cap — never silence
        await _run_unavailable(ctx, state, gate)
        return
    if not await _line_free(state):
        await _run_busy_line(ctx, state)
        return
    logger.info("Call %s started for %s (%s, caller %s)", state.call_id, profile.business_id, state.channel,
                mask_phone(state.caller_phone) or "unknown")

    await voice_health.load()                 # a voice out of credits is skipped: one voice per call
    session = build_session(ctx.proc.userdata, state)  # providers pre-warm when the agent starts

    turnclock.install()                       # where each reply's time goes (agent/turnclock.py)
    attach_telemetry(session, state)
    if state.channel == "browser":            # what the caller's browser actually played (landing demo)
        listener_stats.attach(ctx.room, state)
    # Longer pauses while digits are read out; afterwards the window of the language the call is in now.
    attach_turn_tuning(session, lambda: endpointing(profile, state.language or None))
    attach_provider_health(session, state)
    stop_counting_stalls = attach_stall_counter(state, settings.VOICE_STALL_WARN_MS)
    recorder = CallRecorder(state)
    recorder.attach(session)
    if visitor is None:
        SilenceWatcher(session, state)
    if state.channel == "phone":
        DtmfWatcher(ctx.room, session, state)      # "press 0 for a person" (Phase 6)
    agent = ReceptionistAgent(state)
    agent.browser_greeting = browser_greeting      # the landing demo's browser played it already
    # Look the caller up now, while the session starts and the greeting plays; their first reply
    # waits briefly for it (ReceptionistAgent.on_user_turn_completed).
    agent.history_task = asyncio.create_task(_load_history(agent, state))

    demo_timers: list[asyncio.TimerHandle] = []
    time_limit: list[CallTimeLimit] = []

    async def _on_shutdown(reason: str) -> None:
        for handle in demo_timers:
            handle.cancel()
        for limit in time_limit:
            limit.cancel()
        if visitor is not None and not visitor.done():
            visitor.cancel()
        stop_counting_stalls()
        await concurrency.release(profile.business_id, state.call_id)
        await recorder.finish(reason)
        turnclock.uninstall()
    ctx.add_shutdown_callback(_on_shutdown)

    room_options = room_io.RoomOptions(
        audio_input=audio_input(state.channel),   # noise filter; browser calls skip LiveKit's gain control
        delete_room_on_close=True,            # caller hangs up → room (and job) closes
    )
    if identity:
        room_options.participant_identity = identity   # the landing demo: only the visitor named in the dispatch
    await session.start(
        agent=agent,
        room=ctx.room,
        room_options=room_options,
        # Never recorded (owner, 2026-11-23). Left unset, livekit-agents follows LiveKit Cloud's project
        # switch and uploads the call's audio, transcript and logs when it is on.
        record=False,
    )
    state.mark("session")

    recorder.start()
    if visitor is not None:                         # the landing demo: its clock starts when the visitor arrives
        asyncio.create_task(_when_visitor_joins(visitor, session, state, demo_timers))
    elif state.web_demo_lead_id:                   # landing-page demo joined on its own: a hard cap, wrap-up line
        demo_timers.extend(web_demo_calls.start_timers(session, settings.WEB_DEMO_MAX_SECONDS))
    else:                                          # the practice's max_call_minutes, wrap-up a minute before
        time_limit.append(CallTimeLimit(session, state, profile.tenant.agent.max_call_minutes * 60))
    # While the greeting plays (or the demo's visitor is still connecting): fetch this week's diary so "when can
    # I come in?" doesn't wait on the PMS.
    asyncio.create_task(prefetch_availability(state.tool_context().repos(), profile.tenant))
    asyncio.create_task(record_contact_call(state))
    asyncio.create_task(_start_background_audio(ctx, session, state))


async def _when_visitor_joins(visitor: asyncio.Future[bool], session: Any, state: CallState,
                              demo_timers: list[asyncio.TimerHandle]) -> None:
    if not await visitor:
        logger.info("Web demo %s: the visitor never joined; closing the room", state.call_id)
        state.set_outcome("visitor_never_joined", override=True)   # kept (the shutdown sets ended_reason)
        state.web_demo_lead_id = None              # nothing to add to their lead: there was no call
        await hang_up("visitor_never_joined")
        return
    demo_timers.extend(web_demo_calls.start_timers(session, settings.WEB_DEMO_MAX_SECONDS))
    SilenceWatcher(session, state)


def main() -> None:
    missing = [v for v in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "OPENAI_API_KEY")
               if not getattr(settings, v)]
    if missing:
        raise SystemExit(f"Missing settings for the voice agent: {', '.join(missing)}")
    worker_identity.check_or_exit(settings.LIVEKIT_AGENT_NAME, logger)   # the laptop's name never on the server
    _export_livekit_credentials()           # job processes inherit it (prewarm sets it again per process)
    logger.info("Voice agent '%s' on %s (env=%s, telephony=%s, LLM %s%s, STT %s, TTS %s, drain %ss, redis %s)",
                settings.LIVEKIT_AGENT_NAME, worker_identity.worker_host(), settings.APP_ENV,
                settings.telephony_provider, settings.VOICE_LLM_MODEL,
                f" → {settings.VOICE_LLM_FALLBACK_MODEL}" if settings.VOICE_LLM_FALLBACK_MODEL else "",
                settings.VOICE_STT_PROVIDER, settings.VOICE_TTS_PROVIDER, settings.LIVEKIT_DRAIN_TIMEOUT,
                "on" if settings.redis_enabled else "off (no per-business call limit)")
    _skip_local_models()
    if (cpus := worker_identity.count_own_cpus()) is not None:
        logger.info("Load counted on this worker's %d CPUs (its cpuset), not the whole host", cpus)
    if forkserver.register("agent.preload"):
        logger.info("Shared module on: call processes start with agent.preload already imported")
    single_handler_for_livekit(settings.LOG_LEVEL)
    cli.run_app(server)


def _skip_local_models() -> None:
    """LiveKit preloads its local voice-activity and turn models (the turn weights are ~244 MB) unless told not to.
    We use Silero for voice activity, Flux decides English turns, and other languages use LiveKit's cloud turn model
    without a local fallback (session_factory.turn_detection), so neither is needed. An explicit
    LIVEKIT_AGENTS_PRELOAD_LOCAL_INFERENCE in the environment still wins."""
    os.environ.setdefault("LIVEKIT_AGENTS_PRELOAD_LOCAL_INFERENCE", "0")


if __name__ == "__main__":
    main()
