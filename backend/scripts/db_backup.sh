#!/usr/bin/env bash
# Production database backup, run ON the production server:
#   - by deploy_backend.sh before every deploy (a deploy whose backup fails does not go ahead)
#   - nightly from cron (installed by deploy_backend.sh)
#
# pg_dump -Fc to /home/HRMS/backups/<label>-<UTC time>.dump, then `pg_restore --list` must read it back (a dump that
# cannot be listed is deleted and the run fails). The newest KEEP dumps are kept. Connection details come from the
# app's own settings (backend/.env) and reach pg_dump as PG* environment variables, never on a command line.
# Restore: pg_restore --clean --if-exists --no-owner -d <database> <dump> (drilled on every masked production copy:
# .github/workflows/prod-masked-copy.yml dumps production and backend/scripts/prodcopy_restore.py restores it).
#
# Usage: db_backup.sh <label>     (label: pre-deploy | nightly)
set -euo pipefail

LABEL="${1:-manual}"
REPO=/home/HRMS/WROS-Master
VENV="$REPO/venv"
DIR=/home/HRMS/backups
KEEP="${BACKUP_KEEP:-14}"

command -v pg_dump >/dev/null || { echo "[backup] pg_dump is not installed"; exit 1; }
mkdir -p "$DIR"
chmod 700 "$DIR"

eval "$(cd "$REPO/backend" && "$VENV/bin/python" - <<'PY'
import shlex
from urllib.parse import unquote, urlsplit

from app.core.config import settings

url = urlsplit(settings.DATABASE_URL.replace("+psycopg2", "").replace("+psycopg", ""))
pairs = {"PGHOST": url.hostname or "localhost", "PGPORT": str(url.port or 5432),
         "PGUSER": unquote(url.username or ""), "PGPASSWORD": unquote(url.password or ""),
         "PGDATABASE": url.path.lstrip("/")}
print(" ".join(f"export {k}={shlex.quote(v)};" for k, v in pairs.items()))
PY
)"

FILE="$DIR/$LABEL-$(date -u +%Y%m%dT%H%M%SZ).dump"
umask 077
pg_dump -Fc -f "$FILE"
if ! pg_restore --list "$FILE" >/dev/null; then
  rm -f "$FILE"
  echo "[backup] $FILE could not be read back; deleted"
  exit 1
fi
echo "[backup] $FILE ($(du -h "$FILE" | cut -f1), $(pg_restore --list "$FILE" | grep -c 'TABLE DATA') tables)"

# keep the newest KEEP dumps
ls -1t "$DIR"/*.dump 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm -f
