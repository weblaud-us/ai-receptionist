"""
Speech-to-text benchmark on real call audio (comparison report item 6).

Streams recorded calls through the same speech-to-text the live agent builds (agent/session_factory.py:
Deepgram Flux for English, Nova-3 otherwise, with the practice's keyterms), and scores each transcript
against what was really said. Use it before changing VOICE_STT_MODEL, the Flux thresholds or the keyterms,
and whenever a new accent or region goes live.

    # every WAV in the folder that has a .txt beside it (same name) with what was really said
    uv run python -m scripts.stt_benchmark scratch/stt/
    uv run python -m scripts.stt_benchmark scratch/stt/ --engines flux,nova-3 --country GB
    uv run python -m scripts.stt_benchmark scratch/stt/ --practice "Harbour Dental" --keyterms "Invisalign,Dr Okafor"
    uv run python -m scripts.stt_benchmark scratch/stt/ --tenant ten_abc123 --json results.json

    # on Windows (livekit-agents needs Linux there):
    docker compose -f docker-compose.dev.yml run --rm agent python -m scripts.stt_benchmark scratch/stt/

The audio: WAV, mono, 16-bit PCM, any rate. Phone recordings are already 8 kHz; convert anything else with
`ffmpeg -i in.m4a -ac 1 -ar 8000 -c:a pcm_s16le out.wav`. A useful set is 20–40 short clips per country of what
callers really say to a dental practice: names, dates of birth, mobile numbers, Medicare / NHS numbers,
treatment words, the practice's and dentists' names, in the accents of the practice's patients. Recordings
of real patients are health data: keep them out of git (scratch/ is ignored) and get consent first.

The .txt: what was said, numbers written as digits ("my number is 0412 345 678"). For each clip and engine:

    WER        word error rate (lower is better; digits and digit words compare equal)
    numbers    every run of 4+ digits in the .txt (a phone number, a date of birth) came through exactly
    keyterms   how many of the keyterms said in the clip were recognised
    final_s    seconds from the end of the audio to the last final transcript

Needs DEEPGRAM_API_KEY (and OPENAI_API_KEY for --engines openai). Audio is streamed in real time by default, as
on a call (Flux's turn-taking depends on it); --fast streams it 4× faster.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, List, Optional, Sequence

FRAME_MS = 20
TAIL_SILENCE_S = 1.5
CLOSE_TIMEOUT_S = 15.0
ENGINES = ("flux", "nova-3", "openai")
_DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
                "six": "6", "seven": "7", "eight": "8", "nine": "9"}


@dataclass
class Score:
    clip: str
    engine: str
    wer: float
    numbers_ok: int
    numbers: int
    keyterms_hit: int
    keyterms: int
    final_s: Optional[float]
    heard: str


# ── Scoring (pure) ───────────────────────────────────────────────────────────

def words(text: str) -> List[str]:
    """Lower case, no punctuation, every digit its own token, digit words as digits ("oh four" = "0 4")."""
    text = re.sub(r"[^\w\s']", " ", (text or "").lower().replace("-", " "))
    out: List[str] = []
    tokens = text.split()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("double", "triple") and i + 1 < len(tokens) and tokens[i + 1] in _DIGIT_WORDS:
            out += [_DIGIT_WORDS[tokens[i + 1]]] * (2 if tok == "double" else 3)
            i += 2
            continue
        if tok.isdigit():
            out += list(tok)
        else:
            out.append(_DIGIT_WORDS.get(tok, tok))
        i += 1
    return out


def wer(reference: str, hypothesis: str) -> float:
    ref, hyp = words(reference), words(hypothesis)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def number_runs(reference: str) -> List[str]:
    """The digit runs that matter: 4+ digits once spaces and dashes inside them are removed ("0412 345 678")."""
    runs = re.findall(r"\d[\d \-/]*\d", reference or "")
    return [d for d in (re.sub(r"\D", "", r) for r in runs) if len(d) >= 4]


def numbers_right(reference: str, hypothesis: str) -> tuple[int, int]:
    wanted = number_runs(reference)
    heard = "".join(w for w in words(hypothesis) if w.isdigit())
    return sum(1 for d in wanted if d in heard), len(wanted)


def keyterms_heard(reference: str, hypothesis: str, keyterms: Sequence[str]) -> tuple[int, int]:
    ref, hyp = " ".join(words(reference)), " ".join(words(hypothesis))
    said = [k for k in keyterms if k.strip() and " ".join(words(k)) in ref]
    return sum(1 for k in said if " ".join(words(k)) in hyp), len(said)


def score(clip: str, engine: str, reference: str, heard: str, keyterms: Sequence[str],
          final_s: Optional[float]) -> Score:
    n_ok, n = numbers_right(reference, heard)
    k_ok, k = keyterms_heard(reference, heard, keyterms)
    return Score(clip, engine, round(wer(reference, heard), 3), n_ok, n, k_ok, k, final_s, heard)


# ── Streaming through the live agent's speech-to-text ────────────────────────

def build_engine(engine: str, profile: Any) -> Any:
    from agent import session_factory as sf

    if engine == "flux":
        return sf._flux_stt(profile)
    if engine == "nova-3":
        return sf._nova_stt(profile, None)
    return sf._openai_stt(profile)


async def transcribe(stt: Any, path: Path, *, fast: bool) -> tuple[str, Optional[float]]:
    from livekit import rtc
    from livekit.agents import stt as lk_stt

    if not stt.capabilities.streaming:
        from livekit.agents.stt import StreamAdapter
        from livekit.plugins import silero

        stt = StreamAdapter(stt=stt, vad=silero.VAD.load())
    finals: List[str] = []
    last_final: List[float] = []
    with wave.open(str(path), "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
            raise ValueError(f"{path.name}: needs mono 16-bit PCM WAV")
        rate = wav.getframerate()
        pcm = wav.readframes(wav.getnframes())
    per_frame = rate * FRAME_MS // 1000
    silence = b"\x00\x00" * int(rate * TAIL_SILENCE_S)
    stream = stt.stream()

    async def read() -> None:
        async for ev in stream:
            if ev.type == lk_stt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives:
                text = ev.alternatives[0].text.strip()
                if text:
                    finals.append(text)
                    last_final.append(time.monotonic())

    reader = asyncio.create_task(read())
    pace = FRAME_MS / 1000 / (4 if fast else 1)

    async def push(audio: bytes) -> None:
        for i in range(0, len(audio), per_frame * 2):
            chunk = audio[i:i + per_frame * 2]
            if len(chunk) < per_frame * 2:
                chunk += b"\x00" * (per_frame * 2 - len(chunk))
            stream.push_frame(rtc.AudioFrame(chunk, rate, 1, per_frame))
            await asyncio.sleep(pace)

    await push(pcm)
    audio_end = time.monotonic()                   # the caller stopped talking here
    await push(silence)                            # the line stays open, as on a call
    stream.end_input()
    try:
        await asyncio.wait_for(reader, CLOSE_TIMEOUT_S)
    except asyncio.TimeoutError:
        reader.cancel()
    await stream.aclose()
    final_s = round(last_final[-1] - audio_end, 2) if last_final else None
    return " ".join(finals), final_s


def clips(folder: Path) -> List[tuple[Path, str]]:
    found = []
    for wav_path in sorted(folder.glob("*.wav")):
        txt = wav_path.with_suffix(".txt")
        if txt.exists():
            found.append((wav_path, txt.read_text(encoding="utf-8").strip()))
        else:
            print(f"skipped {wav_path.name}: no {txt.name} with what was said", file=sys.stderr)
    return found


async def load_profile_for(args: argparse.Namespace) -> Any:
    from agent.profile import VoiceProfile, resolve_profile
    from core.tenancy.models import TenantConfig

    if args.tenant:
        from agent.db import ensure_db

        await ensure_db()
        profile = await resolve_profile(tenant_id=args.tenant)
        if profile is None:
            raise SystemExit(f"No active practice {args.tenant}")
    else:
        t = TenantConfig.model_validate({"_id": "stt_bench", "name": args.practice, "slug": "stt-bench",
                                         "vertical": "dental", "country": args.country})
        t.agent.stt_language = {"AU": "en-AU", "GB": "en-GB"}.get(args.country, "en-US")
        profile = VoiceProfile(tenant=t)
    extra = [k.strip() for k in (args.keyterms or "").split(",") if k.strip()]
    if extra:
        profile.tenant.agent.stt_keyterms = [*profile.tenant.agent.stt_keyterms, *extra]
    return profile


def report(scores: List[Score]) -> None:
    print(f"\n{'clip':<28} {'engine':<8} {'WER':>6} {'numbers':>8} {'keyterms':>9} {'final_s':>8}")
    for s in scores:
        print(f"{s.clip[:28]:<28} {s.engine:<8} {s.wer:>6.1%} {f'{s.numbers_ok}/{s.numbers}':>8} "
              f"{f'{s.keyterms_hit}/{s.keyterms}':>9} {s.final_s if s.final_s is not None else '-':>8}")
    print("\nSummary per engine")
    for engine in dict.fromkeys(s.engine for s in scores):
        mine = [s for s in scores if s.engine == engine]
        n_ok, n = sum(s.numbers_ok for s in mine), sum(s.numbers for s in mine)
        k_ok, k = sum(s.keyterms_hit for s in mine), sum(s.keyterms for s in mine)
        finals = sorted(s.final_s for s in mine if s.final_s is not None)
        print(f"  {engine:<8} mean WER {sum(s.wer for s in mine) / len(mine):.1%}   numbers {n_ok}/{n}   "
              f"keyterms {k_ok}/{k}   median final {finals[len(finals) // 2] if finals else '-'} s")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1], formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("folder", type=Path, help="WAV clips, each with a .txt of what was said")
    parser.add_argument("--engines", default="flux,nova-3", help=f"comma-separated: {', '.join(ENGINES)}")
    parser.add_argument("--country", default="AU", choices=("AU", "GB", "US"))
    parser.add_argument("--practice", default="the practice", help="practice name (it's a keyterm)")
    parser.add_argument("--keyterms", default="", help="extra keyterms, comma-separated")
    parser.add_argument("--tenant", default="", help="use this practice's own keyterms (needs the database)")
    parser.add_argument("--fast", action="store_true", help="stream 4× faster than real time")
    parser.add_argument("--json", type=Path, help="also write every result here")
    args = parser.parse_args()

    engines = [e.strip() for e in args.engines.split(",") if e.strip()]
    if bad := [e for e in engines if e not in ENGINES]:
        raise SystemExit(f"Unknown engine(s): {', '.join(bad)}")
    found = clips(args.folder)
    if not found:
        raise SystemExit(f"No .wav + .txt pairs in {args.folder}")
    profile = await load_profile_for(args)
    keyterms = list(profile.keyterms)
    print(f"{len(found)} clip(s), engines {', '.join(engines)}, {len(keyterms)} keyterm(s)")

    from livekit.agents.utils import http_context

    scores: List[Score] = []
    async with http_context.open():                  # the plugins' HTTP session, outside a call
        for engine in engines:
            stt = build_engine(engine, profile)
            for path, reference in found:
                try:
                    heard, final_s = await transcribe(stt, path, fast=args.fast)
                except Exception as e:                       # noqa: BLE001 — one bad clip doesn't stop the run
                    print(f"{path.name} / {engine}: failed: {e}", file=sys.stderr)
                    continue
                scores.append(score(path.stem, engine, reference, heard, keyterms, final_s))
                print(f"  {engine:<8} {path.stem}: {heard[:80]}")
    report(scores)
    if args.json:
        args.json.write_text(json.dumps([asdict(s) for s in scores], indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
