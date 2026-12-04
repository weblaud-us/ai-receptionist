#!/usr/bin/env bash
# Move the LaudLine database to another MongoDB cluster (2026-12-04: the free Atlas cluster in Frankfurt,
# next to the server; the old one was ~100 ms per query away). Run it on the server, from the repo:
#
#   ./deploy/move-db.sh              asks for the new connection string (not echoed, not kept in history)
#   NEW_MONGODB_URI='mongodb+srv://…' ./deploy/move-db.sh
#
# The database gets a new name on the way: MONGODB_DB_NAME (default hotel_ai_dev) on the old cluster becomes
# NEW_MONGODB_DB_NAME (default receptionist_ai, 2026-12-04) on the new one, and both settings are switched.
#
# What it does, in order (about 5 minutes of downtime; the data is small):
#   1. checks the new cluster answers
#   2. stops everything that writes: api, worker, jobs, sales-worker
#   3. copies the database with mongodump → mongorestore (the mongo:7 image: nothing to install), indexes included
#   4. compares the document count of every collection on both sides; stops here if any differ
#   5. writes the new MONGODB_URI and MONGODB_DB_NAME into AI-receptionist-1/.env (the old file is kept as .env.bak-<time>)
#   6. starts api, worker and jobs again
#
# Before you run it: stop the laptop's API, worker and jobs too (they write to the same database), and in
# Atlas allow this server's IP (Network Access). Afterwards: put the new MONGODB_URI in the laptop's .env,
# keep the old copy of the database for a week in case you need to go back, and set up deploy/backup-db.sh.
# Only this one database moves (MONGODB_DB_NAME, default hotel_ai_dev). Never delete the old cluster itself:
# it also holds other projects' databases.
# Going back: restore AI-receptionist-1/.env from the .env.bak-<time> file and run
#   ./deploy/dev-server.sh restart api worker jobs
set -euo pipefail

cd "$(dirname "$0")/.."
BACKEND_ENV=AI-receptionist-1/.env
ENV_FILE=deploy/dev-server.env
MONGO_IMAGE=mongo:7
[ -f "$BACKEND_ENV" ] || { echo "Missing $BACKEND_ENV" >&2; exit 1; }

backend_setting() { grep -E "^[[:space:]]*$1=" "$BACKEND_ENV" | tail -n1 | cut -d= -f2- | sed -E 's/[[:space:]]+#.*$//' | tr -d "\"' " || true; }
# mongodump/mongorestore take the database with --db / --nsInclude: drop a database name from the URI path.
without_db() { printf '%s' "$1" | sed -E 's#^(mongodb(\+srv)?://[^/?]+)/[^?]*#\1/#'; }

OLD_URI="$(backend_setting MONGODB_URI)"
DB="$(backend_setting MONGODB_DB_NAME)"; DB="${DB:-hotel_ai_dev}"
NEW_DB="${NEW_MONGODB_DB_NAME:-receptionist_ai}"
[ -n "$OLD_URI" ] || { echo "MONGODB_URI is empty in $BACKEND_ENV" >&2; exit 1; }

NEW_URI="${NEW_MONGODB_URI:-}"
if [ -z "$NEW_URI" ]; then
  read -rsp "New MONGODB_URI (from Atlas → Connect → Drivers): " NEW_URI; echo
fi
[ -n "$NEW_URI" ] || { echo "No new connection string given." >&2; exit 1; }
[ "$NEW_URI" != "$OLD_URI" ] || { echo "That is the connection string already in use." >&2; exit 1; }

RAW_NEW="$NEW_URI"                       # written to .env as given
OLD_URI="$(without_db "$OLD_URI")"; NEW_URI="$(without_db "$NEW_URI")"
export OLD_URI NEW_URI DB NEW_DB RAW_NEW

