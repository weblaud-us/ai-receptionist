"""
Build the AgentSession for one call (Roadmap Tasks 1.3 and 1.4.b).

    STT  Deepgram Flux (English, all accents) or Nova-3 (VOICE_STT_MODEL; a call switched to another
         language uses Nova-3 in it)       (fallback: OpenAI gpt-4o-mini-transcribe)
    LLM  VOICE_LLM_MODEL, streamed, tools   (Claude on Anthropic by default; one warm client per process;
                                             fallback: VOICE_LLM_FALLBACK_MODEL on the other provider
                                             (OpenAI), started alongside after VOICE_LLM_HEDGE_AFTER_S of
                                             silence. The model name picks the provider: claude-* = Anthropic)
    TTS  VOICE_TTS_PROVIDER (default Speechify Simba 3.5), then VOICE_TTS_FALLBACKS (default Deepgram Aura,
         then Cartesia); a voice that refused with a credit / key error is skipped for a while
         (agent/voice_health.py)
    Turn Flux's own end of turn (English on Flux), else LiveKit turn detector; Silero VAD for barge-in
         (VAD loaded once per process in prewarm)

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
from livekit.plugins.speechify import tts as speechify_tts
from livekit.plugins import openai as lk_openai

from agent import turnclock, voice_health
from agent.llm_race import HedgedFallbackAdapter
from agent.speechify_stream import PipelinedSpeechifyTTS
from core.languages import is_english
from agent.profile import VoiceProfile
from agent.state import CallState
from config import settings
from core.voices import is_flux_tts, voice_for
# How a call asks Claude for a reply (shared with scripts/llm_benchmark.py).
from core.voice_llm import (CLAUDE_ALWAYS_THINKS, CLAUDE_MAX_TOKENS, CLAUDE_NO_EFFORT,  # noqa: F401
                            CLAUDE_VOICE_EFFORT, THINKING_OFF, thinking_off_for)

logger = logging.getLogger(__name__)

MAX_TOOL_STEPS = 4
LLM_ATTEMPT_TIMEOUT_S = 6.0      # no first token by then → next LLM
STT_ATTEMPT_TIMEOUT_S = 8.0

# One OpenAI client per worker process, bound to the loop it was created in. Reusing it keeps
# the HTTP/TLS connection to the LLM warm between calls (Task 1.4.d). Within a call, LiveKit
# pre-warms STT, LLM and TTS itself when the agent starts.
_openai_client: Optional[openai_sdk.AsyncClient] = None
_openai_loop: Optional[asyncio.AbstractEventLoop] = None
_ssl_context: Any = None


def ssl_context() -> Any:
    """The TLS settings (CA bundle) the LLM clients share. Built once per process, in prewarm: building it
    inside a call took ~0.4 s of CPU on the call's event loop, a stall the caller heard in the greeting."""
    global _ssl_context
    if _ssl_context is None:
        import httpx

        _ssl_context = httpx.create_ssl_context()
    return _ssl_context


def openai_client() -> openai_sdk.AsyncClient:
    global _openai_client, _openai_loop
    loop = asyncio.get_running_loop()
    if _openai_client is None or _openai_loop is not loop:
        # connect 2 s / total 15 s: a hung provider must fail fast enough for the fallback to matter
        _openai_client = openai_sdk.AsyncClient(
            api_key=settings.OPENAI_API_KEY, max_retries=0,
            timeout=openai_sdk.Timeout(15.0, connect=2.0),
            http_client=openai_sdk.DefaultAsyncHttpxClient(verify=ssl_context()))
        _openai_loop = loop
    return _openai_client


def _openai_stt(p: VoiceProfile, language: Optional[str] = None) -> Any:
    return lk_openai.STT(model="gpt-4o-mini-transcribe", language=language or p.tts_language,
                         api_key=settings.OPENAI_API_KEY)


def is_flux_stt(model: str) -> bool:
    return (model or "").startswith("flux")


