"""Plan 2026-11-29 §1–2: the agent's "hmm" / "mm-hmm" instead of the keyboard loop, and audio-stall counting."""

import asyncio
import logging
import random
from types import SimpleNamespace

import numpy as np
import pytest

from agent import humanize
from agent.health import StallCounter, attach_stall_counter
from config import Settings, settings


# ── Settings ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    (True, "voice"), (False, "off"), ("true", "voice"), ("false", "off"), ("1", "voice"), ("", "off"),
    ("voice", "voice"), ("keyboard", "keyboard"), ("off", "off"),
])
def test_the_old_true_false_thinking_sound_still_works(raw, expected):
    # Existing .env files say VOICE_THINKING_SOUND=true: that now means the agent's own "hmm".
    assert Settings(VOICE_THINKING_SOUND=raw).VOICE_THINKING_SOUND == expected


def test_barge_in_is_less_jumpy_by_default():
    s = Settings()
    assert s.VOICE_INTERRUPT_MIN_DURATION == 0.4 and s.VOICE_INTERRUPT_MIN_DURATION_BROWSER == 0.5
    assert s.VOICE_FALSE_INTERRUPTION_TIMEOUT == 1.0
    assert s.VOICE_BACKCHANNELS == "browser"


# ── Clips ────────────────────────────────────────────────────────────────────

def _tone(seconds: float, rate: int = 24_000, amp: int = 8000) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.int16)


def test_a_clip_is_trimmed_faded_and_at_the_background_rate():
    silence = np.zeros(12_000, dtype=np.int16)                        # 0.5 s each side at 24 kHz
    pcm = np.concatenate([silence, _tone(0.3), silence]).tobytes()
    clip, rate, channels = humanize.trim_clip(pcm, 24_000, 1)
    samples = np.frombuffer(clip, dtype=np.int16)
    assert (rate, channels) == (48_000, 1)
    seconds = samples.size / rate
    assert 0.3 <= seconds <= 0.3 + 2 * humanize.PAD_MS / 1000 + 0.01  # the silence is gone, a little padding kept
    assert abs(int(samples[0])) < 200 and abs(int(samples[-1])) < 200  # faded in and out: no click


def test_a_long_rendering_is_capped_and_silence_gives_no_clip():
    clip, rate, _ = humanize.trim_clip(_tone(2.0).tobytes(), 24_000, 1)
    assert len(clip) / 2 / rate <= humanize.MAX_CLIP_MS / 1000 + 0.01
    assert humanize.trim_clip(np.zeros(24_000, dtype=np.int16).tobytes(), 24_000, 1)[0] == b""
    assert humanize.trim_clip(b"", 24_000, 1)[0] == b""


def test_stereo_is_mixed_down():
    mono = _tone(0.2)
    stereo = np.repeat(mono, 2).tobytes()
    clip, rate, channels = humanize.trim_clip(stereo, 24_000, 2)
    assert channels == 1 and clip


def test_a_clip_never_repeats_twice_in_a_row():
    clips = humanize.ClipSet(rng=random.Random(3))
    clips.entries = {t: (b"\x01\x00", 48_000, 1) for t in humanize.THINKING}
    picks = [clips.pick(humanize.THINKING) for _ in range(40)]
    assert all(a != b for a, b in zip(picks, picks[1:]))
    assert clips.pick(("Not rendered.",)) is None                   # not rendered yet: nothing plays


async def test_clips_are_cached_per_voice_and_trimmed(monkeypatch):
    from agent import greeting

    rendered = []

    class TTS:
        provider, model, sample_rate = "cartesia", "sonic-3", 24_000

    async def fake_render(key, text, tts, *, post=None, label=""):
        rendered.append((text, label))
        pcm, rate, ch = post(np.concatenate([np.zeros(4000, dtype=np.int16), _tone(0.25)]).tobytes(), 24_000, 1)
        greeting._memory[key] = (pcm, rate, ch)

    monkeypatch.setattr(greeting, "render", fake_render)

    async def no_shared(key):
        return None

    monkeypatch.setattr(greeting, "load_shared", no_shared)
    clips = humanize.ClipSet(TTS(), "cartesia:voice-a")
    await clips.prepare(("Hmm.", "Mm-hmm."))
    assert set(clips.entries) == {"Hmm.", "Mm-hmm."} and all(e[1] == 48_000 for e in clips.entries.values())
    assert rendered == [("Hmm.", "Sound clip"), ("Mm-hmm.", "Sound clip")]
    assert humanize.clip_key("Hmm.", TTS(), "cartesia:voice-a") != humanize.clip_key("Hmm.", TTS(), "cartesia:voice-b")


