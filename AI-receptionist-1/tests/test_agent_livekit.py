"""
Voice agent wiring that needs the LiveKit runtime: shared tools, agent construction, provider
selection. Skipped where livekit-agents can't be imported (some Windows builds); always runs in
CI on Linux and in `docker compose -f docker-compose.dev.yml run --rm tests`.
"""

import json

import pytest

from tests.conftest import livekit_agents_importable

if not livekit_agents_importable():
    pytest.skip("livekit-agents can't be imported on this machine", allow_module_level=True)

from agent import session_factory  # noqa: E402
from agent.profile import load_profile  # noqa: E402
from agent.receptionist import ReceptionistAgent  # noqa: E402
from agent.state import CallState  # noqa: E402
from agent.tools import shared_tools  # noqa: E402
from config import settings  # noqa: E402
from core.tools.registry import AI_TOOL_SCHEMAS  # noqa: E402


def _state(**kw) -> CallState:
    return CallState(call_id="call-lk", profile=load_profile(), **kw)


def _name(tool) -> str:
    return tool.info.name


def test_voice_uses_the_shared_schemas_unchanged():
    tools = {_name(t): t for t in shared_tools(load_profile())}
    assert set(tools) == {s["function"]["name"] for s in AI_TOOL_SCHEMAS}
    for schema in AI_TOOL_SCHEMAS:
        assert tools[schema["function"]["name"]].info.raw_schema["parameters"] == schema["function"]["parameters"]


async def test_voice_tool_runs_the_shared_implementation(db):
    class Ctx:
        userdata = _state(caller_phone="+8801711111111")

    take_message = next(t for t in shared_tools(load_profile()) if _name(t) == "take_message")
    result = json.loads(await take_message(raw_arguments={
        "caller_name": "Rahim", "callback_number": "+8801711111111", "message": "Late check-out?"}, context=Ctx()))
    assert result["success"]
    assert Ctx.userdata.outcome == "message"
    assert (await db.messages.find_one({"message_id": result["message_id"]}))["channel"] == "voice"


async def test_slow_tools_run_inside_a_filler_and_fast_ones_dont(db):
    from contextlib import asynccontextmanager

    opened: list = []

    class Ctx:
        userdata = _state(caller_phone="+8801711111111")

        @asynccontextmanager
        async def with_filler(self, source, *, delay=0, interval=None, max_steps=None):
            opened.append((source(0), delay, max_steps))
            yield

    tools = {_name(t): t for t in shared_tools(load_profile())}
    await tools["take_message"](raw_arguments={"caller_name": "Rahim", "callback_number": "+8801711111111",
                                               "message": "Late check-out?"}, context=Ctx())
    assert opened == []                                   # nothing to wait for: no filler
    slow = next(n for n in ("check_availability", "check_room_availability") if n in tools)
    await tools[slow](raw_arguments={"date": "2026-12-01"}, context=Ctx())
    assert len(opened) == 1 and opened[0][1] == 0.7 and opened[0][2] == 1 and opened[0][0]


def test_agent_has_voice_only_tools_and_prompt():
    agent = ReceptionistAgent(_state())
    names = {_name(t) for t in agent.tools}
    assert {"end_call", "transfer_to_human", "switch_language", "create_booking", "take_message"} <= names
    assert "You are an AI assistant" in agent.instructions


async def test_stt_falls_back_to_openai_without_deepgram(monkeypatch):
    from livekit.plugins import deepgram
    from livekit.plugins import openai as lk_openai

    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "")
    assert isinstance(session_factory.build_stt(load_profile()), lk_openai.STT)
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "dg-test")
    assert isinstance(session_factory.build_stt(load_profile()), deepgram.STTv2)       # Flux, the default
    monkeypatch.setattr(settings, "VOICE_STT_MODEL", "nova-3")
    assert isinstance(session_factory.build_stt(load_profile()), deepgram.STT)


async def test_tts_primary_with_fallback(monkeypatch):
    from livekit.agents import tts as lk_tts
    from livekit.plugins import elevenlabs

    monkeypatch.setattr(settings, "VOICE_TTS_PROVIDER", "elevenlabs")
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "el-test")
    monkeypatch.setattr(settings, "CARTESIA_API_KEY", "")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    assert isinstance(session_factory.build_tts(load_profile()), elevenlabs.TTS)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    assert isinstance(session_factory.build_tts(load_profile()), lk_tts.FallbackAdapter)


def _voices(monkeypatch, **kw):
    """Every voice off, then only the ones given on (keys / Kokoro URL / order)."""
    for name, val in {"ELEVENLABS_API_KEY": "", "CARTESIA_API_KEY": "", "DEEPGRAM_API_KEY": "", "SPEECHIFY_API_KEY": "",
                      "KOKORO_BASE_URL": "", "OPENAI_API_KEY": "", **kw}.items():
        monkeypatch.setattr(settings, name, val)


async def test_deepgram_aura_first_kokoro_then_openai(monkeypatch):
    from livekit.agents import tts as lk_tts
    from livekit.plugins import deepgram

    _voices(monkeypatch, VOICE_TTS_PROVIDER="deepgram", VOICE_TTS_FALLBACKS="kokoro,openai",
            DEEPGRAM_API_KEY="dg-test", KOKORO_BASE_URL="http://kokoro:8880/v1", OPENAI_API_KEY="sk-test",
            DEEPGRAM_TTS_MODEL="aura-2-luna-en")
    tts = session_factory.build_tts(load_profile())
    assert isinstance(tts, lk_tts.FallbackAdapter)
    engines = tts._tts_instances
    assert isinstance(engines[0], deepgram.TTS) and engines[0]._opts.model == "aura-2-luna-en"
    assert "kokoro" in str(engines[1]._client.base_url) and len(engines) == 3


