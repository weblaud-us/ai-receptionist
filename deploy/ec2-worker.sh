#!/usr/bin/env bash
# The voice worker alone, on a small VM without Docker (sized for an EC2 t2.medium: 2 vCPUs, 4 GB RAM). The API,
# jobs, Redis and the websites stay on the dev server (deploy/dev-server.sh); this machine only takes calls.
#
#   sudo ./deploy/ec2-worker.sh setup     once: git + curl, uv, 2 GB swap, the systemd service (laudline-worker)
#   ./deploy/ec2-worker.sh check          how late this machine wakes a thread (deploy/jitter-check.py): run it
#                                         before moving calls here
#   ./deploy/ec2-worker.sh up             git pull, install packages, (re)start once no call is live, warm greetings
#   ./deploy/ec2-worker.sh up --now       the same without waiting for live calls to end
#   ./deploy/ec2-worker.sh status         service, health endpoint, memory, live calls
#   ./deploy/ec2-worker.sh logs           follow the worker's log
#   ./deploy/ec2-worker.sh restart|stop   stop = drain: live calls finish first (up to 15 minutes)
#
# Settings: deploy/ec2-worker.env (copy deploy/ec2-worker.env.example) on top of AI-receptionist-1/.env (copy the
# dev server's). Then stop the dev server's own worker, or LiveKit splits calls between the two machines:
# SERVER_VOICE_WORKER=off in the dev server's deploy/dev-server.env, then ./deploy/dev-server.sh up there.
set -euo pipefail

cd "$(dirname "$0")/.."
REPO="$(pwd)"
APP="$REPO/AI-receptionist-1"
ENV_FILE="$REPO/deploy/ec2-worker.env"
SERVICE=laudline-worker
UNIT="/etc/systemd/system/$SERVICE.service"
UV_VERSION=0.13.1                  # the version the Docker images use (AI-receptionist-1/Dockerfile)
PY="$APP/.venv/bin/python"

