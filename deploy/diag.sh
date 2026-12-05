#!/usr/bin/env bash
# Where the server's CPU and memory go (read-only: changes nothing). Run it on the server, from the repo:
#
#   ./deploy/diag.sh            once while idle, and once during a "Talk to Ava" call; send me both outputs
#
# Prints:
#   host      cores, load, memory, swap, disk, `vmstat` (st = CPU taken by other customers on a shared host),
#             each CPU's busy and stolen share over 10 s, and pressure (time tasks waited for CPU, disk, memory)
#   docker    every container on the host, ours and any other project's: CPU %, memory, which CPUs it may use
#   worker    each process in the voice worker: RSS (its pages) and PSS (its share of pages shared with others);
#             the container's CPU throttling and pressure; during a call, the busiest process and its threads:
#             CPU, time spent WAITING for a CPU, and pages read back from disk (2026-12-04 freeze hunt)
#   calls     live LiveKit rooms; spare-process start times and audio freezes in the worker's recent logs
set -uo pipefail

cd "$(dirname "$0")/.."
ENV_FILE=deploy/dev-server.env
files=(-f deploy/docker-compose.dev-server.yml)
if grep -qE '^[[:space:]]*EDGE_NETWORK=.+' "$ENV_FILE" 2>/dev/null; then files+=(-f deploy/docker-compose.dev-server.edge.yml); fi
compose() { docker compose --env-file "$ENV_FILE" "${files[@]}" "$@"; }
section() { printf '\n== %s ==\n' "$1"; }

section "host ($(hostname), $(date -u +%FT%TZ))"
echo "cores: $(nproc)   load (1/5/15 min): $(cut -d' ' -f1-3 /proc/loadavg)"
free -h
swapon --show 2>/dev/null || true
df -h / | tail -n1
echo "vmstat (5 samples; 'st' = steal, 'wa' = waiting on disk):"
vmstat 1 5
echo "each CPU over 10 s (the voice worker's are VOICE_CPUSET, default 4-7):"
cpus_now() { grep -E '^cpu[0-9]+ ' /proc/stat; }
before="$(cpus_now)"; sleep 10; after="$(cpus_now)"
paste <(echo "$before") <(echo "$after") | awk '{
  t1 = $2+$3+$4+$5+$6+$7+$8+$9;  t2 = $13+$14+$15+$16+$17+$18+$19+$20
  dt = t2 - t1; di = ($16+$17) - ($5+$6); ds = $20 - $9
  if (dt > 0) printf "  %-6s busy %5.1f %%   stolen %5.1f %%\n", $1, 100*(dt-di-ds)/dt, 100*ds/dt }'
echo "pressure (share of time some task waited; avg10 = last 10 s):"
for kind in cpu io memory; do printf '  %-7s %s\n' "$kind" "$(head -n1 /proc/pressure/$kind 2>/dev/null || echo n/a)"; done

section "containers (every project on this host)"
docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.PIDs}}' | sort -k1,1
echo "which CPUs each container may use (ALL = the voice worker's too):"
docker ps -q | xargs -r docker inspect -f '  {{.Name}}  cpus: {{if .HostConfig.CpusetCpus}}{{.HostConfig.CpusetCpus}}{{else}}ALL{{end}}' | sed 's#  /#  #' | sort

section "voice worker processes"
compose exec -T worker python - <<'PY' 2>/dev/null || echo "(worker not running)"
import os

def field(pid, name):
    try:
        with open(f"/proc/{pid}/smaps_rollup") as f:
            for line in f:
                if line.startswith(name + ":"):
                    return int(line.split()[1]) // 1024
    except OSError:
        return None

rows = []
for pid in filter(str.isdigit, os.listdir("/proc")):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        continue
    if cmd:
        rows.append((int(pid), field(pid, "Rss"), field(pid, "Pss"), cmd[:90]))
print(f"{'pid':>6} {'RSS MB':>7} {'PSS MB':>7}  command")
for pid, rss, pss, cmd in sorted(rows):
    print(f"{pid:>6} {rss if rss is not None else '?':>7} {pss if pss is not None else '?':>7}  {cmd}")