async def test_missing_clips_wait_until_the_agent_is_silent(monkeypatch):
    # Rendering a clip while the greeting streams is two Cartesia requests at once: a 429 and a slow greeting.
    from agent import greeting

    rendered: list[str] = []
    speaking = [True]

    class TTS:
        provider, model, sample_rate = "cartesia", "sonic-3", 24_000

    async def fake_render(key, text, tts, *, post=None, label=""):
        assert not speaking[0], "rendered while the agent was speaking"
        rendered.append(text)
        greeting._memory[key] = post(_tone(0.25).tobytes(), 24_000, 1)

    async def no_shared(key):
        return None

    monkeypatch.setattr(greeting, "render", fake_render)
    monkeypatch.setattr(greeting, "load_shared", no_shared)
    cached = humanize.clip_key("Hmm.", TTS(), "cartesia:voice-q")
    greeting._memory[cached] = (b"\x01\x00", 48_000, 1)
    clips = humanize.ClipSet(TTS(), "cartesia:voice-q", quiet=lambda: not speaking[0])
    task = asyncio.create_task(clips.prepare(("Hmm.", "Mm-hmm.")))
    await asyncio.sleep(0.3)
    assert "Hmm." in clips.entries and rendered == []                 # cached: ready at once; missing: waits
    speaking[0] = False
    await asyncio.wait_for(task, 2)
    assert rendered == ["Mm-hmm."] and "Mm-hmm." in clips.entries


# ── PauseFiller ──────────────────────────────────────────────────────────────

class FakeSession:
    def __init__(self) -> None:
        self.handlers: dict = {}
        self.agent_state = "listening"
        self.user_state = "listening"

    def on(self, name, fn=None):
        self.handlers.setdefault(name, []).append(fn)
        return fn

    def emit(self, name, **kw):
        ev = SimpleNamespace(**kw)
        if name == "agent_state_changed":
            self.agent_state = kw["new_state"]
        if name == "user_state_changed":
            self.user_state = kw["new_state"]
        for fn in self.handlers.get(name, []):
            fn(ev)


class Handle:
    def __init__(self) -> None:
        self.stopped = False

    def done(self) -> bool:
        return self.stopped

    def stop(self) -> None:
        self.stopped = True


def _clips():
    clips = humanize.ClipSet(rng=random.Random(1))
    clips.entries = {t: (b"\x01\x00", 48_000, 1) for t in humanize.ALL_CLIPS}
    return clips


def _player():
    played: list = []

    def play(text, volume):
        h = Handle()
        played.append((text, volume, h))
        return h
    return played, play


async def _turn(session, filler, *, slow: bool, tool: bool = False, state=None):
    session.emit("agent_state_changed", new_state="thinking")
    if state is not None:
        state.tool_running = tool
    if slow:
        filler.fire()                       # what the timer does when the reply is still not speaking
    session.emit("agent_state_changed", new_state="speaking")
    session.emit("agent_state_changed", new_state="listening")


async def test_a_slow_reply_gets_one_hmm_and_a_fast_one_none():
    session, state = FakeSession(), SimpleNamespace(tool_running=False, sounds={})
    played, play = _player()
    filler = humanize.PauseFiller(session, _clips(), state, play, after_s=0.8)
    await _turn(session, filler, slow=False)
    assert played == []
    await _turn(session, filler, slow=True)
    assert len(played) == 1 and played[0][0] in humanize.THINKING and state.sounds == {"pause": 1}
    assert played[0][2].stopped                                       # faded out when the reply started