async def test_a_business_aura_voice_is_used_and_other_ids_never_reach_deepgram(monkeypatch):
    from types import SimpleNamespace

    from livekit.plugins import deepgram

    _voices(monkeypatch, VOICE_TTS_PROVIDER="deepgram", VOICE_TTS_FALLBACKS="", DEEPGRAM_API_KEY="dg-test",
            DEEPGRAM_TTS_MODEL="aura-2-andromeda-en")
    profile = load_profile()

    def as_business(provider, voice_id):
        agent = profile.tenant.agent.model_copy(update={"voice_provider": provider, "voice_id": voice_id})
        tenant = profile.tenant.model_copy(update={"agent": agent})
        return SimpleNamespace(tenant=tenant, voice_provider=provider, voice_id=voice_id,
                               tts_language="en")

    assert session_factory.aura_model(as_business("deepgram", "aura-2-theia-en")) == "aura-2-theia-en"
    # An ElevenLabs id on a business that switched to Deepgram's fallback: the platform Aura default
    assert session_factory.aura_model(as_business("elevenlabs", "EST9Ui6982FZPSi7gCHi")) == "aura-2-andromeda-en"
    assert session_factory.aura_model(as_business("deepgram", "")) == "aura-2-andromeda-en"
    tts = session_factory._tts_for("deepgram", as_business("deepgram", "aura-2-draco-en"))
    assert isinstance(tts, deepgram.TTS) and tts._opts.model == "aura-2-draco-en"


async def test_fallback_voices_keep_the_practice_accent_and_their_own_ids(monkeypatch):
    """An AU practice on Aura: if Aura fails, ElevenLabs and Cartesia speak in their AU voices —
    the Aura model name is never sent to them."""
    from types import SimpleNamespace

    from livekit.agents import tts as lk_tts
    from livekit.plugins import cartesia, deepgram, elevenlabs

    _voices(monkeypatch, VOICE_TTS_PROVIDER="elevenlabs", VOICE_TTS_FALLBACKS="cartesia",
            DEEPGRAM_API_KEY="dg-test", ELEVENLABS_API_KEY="el-test", CARTESIA_API_KEY="ca-test",
            ELEVENLABS_VOICE_ID_AU="el-au-voice", CARTESIA_VOICE_ID_AU="ca-au-voice",
            ELEVENLABS_TTS_MODEL="eleven_v4_turbo", ELEVENLABS_ENCODING="pcm_24000",
            DEEPGRAM_TTS_MODEL="flux-hannah-en", DEEPGRAM_TTS_MODEL_AU="")
    base = load_profile()
    agent = base.tenant.agent.model_copy(update={"voice_provider": "deepgram", "voice_id": "aura-2-theia-en"})
    tenant = base.tenant.model_copy(update={"agent": agent, "country": "AU"})
    p = SimpleNamespace(tenant=tenant, voice_provider="deepgram", voice_id="aura-2-theia-en", tts_language="en")

    el = session_factory._tts_for("elevenlabs", p)
    assert isinstance(el, elevenlabs.TTS) and el._opts.voice_id == "el-au-voice"
    assert el._opts.encoding == "pcm_24000" and el.sample_rate == 24000
    ca = session_factory._tts_for("cartesia", p)
    assert isinstance(ca, cartesia.TTS) and ca._opts.voice == "ca-au-voice"
    dg = session_factory._tts_for("deepgram", p)
    assert isinstance(dg, deepgram.TTS) and dg._opts.model == "aura-2-theia-en"
    assert isinstance(session_factory.build_tts(p), lk_tts.FallbackAdapter)


async def test_a_flux_voice_uses_deepgrams_v2_endpoint_and_aura_stays_on_v1(monkeypatch):
    from types import SimpleNamespace

    from livekit.plugins import deepgram

    _voices(monkeypatch, VOICE_TTS_PROVIDER="deepgram", VOICE_TTS_FALLBACKS="", DEEPGRAM_API_KEY="dg-test",
            DEEPGRAM_TTS_MODEL="flux-hannah-en", DEEPGRAM_TTS_MODEL_AU="")
    base = load_profile()

    def biz(voice_id):
        agent = base.tenant.agent.model_copy(update={"voice_provider": "deepgram", "voice_id": voice_id})
        return SimpleNamespace(tenant=base.tenant.model_copy(update={"agent": agent, "country": "AU"}),
                               voice_provider="deepgram", voice_id=voice_id, tts_language="en")

    flux = session_factory._tts_for("deepgram", biz(""))
    assert isinstance(flux, deepgram.TTSv2) and flux._opts.model == "flux-hannah-en"
    aura = session_factory._tts_for("deepgram", biz("aura-2-theia-en"))
    assert isinstance(aura, deepgram.TTS) and not isinstance(aura, deepgram.TTSv2)


async def test_greeting_cache_follows_the_voice_that_speaks(monkeypatch):
    from types import SimpleNamespace

    _voices(monkeypatch, VOICE_TTS_PROVIDER="elevenlabs", VOICE_TTS_FALLBACKS="deepgram",
            ELEVENLABS_API_KEY="el-test", DEEPGRAM_API_KEY="dg-test", ELEVENLABS_VOICE_ID_GB="el-gb-1",
            DEEPGRAM_TTS_MODEL="aura-2-andromeda-en", DEEPGRAM_TTS_MODEL_GB="aura-2-pandora-en")
    base = load_profile()
    agent = base.tenant.agent.model_copy(update={"voice_provider": "elevenlabs", "voice_id": ""})
    tenant = base.tenant.model_copy(update={"agent": agent, "country": "GB"})
    p = SimpleNamespace(tenant=tenant, voice_provider="elevenlabs", voice_id="", tts_language="en")
    assert session_factory.spoken_voice(p) == "elevenlabs:el-gb-1"
    monkeypatch.setattr(settings, "ELEVENLABS_VOICE_ID_GB", "el-gb-2")     # a new platform default…
    assert session_factory.spoken_voice(p) == "elevenlabs:el-gb-2"          # …is a new greeting cache key
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "")
    assert session_factory.spoken_voice(p) == "deepgram:aura-2-pandora-en"


async def test_kokoro_alone_points_at_the_local_server(monkeypatch):
    from livekit.plugins import openai as lk_openai

    _voices(monkeypatch, VOICE_TTS_PROVIDER="kokoro", KOKORO_BASE_URL="http://localhost:8880/v1",
            KOKORO_VOICE="af_bella")
    tts = session_factory.build_tts(load_profile())
    assert isinstance(tts, lk_openai.TTS)
    assert "localhost:8880" in str(tts._client.base_url) and tts._opts.voice == "af_bella"


