"""
Is the host starving the call? (plan 2026-12-04, 1.2)

On 4 Dec most audio freezes were Ava's audio thread getting almost no CPU while the rest of the process ran.
From inside the call there are two possible reasons: the host's CPUs were busy or taken away (the hosting
provider's other customers: "steal"), or the thread was waiting behind other threads. These counters tell them
apart, per freeze and per call.

A small daemon thread in the call process reads, every SAMPLE_S, a few kernel counters (plain file reads; no
subprocess, nothing that holds the GIL for long):

- /proc/stat, for the worker's own CPUs (its cpuset): busy time, and steal (CPU time the hypervisor gave to
  someone else while this machine wanted it)
- /proc/pressure/{cpu,io,memory}: the share of time some task waited for CPU, disk or memory (PSI)
- the container's /sys/fs/cgroup/cpu.stat (CPU-quota throttling) and cpu.pressure
- the call's audio loop thread (/proc/self/task/<tid>/schedstat): its time on a CPU and its time WAITING for one,
  and the process's major page faults (code or data read back from disk: memory pressure)

Per freeze, these tell the causes apart: the loop thread waited for a CPU (`loop_wait_ms`: the CPUs were busy), it
neither ran nor waited while CPU was stolen (`steal_pct`: the hosting provider), or it was blocked (neither, and no
steal: a lock, the disk, `major_faults`).

    watch = hostwatch.start()          # at the start of a call (agent/health.attach_stall_counter)
    hostwatch.recent(2.0)              # each freeze: the signals over its last 2 s
    totals = hostwatch.stop(watch)     # the call document's `host_signals`

A counter that isn't there (the Windows laptop, an old kernel, cgroup v1) is None. Never raises.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from typing import Any, Optional

logger = logging.getLogger(__name__)

SAMPLE_S = 0.5
KEEP_S = 10.0                       # samples kept for recent(): long enough for any one freeze

PROC_STAT = "/proc/stat"
PSI = {"cpu": "/proc/pressure/cpu", "io": "/proc/pressure/io", "memory": "/proc/pressure/memory"}
CG_CPU_STAT = "/sys/fs/cgroup/cpu.stat"
CG_CPU_PRESSURE = "/sys/fs/cgroup/cpu.pressure"
SELF_STAT = "/proc/self/stat"


# ── Reading the counters ─────────────────────────────────────────────────────

def _read(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="ascii", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def parse_cpu(text: Optional[str], cpus: Optional[set[int]]) -> Optional[tuple[int, int, int]]:
    """(total, idle, steal) jiffies over `cpus` (None = every CPU) from /proc/stat. idle includes iowait."""
    if not text:
        return None
    total = idle = steal = 0
    found = False
    for line in text.splitlines():
        if not line.startswith("cpu") or line.startswith("cpu "):
            continue
        name, *fields = line.split()
        try:
            cpu = int(name[3:])
            values = [int(v) for v in fields[:8]]
        except ValueError:
            continue
        if cpus is not None and cpu not in cpus:
            continue
        values += [0] * (8 - len(values))
        user, nice, system, idle_, iowait, irq, softirq, steal_ = values
        total += user + nice + system + idle_ + iowait + irq + softirq + steal_
        idle += idle_ + iowait
        steal += steal_
        found = True
    return (total, idle, steal) if found else None


def parse_psi(text: Optional[str]) -> Optional[int]:
    """The "some" total (µs some task was stalled) from a /proc/pressure or cgroup *.pressure file."""
    if not text:
        return None
    for line in text.splitlines():
        if line.startswith("some "):
            for part in line.split():
                if part.startswith("total="):
                    try:
                        return int(part[6:])
                    except ValueError:
                        return None
    return None


def parse_cg_throttled(text: Optional[str]) -> Optional[int]:
    """µs the container was throttled by a CPU quota, from cgroup v2 cpu.stat."""
    if not text:
        return None
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if key == "throttled_usec":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def parse_schedstat(text: Optional[str]) -> Optional[tuple[int, int]]:
    """(ns on a CPU, ns runnable but waiting for one) from /proc/.../schedstat."""
    if not text:
        return None
    parts = text.split()
    try:
        return int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return None


def parse_major_faults(text: Optional[str]) -> Optional[int]:
    """Major page faults (pages read back from disk) from /proc/self/stat: field 12, counted after the ")" of the
    process name, which may itself contain spaces."""
    if not text or ")" not in text:
        return None
    fields = text.rsplit(")", 1)[1].split()
    try:
        return int(fields[9])
    except (IndexError, ValueError):
        return None


def own_cpus() -> Optional[set[int]]:
    affinity = getattr(os, "sched_getaffinity", None)     # Linux only
    if affinity is None:
        return None
    try:
        return {int(cpu) for cpu in affinity(0)}
    except OSError:
        return None


class Sample:
    __slots__ = ("at", "cpu", "psi", "cg_pressure", "cg_throttled", "loop", "faults")

    def __init__(self, at: float, cpu: Optional[tuple[int, int, int]], psi: dict[str, Optional[int]],
                 cg_pressure: Optional[int], cg_throttled: Optional[int],
                 loop: Optional[tuple[int, int]] = None, faults: Optional[int] = None) -> None:
        self.at, self.cpu, self.psi = at, cpu, psi
        self.cg_pressure, self.cg_throttled = cg_pressure, cg_throttled
        self.loop, self.faults = loop, faults


def take_sample(cpus: Optional[set[int]], now: Optional[float] = None, loop_tid: Optional[int] = None) -> Sample:
    return Sample(
        at=time.monotonic() if now is None else now,
        cpu=parse_cpu(_read(PROC_STAT), cpus),
        psi={kind: parse_psi(_read(path)) for kind, path in PSI.items()},
        cg_pressure=parse_psi(_read(CG_CPU_PRESSURE)),
        cg_throttled=parse_cg_throttled(_read(CG_CPU_STAT)),
        loop=parse_schedstat(_read(f"/proc/self/task/{loop_tid}/schedstat")) if loop_tid else None,
        faults=parse_major_faults(_read(SELF_STAT)),
    )


def _pct(part: float, whole: float) -> Optional[float]:
    return round(100.0 * part / whole, 1) if whole > 0 else None


def between(a: Sample, b: Sample) -> dict[str, Any]:
    """What happened between two samples, as percentages of the time (and throttled ms)."""
    out: dict[str, Any] = {}
    if a.cpu and b.cpu:
        total = b.cpu[0] - a.cpu[0]
        idle = b.cpu[1] - a.cpu[1]
        steal = b.cpu[2] - a.cpu[2]
        if total > 0:
            out["steal_pct"] = _pct(steal, total)
            out["cpu_busy_pct"] = _pct(max(total - idle - steal, 0), total)
    wall_us = (b.at - a.at) * 1_000_000
    for kind in PSI:
        x, y = a.psi.get(kind), b.psi.get(kind)
        if x is not None and y is not None and wall_us > 0:
            out[f"{kind}_pressure_pct"] = _pct(max(y - x, 0), wall_us)
    if a.cg_pressure is not None and b.cg_pressure is not None and wall_us > 0:
        out["container_cpu_pressure_pct"] = _pct(max(b.cg_pressure - a.cg_pressure, 0), wall_us)
    if a.cg_throttled is not None and b.cg_throttled is not None:
        out["throttled_ms"] = int(max(b.cg_throttled - a.cg_throttled, 0) / 1000)
    if a.loop and b.loop:
        out["loop_cpu_ms"] = int(max(b.loop[0] - a.loop[0], 0) / 1_000_000)
        out["loop_wait_ms"] = int(max(b.loop[1] - a.loop[1], 0) / 1_000_000)
    if a.faults is not None and b.faults is not None:
        out["major_faults"] = max(b.faults - a.faults, 0)
    return out


# ── The watcher ──────────────────────────────────────────────────────────────

class HostWatch:
    def __init__(self, cpus: Optional[set[int]] = None, interval: float = SAMPLE_S,
                 loop_tid: Optional[int] = None) -> None:
        self.cpus = cpus
        self.interval = interval
        self.loop_tid = loop_tid                 # the native id of the call's event-loop thread
        self._samples: deque[Sample] = deque(maxlen=max(4, int(KEEP_S / interval) + 2))
        self._first: Optional[Sample] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def add(self, sample: Sample) -> None:
        with self._lock:
            if self._first is None:
                self._first = sample
            self._samples.append(sample)

    def start(self) -> None:
        self.add(take_sample(self.cpus, loop_tid=self.loop_tid))
        self._thread = threading.Thread(target=self._run, name="laudline-hostwatch", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.add(take_sample(self.cpus, loop_tid=self.loop_tid))
            except Exception:                         # noqa: BLE001 — never take the call down
                logger.debug("Host sample failed", exc_info=True)

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        try:
            self.add(take_sample(self.cpus, loop_tid=self.loop_tid))
        except Exception:                             # noqa: BLE001
            pass
        return self.totals()

    def recent(self, seconds: float) -> dict[str, Any]:
        """The signals over (about) the last `seconds`: from the newest sample at least that old to the newest."""
        with self._lock:
            samples = list(self._samples)
        if len(samples) < 2:
            return {}
        newest = samples[-1]
        older = [s for s in samples[:-1] if newest.at - s.at >= seconds]
        return between(older[-1] if older else samples[0], newest)

    def totals(self) -> dict[str, Any]:
        with self._lock:
            first, last = self._first, (self._samples[-1] if self._samples else None)
        if first is None or last is None or last is first:
            return {}
        out = between(first, last)
        if self.cpus:
            out["cpus"] = _cpu_list(self.cpus)
        return out


def _cpu_list(cpus: set[int]) -> str:
    """{4, 5, 6, 7} → "4-7"; {0, 2} → "0,2"."""
    ordered = sorted(cpus)
    runs: list[str] = []
    start = prev = ordered[0]
    for cpu in ordered[1:]:
        if cpu == prev + 1:
            prev = cpu
            continue
        runs.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = cpu
    runs.append(str(start) if start == prev else f"{start}-{prev}")
    return ",".join(runs)


# ── One watcher per call (one call per job process) ──────────────────────────

_watch: Optional[HostWatch] = None


def available() -> bool:
    return os.path.exists(PROC_STAT)


def start() -> Optional[HostWatch]:
    """Start watching for this call, from the call's event-loop thread (its scheduler stats are followed). None
    where there's nothing to read (not Linux)."""
    global _watch
    if not available():
        return None
    try:
        watch = HostWatch(own_cpus(), loop_tid=threading.get_native_id())
        watch.start()
    except Exception:                                 # noqa: BLE001
        logger.debug("Host watch unavailable", exc_info=True)
        return None
    _watch = watch
    return watch


def recent(seconds: float = 2.0) -> dict[str, Any]:
    watch = _watch
    if watch is None:
        return {}
    try:
        return watch.recent(seconds)
    except Exception:                                 # noqa: BLE001
        return {}


def stop(watch: Optional[HostWatch]) -> dict[str, Any]:
    """Stop watching; the call's totals ({} if there was nothing to watch)."""
    global _watch
    if watch is None:
        return {}
    if _watch is watch:
        _watch = None
    try:
        return watch.stop()
    except Exception:                                 # noqa: BLE001
        return {}
