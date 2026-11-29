"""
Voice quality across the platform (plan 2026-11-29 §9): the numbers that tell whether callers hear a
quick, natural receptionist, for this stack's region and per practice.

    report(db, days=7) -> {"overall": {...}, "practices": [...], "targets": {...}}

Everything comes from what each call already stores (agent/persistence.call_document): its latency
summary, provider fallbacks, audio stalls, guard hits, how often the caller asked "are you an AI?",
the "hmm" / "mm-hmm" sounds and how it ended. Response times are the median of the calls' own p50 and
the 95th percentile of their p95: close enough to steer by; scripts/latency_report.py has the per-turn
numbers. At most MAX_CALLS of the newest calls are read.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

MAX_CALLS = 20_000
EARLY_HANG_UP_S = 15.0                 # an inbound caller gone this fast probably didn't like what they heard

# The launch targets (scripts/latency_report.py TARGETS, plan §8), so the page can colour them.
TARGETS = {"response_p50_s": 0.8, "response_p95_s": 1.4, "fallback_rate": 0.02, "stall_rate": 0.0}

_FIELDS = {"tenant_id": 1, "started_at": 1, "duration_s": 1, "outcome": 1, "direction": 1, "channel": 1,
           "transfer": 1, "latency": 1, "fallbacks": 1, "provider_errors": 1, "audio_stalls": 1,
           "audio_stalls_starved": 1, "clinical_guard_hits": 1, "honesty_guard_hits": 1, "ai_asked": 1,
           "sounds": 1, "_id": 0}


def _pct(values: List[float], q: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return round(s[lo] + (s[hi] - s[lo]) * (k - lo), 3)


def _num(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def summarise(calls: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    rows = list(calls)
    n = len(rows)
    p50s = [_num((c.get("latency") or {}).get("p50_s")) for c in rows if (c.get("latency") or {}).get("p50_s")]
    p95s = [_num((c.get("latency") or {}).get("p95_s")) for c in rows if (c.get("latency") or {}).get("p95_s")]
    fallback_calls = sum(1 for c in rows if any(_num(v) for v in (c.get("fallbacks") or {}).values()))
    stall_calls = sum(1 for c in rows if _num(c.get("audio_stalls")))
    asked_calls = sum(1 for c in rows if _num(c.get("ai_asked")))
    early = sum(1 for c in rows if c.get("direction", "inbound") == "inbound" and c.get("duration_s") is not None
                and _num(c.get("duration_s")) < EARLY_HANG_UP_S and c.get("outcome") in (None, "completed"))
    transferred = sum(1 for c in rows if c.get("outcome") == "transferred" or c.get("transfer") == "ok")

    def total(key: str) -> int:
        return int(sum(_num(c.get(key)) for c in rows))

    def sound(kind: str) -> int:
        return int(sum(_num((c.get("sounds") or {}).get(kind)) for c in rows))

    def rate(k: int) -> Optional[float]:
        return round(k / n, 4) if n else None

    return {
        "calls": n,
        "response_p50_s": _pct(p50s, 0.5),
        "response_p95_s": _pct(p95s, 0.95),
        "fallback_calls": fallback_calls, "fallback_rate": rate(fallback_calls),
        "stall_calls": stall_calls, "stall_rate": rate(stall_calls),
        "audio_stalls": total("audio_stalls"), "audio_stalls_starved": total("audio_stalls_starved"),
        "honesty_guard_hits": total("honesty_guard_hits"), "clinical_guard_hits": total("clinical_guard_hits"),
        "asked_if_ai_calls": asked_calls, "asked_if_ai_rate": rate(asked_calls),
        "early_hang_ups": early, "early_hang_up_rate": rate(early),
        "transferred": transferred, "messages": sum(1 for c in rows if c.get("outcome") == "message"),
        "pause_sounds": sound("pause"), "backchannels": sound("backchannel"),
    }


async def report(db: Any, *, days: int = 7, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=max(1, min(int(days), 90)))
    calls = await db.calls.find(  # cross-tenant: platform voice-quality report (platform admin)
        {"started_at": {"$gte": since}, "status": "completed"}, _FIELDS).sort("started_at", -1).to_list(MAX_CALLS)
    by_tenant: Dict[str, List[Dict[str, Any]]] = {}
    for c in calls:
        by_tenant.setdefault(str(c.get("tenant_id") or ""), []).append(c)
    names = {t["_id"]: t.get("name") or t["_id"]
             for t in await db.tenants.find({"_id": {"$in": list(by_tenant)}}, {"name": 1}).to_list(len(by_tenant) or 1)}
    practices = [{"tenant_id": tid, "name": names.get(tid, tid or "(no business)"), **summarise(rows)}
                 for tid, rows in by_tenant.items()]
    practices.sort(key=lambda p: (-(p["calls"] or 0), str(p["name"])))
    return {"days": (now - since).days, "since": since.isoformat(), "capped": len(calls) >= MAX_CALLS,
            "targets": TARGETS, "overall": summarise(calls), "practices": practices}
