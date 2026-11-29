"""
Build the AgentSession for one call (Roadmap Tasks 1.3 and 1.4.b).

    STT  Deepgram Nova-3 streaming         (fallback: OpenAI gpt-4o-mini-transcribe)
    LLM  VOICE_LLM_MODEL, streamed, tools   (OpenAI; one warm client per process;
                                             fallback: VOICE_LLM_FALLBACK_MODEL on Anthropic)
    TTS  VOICE_TTS_PROVIDER, then VOICE_TTS_FALLBACKS (default Cartesia, then Deepgram Aura)
    Turn LiveKit turn detector + Silero VAD (VAD loaded once per process in prewarm)

Phase 3 (Task 3.5): each of STT, LLM and TTS is a LiveKit FallbackAdapter when a second provider
is configured, so a provider's bad hour does not take calls down. A fallback is only built when
its key is set; with one provider the plain plugin is used. agent/health.py records every switch.

Every provider is a LiveKit plugin, so swapping one is a one-line change here. API keys are
passed explicitly from settings — the worker never depends on .env being in os.environ.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

import openai as openai_sdk
from livekit.agents import NOT_GIVEN, AgentSession, inference
from livekit.agents import llm as lk_llm
from livekit.agents import stt as lk_stt
from livekit.agents import tts as lk_tts
from livekit.plugins import cartesia, deepgram, elevenlabs
from livekit.plugins import openai as lk_openai

from agent.profile import VoiceProfile
from agent.state import CallState
from config import settings
from core.voices import is_flux_tts, voice_for

logger = logging.getLogger(__name__)

MAX_TOOL_STEPS = 4
LLM_ATTEMPT_TIMEOUT_S = 6.0      # no first token by then → next LLM
STT_ATTEMPT_TIMEOUT_S = 8.0

# One OpenAI client per worker process, bound to the loop it was created in. Reusing it keeps
# the HTTP/TLS connection to the LLM warm between calls (Task 1.4.d). Within a call, LiveKit
# pre-warms STT, LLM and TTS itself when the agent starts.
_openai_client: Optional[openai_sdk.AsyncClient] = None
_openai_loop: Optional[asyncio.AbstractEventLoop] = None


def openai_client() -> openai_sdk.AsyncClient:
    global _openai_client, _openai_loop
    loop = asyncio.get_running_loop()
    if _openai_client is None or _openai_loop is not loop:
        # connect 2 s / total 15 s: a hung provider must fail fast enough for the fallback to matter
        _openai_client = openai_sdk.AsyncClient(
            api_key=settings.OPENAI_API_KEY, max_retries=0,
            timeout=openai_sdk.Timeout(15.0, connect=2.0))
        _openai_loop = loop
    return _openai_client


def _openai_stt(p: VoiceProfile) -> Any:
    return lk_openai.STT(model="gpt-4o-mini-transcribe", language=p.tts_language,
                         api_key=settings.OPENAI_API_KEY)


def build_stt(p: VoiceProfile, vad: Any = None) -> Any:
    """Deepgram streaming, with OpenAI speech-to-text behind it (needs the VAD to chunk audio)."""
    if settings.VOICE_STT_PROVIDER == "deepgram":
        if settings.DEEPGRAM_API_KEY:
            kwargs: dict[str, Any] = {
                "model": settings.VOICE_STT_MODEL,
                "language": p.stt_language,
                "api_key": settings.DEEPGRAM_API_KEY,
                "interim_results": True,
                "filler_words": True,       # helps the turn detector
                "mip_opt_out": settings.DEEPGRAM_MIP_OPT_OUT,   # no training on callers' audio
            }
            if settings.VOICE_STT_MODEL.startswith("nova-3") and p.keyterms:
                kwargs["keyterm"] = list(p.keyterms)  # business/agent names STT should expect
            primary = deepgram.STT(**kwargs)
            if settings.VOICE_STT_FALLBACK and settings.OPENAI_API_KEY and vad is not None:
                return lk_stt.FallbackAdapter([primary, _openai_stt(p)], vad=vad,
                                              attempt_timeout=STT_ATTEMPT_TIMEOUT_S)
            return primary
        logger.warning("VOICE_STT_PROVIDER=deepgram but DEEPGRAM_API_KEY is empty — using OpenAI STT (slower)")
    return _openai_stt(p)


def _own_voice(p: VoiceProfile, provider: str) -> str:
    """The voice for `provider`: the business's own pick when made for it, else its country's default."""
    agent = p.tenant.agent
    return voice_for(provider, p.voice_provider, agent.voice_id, p.tenant.country)


def _elevenlabs_settings() -> Any:
    """Optional stability / speed from .env; unset = the voice's own settings."""
    if not (settings.ELEVENLABS_STABILITY or settings.ELEVENLABS_SPEED):
        return NOT_GIVEN
    kwargs: dict[str, Any] = {"stability": settings.ELEVENLABS_STABILITY or 0.5, "similarity_boost": 0.75}
    if settings.ELEVENLABS_SPEED:
        kwargs["speed"] = settings.ELEVENLABS_SPEED
    return elevenlabs.VoiceSettings(**kwargs)