known = [p for p in rows if p[2] is not None]
print(f"total PSS: {sum(p[2] for p in known)} MB in {len(known)} processes")
PY

echo "worker container: CPU throttling and pressure, memory pools:"
compose exec -T worker sh -c 'grep -E "^(nr_periods|nr_throttled|throttled_usec)" /sys/fs/cgroup/cpu.stat 2>/dev/null; head -n1 /sys/fs/cgroup/cpu.pressure 2>/dev/null; echo "MALLOC_ARENA_MAX=${MALLOC_ARENA_MAX:-unset}  CPUs: $(nproc)"' 2>/dev/null | sed 's/^/  /' || true

section "busiest voice worker process and its threads (run it during a call)"
compose exec -T worker python - <<'PY' 2>/dev/null || echo "(worker not running)"
import os, time

TICK = os.sysconf("SC_CLK_TCK")


def stat(path):
    """(utime+stime ticks, major faults) from a /proc stat file."""
    try:
        with open(path) as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return int(fields[11]) + int(fields[12]), int(fields[9])
    except (OSError, IndexError, ValueError):
        return None


def sched(path):
    """(ns on a CPU, ns waiting for one) from a schedstat file."""
    try:
        with open(path) as f:
            on, wait = f.read().split()[:2]
        return int(on), int(wait)
    except (OSError, ValueError):
        return None


def text(path):
    try:
        with open(path, "rb") as f:
            return " ".join(f.read().decode(errors="replace").split(chr(0))).strip()
    except OSError:
        return "?"


pids = [p for p in os.listdir("/proc") if p.isdigit()]
first = {p: stat(f"/proc/{p}/stat") for p in pids}
time.sleep(5)
busy = []
for p in pids:
    a, b = first.get(p), stat(f"/proc/{p}/stat")
    if a and b:
        busy.append((b[0] - a[0], p))
busy.sort(reverse=True)
for ticks, p in busy[:3]:
    print(f"  pid {p}: {100 * ticks / TICK / 5:5.1f} % CPU  {text(f'/proc/{p}/cmdline')[:70]}")
if not busy:
    raise SystemExit
pid = busy[0][1]
tids = os.listdir(f"/proc/{pid}/task")
before = {t: (stat(f"/proc/{pid}/task/{t}/stat"), sched(f"/proc/{pid}/task/{t}/schedstat")) for t in tids}
time.sleep(5)
rows = []
for t in tids:
    (s1, q1), s2, q2 = before[t], stat(f"/proc/{pid}/task/{t}/stat"), sched(f"/proc/{pid}/task/{t}/schedstat")
    if s1 and s2:
        wait = (q2[1] - q1[1]) / 1e6 if q1 and q2 else 0.0
        rows.append(((s2[0] - s1[0]) / TICK * 1000, wait, s2[1] - s1[1], t, text(f"/proc/{pid}/task/{t}/comm")))
rows.sort(reverse=True)
print(f"  threads of pid {pid} over 5 s (ms on a CPU / ms waiting for one / pages read from disk):")
for cpu_ms, wait_ms, faults, t, name in rows[:12]:
    print(f"    {t:>7} {name[:22]:<22} cpu {cpu_ms:6.0f}  waited {wait_ms:6.0f}  faults {faults}")
PY

section "calls"
compose exec -T api python -m scripts.live_calls 2>/dev/null || echo "(couldn't list LiveKit rooms)"
echo "worker, last 60 min:"
logs="$(compose logs --since 60m worker 2>/dev/null)"
echo "  spare processes started: $(grep -ci 'process initialized' <<<"$logs")"
grep -i 'process initialized' <<<"$logs" | tail -n 3 | sed 's/^/    /'
echo "  audio freezes (event loop blocked): $(grep -c 'event loop blocked' <<<"$logs")"
grep 'audio stall' <<<"$logs" | tail -n 3 | sed 's/^/    /'
