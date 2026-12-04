"""Speechify without gaps between sentences (agent/speechify_stream.py): the next sentence's request starts while the
current one is still streaming, at most MAX_IN_FLIGHT at once, and the audio comes out strictly in order."""

from __future__ import annotations

import asyncio
import base64

import pytest

from tests.conftest import livekit_agents_importable

if not livekit_agents_importable():
    pytest.skip("livekit-agents can't be imported on this machine", allow_module_level=True)

from speechify.types.speech_stream_event import SpeechStreamEvent_SpeechChunk  # noqa: E402

from agent import session_factory  # noqa: E402,F401  (applies the simba-3.5 streaming patch)
from agent.speechify_stream import MAX_IN_FLIGHT, PipelinedSpeechifyTTS  # noqa: E402

SENTENCES = ["This is the first sentence of the reply.", "And here comes the second sentence now.",
             "Finally the third sentence closes it off."]


class _FakeAudio:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.events: list[str] = []           # "start 0", "end 0", … in the order they happened
        self.live = 0
        self.max_live = 0

    def stream_with_timestamps(self, *, input: str, **_: object):
        index = SENTENCES.index(input)

        async def events():
            self.started.append(input)
            self.events.append(f"start {index}")
            self.live += 1
            self.max_live = max(self.max_live, self.live)
            try:
                for _ in range(3):                    # three chunks, 40 ms apart: a sentence takes ~120 ms
                    await asyncio.sleep(0.04)
                    yield SpeechStreamEvent_SpeechChunk(audio=base64.b64encode(bytes([index + 1, 0]) * 480).decode())
            finally:
                self.live -= 1
                self.events.append(f"end {index}")

        return events()


class _FakeClient:
    def __init__(self) -> None:
        self.audio = _FakeAudio()


async def test_sentences_are_fetched_ahead_and_played_in_order():
    client = _FakeClient()
    voice = PipelinedSpeechifyTTS(model="simba-3.5", voice_id="harper_32", client=client)
    stream = voice.stream()
    stream.push_text(" ".join(SENTENCES))
    stream.flush()
    stream.end_input()
    audio = bytearray()
    async for ev in stream:
        audio.extend(bytes(ev.frame.data))
    await stream.aclose()

    assert client.audio.started == SENTENCES
    # The second request began before the first one had finished streaming: no gap between them.
    events = client.audio.events
    assert events.index("start 1") < events.index("end 0"), events
    assert client.audio.max_live == MAX_IN_FLIGHT, events
    # Strictly in order: every sample of sentence 1, then 2, then 3 (the last frame is padded with silence).
    samples = [audio[i] for i in range(0, len(audio), 2) if audio[i]]
    order = [v for i, v in enumerate(samples) if i == 0 or samples[i - 1] != v]
    assert order == [1, 2, 3]