def uses_flux(language: Optional[str] = None) -> bool:
    """True when this call's speech-to-text is Deepgram Flux, which then also decides the end of each turn.
    Flux is English only, so a call switched to another language never uses it."""
    return (settings.VOICE_STT_PROVIDER == "deepgram" and bool(settings.DEEPGRAM_API_KEY)
            and is_flux_stt(settings.VOICE_STT_MODEL) and is_english(language))


def _nova_model() -> str:
    """The Nova model for a call in another language (or the English model when it isn't Flux)."""
    model = settings.VOICE_STT_MODEL
    return model if model.startswith("nova") else "nova-3"


def _flux_stt(p: VoiceProfile) -> Any:
    eot = settings.VOICE_FLUX_EOT_THRESHOLD
    kwargs: dict[str, Any] = {
        "model": settings.VOICE_STT_MODEL,
        "api_key": settings.DEEPGRAM_API_KEY,
        "eot_threshold": eot,
        "eager_eot_threshold": min(settings.VOICE_FLUX_EAGER_EOT, eot),   # early guess → preemptive reply
        "eot_timeout_ms": settings.VOICE_FLUX_EOT_TIMEOUT_MS,
        "mip_opt_out": settings.DEEPGRAM_MIP_OPT_OUT,   # no training on callers' audio
    }
    if p.keyterms:
        kwargs["keyterm"] = list(p.keyterms)            # business/agent names, dental words
    return deepgram.STTv2(**kwargs)


def _nova_stt(p: VoiceProfile, language: Optional[str]) -> Any:
    english = is_english(language)
    model = _nova_model()
    kwargs: dict[str, Any] = {
        "model": model,
        "language": p.stt_language if english else language,
        "api_key": settings.DEEPGRAM_API_KEY,
        "interim_results": True,
        "filler_words": True,       # helps the turn detector
        "mip_opt_out": settings.DEEPGRAM_MIP_OPT_OUT,   # no training on callers' audio
    }
    # Keyterms are English words and names; Deepgram may reject them for another language.
    if english and model.startswith("nova-3") and p.keyterms:
        kwargs["keyterm"] = list(p.keyterms)  # business/agent names STT should expect
    return deepgram.STT(**kwargs)


def build_stt(p: VoiceProfile, vad: Any = None, language: Optional[str] = None) -> Any:
    """Deepgram streaming (Flux for English when configured, Nova-3 otherwise and for any other language),
    with OpenAI speech-to-text behind it (needs the VAD to chunk audio). `language`: the language the call
    was switched to (core/languages.py); None = the practice's own."""
    english = is_english(language)
    if settings.VOICE_STT_PROVIDER == "deepgram":
        if settings.DEEPGRAM_API_KEY:
            primary = _flux_stt(p) if uses_flux(language) else _nova_stt(p, language)
            if settings.VOICE_STT_FALLBACK and settings.OPENAI_API_KEY and vad is not None:
                return lk_stt.FallbackAdapter([primary, _openai_stt(p, None if english else language)], vad=vad,
                                              attempt_timeout=STT_ATTEMPT_TIMEOUT_S)
            return primary
        logger.warning("VOICE_STT_PROVIDER=deepgram but DEEPGRAM_API_KEY is empty — using OpenAI STT (slower)")
    return _openai_stt(p, None if english else language)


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


MULTILINGUAL_TTS = ("speechify", "cartesia", "elevenlabs", "openai")   # voices that can speak another language

# Simba 3.5's languages (docs.speechify.ai, language support, 2026-12-03). A call switched to a language outside
# this set, or in SPEECHIFY_LANGUAGES_OFF (Bengali: poor on Simba 3.5), skips Speechify and goes to the next voice
# (Cartesia), which covers it.
SPEECHIFY_LANGUAGES = frozenset(
    "ar be bn bs my ca zh hr cs da nl en fi fr ka de el gu he hi hu id it ja kk ko la ms mr no fa pl pt ro ru sr sk "
    "sl es sv tl ta te th tr uk ur vi".split())
# Models without the streaming route (one request per sentence, the whole clip before the first sound).
SPEECHIFY_LEGACY_MODELS = ("simba-english", "simba-multilingual")