async def test_never_two_turns_in_a_row_and_never_during_a_tool():
    session, state = FakeSession(), SimpleNamespace(tool_running=False, sounds={})
    played, play = _player()
    filler = humanize.PauseFiller(session, _clips(), state, play, after_s=0.8)
    await _turn(session, filler, slow=True)
    await _turn(session, filler, slow=True)                           # the very next turn: quiet
    assert len(played) == 1
    await _turn(session, filler, slow=True, tool=True, state=state)   # a tool's own "one sec" covers it
    assert len(played) == 1
    state.tool_running = False
    await _turn(session, filler, slow=True)
    assert len(played) == 2


async def test_the_timer_only_fires_while_still_thinking():
    session, state = FakeSession(), SimpleNamespace(tool_running=False, sounds={})
    played, play = _player()
    humanize.PauseFiller(session, _clips(), state, play, after_s=0.05)    # listens to the session's events
    session.emit("agent_state_changed", new_state="thinking")
    session.emit("agent_state_changed", new_state="speaking")         # the reply came in time
    await asyncio.sleep(0.1)
    assert played == []
    session.emit("agent_state_changed", new_state="listening")
    session.emit("agent_state_changed", new_state="listening")
    session.emit("agent_state_changed", new_state="thinking")
    await asyncio.sleep(0.1)                                          # slow: the timer plays the "hmm"
    assert len(played) == 1


async def test_no_hmm_after_a_person_takes_over():
    session, state = FakeSession(), SimpleNamespace(tool_running=False, sounds={}, human_in_control=True)
    played, play = _player()
    filler = humanize.PauseFiller(session, _clips(), state, play, after_s=0.8)
    await _turn(session, filler, slow=True)
    assert played == []


# ── Backchannels ─────────────────────────────────────────────────────────────

def _opportunity(margin: float, language: str = "en"):
    return SimpleNamespace(probability=0.9, threshold=0.5, end_of_turn_probability=0.5 - margin,
                           end_of_turn_threshold=0.5, language=language)


def _backchanneler(now):
    session, state = FakeSession(), SimpleNamespace(sounds={})
    played, play = _player()
    bc = humanize.Backchanneler(session, _clips(), state, play, clock=lambda: now[0])
    return session, state, played, bc


def test_mm_hmm_only_after_they_have_talked_a_while_and_not_too_often():
    now = [100.0]
    session, state, played, bc = _backchanneler(now)
    session.emit("user_state_changed", new_state="speaking")
    now[0] += 1.0
    bc.on_opportunity(_opportunity(0.4))                              # only 1 s in: too soon
    assert played == []
    now[0] += 2.0
    bc.on_opportunity(_opportunity(0.4))
    assert len(played) == 1 and played[0][1] == humanize.BACKCHANNEL_VOLUME
    now[0] += 3.0
    bc.on_opportunity(_opportunity(0.4))                              # 3 s after the last: too often
    assert len(played) == 1
    now[0] += humanize.BACKCHANNEL_GAP_S
    bc.on_opportunity(_opportunity(0.4))
    assert len(played) == 2 and state.sounds == {"backchannel": 2}


def test_the_risky_words_only_when_they_are_clearly_still_going():
    now = [0.0]
    session, _, played, bc = _backchanneler(now)
    session.emit("user_state_changed", new_state="speaking")
    for i in range(30):
        now[0] += humanize.BACKCHANNEL_GAP_S + 0.1
        bc.on_opportunity(_opportunity(0.1))                          # small margin: safe sounds only
    assert played and all(p[0] in humanize.BACKCHANNEL_SAFE for p in played)
    count = len(played)
    now[0] += humanize.BACKCHANNEL_GAP_S + 0.1
    bc.on_opportunity(_opportunity(0.0))                              # a reply is imminent: stay quiet
    assert len(played) == count


def test_no_mm_hmm_while_the_agent_talks_in_another_language_or_after_a_takeover():
    now = [0.0]
    session, state, played, bc = _backchanneler(now)
    session.emit("user_state_changed", new_state="speaking")
    now[0] += 5.0
    session.agent_state = "speaking"
    bc.on_opportunity(_opportunity(0.4))
    session.agent_state = "listening"
    bc.on_opportunity(_opportunity(0.4, language="es"))
    state.human_in_control = True
    bc.on_opportunity(_opportunity(0.4))
    assert played == []


