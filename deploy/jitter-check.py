#!/usr/bin/env python3
"""
How late does this machine wake a sleeping thread? (Python standard library only; changes nothing.)

    python3 deploy/jitter-check.py              # 60 s on each CPU, one after the other
    python3 deploy/jitter-check.py --seconds 20

The voice worker sends 10-20 ms audio frames. If the host pauses its virtual CPUs, the worker wakes up late, and
the caller hears the voice break up. On 2026-12-05 the Contabo server was 23-51 ms late once in every 100 wake-ups
(worst 126-148 ms) while it reported 0 % steal. That is why this tests wake-ups, not CPU use or steal.

Run it on an idle machine. Healthy: p99 under 2 ms and worst under 10 ms. A server that misses that will make
the voice stutter, whatever the code does.
"""

from __future__ import annotations

import argparse
import os
import time

SLEEP_S = 0.010


def measure(seconds: float) -> list[float]:
    """Lateness of each 10 ms sleep, in milliseconds."""
    late = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        start = time.perf_counter()
        time.sleep(SLEEP_S)
        late.append((time.perf_counter() - start - SLEEP_S) * 1000)
    return late


def pct(values: list[float], p: float) -> float:
    return values[min(len(values) - 1, int(len(values) * p))]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seconds", type=float, default=60, help="seconds per CPU (default 60)")
    args = parser.parse_args()
    cpus = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else [None]
    print(f"10 ms sleeps, {args.seconds:.0f} s per CPU. Healthy: p99 < 2 ms, worst < 10 ms.")
    verdict = "healthy"
    for cpu in cpus:
        if cpu is not None:
            os.sched_setaffinity(0, {cpu})
        late = sorted(measure(args.seconds))
        p99, worst = pct(late, 0.99), late[-1]
        print(f"  CPU {cpu if cpu is not None else 'any'}: p50 {pct(late, 0.5):6.2f} ms   p99 {p99:6.2f} ms   "
              f"p99.9 {pct(late, 0.999):6.2f} ms   worst {worst:6.2f} ms   ({len(late)} wake-ups)")
        if p99 >= 2 or worst >= 10:
            verdict = "NOT healthy: expect the voice to break up on calls"
    print(f"Verdict: {verdict}")


if __name__ == "__main__":
    main()