async def test_voice_without_key_or_url_is_skipped(monkeypatch):
    from livekit.plugins import openai as lk_openai

    # Deepgram first by .env, but no key and no Kokoro URL: only OpenAI is usable
    _voices(monkeypatch, VOICE_TTS_PROVIDER="deepgram", VOICE_TTS_FALLBACKS="kokoro,openai", OPENAI_API_KEY="sk-test")
    assert isinstance(session_factory.build_tts(load_profile()), lk_openai.TTS)


async def test_no_voice_configured_is_a_clear_error(monkeypatch):
    _voices(monkeypatch, VOICE_TTS_PROVIDER="deepgram")
    with pytest.raises(RuntimeError, match="No voice configured"):
        session_factory.build_tts(load_profile())


async def test_session_builds_with_turn_detection(monkeypatch):
    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "el-test")
    session = session_factory.build_session({"vad": None}, _state())
    assert session.userdata.call_id == "call-lk"


def test_turn_taking_is_explicit_about_the_cloud_models(monkeypatch):
    # Unset, `start` on our own hosts silently picks the local turn model and no adaptive barge-in.
    monkeypatch.setattr(settings, "LIVEKIT_API_KEY", "APIkey")
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", "secret")
    th = session_factory.turn_handling(load_profile())
    assert th["interruption"]["mode"] == settings.VOICE_INTERRUPT_MODE == "adaptive"
    # 0.25 s let a cough or the agent's own echo stop it mid-sentence; a false stop now resumes after 1 s.
    assert th["interruption"]["min_duration"] == 0.4 and th["interruption"]["resume_false_interruption"]
    assert th["interruption"]["false_interruption_timeout"] == settings.VOICE_FALSE_INTERRUPTION_TIMEOUT == 1.0
    assert session_factory.turn_handling(load_profile(), "browser")["interruption"]["min_duration"] == 0.5
    assert th["preemptive_generation"] == {"enabled": True, "preemptive_tts": True}
    assert th["endpointing"]["mode"] == "dynamic"
    assert th["turn_detection"].model == "turn-detector-v1"
    monkeypatch.setattr(settings, "VOICE_PREEMPTIVE_TTS", False)
    monkeypatch.setattr(settings, "VOICE_INTERRUPT_MODE", "vad")
    th = session_factory.turn_handling(load_profile())
    assert th["preemptive_generation"]["preemptive_tts"] is False and th["interruption"]["mode"] == "vad"
    # No LiveKit keys (tests, a laptop): the local model, never a crash.
    monkeypatch.setattr(settings, "LIVEKIT_API_SECRET", "")
    assert session_factory.turn_detector_version() == "v1-mini"
    assert session_factory.turn_handling(load_profile())["turn_detection"].model == "turn-detector-v1-mini"


async def test_turn_tuning_changes_a_real_sessions_endpointing(monkeypatch):
    from agent.turn_tuning import PATIENT_ENDPOINTING, TurnTuner

    monkeypatch.setattr(settings, "ELEVENLABS_API_KEY", "el-test")
    state = _state()
    session = session_factory.build_session({"vad": None}, state)
    normal = session_factory.endpointing(state.profile)
    tuner = TurnTuner(lambda o: session.update_options(endpointing_opts=o), normal)
    tuner.on_assistant_message("What's the best number to reach you on?")
    assert session._opts.endpointing["max_delay"] == PATIENT_ENDPOINTING["max_delay"]
    tuner.on_user_message()
    assert session._opts.endpointing["max_delay"] == normal["max_delay"]
    assert session._opts.endpointing["min_delay"] == normal["min_delay"]


# ── Phase 3: fallbacks, provider health, busy lines, per-business call limit ──


async def test_claude_answers_first_and_openai_takes_over(monkeypatch):
    from livekit.agents import llm as lk_llm
    from livekit.plugins import anthropic
    from livekit.plugins import openai as lk_openai

    assert session_factory.is_claude(settings.VOICE_LLM_MODEL)
    assert not session_factory.is_claude(settings.VOICE_LLM_FALLBACK_MODEL)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")         # no Anthropic key: OpenAI answers alone
    alone = session_factory.build_llm(load_profile())
    assert isinstance(alone, lk_openai.LLM) and alone.model == settings.VOICE_LLM_FALLBACK_MODEL
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    llm = session_factory.build_llm(load_profile())
    assert isinstance(llm, lk_llm.FallbackAdapter)
    primary, fallback = llm._llm_instances
    assert isinstance(primary, anthropic.LLM) and primary.model == settings.VOICE_LLM_MODEL
    assert isinstance(fallback, lk_openai.LLM) and fallback.model == settings.VOICE_LLM_FALLBACK_MODEL


async def test_a_business_on_openai_keeps_claude_as_its_backup(monkeypatch):
    """A practice on OpenAI (the demo practices were, until 2026-12-04): the backup must still be on the other
    provider."""
    from livekit.plugins import anthropic
    from livekit.plugins import openai as lk_openai

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    p = load_profile()
    p.tenant.agent.llm_model = "gpt-4.1"
    assert session_factory.llm_chain(p) == ["gpt-4.1", settings.VOICE_LLM_MODEL]
    primary, fallback = session_factory.build_llm(p)._llm_instances
    assert isinstance(primary, lk_openai.LLM) and primary.model == "gpt-4.1"
    assert isinstance(fallback, anthropic.LLM)


async def test_claude_requests_suit_the_5_5_models(monkeypatch):
    """No temperature (Haiku 5.5 rejects it), low effort, and no prefill (the plugin only knew 4.6)."""
    from livekit.plugins import anthropic
    from livekit.plugins.anthropic import llm as anthropic_llm

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    seen = {}
    monkeypatch.setattr(anthropic.LLM, "chat", lambda self, **kw: seen.update(kw))
    claude = session_factory.llm_alone("claude-haiku-5-5", load_profile())
    assert not anthropic_llm.is_given(claude._opts.temperature)
    assert claude._opts.caching == "ephemeral"
    assert anthropic_llm._model_disables_prefill("claude-haiku-5-5")
    claude.chat(chat_ctx=None)
    assert seen["extra_kwargs"] == {"output_config": {"effort": "low"}}
    seen.clear()
    session_factory.llm_alone("claude-haiku-4-5", load_profile()).chat(chat_ctx=None)
    assert seen["extra_kwargs"] == {}                                # 4.5 rejects `effort`


