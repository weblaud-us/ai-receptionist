"""scripts/stt_benchmark.py: scoring speech-to-text against what callers really said."""

import asyncio
import wave
from types import SimpleNamespace

import pytest

from scripts import stt_benchmark as bench


def test_digits_and_digit_words_compare_equal():
    assert bench.wer("my number is 0412 345 678", "my number is oh four one two three four five six seven eight") == 0
    assert bench.wer("double four", "44") == 0


def test_word_error_rate_counts_substitutions_and_drops():
    assert bench.wer("book a check up on tuesday", "book a check up tuesday") == pytest.approx(1 / 6)
    assert bench.wer("", "") == 0 and bench.wer("", "hello") == 1


def test_numbers_must_come_through_exactly():
    ref = "It's 0412 345 678 and I was born on 14/03/1985"
    assert bench.numbers_right(ref, "it's 0412345678 and I was born on 14 03 1985") == (2, 2)
    assert bench.numbers_right(ref, "it's 0412345679 and I was born on 14 03 1985") == (1, 2)


def test_only_keyterms_actually_said_count():
    terms = ["Harbour Dental", "Invisalign", "Dr Okafor"]
    hit, said = bench.keyterms_heard("I'd like Invisalign with Dr Okafor", "I'd like in visa line with Dr Okafor", terms)
    assert (hit, said) == (1, 2)


async def test_a_clip_is_streamed_and_scored(tmp_path, monkeypatch):
    from tests.conftest import livekit_agents_importable

    if not livekit_agents_importable():
        pytest.skip("livekit-agents can't be imported on this machine")
    from livekit.agents import stt as lk_stt

    clip = tmp_path / "au_dob_01.wav"
    with wave.open(str(clip), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 4000)                        # half a second
    clip.with_suffix(".txt").write_text("Born 14 03 1985", encoding="utf-8")

    class FakeStream:
        def __init__(self):
            self.frames, self.q = 0, asyncio.Queue()

        def push_frame(self, frame):
            self.frames += 1

        def end_input(self):
            self.q.put_nowait(SimpleNamespace(type=lk_stt.SpeechEventType.FINAL_TRANSCRIPT,
                                              alternatives=[SimpleNamespace(text="born 14031985")]))
            self.q.put_nowait(None)

        def __aiter__(self):
            return self

        async def __anext__(self):
            ev = await self.q.get()
            if ev is None:
                raise StopAsyncIteration
            return ev

        async def aclose(self):
            pass

    stream = FakeStream()
    fake = SimpleNamespace(capabilities=SimpleNamespace(streaming=True), stream=lambda: stream)
    [(path, reference)] = bench.clips(tmp_path)
    heard, final_s = await bench.transcribe(fake, path, fast=True)
    assert heard == "born 14031985" and stream.frames >= 25        # 0.5 s audio + 1.5 s line held open, 20 ms frames
    s = bench.score(path.stem, "flux", reference, heard, [], final_s)
    assert s.wer == 0 and (s.numbers_ok, s.numbers) == (1, 1)
