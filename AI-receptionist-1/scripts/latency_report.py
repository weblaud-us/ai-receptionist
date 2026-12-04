"""
Voice latency over the last N calls, against the Phase 1 targets (Roadmap Tasks 1.1, 1.12.c).

    python -m scripts.latency_report              # last 20 calls
    python -m scripts.latency_report --calls 50 --channel phone
    python -m scripts.latency_report --demo       # "Talk to Ava" calls, each with how it got going and its freezes

Reads the per-turn rows the voice agent stores on each `calls` document. Run it after every
change to the voice pipeline: the numbers, not a feeling, decide whether a change helped.
"""

import argparse
import asyncio
from typing import Any, Optional

from agent.telemetry import STAGE_KEYS, percentile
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


def demo_timelines(calls: list[dict[str, Any]]) -> None:
    """Each landing demo call: how it got going (ms from the job's arrival; agent/worker.py) and its audio freezes."""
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
        for d in (c.get("audio_stall_details") or [])[:2]:
            where = " > ".join(d.get("stack") or [d.get("at") or "?"])
            print(f"      freeze {d.get('ms')} ms at {d.get('t_s')} s: {where}")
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
                  "audio_stall_details": 1}
        calls = await get_db().calls.find(query, fields).sort("started_at", -1).limit(args.calls).to_list(args.calls)
        if args.demo:
            demo_timelines(calls)
        report(calls)
    finally:
        await disconnect_db()


if __name__ == "__main__":
    asyncio.run(main())
