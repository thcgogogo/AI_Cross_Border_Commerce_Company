#!/usr/bin/env bash
#
# backup.sh — backup of a server that runs with Docker Compose (docs/ops.md, section 3).
#
#   backups/YYYY-MM-DD.sql.gz          the database         (14 newest are kept)
#   backups/YYYY-MM-DD.files.tar.gz    uploads, reports, photos, videos  (BACKUP_KEEP_FILES, 3)
#   backups/weekly/YYYY-MM-DD.sql.gz   on Sundays           (8 newest are kept)
#   and a copy elsewhere with rclone when BACKUP_REMOTE is set (Alibaba OSS, Tencent COS or any
#   S3-compatible storage)
#
# Not in it: .env, and the model keys of the sellers. It ends with an error, and leaves no file that
# looks like a backup, when something could not be saved.
#
# The dump runs inside the `postgres` container, so the host needs only Docker. For a managed or
# external Postgres set BACKUP_PGDUMP_DIRECT=1 (runs `pg_dump "$DATABASE_URL"` on this host).
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/backup_common.sh"

STAMP="$(date +%F)"               # YYYY-MM-DD (sorts chronologically = lexically)
OUT="$BACKUP_DIR/$STAMP.sql.gz"
FILES="$BACKUP_DIR/$STAMP.files.tar.gz"
trap 'rm -f "$OUT.part" "$FILES.part"' EXIT

fail() { echo "[backup] ERROR: $1" >&2; exit 1; }

echo "[backup] $(date -u +%FT%TZ) database '$DB' → $OUT"
if [ "$(setting BACKUP_PGDUMP_DIRECT 0)" = "1" ]; then
  URL="$(setting DATABASE_URL)"
  [ -n "$URL" ] || fail "BACKUP_PGDUMP_DIRECT=1 needs DATABASE_URL"
  pg_dump "$URL" | gzip > "$OUT.part" || fail "the database could not be read"
else
  docker compose exec -T postgres pg_dump -U "$DB_USER" "$DB" | gzip > "$OUT.part" \
    || fail "the database could not be read"
fi
# pg_dump writes this line last, so a dump that broke off is never kept.
gunzip -c "$OUT.part" | tail -n 5 | grep -q "PostgreSQL database dump complete" \
  || fail "the copy of the database is not complete"
mv "$OUT.part" "$OUT"
echo "[backup] wrote $(du -h "$OUT" | cut -f1)"

if [ "$(date +%u)" = "7" ]; then
  cp -f "$OUT" "$WEEKLY_DIR/$STAMP.sql.gz"
  echo "[backup] weekly copy → $WEEKLY_DIR/$STAMP.sql.gz"
fi

# After the database, so that every file the database speaks of is in it.
echo "[backup] files → $FILES"
save_files "$FILES" || fail "the files could not be saved (is the app container running?)"
echo "[backup] wrote $(du -h "$FILES" | cut -f1)"

REMOTE="$(setting BACKUP_REMOTE)"
if [ -n "$REMOTE" ]; then
  command -v rclone >/dev/null 2>&1 || fail "BACKUP_REMOTE is set but rclone is not installed"
  echo "[backup] uploading → $REMOTE/"
  rclone copy "$OUT" "$REMOTE/"
  rclone copy "$FILES" "$REMOTE/"
  if [ -f "$WEEKLY_DIR/$STAMP.sql.gz" ]; then
    rclone copy "$WEEKLY_DIR/$STAMP.sql.gz" "$REMOTE/weekly/"
  fi
fi

# Keep the newest N; the names are dates, so sorting them is enough. Others are left alone.
keep_newest() {
  local count="$1" old
  shift
  { ls -1 "$@" 2>/dev/null || true; } | sort -r | tail -n +"$((count + 1))" | while read -r old; do
    echo "[backup] deleting an old one: $old"
    rm -f "$old"
  done
}
keep_newest 14 "$BACKUP_DIR"/20??-??-??.sql.gz
keep_newest 8 "$WEEKLY_DIR"/20??-??-??.sql.gz
keep_newest "$(setting BACKUP_KEEP_FILES 3)" "$BACKUP_DIR"/20??-??-??.files.tar.gz

# Only now, when everything worked: the owner page shows this time, and the owner gets an email when
# it is too long ago (agent_team/owner_watch.py).
docker compose exec -T app sh -c "date -u +%FT%TZ > /app/memory_store/last_backup" \
  || echo "[backup] the owner page could not be told of this backup" >&2

echo "[backup] done."