def _tts_for(provider: str, p: VoiceProfile) -> Optional[Any]:
    if not settings.tts_available(provider):
        return None
    if provider == "elevenlabs":
        return elevenlabs.TTS(
            voice_id=_own_voice(p, "elevenlabs") or elevenlabs.DEFAULT_VOICE_ID,
            model=settings.ELEVENLABS_TTS_MODEL,
            encoding=settings.ELEVENLABS_ENCODING,  # type: ignore[arg-type]
            voice_settings=_elevenlabs_settings(),
            api_key=settings.ELEVENLABS_API_KEY,
            language=p.tts_language,
            apply_text_normalization="auto",
            enable_logging=not settings.ELEVENLABS_ZDR_ENABLED,   # zero-retention mode (enterprise)
        )
    if provider == "cartesia":
        kwargs: dict[str, Any] = {"api_key": settings.CARTESIA_API_KEY, "model": settings.CARTESIA_MODEL,
                                  "language": p.tts_language}
        if voice := _own_voice(p, "cartesia"):
            kwargs["voice"] = voice
        if settings.CARTESIA_SPEED:
            kwargs["speed"] = settings.CARTESIA_SPEED
        return cartesia.TTS(**kwargs)
    if provider == "deepgram":     # same key as the streaming STT. The voice is the model name.
        model = aura_model(p)
        if is_flux_tts(model):     # Flux TTS: /v2/speak, streamed over WebSocket
            return deepgram.TTSv2(model=model, api_key=settings.DEEPGRAM_API_KEY,
                                  mip_opt_out=settings.DEEPGRAM_MIP_OPT_OUT)
        return deepgram.TTS(model=model, api_key=settings.DEEPGRAM_API_KEY, mip_opt_out=settings.DEEPGRAM_MIP_OPT_OUT)
    if provider == "kokoro":       # local Kokoro-82M behind Kokoro-FastAPI's OpenAI-compatible endpoint
        return lk_openai.TTS(model=settings.KOKORO_MODEL, voice=settings.KOKORO_VOICE,
                             base_url=settings.KOKORO_BASE_URL, api_key="not-needed")
    if provider == "openai":
        return lk_openai.TTS(model=settings.OPENAI_TTS_MODEL, voice=settings.OPENAI_TTS_VOICE,
                             api_key=settings.OPENAI_API_KEY)
    return None


def aura_model(p: VoiceProfile) -> str:
    """The business's own Deepgram voice (Flux or Aura) when it picked Deepgram, else the country's /
    platform default (DEEPGRAM_TTS_MODEL[_AU / _GB]). An id chosen for another provider never reaches Deepgram."""
    return _own_voice(p, "deepgram")


def tts_chain(p: VoiceProfile) -> list[str]:
    """Usable voice providers for this business, best first."""
    primary = p.voice_provider if not p.tenant.is_legacy else settings.VOICE_TTS_PROVIDER
    return [name for name in settings.tts_order(primary) if settings.tts_available(name)]


def spoken_voice(p: VoiceProfile) -> str:
    """The engine that speaks first and its voice, as "provider:voice". It is the greeting cache key,
    so a new platform default (ELEVENLABS_VOICE_ID_AU…) re-renders greetings instead of replaying the old."""
    chain = tts_chain(p)
    if not chain:
        return ""
    fixed = {"kokoro": settings.KOKORO_VOICE, "openai": settings.OPENAI_TTS_VOICE}
    return f"{chain[0]}:{fixed.get(chain[0]) or _own_voice(p, chain[0])}"


class _StickyChunkedStream(lk_tts.FallbackChunkedStream):
    def _try_recovery(self, tts: Any) -> None:     # the failed voice is not probed, so it doesn't come back
        return None


class _StickySynthesizeStream(lk_tts.FallbackSynthesizeStream):
    def _try_recovery(self, tts: Any) -> None:
        return None