def test_a_new_agent_turn_resets_the_talk_timer_and_stops_the_clip():
    now = [0.0]
    session, _, played, bc = _backchanneler(now)
    session.emit("user_state_changed", new_state="speaking")
    now[0] += 3.0
    bc.on_opportunity(_opportunity(0.4))
    session.emit("user_state_changed", new_state="listening")         # they finished; the agent replies
    session.emit("agent_state_changed", new_state="thinking")
    assert played[0][2].stopped
    session.emit("agent_state_changed", new_state="listening")
    now[0] += humanize.BACKCHANNEL_GAP_S + 1
    bc.on_opportunity(_opportunity(0.4))                              # they haven't started talking again
    assert len(played) == 1


def test_backchannels_are_browser_only_until_switched_on(monkeypatch):
    monkeypatch.setattr(settings, "VOICE_BACKCHANNELS", "browser")
    assert humanize.backchannels_enabled("browser") and not humanize.backchannels_enabled("phone")
    monkeypatch.setattr(settings, "VOICE_BACKCHANNELS", "all")
    assert humanize.backchannels_enabled("phone")
    monkeypatch.setattr(settings, "VOICE_BACKCHANNELS", "off")
    assert not humanize.backchannels_enabled("browser")


def test_the_backchannel_hook_exists_in_the_pinned_livekit():
    from tests.conftest import livekit_agents_importable

    if not livekit_agents_importable():
        pytest.skip("livekit-agents can't be imported on this machine")
    from livekit.agents.voice.agent_activity import AgentActivity

    # livekit-agents 1.8.6 computes backchannel opportunities and leaves this hook a no-op. If an upgrade
    # renames it, this fails: backchannels would otherwise go quietly silent.
    assert callable(getattr(AgentActivity, "on_agent_backchannel_opportunity", None))
    assert humanize.install_backchannel_hook() and humanize.install_backchannel_hook()   # idempotent
    calls = []
    session = object.__new__(type("S", (), {}))
    humanize._listeners[session] = calls.append
    activity = object.__new__(AgentActivity)
    activity._session = session
    AgentActivity.on_agent_backchannel_opportunity(activity, "ev")
    assert calls == ["ev"]


# ── Tone and pace (VOICE_EXPRESSIVE) ─────────────────────────────────────────

class FakeTTS:
    def __init__(self) -> None:
        self.updates: list = []

    def update_options(self, **kw):
        self.updates.append(kw)


def _say(session, now, text, seconds):
    session.emit("user_state_changed", new_state="speaking")
    now[0] += seconds
    session.emit("user_state_changed", new_state="listening")
    session.emit("user_input_transcribed", transcript=text, is_final=True)


def test_the_voice_turns_calm_when_they_mention_pain_and_back_after_a_few_replies():
    now = [0.0]
    session, tts = FakeSession(), FakeTTS()
    humanize.ExpressiveVoice(session, tts, clock=lambda: now[0])
    _say(session, now, "Hi, I've got a really bad toothache and my face is swollen", 3.5)
    assert tts.updates[-1]["emotion"] == humanize.CALM
    for _ in range(humanize.CALM_TURNS):
        _say(session, now, "Yes that's right, Tuesday works for me", 2.5)
    assert tts.updates[-1]["emotion"] == []                           # back to the voice's own tone


def test_the_pace_follows_a_slow_or_fast_talker_and_only_changes_when_needed():
    now = [0.0]
    session, tts = FakeSession(), FakeTTS()
    humanize.ExpressiveVoice(session, tts, clock=lambda: now[0])
    _say(session, now, "I would like to book an appointment for my son please", 6.0)     # ~1.8 words/s
    assert tts.updates[-1]["speed"] == humanize.SLOW_SPEED
    count = len(tts.updates)
    _say(session, now, "and could it be on a Tuesday morning if possible", 5.5)         # still slow: no change
    assert len(tts.updates) == count
    _say(session, now, "actually could you also tell me whether you do Invisalign at your clinic there", 3.5)
    assert tts.updates[-1]["speed"] == humanize.FAST_SPEED
    _say(session, now, "partial words", 0.5)                                            # too short to judge
    assert tts.updates[-1]["speed"] == humanize.FAST_SPEED