async def test_claude_thinking_can_be_turned_off_for_calls(monkeypatch):
    """VOICE_LLM_THINKING=off: Haiku 5.5 answers without thinking first; models that always think are left alone
    (a disabled thinking is a 400 there)."""
    from livekit.plugins import anthropic

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    seen = {}
    monkeypatch.setattr(anthropic.LLM, "chat", lambda self, **kw: seen.update(kw))
    monkeypatch.setattr(settings, "VOICE_LLM_THINKING", "off")
    session_factory.llm_alone("claude-haiku-5-5", load_profile()).chat(chat_ctx=None)
    assert seen["extra_kwargs"] == {"output_config": {"effort": "low"}, "thinking": {"type": "disabled"}}
    seen.clear()
    session_factory.llm_alone("claude-opus-5-5", load_profile()).chat(chat_ctx=None)
    assert "thinking" not in seen["extra_kwargs"]
    seen.clear()
    monkeypatch.setattr(settings, "VOICE_LLM_THINKING", "model_default")      # read per request
    session_factory.llm_alone("claude-haiku-5-5", load_profile()).chat(chat_ctx=None)
    assert "thinking" not in seen["extra_kwargs"]


async def test_stt_falls_back_to_openai_when_deepgram_fails(monkeypatch):
    from livekit.agents import stt as lk_stt
    from livekit.plugins import deepgram, silero

    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(settings, "VOICE_STT_FALLBACK", True)
    stt = session_factory.build_stt(load_profile(), silero.VAD.load())
    assert isinstance(stt, lk_stt.FallbackAdapter)
    assert isinstance(stt._stt_instances[0], deepgram.STTv2)
    monkeypatch.setattr(settings, "VOICE_STT_FALLBACK", False)
    assert isinstance(session_factory.build_stt(load_profile(), silero.VAD.load()), deepgram.STTv2)


async def test_provider_health_is_recorded_from_a_real_session(monkeypatch):
    from types import SimpleNamespace

    from livekit.agents import AgentSession

    from agent.health import attach_provider_health

    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    state = _state()
    session = AgentSession(llm=session_factory.build_llm(state.profile), userdata=state)
    attach_provider_health(session, state)
    session.emit("error", SimpleNamespace(error=SimpleNamespace(type="llm_error", label="openai", recoverable=True)))
    session.llm.emit("llm_availability_changed", SimpleNamespace(llm=object(), available=False))
    assert state.provider_errors == {"llm": 1}
    assert state.fallbacks == {"llm": 1}


async def test_busy_line_agent_apologises_and_ends(monkeypatch):
    from agent.receptionist import BUSY_MESSAGE, BusyLineAgent

    said = []

    class Handle:
        async def wait_for_playout(self):
            return None

    class FakeSession:
        def say(self, text, **_):
            said.append(text)
            return Handle()

        def shutdown(self):
            said.append("<shutdown>")

    state = _state()
    agent = BusyLineAgent(state)
    monkeypatch.setattr(BusyLineAgent, "session", property(lambda self: FakeSession()))
    await agent.on_enter()
    assert said == [BUSY_MESSAGE.format(name=state.profile.tenant.name), "<shutdown>"]
    assert state.outcome == "busy" and state.ended_reason == "concurrency_limit"


async def test_worker_enforces_the_per_business_call_limit(redis):
    from agent import worker
    from agent.profile import VoiceProfile

    tenant = load_profile().tenant.model_copy(deep=True)
    tenant.id = "ten_busy"
    tenant.limits.max_concurrent_calls = 1
    one = CallState(call_id="room-1", profile=VoiceProfile(tenant=tenant))
    two = CallState(call_id="room-2", profile=VoiceProfile(tenant=tenant))
    assert await worker._line_free(one)
    assert not await worker._line_free(two)
    assert await worker._line_free(_state())          # the legacy .env hotel has no plan limit


# ── Landing-page live demo ─────────────────────────────────────────────────

def _participant(kind, attrs):
    from types import SimpleNamespace

    return SimpleNamespace(kind=kind, attributes=attrs)


async def test_demo_lead_comes_only_from_a_browser_token_and_only_on_a_demo_practice(monkeypatch):
    from livekit import rtc

    from agent import worker
    from agent.profile import VoiceProfile

    browser = worker._caller_attributes(_participant(rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD,
                                                     {"tenant_id": "ten_demo_au", "web_demo_lead": "dml_1"}))
    sip = worker._caller_attributes(_participant(rtc.ParticipantKind.PARTICIPANT_KIND_SIP,
                                                 {"web_demo_lead": "dml_1", "sip.trunkPhoneNumber": "+61255500123"}))
    assert browser["web_demo_lead"] == "dml_1" and sip["web_demo_lead"] is None

    monkeypatch.setattr(settings, "WEB_DEMO_TENANT_AU", "ten_demo_au")
    demo = load_profile().tenant.model_copy(update={"id": "ten_demo_au"})
    real = load_profile().tenant.model_copy(update={"id": "ten_real"})
    ctx = type("Ctx", (), {"room": type("Room", (), {"name": "demo-1"})()})()
    assert worker._call_state(ctx, browser, VoiceProfile(tenant=demo)).web_demo_lead_id == "dml_1"
    assert worker._call_state(ctx, browser, VoiceProfile(tenant=real)).web_demo_lead_id is None


async def test_noise_cancellation_is_for_phone_calls_and_the_sales_test_call(monkeypatch):
    monkeypatch.setattr(settings, "VOICE_NOISE_CANCELLATION", True)
    phone = session_factory.noise_filter("phone")
    assert phone is not None
    # Browser calls: the browser suppresses noise itself, and loading the model cost ~1.4 s on the call.
    assert session_factory.noise_filter("browser") is None
    speakers = session_factory.noise_filter("browser", echo_guard=True)   # the agent's echo on laptop speakers
    assert speakers is not None
    assert phone.options["modelPath"] != speakers.options["modelPath"]    # telephony model vs full-band BVC
    monkeypatch.setattr(settings, "VOICE_NOISE_CANCELLATION", False)
    assert session_factory.noise_filter("phone") is None