def _speechify_streams(model: Any) -> bool:
    """livekit-plugins-speechify 1.8.6 only streams the models it knew (simba-3.0 / 3.2), so simba-3.5 would take
    the slow, unstreamed route: the whole sentence rendered before the caller hears any of it. Every model but
    the legacy ones streams (the plugin's own rule from 1.9 on)."""
    return not isinstance(model, str) or model not in SPEECHIFY_LEGACY_MODELS


speechify_tts._supports_streaming_marks = _speechify_streams
_speechify_voice_warning = speechify_tts._warn_voice_model_compat


def _speechify_voice_check(voice_id: str, model: Any) -> None:
    """The 1.8.6 plugin warns on every call that a "*_32" voice may not suit any model but simba-3.2. Simba 3.5
    takes every catalogue voice (Speechify's docs), so the warning is noise there."""
    if model == "simba-3.5":
        return
    _speechify_voice_warning(voice_id, model)


speechify_tts._warn_voice_model_compat = _speechify_voice_check


# Models that speak fewer languages than Simba 3.5 (docs.speechify.ai, models): 3.2 is English only.
SPEECHIFY_MODEL_LANGUAGES = {"simba-3.2": frozenset({"en"}),
                             "simba-3.0": frozenset({"en", "de", "es", "fr", "it", "pt"})}


def speechify_speaks(language: str) -> bool:
    """Speechify takes a call switched to `language` ("es", "pt-BR"…): the configured model (SPEECHIFY_MODEL)
    speaks it and it isn't turned off."""
    code = (language or "").split("-")[0].strip().lower()
    off = {c.strip().lower() for c in settings.SPEECHIFY_LANGUAGES_OFF.split(",") if c.strip()}
    spoken = SPEECHIFY_MODEL_LANGUAGES.get(settings.SPEECHIFY_MODEL, SPEECHIFY_LANGUAGES)
    return code in spoken and code not in off


def _speechify(p: VoiceProfile, language: str) -> Any:
    # The next sentence's request starts while the current one plays: no gaps mid-reply (agent/speechify_stream.py).
    return PipelinedSpeechifyTTS(model=settings.SPEECHIFY_MODEL,  # type: ignore[arg-type]
                         voice_id=_own_voice(p, "speechify") or speechify_tts.DEFAULT_VOICE_ID,
                         language=language, api_key=settings.SPEECHIFY_API_KEY,
                         text_normalization=settings.SPEECHIFY_TEXT_NORMALIZATION)


def _tts_for(provider: str, p: VoiceProfile, language: Optional[str] = None) -> Optional[Any]:
    if not settings.tts_available(provider):
        return None
    if not is_english(language):
        return _multilingual_tts(provider, p, language or "")
    if provider == "speechify":    # language: the practice's own (en-GB / en-AU / en-IE), for numbers and dates
        return _speechify(p, p.tts_language)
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


def _multilingual_tts(provider: str, p: VoiceProfile, language: str) -> Optional[Any]:
    """The same voice speaking `language`, for a call switched to it. Deepgram's voices and Kokoro are English
    only, so they have none; Speechify has none for a language Simba 3.5 doesn't speak."""
    if provider == "speechify":           # every voice speaks all of Simba 3.5's languages
        return _speechify(p, language) if speechify_speaks(language) else None
    if provider == "cartesia":
        kwargs: dict[str, Any] = {"api_key": settings.CARTESIA_API_KEY, "model": settings.CARTESIA_MODEL,
                                  "language": language}
        if voice := _own_voice(p, "cartesia"):
            kwargs["voice"] = voice           # Sonic-3 voices speak every language in their own voice
        if settings.CARTESIA_SPEED:
            kwargs["speed"] = settings.CARTESIA_SPEED
        return cartesia.TTS(**kwargs)
    if provider == "elevenlabs":
        return elevenlabs.TTS(
            voice_id=_own_voice(p, "elevenlabs") or elevenlabs.DEFAULT_VOICE_ID,
            model=settings.ELEVENLABS_TTS_MODEL, encoding=settings.ELEVENLABS_ENCODING,  # type: ignore[arg-type]
            voice_settings=_elevenlabs_settings(), api_key=settings.ELEVENLABS_API_KEY, language=language,
            apply_text_normalization="auto", enable_logging=not settings.ELEVENLABS_ZDR_ENABLED)
    if provider == "openai":              # gpt-4o-mini-tts speaks the language of the text it gets
        return lk_openai.TTS(model=settings.OPENAI_TTS_MODEL, voice=settings.OPENAI_TTS_VOICE,
                             api_key=settings.OPENAI_API_KEY)
    return None


