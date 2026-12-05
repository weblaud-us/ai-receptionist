#!/usr/bin/env bash
# Dev server: build this clone and run it (deploy/docker-compose.dev-server.yml).
#
#   ./deploy/dev-server.sh                 git pull, rebuild what changed (one image at a time, once no call
#                                          is live), start everything, show status
#   ./deploy/dev-server.sh up --all        the same, but rebuild every image
#   ./deploy/dev-server.sh up --profile dialer   the same, plus the outbound sales dialer
#   ./deploy/dev-server.sh pin-others [cpus]     keep other projects' containers on CPUs 0-3 (the voice
#                                          worker's 4-7 stay free for calls); undone when they're recreated
#   ./deploy/dev-server.sh logs [service]  follow logs (all services, or one: api, worker, jobs…)
#   ./deploy/dev-server.sh ps              status
#   ./deploy/dev-server.sh restart [svc]   restart without rebuilding
#   ./deploy/dev-server.sh down            stop everything (data volumes are kept)
#   ./deploy/dev-server.sh exec api python -m scripts.seed_web_demo     any other compose command
#
# Host already has a reverse proxy on 80/443 (EDGE_* in dev-server.env):
#   ./deploy/dev-server.sh edge-setup      add our site file to that nginx, get the certificate, reload
#   ./deploy/dev-server.sh edge-remove     take our site file out again
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE=deploy/dev-server.env
BACKEND_ENV=AI-receptionist-1/.env

[ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE: cp deploy/dev-server.env.example $ENV_FILE and fill it in." >&2; exit 1; }
[ -f "$BACKEND_ENV" ] || { echo "Missing $BACKEND_ENV: cp AI-receptionist-1/.env.example $BACKEND_ENV and fill it in." >&2; exit 1; }

setting() { grep -E "^[[:space:]]*$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- | tr -d "\"' " || true; }

[ -n "$(setting REDIS_PASSWORD)" ] || { echo "Set REDIS_PASSWORD in $ENV_FILE (openssl rand -hex 24)." >&2; exit 1; }

API_DOMAIN="$(setting API_DOMAIN)"; APP_DOMAIN="$(setting APP_DOMAIN)"
ADMIN_DOMAIN="$(setting ADMIN_DOMAIN)"; SITE_DOMAIN="$(setting SITE_DOMAIN)"
EDGE_NETWORK="$(setting EDGE_NETWORK)"
EDGE_PROXY="$(setting EDGE_PROXY)"                     # the proxy container, e.g. storexfly_web
EDGE_SITES_DIR="$(setting EDGE_SITES_DIR)"             # host folder that proxy includes *.conf from
EDGE_CERTBOT_CONF="$(setting EDGE_CERTBOT_CONF)"       # its /etc/letsencrypt volume
EDGE_CERTBOT_WWW="$(setting EDGE_CERTBOT_WWW)"         # its /var/www/certbot (webroot) volume
SITE_FILE="${EDGE_SITES_DIR}/laudline.conf"

# Landing "Talk to Ava": the build needs the Google sign-in client id the API checks sign-ins against.
# When dev-server.env leaves VITE_GOOGLE_CLIENT_ID empty, take the backend's own (GOOGLE_SIGNIN_CLIENT_ID,
# else GOOGLE_OAUTH_CLIENT_ID, the API's fallback), so the two always match and the demo never quietly
# disappears from the site. Exported values beat --env-file ones in docker compose.
backend_setting() { grep -E "^[[:space:]]*$1=" "$BACKEND_ENV" | tail -n1 | cut -d= -f2- | sed -E 's/[[:space:]]+#.*$//' | tr -d "\"' " || true; }
if [ -z "$(setting VITE_GOOGLE_CLIENT_ID)" ]; then
  VITE_GOOGLE_CLIENT_ID="$(backend_setting GOOGLE_SIGNIN_CLIENT_ID)"
  [ -n "$VITE_GOOGLE_CLIENT_ID" ] || VITE_GOOGLE_CLIENT_ID="$(backend_setting GOOGLE_OAUTH_CLIENT_ID)"
  export VITE_GOOGLE_CLIENT_ID
fi
demo_status() {
  if [ "$(setting VITE_WEB_DEMO)" = "false" ]; then
    echo "==> landing: \"Talk to Ava\" OFF (VITE_WEB_DEMO=false in $ENV_FILE)"
  elif [ -z "${VITE_GOOGLE_CLIENT_ID:-$(setting VITE_GOOGLE_CLIENT_ID)}" ]; then
    echo "==> landing: \"Talk to Ava\" OFF: no Google client id (set GOOGLE_SIGNIN_CLIENT_ID in $BACKEND_ENV)" >&2
  elif [ "$(backend_setting WEB_DEMO_ENABLED)" != "true" ]; then
    echo "==> landing: \"Talk to Ava\" shown, but WEB_DEMO_ENABLED isn't true in $BACKEND_ENV: calls won't start" >&2
  else
    echo "==> landing: \"Talk to Ava\" ON"
  fi
}

files=(-f deploy/docker-compose.dev-server.yml)
[ -n "$EDGE_NETWORK" ] && files+=(-f deploy/docker-compose.dev-server.edge.yml)
compose() { docker compose --env-file "$ENV_FILE" "${files[@]}" "$@"; }

# ── Deploys that don't disturb calls ────────────────────────────────────────
# A deploy used to build every image at once on this 4-CPU host (three website builds of ~1 GB each in
# parallel) while calls were live, and the voice stuttered. Now: only the images whose files changed since the
# last deploy (deploy/.deployed-commit), one at a time, after the live calls have ended (up to 10 minutes).
DEPLOYED_FILE=deploy/.deployed-commit
BACKEND_SERVICES=(api worker jobs)
FRONTEND_SERVICES=(dashboard platform-dashboard landing)

changed_services() {   # changed_services <from-commit> <to-commit>: services whose image depends on what changed
  local diff
  diff="$(git diff --name-only "$1" "$2")" || return 1
  {
    grep -q '^AI-receptionist-1/' <<<"$diff" && printf '%s\n' "${BACKEND_SERVICES[@]}"
    grep -qE '^(package\.json|package-lock\.json)$' <<<"$diff" && printf '%s\n' "${FRONTEND_SERVICES[@]}"
    grep -q '^packages/shared/' <<<"$diff" && printf '%s\n' dashboard platform-dashboard
    grep -q '^dashboard/' <<<"$diff" && echo dashboard
    grep -q '^platform-dashboard/' <<<"$diff" && echo platform-dashboard
    grep -q '^landing-page/' <<<"$diff" && echo landing
    true
  } | awk '!seen[$0]++'
}

wait_for_calls() {     # a build takes the CPU a call needs: let live calls finish first (at most 10 minutes)
  if compose ps --status running --services 2>/dev/null | grep -qx api; then
    compose exec -T api python -m scripts.live_calls --wait 600 \
      || echo "==> calls still live after 10 minutes: building anyway" >&2
  fi
}

build_args=()
BUILD_CPUSET="$(setting BUILD_CPUSET)"
if [ -n "$BUILD_CPUSET" ]; then       # optional: a builder limited to BUILD_CPUSET / BUILD_MEMORY
  if ! docker buildx inspect laudline-lowprio >/dev/null 2>&1; then
    BUILD_MEMORY="$(setting BUILD_MEMORY)"
    docker buildx create --name laudline-lowprio --driver docker-container \
      --driver-opt "cpuset-cpus=$BUILD_CPUSET" --driver-opt "memory=${BUILD_MEMORY:-6g}" >/dev/null
  fi
  build_args=(--builder laudline-lowprio)
fi

build_services() {     # build_services svc...: one image at a time (peak memory of one build, not six)
  local svc
  for svc in "$@"; do
    echo "==> building $svc"
    compose build "${build_args[@]}" "$svc"
  done
}

# ── Site file for the host's nginx ──────────────────────────────────────────
# Upstreams are variables resolved through Docker's DNS per request, so the host's nginx still
# starts and reloads when this stack is down (it answers 502 for our hosts only).

proxy_block() {   # proxy_block <server_name> <upstream>
  cat <<EOF
server {
    listen 443 ssl;
    server_name $1;
    ssl_certificate /etc/letsencrypt/live/${SITE_DOMAIN}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/${SITE_DOMAIN}/privkey.pem;
    resolver 127.0.0.11 valid=10s ipv6=off;
    client_max_body_size 25m;
    location / {
        set \$laudline_upstream http://$2;
        proxy_pass \$laudline_upstream;
        proxy_http_version 1.1;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \$http_connection;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 300s;
    }
}
EOF
}

site_conf() {     # site_conf http|https
  cat <<EOF
# LaudLine dev server (receptionist repo, deploy/dev-server.sh edge-setup). Safe to delete.
server {
    listen 80;
    server_name ${SITE_DOMAIN} ${API_DOMAIN} ${APP_DOMAIN} ${ADMIN_DOMAIN};
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://\$host\$request_uri; }
}
EOF
  if [ "$1" = https ]; then
    proxy_block "$API_DOMAIN" laudline-api:8002
    proxy_block "$APP_DOMAIN" laudline-app:8080
    proxy_block "$ADMIN_DOMAIN" laudline-admin:8080
    proxy_block "$SITE_DOMAIN" laudline-site:8080
  fi
}

write_site() {    # write_site <content>; sudo only when the folder isn't ours
  if [ -w "$EDGE_SITES_DIR" ]; then printf '%s\n' "$1" > "$SITE_FILE"; else printf '%s\n' "$1" | sudo tee "$SITE_FILE" >/dev/null; fi
}

remove_site() { if [ -w "$EDGE_SITES_DIR" ]; then rm -f "$SITE_FILE"; else sudo rm -f "$SITE_FILE"; fi; }

reload_edge() {   # test first; on failure take our file out so the other sites keep working
  if docker exec "$EDGE_PROXY" nginx -t; then
    docker exec "$EDGE_PROXY" nginx -s reload
  else
    echo "nginx -t failed: removing $SITE_FILE so $EDGE_PROXY keeps serving its own sites." >&2
    remove_site
    docker exec "$EDGE_PROXY" nginx -t && docker exec "$EDGE_PROXY" nginx -s reload
    exit 1
  fi
}

need_edge() {
  for v in EDGE_NETWORK EDGE_PROXY EDGE_SITES_DIR EDGE_CERTBOT_CONF EDGE_CERTBOT_WWW SITE_DOMAIN API_DOMAIN APP_DOMAIN ADMIN_DOMAIN; do
    [ -n "${!v}" ] || { echo "Set $v in $ENV_FILE first." >&2; exit 1; }
  done
}

cmd="${1:-up}"
[ $# -gt 0 ] && shift
case "$cmd" in
  up)
    profiles=(); all=false
    while [ $# -gt 0 ]; do
      case "$1" in
        --all) all=true; shift ;;
        --profile) [ -n "${2:-}" ] || { echo "--profile needs a name" >&2; exit 1; }; profiles+=(--profile "$2"); shift 2 ;;
        *) echo "Unknown option for up: $1" >&2; exit 1 ;;
      esac
    done
    if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      echo "==> git pull"
      git pull --ff-only
    fi
    head="$(git rev-parse HEAD 2>/dev/null || true)"
    deployed="$(cat "$DEPLOYED_FILE" 2>/dev/null || true)"
    demo_status
    if $all || [ -z "$deployed" ] || [ -z "$head" ] || ! git cat-file -e "${deployed}^{commit}" 2>/dev/null; then
      to_build=("${BACKEND_SERVICES[@]}" "${FRONTEND_SERVICES[@]}")
      echo "==> rebuilding every image"
    else
      mapfile -t to_build < <(changed_services "$deployed" "$head")
      echo "==> changed since ${deployed:0:7}: ${to_build[*]:-nothing to rebuild}"
    fi
    if [ ${#to_build[@]} -gt 0 ]; then
      wait_for_calls
      build_services "${to_build[@]}"
    fi
    echo "==> start"
    # Recreates only what changed (a new image or new settings). A replaced voice worker drains first: live
    # calls finish (stop_grace_period) before it stops.
    # SERVER_VOICE_WORKER=off: calls are taken by a worker on another machine (deploy/ec2-worker.sh), so this
    # server runs none; two workers under one name would split the calls between the machines.
    scale=(); greeter=worker
    if [ "$(setting SERVER_VOICE_WORKER)" = "off" ]; then
      scale=(--scale worker=0); greeter=api
      echo "==> voice worker OFF on this server (SERVER_VOICE_WORKER=off): calls go to the other machine"
    fi
    compose ${profiles[@]+"${profiles[@]}"} up -d --no-build --remove-orphans ${scale[@]+"${scale[@]}"}
    [ -n "$head" ] && echo "$head" > "$DEPLOYED_FILE"
    # Greetings rendered before the first caller needs them (and the landing demo's instant opening ready: the
    # API serves it from Redis, so with the worker elsewhere the API container renders it).
    echo "==> warming greetings"
    compose exec -T "$greeter" python -m scripts.warm_greetings \
      || echo "==> greetings not warmed (the first call after a change renders its own)" >&2
    docker image prune -f >/dev/null || true
    # Build cache older than a week: the package caches (uv, npm) in use are kept, so the next build stays fast.
    docker builder prune -f --filter until=168h >/dev/null 2>&1 || true
    compose ps
    ;;
  pin-others)
    cpus="${1:-$(setting OTHER_CPUSET)}"; cpus="${cpus:-0-3}"
    ours="$(compose ps -q 2>/dev/null)"
    for id in $(docker ps -q); do
      grep -q "$id" <<<"$ours" && continue
      docker update --cpuset-cpus "$cpus" "$id" >/dev/null \
        && echo "pinned $(docker inspect -f '{{.Name}}' "$id" | sed 's#^/##') to CPUs $cpus"
    done
    echo "Done. A container that is recreated loses the pin: run this again after the other project deploys."
    ;;
  edge-setup)
    need_edge
    echo "==> 1/3 HTTP site for the certificate challenge"
    write_site "$(site_conf http)"
    reload_edge
    if docker run --rm -v "$EDGE_CERTBOT_CONF":/etc/letsencrypt -v "$EDGE_CERTBOT_WWW":/var/www/certbot \
         certbot/certbot certificates --cert-name "$SITE_DOMAIN" 2>/dev/null | grep -q "Certificate Name: $SITE_DOMAIN"; then
      echo "==> 2/3 certificate for $SITE_DOMAIN already exists"
    else
      echo "==> 2/3 certificate for $SITE_DOMAIN, $API_DOMAIN, $APP_DOMAIN, $ADMIN_DOMAIN"
      docker run --rm -v "$EDGE_CERTBOT_CONF":/etc/letsencrypt -v "$EDGE_CERTBOT_WWW":/var/www/certbot \
        certbot/certbot certonly --webroot -w /var/www/certbot --cert-name "$SITE_DOMAIN" \
        -d "$SITE_DOMAIN" -d "$API_DOMAIN" -d "$APP_DOMAIN" -d "$ADMIN_DOMAIN" \
        --non-interactive --agree-tos --register-unsafely-without-email --keep-until-expiring
    fi
    echo "==> 3/3 HTTPS sites"
    write_site "$(site_conf https)"
    reload_edge
    echo "Done: https://$SITE_DOMAIN  https://$APP_DOMAIN  https://$ADMIN_DOMAIN  https://$API_DOMAIN/docs"
    ;;
  edge-remove)
    need_edge
    remove_site
    docker exec "$EDGE_PROXY" nginx -t && docker exec "$EDGE_PROXY" nginx -s reload
    ;;
  logs) compose logs -f --tail=200 "$@" ;;
  *)    compose "$cmd" "$@" ;;
esac