async def test_once_the_backup_voice_takes_over_it_keeps_the_call(monkeypatch):
    from livekit.agents import tts as lk_tts

    # Stock FallbackAdapter probes the failed voice and switches back mid-call: one voice, then another,
    # then the first again. Ours never probes, so the backup keeps the rest of the call.
    monkeypatch.setattr(settings, "CARTESIA_API_KEY", "ca-test")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setattr(settings, "VOICE_TTS_PROVIDER", "cartesia")
    monkeypatch.setattr(settings, "VOICE_TTS_FALLBACKS", "deepgram")
    adapter = session_factory.build_tts(load_profile())
    assert isinstance(adapter, session_factory.StickyFallbackAdapter) and isinstance(adapter, lk_tts.FallbackAdapter)
    stream = adapter.stream()
    try:
        assert stream._try_recovery(adapter._tts_instances[0]) is None
        assert all(s.recovering_stream_task is None and s.recovering_synthesize_task is None for s in adapter._status)
    finally:
        await stream.aclose()


async def test_sales_test_calls_get_noise_cancellation_too():
    import inspect

    from agent import sales

    # A tester on laptop speakers: without it, the agent's own echo interrupted it.
    assert 'noise_filter("browser", echo_guard=True)' in inspect.getsource(sales.test_call)


async def test_the_keyboard_loop_only_plays_when_asked_for(monkeypatch):
    from agent import humanize

    started = []

    class Player:
        def __init__(self, *, thinking_sound=None, ambient_sound=None):
            started.append((thinking_sound, ambient_sound))

        async def start(self, **kw):
            pass

    monkeypatch.setattr("livekit.agents.BackgroundAudioPlayer", Player)
    state = _state()
    session = type("S", (), {"on": lambda self, *a, **k: None, "agent_state": "listening"})()
    monkeypatch.setattr(settings, "VOICE_THINKING_SOUND", "voice")
    await humanize.start(None, session, state)
    monkeypatch.setattr(settings, "VOICE_THINKING_SOUND", "keyboard")
    await humanize.start(None, session, state)
    assert started[0][0] is None and started[1][0] is not None          # no typing unless asked for


async def test_demo_cap_says_the_wrap_up_then_ends_the_call():
    import asyncio

    from agent import web_demo as demo_calls

    said, ended = [], []

    class Session:
        def say(self, text, **kw):
            said.append((text, kw.get("allow_interruptions")))

    async def end(reason):
        ended.append(reason)

    wrap_up, cap = demo_calls.start_timers(Session(), 180, on_end=end)
    assert round(cap.when() - wrap_up.when()) == demo_calls.WRAP_UP_BEFORE_S
    for handle in (wrap_up, cap):          # run them now rather than wait three minutes
        handle._run()
        handle.cancel()                    # (cancel clears the callback, so only after running it)
    await asyncio.sleep(0)
    assert said == [(demo_calls.WRAP_UP_LINE, False)] and ended == ["demo_time_limit"]


# ── Phase 2.2: warm transfer ───────────────────────────────────────────────

class _IO:
    def __init__(self):
        self.enabled = True

    def set_audio_enabled(self, on):
        self.enabled = on


class _TransferCtx:
    def __init__(self):
        class Session:
            input = _IO()
            output = _IO()
        self.session = Session()


class _Sip:
    attributes = {"sip.trunkPhoneNumber": "+61290000000"}


def _fake_task(monkeypatch, *, fail: bool):
    import livekit.agents.beta.workflows as wf
    from livekit.agents.llm.tool_context import ToolError

    seen: dict = {}

    class FakeWarmTransfer:
        def __init__(self, sip_call_to=None, **kw):
            seen.update(kw, sip_call_to=sip_call_to)

        def __await__(self):
            async def run():
                if fail:
                    raise ToolError("could not dial human agent")
                return object()
            return run().__await__()

    monkeypatch.setattr(wf, "WarmTransferTask", FakeWarmTransfer)
    return seen


async def test_a_warm_transfer_briefs_staff_then_the_assistant_goes_quiet(monkeypatch):
    from agent import transfer

    monkeypatch.setattr(settings, "LIVEKIT_SIP_OUTBOUND_TRUNK_ID", "ST_abc")
    seen = _fake_task(monkeypatch, fail=False)
    state = _state()
    agent = ReceptionistAgent(state)
    ctx = _TransferCtx()
    out = await agent._warm_transfer(ctx, _Sip(), "Wants to discuss an invoice")
    assert out == transfer.CONNECTED and state.transfer == "ok" and state.outcome == "transferred"
    assert seen["sip_trunk_id"] == "ST_abc" and seen["sip_number"] == "+61290000000"
    assert seen["ringing_timeout"] == transfer.RINGING_TIMEOUT_S
    assert ctx.session.input.enabled is False and ctx.session.output.enabled is False


async def test_nobody_answering_a_warm_transfer_brings_the_caller_back(monkeypatch):
    from agent import transfer

    monkeypatch.setattr(settings, "LIVEKIT_SIP_OUTBOUND_TRUNK_ID", "ST_abc")
    _fake_task(monkeypatch, fail=True)
    state = _state()
    ctx = _TransferCtx()
    out = await ReceptionistAgent(state)._warm_transfer(ctx, _Sip(), "Billing question")
    assert out == transfer.NO_ANSWER and state.transfer == "failed" and state.outcome != "transferred"
    assert ctx.session.input.enabled is True                     # the assistant keeps the caller


# ── Phase 2.5: confirmation calls ──────────────────────────────────────────