def aura_model(p: VoiceProfile) -> str:
    """The business's own Deepgram voice (Flux or Aura) when it picked Deepgram, else the country's /
    platform default (DEEPGRAM_TTS_MODEL[_AU / _GB]). An id chosen for another provider never reaches Deepgram."""
    return _own_voice(p, "deepgram")


def tts_chain(p: VoiceProfile, language: Optional[str] = None) -> list[str]:
    """Usable voice providers for this business, best first. A provider that recently refused with a credit or
    key error (agent/voice_health.py) is left out, unless nothing else is left. In another language only the
    multilingual voices, with OpenAI's as the last resort."""
    primary = p.voice_provider if not p.tenant.is_legacy else settings.VOICE_TTS_PROVIDER
    order = settings.tts_order(primary)
    if not is_english(language):
        order = [n for n in [*order, "openai"] if n in MULTILINGUAL_TTS]
        order = list(dict.fromkeys(order))
    chain = [name for name in order if settings.tts_available(name)]
    healthy = [name for name in chain if not voice_health.is_down(name)]
    return healthy or chain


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


def build_tts(p: VoiceProfile, language: Optional[str] = None) -> Any:
    """Voices in the order set by .env (VOICE_TTS_PROVIDER, then VOICE_TTS_FALLBACKS); a business's own
    voice setting goes first. A voice with no key / URL is skipped; if one fails mid-call, LiveKit
    switches to the next. A credit or key error also marks that voice down for the next calls."""
    named: list[tuple[str, Any]] = []
    for name in tts_chain(p, language):
        engine = _tts_for(name, p, language)
        if engine is not None:
            named.append((name, engine))
    if not named:
        raise RuntimeError("No voice configured: set SPEECHIFY_API_KEY, DEEPGRAM_API_KEY, KOKORO_BASE_URL, "
                           "CARTESIA_API_KEY, ELEVENLABS_API_KEY or OPENAI_API_KEY")
    for name, engine in named:
        voice_health.watch(engine, name)
    logger.info("Voice order%s: %s", "" if is_english(language) else f" ({language})",
                " → ".join(name for name, _ in named))
    engines = [engine for _, engine in named]
    return engines[0] if len(engines) == 1 else StickyFallbackAdapter(engines)


def is_claude(model: str) -> bool:
    """Claude models run on Anthropic; every other model name runs on OpenAI."""
    return model.strip().lower().startswith("claude")


_anthropic_client: Any = None
_anthropic_loop: Optional[asyncio.AbstractEventLoop] = None


def anthropic_client() -> Any:
    """One Anthropic client per worker process, like openai_client(): the connection stays warm between calls."""
    global _anthropic_client, _anthropic_loop
    import anthropic as anthropic_sdk     # lazy: only deployments that use Claude load it

    loop = asyncio.get_running_loop()
    if _anthropic_client is None or _anthropic_loop is not loop:
        _anthropic_client = anthropic_sdk.AsyncClient(
            api_key=settings.ANTHROPIC_API_KEY, max_retries=0,
            timeout=anthropic_sdk.Timeout(15.0, connect=2.0),
            http_client=anthropic_sdk.DefaultAsyncHttpxClient(verify=ssl_context()))
        _anthropic_loop = loop
    return _anthropic_client


