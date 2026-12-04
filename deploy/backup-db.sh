#!/usr/bin/env bash
# Nightly database backup for the dev server (the free Atlas tier keeps no backups of its own).
#
#   ./deploy/backup-db.sh                 back up now: <BACKUP_DIR>/laudline-<date>.gz, keeps the newest KEEP
#   ./deploy/backup-db.sh install         add the nightly cron entry (03:15 server time)
#   ./deploy/backup-db.sh list            show the backups
#   ./deploy/backup-db.sh restore FILE    put a backup back into the database in .env (asks first)
#
# BACKUP_DIR defaults to /var/backups/laudline, KEEP to 7. Copy one archive off the server every week
# (e.g. scp it to the laptop): a backup on the same disk doesn't survive losing the server.
set -euo pipefail

cd "$(dirname "$0")/.."
REPO="$(pwd)"
BACKEND_ENV=AI-receptionist-1/.env
MONGO_IMAGE=mongo:7
BACKUP_DIR="${BACKUP_DIR:-/var/backups/laudline}"
KEEP="${KEEP:-7}"
[ -f "$BACKEND_ENV" ] || { echo "Missing $BACKEND_ENV" >&2; exit 1; }

backend_setting() { grep -E "^[[:space:]]*$1=" "$BACKEND_ENV" | tail -n1 | cut -d= -f2- | sed -E 's/[[:space:]]+#.*$//' | tr -d "\"' " || true; }
without_db() { printf '%s' "$1" | sed -E 's#^(mongodb(\+srv)?://[^/?]+)/[^?]*#\1/#'; }

URI="$(without_db "$(backend_setting MONGODB_URI)")"
DB="$(backend_setting MONGODB_DB_NAME)"; DB="${DB:-hotel_ai_dev}"
[ -n "$URI" ] || { echo "MONGODB_URI is empty in $BACKEND_ENV" >&2; exit 1; }
export URI DB

ensure_dir() {
  if [ ! -d "$BACKUP_DIR" ]; then
    mkdir -p "$BACKUP_DIR" 2>/dev/null || { sudo mkdir -p "$BACKUP_DIR" && sudo chown "$(id -u):$(id -g)" "$BACKUP_DIR"; }
  fi
  chmod 700 "$BACKUP_DIR"          # patient data: only this user can read the archives
}

case "${1:-run}" in
  run)
    ensure_dir
    FILE="laudline-$(date -u +%Y-%m-%d-%H%M).gz"
    # As this user (not the container's root), so the archive is ours to chmod and rotate; private from the start.
    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e URI -e DB -v "$BACKUP_DIR":/backup "$MONGO_IMAGE" \
      sh -c "umask 077 && mongodump --uri \"\$URI\" --db \"\$DB\" --gzip --archive=/backup/$FILE --quiet"
    [ -s "$BACKUP_DIR/$FILE" ] || { echo "Backup is empty: $BACKUP_DIR/$FILE" >&2; exit 1; }
    chmod 600 "$BACKUP_DIR/$FILE"
    # keep the newest KEEP archives
    ls -1t "$BACKUP_DIR"/laudline-*.gz 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm -f
    echo "$(date -u +%FT%TZ) backup ok: $BACKUP_DIR/$FILE ($(du -h "$BACKUP_DIR/$FILE" | cut -f1))"
    ;;
  install)
    LINE="15 3 * * * $REPO/deploy/backup-db.sh >> $HOME/laudline-backup.log 2>&1"
    if crontab -l 2>/dev/null | grep -qF "$REPO/deploy/backup-db.sh"; then
      echo "Already installed:"; crontab -l | grep -F "$REPO/deploy/backup-db.sh"
    else
      (crontab -l 2>/dev/null; echo "$LINE") | crontab -
      echo "Installed: $LINE"
    fi
    ;;
  list)
    ls -lh "$BACKUP_DIR"/laudline-*.gz 2>/dev/null || echo "No backups in $BACKUP_DIR yet."
    ;;
  restore)
    FILE="${2:-}"
    [ -n "$FILE" ] && [ -f "$FILE" ] || { echo "Usage: $0 restore /path/to/laudline-<date>.gz" >&2; exit 1; }
    echo "This replaces every collection of '$DB' in the database from $BACKEND_ENV with $FILE."
    read -rp "Type RESTORE to go on: " answer
    [ "$answer" = "RESTORE" ] || { echo "Nothing changed."; exit 1; }
    DIR="$(cd "$(dirname "$FILE")" && pwd)"; NAME="$(basename "$FILE")"
    docker run --rm -e URI -e DB -v "$DIR":/backup:ro "$MONGO_IMAGE" \
      sh -c "mongorestore --uri \"\$URI\" --nsInclude \"\$DB.*\" --drop --gzip --archive=/backup/$NAME"
    echo "Restored. Restart the backend: ./deploy/dev-server.sh restart api worker jobs"
    ;;
  *) echo "Usage: $0 [run|install|list|restore FILE]" >&2; exit 1 ;;
esac