def test_the_confirmation_agent_only_gets_the_tools_it_needs():
    from agent.confirm import ConfirmAgent, ConfirmCallState

    state = ConfirmCallState(call_id="confirm-apt_1-1", profile=load_profile(), direction="outbound",
                             caller_phone="+61412345678", appointment_id="apt_1")
    agent = ConfirmAgent(state, "tomorrow at 10 30 a.m.")
    names = {_name(t) for t in agent.tools}
    assert {"confirm_appointment", "end_call"} <= names
    assert names - {"confirm_appointment", "end_call"} <= {"check_availability", "reschedule_appointment",
                                                           "cancel_appointment", "take_message"}
    assert "book_appointment" not in names and "transfer_to_human" not in names
    assert "they did not call you" in agent.instructions


async def test_confirming_records_the_outcome():
    from agent.confirm import ConfirmAgent, ConfirmCallState, status_for

    state = ConfirmCallState(call_id="confirm-apt_1-1", profile=load_profile(), direction="outbound",
                             caller_phone="+61412345678", appointment_id="apt_1", answered=True, amd="human")
    agent = ConfirmAgent(state, "tomorrow at 10 30 a.m.")
    assert status_for(state) == "no_decision"
    await agent.confirm_appointment(None)
    assert state.confirmed and status_for(state) == "confirmed"


# ── 2026-11-30: Flux, language switching, filler turns, one voice per call ────

def test_flux_listens_to_english_and_decides_the_end_of_turn(monkeypatch):
    from livekit.plugins import deepgram

    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setattr(settings, "VOICE_STT_FALLBACK", False)
    p = load_profile()
    stt = session_factory.build_stt(p)
    assert isinstance(stt, deepgram.STTv2) and stt._opts.model == "flux-general-en"
    assert stt._opts.eot_threshold == settings.VOICE_FLUX_EOT_THRESHOLD == 0.8
    assert stt._opts.eager_eot_threshold == 0.5 and stt._opts.eot_timeout_ms == 3000
    assert list(stt._opts.keyterm) == list(p.keyterms)
    th = session_factory.turn_handling(p)
    assert th["turn_detection"] == "stt" and th["endpointing"]["min_delay"] == 0.0     # Flux already waited
    # Rollback: nova-3 and LiveKit's turn model, as before.
    monkeypatch.setattr(settings, "VOICE_STT_MODEL", "nova-3")
    assert isinstance(session_factory.build_stt(p), deepgram.STT)
    th = session_factory.turn_handling(p)
    assert th["turn_detection"] != "stt" and th["endpointing"]["min_delay"] == settings.VOICE_ENDPOINTING_MIN_DELAY


def test_another_language_listens_with_nova_3_and_speaks_with_a_multilingual_voice(monkeypatch):
    from livekit.agents import tts as lk_tts
    from livekit.plugins import cartesia, deepgram
    from livekit.plugins import openai as lk_openai

    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setattr(settings, "CARTESIA_API_KEY", "sk_car_test")
    monkeypatch.setattr(settings, "VOICE_STT_FALLBACK", False)
    p = load_profile()
    stt = session_factory.build_stt(p, language="bn")
    assert isinstance(stt, deepgram.STT) and stt._opts.language == "bn" and not stt._opts.keyterm
    # English-only voices (Deepgram, Kokoro) are left out; OpenAI's speaks any language, so it's the backup.
    assert session_factory.tts_chain(p, "bn") == ["cartesia", "openai"]
    tts = session_factory.build_tts(p, language="bn")
    assert isinstance(tts, lk_tts.FallbackAdapter)
    main, backup = tts._tts_instances
    assert isinstance(main, cartesia.TTS) and main._opts.language == "bn" and isinstance(backup, lk_openai.TTS)
    th = session_factory.turn_handling(p, language="bn")
    assert th["turn_detection"] != "stt" and th["endpointing"]["min_delay"] >= 0.5


def test_a_voice_out_of_credits_is_skipped_so_the_call_keeps_one_voice(monkeypatch):
    from agent import voice_health

    monkeypatch.setattr(settings, "CARTESIA_API_KEY", "sk_car_test")
    monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "dg-test")
    monkeypatch.setattr(settings, "VOICE_TTS_PROVIDER", "cartesia")      # the main voice runs out of credits
    monkeypatch.setattr(settings, "VOICE_TTS_FALLBACKS", "deepgram")
    p = load_profile()
    voice_health.reset()
    try:
        assert session_factory.tts_chain(p)[:2] == ["cartesia", "deepgram"]
        voice_health.mark_down("cartesia", "402 Model credits limit reached")
        assert session_factory.tts_chain(p)[0] == "deepgram"
        assert session_factory.spoken_voice(p).startswith("deepgram:")         # the greeting is cached in it too
        monkeypatch.setattr(settings, "DEEPGRAM_API_KEY", "")
        monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
        assert session_factory.tts_chain(p) == ["cartesia"]                    # nothing else: try it anyway
    finally:
        voice_health.reset()


def test_switch_language_hands_the_call_over_and_back():
    from livekit.agents import tts as lk_tts

    state = _state()
    agent = ReceptionistAgent(state)
    bengali = agent.switch_to("Bangla")
    assert isinstance(bengali, ReceptionistAgent) and bengali.language == "bn" and bengali.resumed
    assert state.language == "bn" and state.languages == ["en", "bn"] and state.speaking_language == "bn"
    assert "# Language now: Bengali" in bengali.instructions and "বাংলা" in bengali.instructions
    assert bengali.switch_to("Bengali").startswith("The call is already in Bengali")
    english = bengali.switch_to("English")
    assert isinstance(english, ReceptionistAgent) and english.language == "" and english.resumed
    assert state.languages == ["en", "bn", "en"] and state.speaking_language == "en"
    assert "# Language now" not in english.instructions
    assert isinstance(bengali.tts, lk_tts.TTS)


def test_switch_language_says_no_kindly_when_it_cant(monkeypatch):
    state = _state()
    agent = ReceptionistAgent(state)
    refusal = agent.switch_to("Cantonese")
    assert isinstance(refusal, str) and "can't speak Cantonese" in refusal and "message" in refusal
    assert state.languages == [] and state.language == ""
    monkeypatch.setattr(settings, "VOICE_LANGUAGE_SWITCH", False)
    assert "only speak English" in agent.switch_to("Bengali")


