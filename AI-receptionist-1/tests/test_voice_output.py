"""
The agent's voice output (agent/health.py, 2026-12-04): no words lost when Ava pauses for a sound from the caller,
and browser calls skip LiveKit's own gain control.

On 4 Dec each demo call had two "false interruptions": Ava paused, LiveKit dropped the audio queued for her voice
(1 s since we raised the queue on 2 Dec) and resumed past it, skipping up to a second of words.
"""

import ast
import asyncio
import hashlib
import pathlib
from importlib import metadata

import numpy as np
import pytest
from livekit import rtc

from agent import health
from tests.conftest import livekit_agents_importable

RATE = 24_000
FRAME = RATE // 20                                # 50 ms, as LiveKit's output sends them
# livekit-agents 1.8.6's _ParticipantAudioOutput._forward_audio, which health._forward_audio_replaying copies.
FORWARD_AUDIO_SHA = "c5f6b652987f37650db3bf266aaa500765aa18f73a81c74663a30631776a11af"


def test_our_copy_of_forward_audio_matches_the_pinned_livekit():
    # An upgrade that changes LiveKit's forwarding loop fails here: re-check agent/health.py's copy against it.
    assert metadata.version("livekit-agents") == "1.8.6"
    path = pathlib.Path(str(metadata.distribution("livekit-agents").locate_file(
        "livekit/agents/voice/room_io/_output.py")))
    source = path.read_text(encoding="utf-8")
    cls = next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == "_ParticipantAudioOutput")
    fn = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_forward_audio")
    assert hashlib.sha256(ast.get_source_segment(source, fn).encode()).hexdigest() == FORWARD_AUDIO_SHA


def _frame(value: int, samples: int = FRAME) -> rtc.AudioFrame:
    return rtc.AudioFrame(np.full(samples, value, dtype=np.int16).tobytes(), RATE, 1, samples)


def _values(frame: rtc.AudioFrame) -> np.ndarray:
    return np.frombuffer(bytes(frame.data.cast("B")), dtype=np.int16)


def test_the_unplayed_tail_is_exactly_what_was_still_queued():
    f1, f2, f3 = _frame(1000), _frame(2000), _frame(3000)
    tail = health.unplayed_tail([f1, f2, f3], 0.07)
    assert [int(_values(f)[0]) for f in tail] == [2000, 3000]
    assert abs(sum(f.duration for f in tail) - 0.07) < 1e-6           # 20 ms of f2, then all of f3
    assert health.unplayed_tail([f1, f2, f3], 0.0) == []
    short = health.unplayed_tail([f3], 0.2)                           # the record doesn't reach back that far
    assert short == [f3]


