#!/usr/bin/env bash
# Where the server's CPU and memory go (read-only: changes nothing). Run it on the server, from the repo:
#
#   ./deploy/diag.sh            once while idle, and once during a "Talk to Ava" call; send me both outputs
#
# Prints:
#   host      cores, load, memory, swap, disk, and `vmstat` (st = CPU taken by other customers on a shared host)
#   docker    every container on the host, ours and any other project's: CPU %, memory
#   worker    each process in the voice worker: RSS (its pages) and PSS (its share of pages shared with others)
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

section "containers (every project on this host)"
docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.PIDs}}' | sort -k1,1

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

section "calls"
compose exec -T api python -m scripts.live_calls 2>/dev/null || echo "(couldn't list LiveKit rooms)"
echo "worker, last 60 min:"
logs="$(compose logs --since 60m worker 2>/dev/null)"
echo "  spare processes started: $(grep -ci 'process initialized' <<<"$logs")"
grep -i 'process initialized' <<<"$logs" | tail -n 3 | sed 's/^/    /'
echo "  audio freezes (event loop blocked): $(grep -c 'event loop blocked' <<<"$logs")"
grep 'audio stall' <<<"$logs" | tail -n 3 | sed 's/^/    /'