compose() {
  local files=(-f deploy/docker-compose.dev-server.yml)
  if grep -qE '^[[:space:]]*EDGE_NETWORK=.+' "$ENV_FILE" 2>/dev/null; then files+=(-f deploy/docker-compose.dev-server.edge.yml); fi
  docker compose --env-file "$ENV_FILE" "${files[@]}" "$@"
}
mongo() { docker run --rm -e OLD_URI -e NEW_URI -e DB -e NEW_DB "$@"; }

# Document count per collection as "name count" lines, sorted (system collections left out).
COUNT_JS='db = db.getSiblingDB(process.env.COUNT_DB); db.getCollectionNames().filter(n => !n.startsWith("system.")).sort().forEach(n => print(n + " " + db.getCollection(n).countDocuments({})))'

echo "==> 1/6 checking the new cluster"
mongo "$MONGO_IMAGE" sh -c 'mongosh "$NEW_URI" --quiet --eval "db.adminCommand({ping: 1}).ok"' | grep -q 1 \
  || { echo "The new cluster didn't answer. Check the connection string and Atlas → Network Access." >&2; exit 1; }

echo "==> 2/6 stopping api, worker, jobs and sales-worker (a live call is allowed to finish first)"
compose stop api worker jobs sales-worker 2>/dev/null || compose stop api worker jobs

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
echo "==> 3/6 copying database '$DB' to '$NEW_DB' on the new cluster"
mongo -v "$WORK":/dump "$MONGO_IMAGE" sh -c \
  'mongodump --uri "$OLD_URI" --db "$DB" --gzip --archive=/dump/db.gz --quiet &&
   mongorestore --uri "$NEW_URI" --nsInclude "$DB.*" --nsFrom "$DB.*" --nsTo "$NEW_DB.*" --drop --gzip --archive=/dump/db.gz --quiet'

echo "==> 4/6 comparing document counts"
mongo -e COUNT_JS="$COUNT_JS" -e COUNT_DB="$DB" "$MONGO_IMAGE" sh -c 'mongosh "$OLD_URI" --quiet --eval "$COUNT_JS"' > "$WORK/old.txt"
mongo -e COUNT_JS="$COUNT_JS" -e COUNT_DB="$NEW_DB" "$MONGO_IMAGE" sh -c 'mongosh "$NEW_URI" --quiet --eval "$COUNT_JS"' > "$WORK/new.txt"
if ! diff -u "$WORK/old.txt" "$WORK/new.txt"; then
  echo "Counts differ (above). Nothing was switched; starting the old setup again." >&2
  compose up -d --no-build api worker jobs
  exit 1
fi
echo "    $(wc -l < "$WORK/new.txt") collections, counts match"

echo "==> 5/6 switching MONGODB_URI and MONGODB_DB_NAME in $BACKEND_ENV"
STAMP="$(date -u +%Y%m%d-%H%M%S)"
cp -p "$BACKEND_ENV" "$BACKEND_ENV.bak-$STAMP"
awk 'BEGIN { uri = 0; name = 0 }
     /^[[:space:]]*MONGODB_URI=/ { print "MONGODB_URI=" ENVIRON["RAW_NEW"]; uri = 1; next }
     /^[[:space:]]*MONGODB_DB_NAME=/ { print "MONGODB_DB_NAME=" ENVIRON["NEW_DB"]; name = 1; next }
     { print }
     END { if (!uri) print "MONGODB_URI=" ENVIRON["RAW_NEW"]; if (!name) print "MONGODB_DB_NAME=" ENVIRON["NEW_DB"] }' "$BACKEND_ENV.bak-$STAMP" > "$BACKEND_ENV"

echo "==> 6/6 starting api, worker and jobs"
compose up -d --no-build api worker jobs
echo
echo "Done. Old settings kept in $BACKEND_ENV.bak-$STAMP."
echo "Next: put the new MONGODB_URI and MONGODB_DB_NAME=$NEW_DB in the laptop's AI-receptionist-1/.env, and add the nightly backup:"
echo "  ./deploy/backup-db.sh install"
echo "The old copy of $DB stays on the old cluster as a fallback. Don't delete that cluster: other projects use it."