@pytest.mark.parametrize("text, filler", [
    ("So", True), ("So…", True), ("Um,", True), ("Uh, and", True), ("Okay so", True), ("Well, um", True),
    ("Okay.", False), ("So?", False), ("Hello?", False), ("No", False), ("Yes", False),
    ("So I want to book a clean", False), ("", False),
])
def test_filler_only_turns(text, filler):
    from agent.receptionist import is_filler_only

    assert is_filler_only(text) is filler


@pytest.mark.parametrize("said", ["No. Thank you.", "No, thanks.", "no thank you", "Bye!"])
def test_punctuated_goodbyes_let_the_call_end(said):
    from agent.receptionist import caller_ready_to_end

    class Msg:
        def __init__(self, role, text):
            self.type, self.role, self.text_content, self.id = "message", role, text, text

    ctx = type("Ctx", (), {"items": [Msg("assistant", "Are you still there? I'm here to help."), Msg("user", said)]})()
    assert caller_ready_to_end(ctx)


def test_call_document_has_languages_and_false_interruptions():
    from agent.persistence import call_document

    state = _state()
    doc = call_document(state, final=False)
    assert doc["languages"] == ["en"] and doc["false_interruptions"] == 0 and doc["audio_stall_details"] == []
    state.languages, state.false_interruptions = ["en", "bn"], 2
    doc = call_document(state, final=True)
    assert doc["languages"] == ["en", "bn"] and doc["false_interruptions"] == 2


async def test_the_agent_voice_has_a_one_second_buffer():
    # livekit-agents queues 200 ms of the agent's voice: a 200 ms+ stall of the call's loop was a gap mid-sentence.
    from livekit import rtc
    from livekit.agents.voice.room_io import _output

    from agent.health import install_output_buffer

    assert settings.VOICE_OUTPUT_BUFFER_MS == 1000
    seen = []

    class Source:
        def __init__(self, rate, channels, queue_size_ms=1000):
            seen.append(queue_size_ms)

    real = rtc.AudioSource
    try:
        rtc.AudioSource = Source   # type: ignore[misc, assignment]
        assert install_output_buffer(1000) and install_output_buffer(1000)          # idempotent
        _output._ParticipantAudioOutput(None, sample_rate=24000, num_channels=1,  # type: ignore[arg-type]
                                        track_publish_options=rtc.TrackPublishOptions())
    finally:
        rtc.AudioSource = real     # type: ignore[misc]
    assert seen == [200, 1000]       # livekit's own source, replaced by ours before the track is published


async def test_llm_clients_share_one_tls_setup_built_before_the_call(monkeypatch):
    # Building it inside a call cost ~0.4 s of CPU on the call's loop while the greeting played.
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr(session_factory, "_openai_client", None)
    monkeypatch.setattr(session_factory, "_anthropic_client", None)
    ctx = session_factory.ssl_context()
    assert session_factory.ssl_context() is ctx
    for client in (session_factory.openai_client(), session_factory.anthropic_client()):
        pool = client._client._transport._pool                    # httpx → httpcore
        assert pool._ssl_context is ctx


class _FakeSession:
    """What offer_language touches on an AgentSession."""

    def __init__(self, agent=None):
        self.current_agent = agent
        self.vad = None
        self.interrupted = 0
        self.handed_to = None

    def interrupt(self):
        self.interrupted += 1

    def update_agent(self, agent):
        self.handed_to = agent


def _spotting_agent():
    from livekit.agents import llm as lk_llm

    from agent.language_spot import LanguageSpotter

    state = _state()
    state.spotter = LanguageSpotter(transcribe=lambda wav, s: None)
    ctx = lk_llm.ChatContext()
    ctx.add_message(role="assistant", content="Thanks for calling. How can I help?")
    garbled = ctx.add_message(role="user", content="I'm a tea bath")      # Flux's guess at Bangla
    agent = ReceptionistAgent(state, chat_ctx=ctx)
    return state, agent, garbled


def test_a_caller_heard_speaking_bangla_is_asked_in_bangla_with_their_own_words():
    from core import languages

    state, agent, garbled = _spotting_agent()
    session = _FakeSession(agent)
    bengali = agent.offer_language(languages.find("bn"), "আমার দাঁতে ব্যথা", garbled, session=session)
    assert isinstance(bengali, ReceptionistAgent) and bengali.language == "bn" and bengali.offer and bengali.resumed
    assert session.handed_to is bengali and session.interrupted == 1
    assert state.language_spotted == "bn" and state.languages == ["en", "bn"]
    assert state.spotter.mode == "verify" and state.spotter.offered == "bn"     # their answer is read too
    said = [m.text_content for m in bengali.chat_ctx.items if getattr(m, "role", "") == "user"]
    assert said == ["আমার দাঁতে ব্যথা"]                                          # not "I'm a tea bath"
    assert "# Language now: Bengali" in bengali.instructions


def test_the_offer_is_made_once_and_never_over_a_running_tool_or_another_agent():
    from core import languages

    state, agent, garbled = _spotting_agent()
    state.tool_running = True
    assert agent.offer_language(languages.find("hi"), "नमस्ते", garbled, session=_FakeSession(agent)) is None
    state.tool_running = False
    assert agent.offer_language(languages.find("hi"), "नमस्ते", garbled, session=_FakeSession(object())) is None
    assert agent.offer_language(languages.find("hi"), "नमस्ते", garbled, session=_FakeSession(agent)) is not None
    assert agent.offer_language(languages.find("bn"), "আমি", garbled, session=_FakeSession(agent)) is None
    assert state.languages == ["en", "hi"]


def test_the_offer_asks_in_the_language_and_keeps_english_one_step_away():
    from agent.receptionist import offer_instructions
    from core import languages

    text = offer_instructions(languages.find("bn"))
    assert "Bengali (বাংলা)" in text and "switch_language with English" in text and "Don't greet" in text


def test_spotting_starts_only_for_english_practices_with_it_switched_on(monkeypatch):
    from agent import language_spot
    from agent.worker import _call_state

    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    room = type("Room", (), {"name": "call-1"})()
    ctx = type("Ctx", (), {"room": room})()
    caller = {"is_sip": True, "caller": "+447700900123", "dialed": "+442079460418", "sip_call_id": "s",
              "sip_trunk_id": "t"}
    assert isinstance(_call_state(ctx, caller, load_profile()).spotter, language_spot.LanguageSpotter)
    monkeypatch.setattr(settings, "VOICE_LANGUAGE_DETECT", False)
    assert _call_state(ctx, caller, load_profile()).spotter is None


