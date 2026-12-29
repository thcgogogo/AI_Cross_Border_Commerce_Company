#!/usr/bin/env bash
#
# restore.sh — try a backup of backup.sh, or bring it back (docs/ops.md, section 4).
#
#   ./scripts/restore.sh check                 can the newest backup be read? Changes nothing.
#   ./scripts/restore.sh check 2027-01-31      the same for the backup of a day
#   ./scripts/restore.sh 2027-01-31            put the database and the files of that day in place
#
# Bringing one back asks first. The database there was is kept under another name and its files in
# backups/before-restore-….files.tar.gz, so it can be undone.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/backup_common.sh"

say() { echo "[restore] $1"; }
fail() { echo "[restore] ERROR: $1" >&2; exit 1; }
pg() { docker compose exec -T postgres "$@"; }
sql() { pg psql -v ON_ERROR_STOP=1 -q -tA -U "$DB_USER" -d "$1" -c "$2" < /dev/null; }

MODE=restore
if [ "${1:-}" = check ]; then MODE=check; shift; fi
DAY="${1:-}"
if [ -z "$DAY" ]; then
  [ "$MODE" = check ] || fail "say which day, for example: ./scripts/restore.sh 2027-01-31"
  DAY="$({ ls -1 "$BACKUP_DIR"/20??-??-??.sql.gz 2>/dev/null || true; } | sort | tail -n 1)"
  DAY="$(basename "$DAY" .sql.gz)"
  [ -n "$DAY" ] || fail "there is no backup in $BACKUP_DIR"
fi
DUMP="$BACKUP_DIR/$DAY.sql.gz"
[ -f "$DUMP" ] || DUMP="$WEEKLY_DIR/$DAY.sql.gz"
[ -f "$DUMP" ] || fail "there is no backup of '$DAY' in $BACKUP_DIR or $WEEKLY_DIR"

# The files of that day, else of the next day there is, else the newest.
FILES=""
for one in "$BACKUP_DIR"/20??-??-??.files.tar.gz; do
  [ -f "$one" ] || continue
  FILES="$one"
  [[ "$(basename "$one" .files.tar.gz)" < "$DAY" ]] || break
done

# Everything is read into a database of its own first, so a broken backup never replaces anything.
NEW=restore_check
say "database: $DUMP"
pg dropdb --if-exists -U "$DB_USER" "$NEW" < /dev/null 2> /dev/null || true
trap 'pg dropdb --if-exists -U "$DB_USER" "$NEW" < /dev/null > /dev/null 2>&1 || true' EXIT
pg createdb -U "$DB_USER" "$NEW" < /dev/null
gunzip -c "$DUMP" | pg psql -v ON_ERROR_STOP=1 -q -U "$DB_USER" -d "$NEW" > /dev/null \
  || fail "this backup cannot be read. Nothing was changed. Try another day."
if [ -n "$FILES" ]; then
  say "files:    $FILES ($(tar -tzf "$FILES" | grep -vc '/$' || true) files)"
  [ "$(basename "$FILES" .files.tar.gz)" = "$DAY" ] || say "          there are none of $DAY itself; this is the closest day"
else
  say "files:    none were saved. Only the database can come back."
fi
printf '%-18s %10s %10s\n' "" "in backup" "now"
for table in accounts companies runs metrics acq_products acq_drafts scheduled_jobs; do
  printf '%-18s %10s %10s\n' "$table" "$(sql "$NEW" "select count(*) from $table")" \
    "$(sql "$DB" "select count(*) from $table" 2>/dev/null || echo -)"
done

if [ "$MODE" = check ]; then
  say "This backup can be read. Nothing was changed."
  exit 0
fi

echo
echo "This puts the site back to $DAY. What came later is no longer on the site: new accounts, files,"
echo "reports, messages. Accounts that were deleted since then come back. The site is off meanwhile."
printf 'Type yes to go on: '
read -r answer
[ "$answer" = yes ] || fail "stopped. Nothing was changed."

NOW="$(date +%Y%m%d_%H%M%S)"
if [ -n "$FILES" ]; then
  # Only while the app still runs. On a new server there is nothing to keep.
  save_files "$BACKUP_DIR/before-restore-$NOW.files.tar.gz" \
    || fail "the files there are now could not be saved first. Nothing was changed. Is the app container running?"
fi
# Whatever goes wrong from here on, the site is started again.
trap 'docker compose up -d app scheduler' EXIT
docker compose stop app scheduler
# A number of a company that was given after the backup must not be given again: files in a folder
# with that number would belong to somebody else.
sql "$NEW" "select setval(pg_get_serial_sequence('companies', 'id'), max(id) + 1000) from companies" > /dev/null
# A database with somebody in it, such as a forgotten psql window, cannot be renamed.
sql postgres "select pg_terminate_backend(pid) from pg_stat_activity where datname in ('$DB', '$NEW')" > /dev/null
sql postgres "alter database \"$DB\" rename to \"before_restore_$NOW\""
sql postgres "alter database \"$NEW\" rename to \"$DB\"" || {
  sql postgres "alter database \"before_restore_$NOW\" rename to \"$DB\""
  fail "the backup could not be put in place. The site goes on as it was."
}
if [ -n "$FILES" ]; then
  docker compose run --rm -T --no-deps --entrypoint sh app -c 'cd /app &&
    find data outputs uploads -mindepth 1 -delete &&
    find memory_store -mindepth 1 -not -path "memory_store/model_keys*" -delete &&
    tar -xzf -' < "$FILES" || fail "the files could not be put back. Run the same command again."
fi
# What is on the site now was last saved on that day, whatever the owner page said before.
docker compose run --rm -T --no-deps --entrypoint sh app -c \
  "echo ${DAY}T00:00:00Z > /app/memory_store/last_backup" < /dev/null || true
trap - EXIT
docker compose up -d app scheduler
docker compose restart nginx          # it remembers the old address of the app container
say "done. Sign in and look at a report and a photo."
say "When all is well, remove what was there before:"
echo "  docker compose exec postgres dropdb -U $DB_USER before_restore_$NOW"
if [ -n "$FILES" ]; then echo "  rm $BACKUP_DIR/before-restore-$NOW.files.tar.gz"; fi
