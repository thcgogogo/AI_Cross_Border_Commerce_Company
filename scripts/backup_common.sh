# backup_common.sh — what backup.sh and restore.sh share. It is read by them, not started.

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
umask 077                       # a backup holds the data of every account: only for this user

# One setting: from the environment, else from .env, else the third word. The file is read and not
# run, because a line such as  SMTP_FROM=My Shop <a@b.com>  is fine for Docker and an error here.
setting() {
  local value="${!1:-}"
  if [ -z "$value" ] && [ -f .env ]; then
    value="$(sed -n "s/^[[:space:]]*$1=//p" .env | tail -n 1 \
      | sed -e 's/\r$//' -e 's/[[:space:]][[:space:]]*#.*$//' -e 's/[[:space:]]*$//' \
            -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/")"
  fi
  printf '%s' "${value:-${2:-}}"
}

DB="$(setting POSTGRES_DB company)"
DB_USER="$(setting POSTGRES_USER company)"
BACKUP_DIR="$(setting BACKUP_DIR "$PROJECT_DIR/backups")"
WEEKLY_DIR="$BACKUP_DIR/weekly"
mkdir -p "$WEEKLY_DIR"

# The files of the app into $1. The sellers' model keys (memory_store/model_keys) stay out: a
# seller enters a key again in a minute, and a copy of them is as dangerous as the keys.
save_files() {
  local code=0
  docker compose exec -T app tar -C /app -czf - --exclude=memory_store/model_keys \
    --exclude=memory_store/last_backup \
    data outputs uploads memory_store > "$1.part" || code=$?
  # 1 says that a file changed while it was read, which is normal while people work.
  if [ "$code" -gt 1 ] || [ ! -s "$1.part" ] || ! tar -tzf "$1.part" > /dev/null 2>&1; then
    rm -f "$1.part"
    return 1
  fi
  mv "$1.part" "$1"
}