def test_a_replay_fades_in_so_it_never_clicks():
    faded = _values(health._fade_in(_frame(8000)))
    ramp = int(RATE * health.REPLAY_FADE_S)
    assert faded[0] == 0 and 3900 <= faded[ramp // 2] <= 4100 and faded[ramp] == 8000 and faded[-1] == 8000


class FakeSource:
    def __init__(self) -> None:
        self.captured: list[rtc.AudioFrame] = []
        self.queued = 0.0

    @property
    def queued_duration(self) -> float:
        return self.queued

    def clear_queue(self) -> None:
        self.queued = 0.0

    async def capture_frame(self, frame: rtc.AudioFrame) -> None:
        self.captured.append(frame)
        self.queued += frame.duration


class Buf:
    """What LiveKit's output reads frames from (utils.aio.Chan)."""

    def __init__(self) -> None:
        self.q: asyncio.Queue = asyncio.Queue()

    def send(self, frame) -> None:
        self.q.put_nowait(frame)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.q.get()
        if item is None:
            raise StopAsyncIteration
        return item


class FakeOutput:
    def __init__(self) -> None:
        self._audio_buf = Buf()
        self._audio_source = FakeSource()
        self._interruption_generation = 0
        self._forwarding_idle = asyncio.Event()
        self._playback_enabled = asyncio.Event()
        self._playback_enabled.set()
        self._interrupted_event = asyncio.Event()
        self._first_frame_event = asyncio.Event()
        self._source_discarded_duration = 0.0
        self._source_pushed_duration = 0.0
        self._pushed_duration = 10.0                  # the segment has audio
        self._flush_task = None
        self._dry_at = None
        self.runs: list[tuple] = []
        self.started = 0

    def _report_run(self, *, offset, ended_at, resumes_at=None) -> None:
        self.runs.append((round(offset, 3), resumes_at if resumes_at is None else round(resumes_at, 3)))

    def on_playback_started(self, *, created_at) -> None:
        self.started += 1


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def _paused_after_three_frames():
    health.reset_pause_stats()
    out = FakeOutput()
    task = asyncio.create_task(health._forward_audio_replaying(out))
    for value in (1000, 2000, 3000):
        out._audio_buf.send(_frame(value))
    await _settle()
    assert len(out._audio_source.captured) == 3 and out.started == 1
    out._audio_source.queued = 0.10               # 50 ms has played; 2000 and 3000 are still queued
    out._playback_enabled.clear()                 # the caller made a sound: Ava pauses
    out._audio_buf.send(_frame(4000))
    await _settle()
    assert out._audio_source.queued == 0.0        # LiveKit's rule: the queue is cleared, so she stops at once
    return out, task


async def test_a_false_interruption_resumes_where_ava_stopped():
    out, task = await _paused_after_three_frames()
    out._playback_enabled.set()                   # it wasn't the caller after all
    await _settle()
    played = [int(_values(f)[-1]) for f in out._audio_source.captured]
    assert played == [1000, 2000, 3000, 2000, 3000, 4000]              # nothing skipped
    assert _values(out._audio_source.captured[3])[0] == 0              # faded in
    assert out.runs == [(0.05, None)] and out._source_discarded_duration == 0.0
    assert abs(out._source_pushed_duration - 0.20) < 1e-6             # each sample counted once
    assert health.pause_stats() == {"count": 1, "replayed_ms": 100}
    task.cancel()


async def test_an_interruption_while_paused_replays_nothing():
    out, task = await _paused_after_three_frames()
    out._interruption_generation += 1             # it was the caller: LiveKit interrupts the speech
    out._playback_enabled.set()
    await _settle()
    assert [int(_values(f)[-1]) for f in out._audio_source.captured] == [1000, 2000, 3000]
    assert health.pause_stats() == {"dropped_interrupted": 1}
    task.cancel()


async def test_audio_older_than_the_record_is_lost_as_before():
    health.reset_pause_stats()
    out = FakeOutput()
    task = asyncio.create_task(health._forward_audio_replaying(out))
    out._audio_buf.send(_frame(3000))
    await _settle()
    out._audio_source.queued = 0.08               # more than was ever pushed through this copy (30 ms unknown)
    out._source_pushed_duration = 0.10
    out._playback_enabled.clear()
    out._audio_buf.send(_frame(4000))
    await _settle()
    out._playback_enabled.set()
    await _settle()
    assert [int(_values(f)[-1]) for f in out._audio_source.captured] == [3000, 3000, 4000]
    assert abs(out._source_discarded_duration - 0.03) < 1e-6
    assert out.runs == [(0.02, 0.05)]             # the next run starts past the 30 ms that never plays
    assert health.pause_stats() == {"count": 1, "replayed_ms": 50, "lost_ms": 30}
    task.cancel()


def test_browser_calls_skip_livekits_gain_control():
    if not livekit_agents_importable():
        pytest.skip("livekit-agents can't be imported on this machine")
    from livekit.agents.utils import is_given

    from agent.session_factory import audio_input

    assert audio_input("browser").auto_gain_control is False
    assert not is_given(audio_input("phone").auto_gain_control)       # LiveKit's own choice: off with the noise filter


def test_the_output_patch_replaces_the_forwarding_loop():
    if not livekit_agents_importable():
        pytest.skip("livekit-agents can't be imported on this machine")
    from livekit.agents.voice.room_io import _output

    assert health.install_output_buffer(1000)
    assert _output._ParticipantAudioOutput._forward_audio is health._forward_audio_replaying
    assert _output._ParticipantAudioOutput.capture_frame.__module__ == "agent.health"