def _speechify_practice(country: str, voice_provider: str = "speechify", voice_id: str = "", lang: str = "en-GB"):
    from types import SimpleNamespace

    base = load_profile()
    agent = base.tenant.agent.model_copy(update={"voice_provider": voice_provider, "voice_id": voice_id})
    tenant = base.tenant.model_copy(update={"agent": agent, "country": country})
    return SimpleNamespace(tenant=tenant, voice_provider=voice_provider, voice_id=voice_id, tts_language=lang)


def test_speechify_simba_3_5_is_the_main_voice_in_the_practices_accent(monkeypatch):
    """2026-12-03: Speechify Simba 3.5 speaks first, Deepgram Aura then Cartesia behind it. A UK or Irish practice
    gets the British voice; a voice id picked for another provider never reaches Speechify."""
    from livekit.agents import tts as lk_tts
    from livekit.plugins import speechify

    _voices(monkeypatch, VOICE_TTS_PROVIDER="speechify", VOICE_TTS_FALLBACKS="deepgram,cartesia",
            SPEECHIFY_API_KEY="sk-speechify", DEEPGRAM_API_KEY="dg-test", CARTESIA_API_KEY="ca-test",
            SPEECHIFY_MODEL="simba-3.5", SPEECHIFY_VOICE_ID="harper_32", SPEECHIFY_VOICE_ID_GB="beatrice_32",
            SPEECHIFY_VOICE_ID_AU="")
    gb = _speechify_practice("GB")
    assert session_factory.tts_chain(gb) == ["speechify", "deepgram", "cartesia"]
    tts = session_factory._tts_for("speechify", gb)
    assert isinstance(tts, speechify.TTS)
    assert tts._opts.model == "simba-3.5" and tts._opts.voice_id == "beatrice_32" and tts._opts.language == "en-GB"
    assert tts._opts.text_normalization is False          # agent/speech.py already wrote the numbers out
    assert session_factory._tts_for("speechify", _speechify_practice("IE", lang="en-IE"))._opts.voice_id == "beatrice_32"
    assert session_factory._tts_for("speechify", _speechify_practice("AU", lang="en-AU"))._opts.voice_id == "harper_32"
    # The practice's own Speechify voice wins; an Aura model name stored for Deepgram is never sent to Speechify.
    assert session_factory._tts_for("speechify", _speechify_practice("GB", voice_id="imogen_32"))._opts.voice_id == \
        "imogen_32"
    assert session_factory._tts_for("speechify", _speechify_practice("GB", "deepgram", "aura-2-pandora-en")
                                    )._opts.voice_id == "beatrice_32"
    assert session_factory.spoken_voice(gb) == "speechify:beatrice_32"
    assert isinstance(session_factory.build_tts(gb), lk_tts.FallbackAdapter)
    # Without a key it is skipped, and the call starts on Deepgram.
    monkeypatch.setattr(settings, "SPEECHIFY_API_KEY", "")
    assert session_factory.tts_chain(gb) == ["deepgram", "cartesia"]


def test_simba_3_5_streams_instead_of_waiting_for_each_whole_sentence():
    """livekit-plugins-speechify 1.8.6 only streamed simba-3.0 / 3.2; any other model took the unstreamed route."""
    from livekit.plugins.speechify import tts as speechify_tts

    assert speechify_tts._supports_streaming_marks("simba-3.5")
    assert speechify_tts._supports_streaming_marks("simba-3.2")
    assert not speechify_tts._supports_streaming_marks("simba-english")


def test_a_switched_call_stays_on_speechify_only_in_a_language_simba_speaks(monkeypatch):
    from livekit.agents import tts as lk_tts
    from livekit.plugins import cartesia, speechify

    _voices(monkeypatch, VOICE_TTS_PROVIDER="speechify", VOICE_TTS_FALLBACKS="deepgram,cartesia",
            SPEECHIFY_API_KEY="sk-speechify", DEEPGRAM_API_KEY="dg-test", CARTESIA_API_KEY="ca-test")
    p = _speechify_practice("GB")
    assert session_factory.tts_chain(p, "es") == ["speechify", "cartesia"]       # Deepgram's voices: English only
    tts = session_factory.build_tts(p, language="es")
    assert isinstance(tts, lk_tts.FallbackAdapter)
    main, backup = tts._tts_instances
    assert isinstance(main, speechify.TTS) and main._opts.language == "es" and isinstance(backup, cartesia.TTS)
    # Kannada: Cartesia speaks it, Simba 3.5 doesn't, so Speechify sits this call out.
    assert session_factory._tts_for("speechify", p, "kn") is None
    assert isinstance(session_factory.build_tts(p, language="kn"), cartesia.TTS)
    # Bengali: Simba 3.5 lists it but it sounded poor (2026-12-03), so Cartesia speaks it.
    assert session_factory._tts_for("speechify", p, "bn") is None
    assert isinstance(session_factory.build_tts(p, language="bn"), cartesia.TTS)
    monkeypatch.setattr(settings, "SPEECHIFY_LANGUAGES_OFF", "bn, ES")
    assert session_factory._tts_for("speechify", p, "es-ES") is None


def test_a_switched_call_skips_speechify_when_its_model_cant_speak_the_language(monkeypatch):
    monkeypatch.setattr(settings, "SPEECHIFY_LANGUAGES_OFF", "")
    monkeypatch.setattr(settings, "SPEECHIFY_MODEL", "simba-3.5")
    assert session_factory.speechify_speaks("es") and session_factory.speechify_speaks("hi")
    monkeypatch.setattr(settings, "SPEECHIFY_MODEL", "simba-3.0")
    assert session_factory.speechify_speaks("es") and not session_factory.speechify_speaks("hi")
    monkeypatch.setattr(settings, "SPEECHIFY_MODEL", "simba-3.2")                 # English only
    assert not session_factory.speechify_speaks("es") and session_factory.speechify_speaks("en-GB")