def _mark_thinking(stream: Any) -> Any:
    """The turn's timeline (agent/turnclock.py) notes when Claude starts thinking: with thinking on, the caller
    hears nothing until it ends. Wraps the stream's own event parser; the stream is otherwise untouched."""
    parse = getattr(stream, "_parse_event", None)
    if parse is None:
        return stream

    def _parse_event(event: Any) -> Any:
        if getattr(event, "type", "") == "content_block_start" and \
                getattr(getattr(event, "content_block", None), "type", "") in ("thinking", "redacted_thinking"):
            turnclock.mark("think")
        return parse(event)

    stream._parse_event = _parse_event
    return stream


def _claude_llm(model: str) -> Optional[Any]:
    if not settings.ANTHROPIC_API_KEY:
        return None
    from livekit.plugins import anthropic
    from livekit.plugins.anthropic import llm as anthropic_llm

    # Claude 4.6 and later reject a reply that ends on an assistant message (prefill) with a 400. The plugin
    # only knows the 4.6 names, so it would send one after e.g. a greeting said with session.say().
    if not anthropic_llm._model_disables_prefill(model):
        anthropic_llm._NO_PREFILL_PATTERNS = (*anthropic_llm._NO_PREFILL_PATTERNS, model)  # type: ignore[assignment]

    send_effort = not model.startswith(CLAUDE_NO_EFFORT)

    class VoiceClaude(anthropic.LLM):
        def chat(self, *, extra_kwargs: Any = NOT_GIVEN, **kwargs: Any) -> Any:
            extra = dict(extra_kwargs) if isinstance(extra_kwargs, dict) else {}
            if send_effort:
                extra.setdefault("output_config", {"effort": CLAUDE_VOICE_EFFORT})
            if thinking_off_for(model):
                extra.setdefault("thinking", THINKING_OFF)
            return _mark_thinking(super().chat(extra_kwargs=extra, **kwargs))

    # No temperature: Claude Haiku 5.5 and later reject any value but the default (400).
    return VoiceClaude(
        model=model,
        api_key=settings.ANTHROPIC_API_KEY,
        client=anthropic_client(),
        max_tokens=CLAUDE_MAX_TOKENS,
        parallel_tool_calls=True,
        caching="ephemeral",           # system prompt, tools and the conversation so far are cached
    )


def _openai_llm(model: str, p: VoiceProfile) -> Any:
    return lk_openai.LLM(
        model=model,
        client=openai_client(),
        temperature=settings.VOICE_LLM_TEMPERATURE,
        parallel_tool_calls=True,
        prompt_cache_key=f"voice-{p.business_id}",   # same static prefix → cache hits across calls
        store=settings.OPENAI_STORE,                  # health data: never kept for OpenAI evals/distillation
    )


def llm_alone(model: str, p: VoiceProfile) -> Optional[Any]:
    """One model, no backup (evals compare models with it). None = its provider's key is not set."""
    return _claude_llm(model) if is_claude(model) else _openai_llm(model, p)


def llm_chain(p: VoiceProfile) -> list[str]:
    """The business's model first (its own setting, else VOICE_LLM_MODEL), then a backup on the OTHER provider,
    so one provider's outage is survivable: VOICE_LLM_FALLBACK_MODEL, or VOICE_LLM_MODEL when the business's
    own model is already on the fallback's provider."""
    main = p.llm_model
    backup = next((m for m in (settings.VOICE_LLM_FALLBACK_MODEL, settings.VOICE_LLM_MODEL)
                   if m and is_claude(m) != is_claude(main)), "")
    return [m for m in (main, backup) if m]


def build_llm(p: VoiceProfile) -> Any:
    llms = [llm for llm in (llm_alone(m, p) for m in llm_chain(p)) if llm is not None]
    if not llms:
        raise RuntimeError("No LLM configured: set ANTHROPIC_API_KEY or OPENAI_API_KEY")
    if len(llms) == 1:
        return llms[0]
    # No retry on the failed LLM (the caller is waiting): go straight to the next one.
    if settings.VOICE_LLM_HEDGE_AFTER_S > 0:
        # A slow first token starts the fallback alongside, instead of 6 s of silence (agent/llm_race.py).
        return HedgedFallbackAdapter(llms, hedge_after=settings.VOICE_LLM_HEDGE_AFTER_S,
                                     attempt_timeout=LLM_ATTEMPT_TIMEOUT_S)
    return lk_llm.FallbackAdapter(llms, attempt_timeout=LLM_ATTEMPT_TIMEOUT_S)


