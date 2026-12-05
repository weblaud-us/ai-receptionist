"""
Voice latency over the last N calls, against the Phase 1 targets (Roadmap Tasks 1.1, 1.12.c).

    python -m scripts.latency_report              # last 20 calls
    python -m scripts.latency_report --calls 50 --channel phone
    python -m scripts.latency_report --demo       # "Talk to Ava" calls: how each got going, its freezes, what the
                                                  # visitor heard, the host, and where each slow reply's time went

Reads the per-turn rows the voice agent stores on each `calls` document. Run it after every
change to the voice pipeline: the numbers, not a feeling, decide whether a change helped.
"""

import argparse
import asyncio
from typing import Any, Optional

from agent.telemetry import STAGE_KEYS, percentile
from agent.turnclock import STEP_LABELS, STEPS, biggest_step
from core.log import configure_logging
from database.mongodb import connect_db, disconnect_db, get_db

TARGETS = {  # metric → (target seconds, label). Launch targets (plan 2026-11-29 §8): a reply that comes
    # this fast sounds like a person thinking, not a machine waiting. Measure in the region the practice is in.
    "plain_p50": (0.8, "Response p50, no tool"),
    "plain_p95": (1.4, "Response p95, no tool"),
    "tool_p50": (1.3, "Response p50, tool turns"),
    "greeting_p50": (0.7, "Greeting starts after connect"),
}


def _fmt(value: Optional[float]) -> str:
    return "   -  " if value is None else f"{value:5.2f}s"


def stage_breakdown(turns: list[dict[str, Any]]) -> dict[str, tuple[Optional[float], Optional[float]]]:
    """p50 and p95 of each pipeline stage. A stage missing from every row is left out."""
    out: dict[str, tuple[Optional[float], Optional[float]]] = {}
    for key in STAGE_KEYS:
        values = [t[key] for t in turns if isinstance(t.get(key), (int, float))]
        if values:
            out[key] = (percentile(values, 50), percentile(values, 95))
    return out


def report(calls: list[dict[str, Any]]) -> dict[str, Optional[float]]:
    turns = [t for c in calls for t in c.get("turns") or [] if t.get("latency_s") is not None]
    plain = [t["latency_s"] for t in turns if not t.get("tool_turn")]
    tool = [t["latency_s"] for t in turns if t.get("tool_turn")]
    greet = [c["greeting_latency_s"] for c in calls if c.get("greeting_latency_s") is not None]
    results = {
        "plain_p50": percentile(plain, 50), "plain_p95": percentile(plain, 95),
        "tool_p50": percentile(tool, 50), "greeting_p50": percentile(greet, 50),
    }
    print(f"{len(calls)} calls, {len(plain)} plain turns, {len(tool)} tool turns\n")
    for key, (target, label) in TARGETS.items():
        value = results[key]
        verdict = "  n/a" if value is None else (" PASS" if value <= target else " FAIL")
        print(f"  {label:<32} {_fmt(value)}   target ≤ {target:.1f}s {verdict}")
    for title, rows in (("plain turns", [t for t in turns if not t.get("tool_turn")]),
                        ("tool turns", [t for t in turns if t.get("tool_turn")])):
        if not rows:
            continue
        print(f"\n  Where the time goes, {title} ({len(rows)}):     p50      p95")
        for key, (p50, p95) in stage_breakdown(rows).items():
            print(f"    {key:<36} {_fmt(p50)}   {_fmt(p95)}")
    outcomes: dict[str, int] = {}
    for c in calls:
        outcomes[c.get("outcome") or "unknown"] = outcomes.get(c.get("outcome") or "unknown", 0) + 1
    print("\n  Outcomes: " + ", ".join(f"{k} {v}" for k, v in sorted(outcomes.items())))
    return results


TIMELINE = ("connected", "db", "profile", "session", "joined", "first_audio")


SLOW_TURN_S = 2.0                # a reply slower than this gets its timeline printed


def _pct(value: Any) -> str:
    return "-" if not isinstance(value, (int, float)) else f"{value:g} %"


def describe_listener(listener: Optional[dict[str, Any]]) -> str:
    """What the visitor's browser played (agent/listener_stats.py), in one line."""
    if not listener:
        return "not measured"
    worst = listener.get("worst") or {}
    line = (f"invented {_pct(listener.get('concealed_pct'))}, stretched {_pct(listener.get('stretched_pct'))}, "
            f"lost {_pct(listener.get('loss_pct'))}, jitter max {listener.get('jitter_ms_max', '-')} ms")
    if worst:
        line += (f"; worst 2 s at {worst.get('t_s')} s: invented {_pct(worst.get('concealed_pct'))}, "
                 f"stretched {_pct(worst.get('stretched_pct'))}")
    return line