def test_only_a_sonic_3_engine_gets_the_controls():
    cartesia = type("TTS", (), {"__module__": "livekit.plugins.cartesia.tts", "model": "sonic-3"})()
    aura = type("TTS", (), {"__module__": "livekit.plugins.deepgram.tts", "model": "aura-2"})()
    adapter = type("FallbackAdapter", (), {"__module__": "livekit.agents.tts.fallback_adapter",
                                           "_tts_instances": [cartesia, aura]})()
    assert humanize.cartesia_engine(cartesia) is cartesia and humanize.cartesia_engine(adapter) is cartesia
    assert humanize.cartesia_engine(aura) is None and humanize.cartesia_engine(None) is None


# ── Audio stalls ─────────────────────────────────────────────────────────────

def _blocked(ms: float, cpu_share: float) -> logging.LogRecord:
    rec = logging.LogRecord("livekit.agents", logging.WARNING, __file__, 1,
                            "event loop blocked for %.0fms%s; synchronous work …", (ms, ""), None)
    rec.duration, rec.cpu_time = ms / 1000, ms / 1000 * cpu_share
    return rec


def test_stalls_are_counted_and_starvation_told_apart():
    state = SimpleNamespace(audio_stalls=0, audio_stall_max_ms=0, audio_stalls_starved=0, call_id="c1")
    counter = StallCounter(state, 250)
    counter.emit(_blocked(120, 0.0))                                  # under the threshold
    counter.emit(_blocked(4907, 0.0))                                 # the process wasn't even scheduled
    counter.emit(_blocked(400, 0.9))                                  # our own slow code
    other = logging.LogRecord("livekit.agents", logging.WARNING, __file__, 1, "something else", (), None)
    counter.emit(other)
    assert (state.audio_stalls, state.audio_stall_max_ms, state.audio_stalls_starved) == (2, 4907, 1)


def test_a_stall_keeps_the_innermost_frames_of_its_stack():
    """The 0.3-0.5 s freezes on demo calls all ended in LiveKit's FFI: the frames above it say which call it was."""
    state = SimpleNamespace(audio_stalls=0, audio_stall_max_ms=0, audio_stalls_starved=0, call_id="c3",
                            audio_stall_details=[])
    rec = _blocked(494, 0.4)
    rec.stack = "\n".join([
        'File "/opt/venv/lib/python3.12/site-packages/livekit/agents/voice/room_io/_output.py", line 120, in capture_frame',
        'File "/opt/venv/lib/python3.12/site-packages/livekit/rtc/audio_source.py", line 160, in capture_frame',
        'File "/opt/venv/lib/python3.12/site-packages/livekit/rtc/_ffi_client.py", line 295, in request',
    ])
    StallCounter(state, 250).emit(rec)
    assert state.audio_stall_details[0]["stack"] == ["room_io/_output.py:120 capture_frame",
                                                     "rtc/audio_source.py:160 capture_frame",
                                                     "rtc/_ffi_client.py:295 request"]


def test_the_counter_hears_livekits_logger_and_detaches(caplog):
    state = SimpleNamespace(audio_stalls=0, audio_stall_max_ms=0, audio_stalls_starved=0, call_id="c2")
    detach = attach_stall_counter(state, 250)
    logging.getLogger("livekit.agents").handle(_blocked(900, 0.0))
    with caplog.at_level(logging.WARNING, logger="agent.health"):
        detach()
    assert state.audio_stalls == 1 and "machine was overloaded" in caplog.text
    logging.getLogger("livekit.agents").handle(_blocked(900, 0.0))
    assert state.audio_stalls == 1                                    # detached
    assert attach_stall_counter(state, 0)() is None                   # 0 = don't count


# ── One copy of each log line ────────────────────────────────────────────────

def test_a_job_process_prints_its_own_lines_once():
    from core.log import RedactionFilter, job_process_logging

    class LogQueueHandler(logging.Handler):
        def emit(self, record):
            pass

    root = logging.getLogger()
    saved = list(root.handlers)
    ours = logging.StreamHandler()
    ours.addFilter(RedactionFilter())
    forward = LogQueueHandler()
    try:
        for h in saved:
            root.removeHandler(h)
        root.addHandler(ours)
        root.addHandler(forward)
        job_process_logging()
        assert ours in root.handlers and forward not in root.handlers
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in saved:
            root.addHandler(h)