FLUX_MIN_DELAY = 0.0                 # Flux already waited for the end of the turn: don't wait again
OTHER_LANGUAGE_MIN_DELAY = 0.5       # the turn model may not know the language: a little more patience


def endpointing(p: Optional[VoiceProfile] = None, language: Optional[str] = None) -> dict[str, Any]:
    """The tenant's normal pause before replying (agent/turn_tuning.py lengthens it for digits). With Flux,
    LiveKit only adds `min_delay` after Flux's own end of turn, so it is 0 there."""
    ep = p.tenant.agent.endpointing if p else None
    min_delay = ep.min_delay if ep else settings.VOICE_ENDPOINTING_MIN_DELAY
    max_delay = ep.max_delay if ep else settings.VOICE_ENDPOINTING_MAX_DELAY
    if uses_flux(language):
        min_delay = FLUX_MIN_DELAY
    elif not is_english(language):
        min_delay = max(min_delay, OTHER_LANGUAGE_MIN_DELAY)
    return {"mode": "dynamic", "min_delay": min_delay, "max_delay": max_delay}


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


def noise_filter(channel: str, *, echo_guard: bool = False) -> Any:
    """LiveKit Cloud background-voice cancellation: the telephony model for 8 kHz SIP audio. Browser calls get
    none (2026-12-01 owner call): the browser already suppresses noise and echo, and LiveKit loads the model
    when the caller's audio opens, ~1.4 s of CPU on the call that delayed or broke up the greeting.
    `echo_guard`: the full-band model anyway, for the sales test call, where the agent otherwise hears itself
    on a tester's laptop speakers. None when VOICE_NOISE_CANCELLATION is off."""
    if not settings.VOICE_NOISE_CANCELLATION:
        return None
    if channel != "phone" and not echo_guard:
        return None
    from livekit.plugins import noise_cancellation

    return noise_cancellation.BVCTelephony() if channel == "phone" else noise_cancellation.BVC()


def audio_input(channel: str, *, echo_guard: bool = False) -> Any:
    """The caller's audio into the call: noise filtering (noise_filter) and gain control. Browser calls skip
    LiveKit's own gain control: the browser already applies it, and it was one more blocking native call on the
    call's event loop every 50 ms (two 4 Dec freezes were caught inside it). Phone calls keep LiveKit's default
    (off whenever the noise filter is on)."""
    from livekit.agents import room_io

    noise = noise_filter(channel, echo_guard=echo_guard)
    if channel == "browser":
        return room_io.AudioInputOptions(noise_cancellation=noise, auto_gain_control=False)
    return room_io.AudioInputOptions(noise_cancellation=noise)


def turn_detection(language: Optional[str] = None) -> Any:
    """Flux (English) decides the end of a turn itself ("stt"): it hears how a sentence ends, so a caller who
    pauses mid-question ("So… um…") isn't cut off. Otherwise LiveKit's multilingual turn model, which falls
    back to pause timing for a language it doesn't know. LiveKit's turn model doesn't run on Flux calls, so the
    "mm-hmm" moments there come from Flux's own end-of-turn confidence (agent/humanize.py, FluxSignal)."""
    if uses_flux(language):
        return "stt"
    # Explicit version: left unset, `start` on our own hosts silently uses the smaller local model.
    # No local fallback (2026-12-04): it needs LiveKit's ~244 MB local turn model in memory on every worker for a
    # rare failure. If the cloud turn service fails mid-call, turns end on the endpointing delay instead.
    return inference.TurnDetector(
        version=turn_detector_version(), local_fallback=False,  # type: ignore[arg-type]
        api_key=settings.LIVEKIT_API_KEY, api_secret=settings.LIVEKIT_API_SECRET)


def turn_handling(p: Optional[VoiceProfile] = None, channel: str = "phone",
                  language: Optional[str] = None) -> dict[str, Any]:
    return {
        "turn_detection": turn_detection(language),
        "endpointing": endpointing(p, language),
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