def describe_host(host: Optional[dict[str, Any]]) -> str:
    """The host over the call (agent/hostwatch.py), in one line."""
    if not host:
        return "not measured"
    parts = [f"{label} {_pct(host.get(key))}" for key, label in (
        ("steal_pct", "stolen"), ("cpu_busy_pct", "CPUs busy"), ("cpu_pressure_pct", "waiting for CPU"),
        ("io_pressure_pct", "waiting for disk"), ("memory_pressure_pct", "waiting for memory"),
        ("container_cpu_pressure_pct", "worker waiting for CPU"))
        if host.get(key) is not None]
    if host.get("throttled_ms"):
        parts.append(f"throttled {host['throttled_ms']} ms")
    if host.get("loop_wait_ms") is not None:      # the call's audio thread: waiting for a CPU vs on one
        parts.append(f"audio thread waited {host['loop_wait_ms']} ms for a CPU, ran {host.get('loop_cpu_ms')} ms")
    if host.get("major_faults"):
        parts.append(f"{host['major_faults']} pages read back from disk")
    return (f"CPUs {host['cpus']}: " if host.get("cpus") else "") + ", ".join(parts)


def describe_turn(turn: dict[str, Any]) -> str:
    """A slow reply: its steps in ms from the moment the caller stopped, and the slowest one."""
    tl = turn.get("timeline_ms") or {}
    steps = " ".join(f"{k} {tl[k]}" for k in ("llm_first", *STEPS) if k in tl)
    worst = biggest_step(tl)
    extra = []
    if tl.get("model"):
        extra.append(str(tl["model"]) + (" (backup started)" if tl.get("hedged") else ""))
    if tl.get("llm_calls"):
        extra.append(f"{tl['llm_calls']} model calls")
    for ev in tl.get("events") or []:
        extra.append(f"{ev.get('kind')} at {ev.get('t')} ms" + (f" ({ev['ms']} ms)" if ev.get("ms") else ""))
    label = STEP_LABELS.get(worst[0], worst[0]) if worst else ""
    if worst and worst[0] == "llm" and "llm_first" in tl:
        label = "tools, then the model asked again"
    slowest = f"; slowest: {label} {worst[1]} ms" if worst else ""
    return f"turn {turn.get('turn')} {turn.get('latency_s')} s: {steps or 'no timeline'}{slowest}" + (
        f" [{'; '.join(extra)}]" if extra else "")


def demo_timelines(calls: list[dict[str, Any]]) -> None:
    """Each landing demo call: how it got going (ms from the job's arrival; agent/worker.py), its audio freezes, what
    the visitor heard, the host, and the slow replies."""
    print(f"  {'started (UTC)':<17}{'machine':<14}{'opening':<9}" + "".join(f"{k:>12}" for k in TIMELINE)
          + f"{'freezes':>9}")
    for c in calls:
        tl = c.get("start_timeline_ms") or {}
        started = c.get("started_at")
        when = started.strftime("%m-%d %H:%M:%S") if hasattr(started, "strftime") else "?"
        opening = "browser" if c.get("browser_greeting") else "agent"
        stalls = c.get("audio_stalls") or 0
        print(f"  {when:<17}{str(c.get('worker_host') or '?')[:13]:<14}{opening:<9}"
              + "".join(f"{(str(tl[k]) + ' ms') if k in tl else '-':>12}" for k in TIMELINE)
              + f"{stalls:>5}" + (f" max {c.get('audio_stall_max_ms')} ms" if stalls else ""))
        if c.get("audio_stall_kinds"):
            print(f"      freezes by kind: {c['audio_stall_kinds']}")
        for d in (c.get("audio_stall_details") or [])[:3]:
            where = " > ".join(d.get("stack") or [d.get("at") or "?"])
            host = f" | host: {describe_host(d['host'])}" if d.get("host") else ""
            print(f"      freeze {d.get('ms')} ms at {d.get('t_s')} s ({d.get('kind', '?')}): {where}{host}")
        print(f"      heard: {describe_listener(c.get('listener_audio'))}")
        print(f"      host:  {describe_host(c.get('host_signals'))}")
        if c.get("audio_pauses"):
            print(f"      pauses for the caller's sounds: {c['audio_pauses']}")
        for turn in c.get("turns") or []:
            if (turn.get("latency_s") or 0) >= SLOW_TURN_S:
                print(f"      slow {describe_turn(turn)}")
    print()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--calls", type=int, default=20)
    parser.add_argument("--channel", choices=["phone", "browser"])
    parser.add_argument("--demo", action="store_true",
                        help='"Talk to Ava" calls only, each with how it got going and its audio freezes')
    args = parser.parse_args()
    configure_logging("WARNING", "text")
    await connect_db(ensure_indexes=False)
    try:
        from core import platform_settings
        from core.demo_greeting import demo_tenants

        await platform_settings.refresh(0)               # the demo practices may be set in the platform admin
        query: dict[str, Any] = {"status": "completed"}
        if args.channel:
            query["channel"] = args.channel
        if args.demo:
            query["tenant_id"] = {"$in": list(demo_tenants().values())}
        fields = {"turns": 1, "greeting_latency_s": 1, "outcome": 1, "started_at": 1, "worker_host": 1,
                  "browser_greeting": 1, "start_timeline_ms": 1, "audio_stalls": 1, "audio_stall_max_ms": 1,
                  "audio_stall_details": 1, "audio_stall_kinds": 1, "host_signals": 1, "listener_audio": 1,
                  "audio_pauses": 1}
        calls = await get_db().calls.find(query, fields).sort("started_at", -1).limit(args.calls).to_list(args.calls)
        if args.demo:
            demo_timelines(calls)
        report(calls)
    finally:
        await disconnect_db()


if __name__ == "__main__":
    asyncio.run(main())
