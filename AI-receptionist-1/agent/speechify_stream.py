"""
Speechify without gaps between sentences (2026-12-04).

livekit-plugins-speechify 1.8.6 speaks a reply one sentence per HTTP request, and starts a sentence's request only
after the previous sentence has fully arrived. Whenever the next sentence's first audio (~0.4–1.3 s) took longer
than what was left of the current one to play, the caller heard a gap mid-reply: the voice "breaking up".

PipelinedSpeechifyTTS starts a sentence's request as soon as its text is complete, while the one before is still
streaming (at most MAX_IN_FLIGHT at once), and plays the audio strictly in order. Word timings are shifted by the
audio of the sentences before, as the plugin does. Same requests, same characters billed: only the timing changes.
Built on the pinned plugin's own helpers (request bodies, streaming-model check, error mapping), so a plugin
upgrade must re-check this file (tests/test_speechify_stream.py).
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any, Optional

from livekit.agents import APIStatusError, tts, utils
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions
from livekit.plugins import speechify
from livekit.plugins.speechify import tts as speechify_tts
from speechify.types.speech_stream_event import SpeechStreamEvent_SpeechChunk, SpeechStreamEvent_SpeechError

from agent import turnclock

MAX_IN_FLIGHT = 2
_DONE = object()


async def _fetch(client: Any, text: str, opts: Any, conn_options: APIConnectOptions, events: asyncio.Queue,
                 in_flight: asyncio.Semaphore) -> None:
    """One sentence's audio and word marks into `events`, then _DONE (an error is queued, to be raised in order)."""
    try:
        async with in_flight:
            request_options = {"timeout_in_seconds": int(conn_options.timeout)}
            # Read through the module, so session_factory's streaming patch for simba-3.5 applies.
            if not speechify_tts._supports_streaming_marks(opts.model):
                response = await client.audio.speech(**speechify_tts._request_kwargs(text, opts),
                                                     request_options=request_options)
                await events.put(("marks_full", response.speech_marks))
                await events.put(("audio", base64.b64decode(response.audio_data)))
                return
            stream = client.audio.stream_with_timestamps(**speechify_tts._stream_request_kwargs(text, opts),
                                                         request_options=request_options)
            # Drain past speech.done: an unread body can't return its connection to the pool.
            async for event in stream:
                if isinstance(event, SpeechStreamEvent_SpeechChunk):
                    if event.audio:
                        await events.put(("audio", base64.b64decode(event.audio)))
                    if event.speech_marks:
                        await events.put(("marks", event.speech_marks))
                elif isinstance(event, SpeechStreamEvent_SpeechError):
                    raise APIStatusError(message=event.error.message, status_code=-1,
                                             request_id=event.request_id, body=None)
    except Exception as e:                    # raised by the player, in order (CancelledError just stops us)
        await events.put(e)
    finally:
        await events.put(_DONE)


class PipelinedSynthesizeStream(speechify_tts.SynthesizeStream):
    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        request_id = utils.shortuuid()
        output_emitter.initialize(request_id=request_id, sample_rate=speechify_tts.SAMPLE_RATE,
                                  num_channels=speechify_tts.NUM_CHANNELS, mime_type=speechify_tts.MIME_TYPE,
                                  stream=True)
        output_emitter.start_segment(segment_id=request_id)
        sent_stream = self._tts._tokenizer.stream()
        sentences: asyncio.Queue[Optional[asyncio.Queue]] = asyncio.Queue()
        in_flight = asyncio.Semaphore(MAX_IN_FLIGHT)
        fetches: list[asyncio.Task[None]] = []

        async def forward_input() -> None:
            async for data in self._input_ch:
                if isinstance(data, self._FlushSentinel):
                    sent_stream.flush()
                    continue
                sent_stream.push_text(data)
            sent_stream.end_input()

        async def schedule() -> None:          # each sentence's request starts as soon as its text is complete
            async for ev in sent_stream:
                text = ev.token.strip()
                if not text:
                    continue
                events: asyncio.Queue = asyncio.Queue()
                turnclock.mark("sentence")           # the turn's timeline: the first sentence went to the voice
                fetches.append(asyncio.create_task(
                    _fetch(self._tts._client, text, self._opts, self._conn_options, events, in_flight)))
                await sentences.put(events)
            await sentences.put(None)

        async def play() -> None:              # strictly in order: a sentence plays as its audio arrives
            offset = 0.0
            while (events := await sentences.get()) is not None:
                self._mark_started()
                pushed = 0
                while (item := await events.get()) is not _DONE:
                    if isinstance(item, BaseException):
                        raise item
                    kind, payload = item
                    if kind == "audio":
                        turnclock.mark("audio")      # the voice's first audio (only the first counts)
                        output_emitter.push(payload)
                        pushed += len(payload)
                        continue
                    timed = (speechify_tts._marks_to_timed(payload, offset) if kind == "marks"
                             else speechify_tts._timed_transcript(payload, offset))
                    if timed:
                        output_emitter.push_timed_transcript(timed)
                output_emitter.flush()
                offset += pushed / (2 * speechify_tts.SAMPLE_RATE * speechify_tts.NUM_CHANNELS)
            output_emitter.end_segment()

        tasks = [asyncio.create_task(forward_input()), asyncio.create_task(schedule()), asyncio.create_task(play())]
        try:
            await asyncio.gather(*tasks)
        except Exception as e:
            speechify_tts._raise_from(e)
        finally:
            await sent_stream.aclose()
            await utils.aio.cancel_and_wait(*tasks, *fetches)


class PipelinedSpeechifyTTS(speechify.TTS):
    """speechify.TTS whose stream() prefetches the next sentence (see the module docstring)."""

    def stream(self, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> PipelinedSynthesizeStream:
        return PipelinedSynthesizeStream(tts=self, conn_options=conn_options)

    def prewarm(self) -> None:
        """Open MAX_IN_FLIGHT connections ahead of the first reply: the second sentence's request then doesn't pay
        for its own TLS handshake while the first is streaming."""
        if not self._owns_client:
            return
        url = self._base_url.rstrip("/") + speechify_tts.PREWARM_PATH

        async def _prewarm() -> None:
            await asyncio.gather(*(self._httpx_client.get(url) for _ in range(MAX_IN_FLIGHT)), return_exceptions=True)

        if self._prewarm_task is None or self._prewarm_task.done():
            self._prewarm_task = asyncio.create_task(_prewarm())