need_settings() {
  [ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE: cp deploy/ec2-worker.env.example deploy/ec2-worker.env and fill it in." >&2; exit 1; }
  [ -f "$APP/.env" ] || { echo "Missing $APP/.env: copy the dev server's AI-receptionist-1/.env here." >&2; exit 1; }
}

uv_bin() { command -v uv 2>/dev/null || echo "$HOME/.local/bin/uv"; }

# Run a Python module of the app with the same settings as the service.
app_py() { (cd "$APP" && set -a && . "$ENV_FILE" && set +a && "$PY" "$@"); }

health() { curl -fsS -m 3 "http://127.0.0.1:$(grep -E '^LIVEKIT_WORKER_PORT=' "$ENV_FILE" | cut -d= -f2 || echo 8081)/" >/dev/null 2>&1; }

cmd="${1:-up}"
[ $# -gt 0 ] && shift
case "$cmd" in
  setup)
    [ "$(id -u)" = 0 ] || { echo "Run it with sudo: sudo ./deploy/ec2-worker.sh setup" >&2; exit 1; }
    RUN_USER="${SUDO_USER:-$(stat -c %U "$REPO")}"
    [ "$RUN_USER" != root ] || { echo "Run it with sudo from your own login (ubuntu / ec2-user), not as root." >&2; exit 1; }
    RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"

    echo "==> packages (git, curl)"
    if ! command -v git >/dev/null || ! command -v curl >/dev/null; then
      if command -v apt-get >/dev/null; then apt-get update -qq && apt-get install -y -qq git curl ca-certificates
      else dnf install -y -q git ca-certificates; fi
    fi

    echo "==> uv $UV_VERSION for $RUN_USER (it also installs Python 3.12 for the app)"
    sudo -u "$RUN_USER" -H sh -c "curl -LsSf https://astral.sh/uv/$UV_VERSION/install.sh | env UV_NO_MODIFY_PATH=1 sh" >/dev/null

    # 4 GB and no swap: one memory spike and the kernel kills a process, maybe a live call. With 2 GB of swap it
    # slows down instead; swappiness 10 keeps it for emergencies.
    if [ -z "$(swapon --show --noheadings 2>/dev/null)" ]; then
      echo "==> 2 GB swap file"
      fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
      chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
      grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
    sysctl -q -w vm.swappiness=10
    echo 'vm.swappiness=10' > /etc/sysctl.d/90-laudline-worker.conf

    echo "==> systemd service $SERVICE (runs as $RUN_USER)"
    cat > "$UNIT" <<EOF
# LaudLine voice worker. Written by deploy/ec2-worker.sh setup; run that again after changing it there.
[Unit]
Description=LaudLine voice worker (LiveKit)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$APP
EnvironmentFile=$ENV_FILE
Environment=PYTHONUNBUFFERED=1 HOME=$RUN_HOME
ExecStart=$PY -m agent.worker start
Restart=always
RestartSec=5
# Stop = drain, as in Docker: only the main process gets SIGTERM, stops taking calls and lets the live ones
# finish (LIVEKIT_DRAIN_TIMEOUT, 900 s). systemd's default would send SIGTERM to every call process at once
# and cut the calls off. Whatever is still running after TimeoutStopSec is killed.
KillMode=mixed
KillSignal=SIGTERM
TimeoutStopSec=16min
LimitNOFILE=65536
# Ahead of anything else on the machine (SSM agent, CloudWatch agent, a deploy) for CPU and disk.
Nice=-5
IOSchedulingClass=best-effort
IOSchedulingPriority=0

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable "$SERVICE" >/dev/null
    echo "Done. Next: fill in deploy/ec2-worker.env and AI-receptionist-1/.env, run ./deploy/ec2-worker.sh check,"
    echo "then ./deploy/ec2-worker.sh up (as $RUN_USER, not with sudo)."
    ;;

  check)
    python3 "$REPO/deploy/jitter-check.py" "$@"
    ;;

  up)
    now=false
    [ "${1:-}" = "--now" ] && now=true
    need_settings
    [ -f "$UNIT" ] || { echo "Run sudo ./deploy/ec2-worker.sh setup first." >&2; exit 1; }
    UV="$(uv_bin)"
    [ -x "$UV" ] || { echo "uv not found: run sudo ./deploy/ec2-worker.sh setup first." >&2; exit 1; }

    # A restart takes this machine off calls for ~30 s; never in the middle of one (at most 10 minutes' wait).
    if ! $now && systemctl is-active -q "$SERVICE" && [ -x "$PY" ]; then
      echo "==> waiting for live calls to end"
      app_py -m scripts.live_calls --wait 600 \
        || { echo "A call is still live after 10 minutes. Run again later, or: ./deploy/ec2-worker.sh up --now" >&2; exit 1; }
    fi
    # Stopped before the code changes: a running worker would import new files into old processes.
    if systemctl is-active -q "$SERVICE"; then echo "==> stopping the worker"; sudo systemctl stop "$SERVICE"; fi

    if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then echo "==> git pull"; git pull --ff-only; fi
    echo "==> packages (uv sync)"
    (cd "$APP" && UV_COMPILE_BYTECODE=1 "$UV" sync --frozen --no-dev --quiet)
    # Model files the plugins need, as the Docker image fetches them at build time: never during a call.
    (cd "$APP" && "$PY" -m livekit.agents download-files >/dev/null 2>&1) || echo "==> model file download failed (calls still work; LiveKit fetches what it needs)" >&2
    # The app compiled once now, not in every call process the first time it imports a file.
    (cd "$APP" && "$PY" -m compileall -q -j 0 -x '/\.venv/' . >/dev/null) || true

    echo "==> starting the worker"
    sudo systemctl start "$SERVICE"
    for _ in $(seq 1 60); do health && break; sleep 2; done
    if health; then echo "==> worker healthy"; else
      echo "==> the worker isn't answering its health check yet; recent log:" >&2
      sudo journalctl -u "$SERVICE" -n 40 --no-pager >&2; exit 1
    fi
    # Greetings rendered before the first caller (this machine's own cache: there's no shared Redis here).
    echo "==> warming greetings"
    app_py -m scripts.warm_greetings --all || echo "==> greetings not warmed (the first call after a change renders its own)" >&2
    "$0" status
    ;;

  status)
    need_settings
    systemctl --no-pager --lines=0 status "$SERVICE" || true
    if health; then echo "health: OK"; else echo "health: NOT answering"; fi
    free -h | sed 's/^/  /'
    echo "worker processes (MB resident):"
    ps -o pid=,rss=,args= -u "$(stat -c %U "$REPO")" | awk '/agent\.worker|multiprocessing|forkserver/ {printf "  %6s %6d  %s\n", $1, $2/1024, substr($0, index($0,$3), 70)}'
    [ -x "$PY" ] && app_py -m scripts.live_calls 2>/dev/null || true
    ;;

  logs)    exec sudo journalctl -u "$SERVICE" -f -n 100 ;;
  restart) sudo systemctl restart "$SERVICE"; echo "restarted (live calls finished first)";;
  stop)    sudo systemctl stop "$SERVICE"; echo "stopped (live calls finished first)";;
  *) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