class StickyFallbackAdapter(lk_tts.FallbackAdapter):
    """LiveKit's TTS fallback, minus mid-call recovery: once the backup voice takes over, it keeps the call.
    Stock FallbackAdapter probes the failed voice and switches back as soon as it answers, so a caller could
    hear one voice, then another, then the first again: the clearest giveaway there is. Each call builds its
    own adapter, so "never recover" means for the rest of this call; the next call starts on the main voice.
    (If every voice fails, all are retried, main voice first, as before.)"""

    def synthesize(self, text: str, *, conn_options: Any = lk_tts.fallback_adapter.DEFAULT_FALLBACK_API_CONNECT_OPTIONS
                   ) -> Any:
        return _StickyChunkedStream(tts=self, input_text=text, conn_options=conn_options)

    def stream(self, *, conn_options: Any = lk_tts.fallback_adapter.DEFAULT_FALLBACK_API_CONNECT_OPTIONS) -> Any:
        return _StickySynthesizeStream(tts=self, conn_options=conn_options)


def primary_tts(p: VoiceProfile) -> Optional[Any]:
    """A fresh instance of the voice that speaks first, without its fallbacks. Short clips rendered with
    it (agent/humanize.py) are always in the call's own voice; if it is down, there's simply no clip,
    never one cached in the backup voice under the main voice's name."""
    for name in tts_chain(p):
        engine = _tts_for(name, p)
        if engine is not None:
            return engine
    return None


def build_tts(p: VoiceProfile) -> Any:
    """Voices in the order set by .env (VOICE_TTS_PROVIDER, then VOICE_TTS_FALLBACKS); a business's own
    voice setting goes first. A voice with no key / URL is skipped; if one fails mid-call, LiveKit
    switches to the next."""
    order = tts_chain(p)
    engines = [e for e in (_tts_for(name, p) for name in order) if e is not None]
    if not engines:
        raise RuntimeError("No voice configured: set DEEPGRAM_API_KEY, KOKORO_BASE_URL, CARTESIA_API_KEY, "
                           "ELEVENLABS_API_KEY or OPENAI_API_KEY")
    logger.info("Voice order: %s", " → ".join(order))
    return engines[0] if len(engines) == 1 else StickyFallbackAdapter(engines)


def _fallback_llm() -> Optional[Any]:
    """A second LLM on a different provider, so an OpenAI outage is survivable. None = not configured."""
    if not (settings.ANTHROPIC_API_KEY and settings.VOICE_LLM_FALLBACK_MODEL):
        return None
    from livekit.plugins import anthropic   # lazy: only deployments with the key load the plugin

    return anthropic.LLM(
        model=settings.VOICE_LLM_FALLBACK_MODEL,
        api_key=settings.ANTHROPIC_API_KEY,
        temperature=settings.VOICE_LLM_TEMPERATURE,
        parallel_tool_calls=True,
        caching="ephemeral",
        max_retries=0,
    )


def build_llm(p: VoiceProfile) -> Any:
    primary = lk_openai.LLM(
        model=p.llm_model,
        client=openai_client(),
        temperature=settings.VOICE_LLM_TEMPERATURE,
        parallel_tool_calls=True,
        prompt_cache_key=f"voice-{p.business_id}",   # same static prefix → cache hits across calls
        store=settings.OPENAI_STORE,                  # health data: never kept for OpenAI evals/distillation
    )
    fallback = _fallback_llm()
    if fallback is None:
        return primary
    # No retry on the failed LLM (the caller is waiting): go straight to the next one.
    return lk_llm.FallbackAdapter([primary, fallback], attempt_timeout=LLM_ATTEMPT_TIMEOUT_S)


def endpointing(p: Optional[VoiceProfile] = None) -> dict[str, Any]:
    """The tenant's normal pause before replying (agent/turn_tuning.py lengthens it for digits)."""
    ep = p.tenant.agent.endpointing if p else None
    return {
        "mode": "dynamic",
        "min_delay": ep.min_delay if ep else settings.VOICE_ENDPOINTING_MIN_DELAY,
        "max_delay": ep.max_delay if ep else settings.VOICE_ENDPOINTING_MAX_DELAY,
    }


def turn_detector_version() -> str:
    """The cloud model needs the LiveKit key pair (an explicit version raises without it, where
    "auto" would quietly fall back), so without keys use the local model."""
    if settings.VOICE_TURN_DETECTOR == "v1" and not (settings.LIVEKIT_API_KEY and settings.LIVEKIT_API_SECRET):
        return "v1-mini"
    return settings.VOICE_TURN_DETECTOR


def interruption_mode() -> str:
    """The adaptive barge-in model (stops for "wait", talks through "mm-hmm") runs on LiveKit's
    inference service and needs the key pair. Without it, say so once and use plain VAD barge-in
    rather than let LiveKit drop the setting quietly. LiveKit also falls back to VAD by itself if
    the detector fails mid-call."""
    mode = settings.VOICE_INTERRUPT_MODE
    if mode == "adaptive" and not (settings.LIVEKIT_API_KEY and settings.LIVEKIT_API_SECRET):
        global _warned_interrupt
        if not _warned_interrupt:
            logger.warning("VOICE_INTERRUPT_MODE=adaptive needs LIVEKIT_API_KEY/SECRET; using VAD barge-in")
            _warned_interrupt = True
        return "vad"
    return mode


_warned_interrupt = False


def interrupt_min_duration(channel: str = "phone") -> float:
    """Seconds of caller speech before the agent stops. Browser calls are often a laptop on speakers,
    where the agent's own echo reaches the mic, so they wait a little longer."""
    if channel == "browser":
        return settings.VOICE_INTERRUPT_MIN_DURATION_BROWSER
    return settings.VOICE_INTERRUPT_MIN_DURATION


def noise_filter(channel: str) -> Any:
    """LiveKit Cloud background-voice cancellation: the telephony model for 8 kHz SIP audio, the
    full-band one for browser calls (the landing-page demo and test calls are often a laptop in an
    open office). None when VOICE_NOISE_CANCELLATION is off."""
    if not settings.VOICE_NOISE_CANCELLATION:
        return None
    from livekit.plugins import noise_cancellation

    return noise_cancellation.BVCTelephony() if channel == "phone" else noise_cancellation.BVC()


def turn_handling(p: Optional[VoiceProfile] = None, channel: str = "phone") -> dict[str, Any]:
    return {
        # Explicit version: left unset, `start` on our own hosts silently uses the smaller local model.
        "turn_detection": inference.TurnDetector(
            version=turn_detector_version(), local_fallback=True,  # type: ignore[arg-type]
            api_key=settings.LIVEKIT_API_KEY, api_secret=settings.LIVEKIT_API_SECRET),
        "endpointing": endpointing(p),
        "interruption": {
            "enabled": True,
            # Explicit too: unset, production mode turns the adaptive detector off.
            "mode": interruption_mode(),
            "min_duration": interrupt_min_duration(channel),   # a real "wait!" still stops the agent
            # A stop that turns out not to be an interruption (a cough, echo, "mm-hmm") resumes the
            # sentence after this. 2 s sounded like the agent had frozen mid-word.
            "false_interruption_timeout": settings.VOICE_FALSE_INTERRUPTION_TIMEOUT,
            "resume_false_interruption": True,
        },
        # Preemptive TTS: the first words are already synthesised when the turn is confirmed. Aura is
        # cheap, so the occasional discarded guess costs little and every turn starts sooner.
        "preemptive_generation": {"enabled": True, "preemptive_tts": settings.VOICE_PREEMPTIVE_TTS},
    }


def build_session(proc_userdata: dict[str, Any], state: CallState) -> AgentSession:
    p = state.profile
    vad = proc_userdata.get("vad")
    if settings.LIVEKIT_USE_REALTIME:
        from livekit.plugins.openai.realtime import RealtimeModel

        logger.info("Realtime (speech-to-speech) mode: %s", settings.OPENAI_VOICE_MODEL)
        return AgentSession(
            userdata=state, vad=vad,
            llm=RealtimeModel(model=settings.OPENAI_VOICE_MODEL, voice=settings.OPENAI_REALTIME_VOICE,
                              api_key=settings.OPENAI_API_KEY),
            user_away_timeout=settings.VOICE_USER_AWAY_TIMEOUT,
            max_tool_steps=MAX_TOOL_STEPS,
        )

    return AgentSession(
        userdata=state,
        vad=vad,
        stt=build_stt(p, vad),
        llm=build_llm(p),
        tts=build_tts(p),
        turn_handling=turn_handling(p, getattr(state, "channel", "phone")),  # type: ignore[arg-type]
        user_away_timeout=settings.VOICE_USER_AWAY_TIMEOUT,
        max_tool_steps=MAX_TOOL_STEPS,
    )
