#!/usr/bin/env bash
# Backend deploy, run ON the production server by
# .github/workflows/test-and-deploy.yml (piped over ssh, so the version of this
# script being deployed is the one that runs).
#
# The server has no GitHub credentials and the deploy user has no passwordless
# sudo, so:
#   - code arrives as a git bundle shipped by the CI runner
#   - wros-backend is restarted by stopping its process; the systemd unit has
#     Restart=always and brings it back on the new code
#   - the queue worker is kept alive by a cron watchdog (flock = one instance)
#   - Outlook mail capture runs from cron every 15 minutes (flock = one instance)
#
# Usage: deploy_backend.sh <bundle-path|-> <commit-sha> [--allow-older]
#   Refuses to move the server to a commit older than the one it runs
#   (CI runs can finish out of order) unless --allow-older (a rollback).
set -euo pipefail

BUNDLE="$1"
SHA="$2"
ALLOW_OLDER="${3:-}"
REPO=/home/HRMS/WROS-Master
VENV="$REPO/venv"
BACKEND_PATTERN="[/]home/HRMS/WROS-Master/venv/bin/uvicorn app.main:app"
WORKER_PATTERN="[/]home/HRMS/WROS-Master/backend/start_worker.py"
WORKER_CRON="* * * * * cd $REPO/backend && /usr/bin/flock -n /tmp/wros-queue-worker.lock $VENV/bin/python $REPO/backend/start_worker.py >> /home/HRMS/wros-queue-worker.log 2>&1"
# Outlook mail capture: one pass every 15 minutes (only users who connected Outlook)
MAIL_SYNC_CRON="*/15 * * * * cd $REPO/backend && /usr/bin/flock -n /tmp/wros-mail-sync.lock $VENV/bin/python -m app.workers.mail_sync_worker >> /home/HRMS/wros-mail-sync.log 2>&1"
# Background jobs (app/core/scheduled_jobs.py); only names in SCHEDULED_JOBS_ENABLED run
JOBS_CRON="*/5 * * * * cd $REPO/backend && /usr/bin/flock -n /tmp/wros-scheduled-jobs.lock $VENV/bin/python -m app.workers.scheduled_jobs_worker >> /home/HRMS/wros-scheduled-jobs.log 2>&1"
# Nightly database backup (backend/scripts/db_backup.sh: verified, newest 14 kept)
BACKUP_CRON="15 2 * * * /usr/bin/flock -n /tmp/wros-db-backup.lock /bin/bash $REPO/backend/scripts/db_backup.sh nightly >> /home/HRMS/wros-db-backup.log 2>&1"
ME="$(id -un)"

cd "$REPO"
PREV="$(git rev-parse HEAD)"

restart_backend() {
  pkill -u "$ME" -f "$BACKEND_PATTERN" || true
}

backend_healthy() {
  for _ in $(seq 1 45); do
    sleep 2
    if [ "$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/health)" = "200" ]; then
      return 0
    fi
  done
  return 1
}

if [ "$BUNDLE" != "-" ]; then
  git fetch -q "$BUNDLE" "+HEAD:refs/remotes/deploy/head"
fi
git cat-file -e "$SHA^{commit}"
if [ "$SHA" = "$PREV" ] && [ "$ALLOW_OLDER" != "--allow-older" ]; then
  echo "[deploy] $SHA is already deployed; nothing to do"
  exit 0
fi
if [ "$SHA" != "$PREV" ] && [ "$ALLOW_OLDER" != "--allow-older" ] && git merge-base --is-ancestor "$SHA" "$PREV"; then
  echo "[deploy] server already runs newer $PREV; not deploying older $SHA (pass --allow-older to roll back)"
  exit 0
fi
git reset -q --hard "$SHA"
echo "[deploy] $PREV -> $SHA"

"$VENV/bin/python" -m pip install -q -r backend/requirements.txt

# A backup before the new code starts (startup applies schema changes); no backup, no deploy
if ! bash backend/scripts/db_backup.sh pre-deploy; then
  echo "[deploy] database backup FAILED, staying on $PREV"
  git reset -q --hard "$PREV"
  exit 1
fi

# Refuse to restart into code that cannot even be imported (a broken import
# is what kept production in a restart loop until 2026-10-05).
if ! (cd backend && timeout 120 "$VENV/bin/python" -c "import app.main" >/tmp/wros-import-check.log 2>&1); then
  echo "[deploy] import check FAILED, staying on $PREV:"
  grep -v "DATABASE_URL" /tmp/wros-import-check.log | tail -30
  git reset -q --hard "$PREV"
  exit 1
fi

# Web server processes (#627): the PROD_WEB_CONCURRENCY repository variable, written to backend/.env (the
# wros-backend unit's EnvironmentFile; uvicorn reads WEB_CONCURRENCY as --workers, and app/core/database.py splits
# DB_CONNECTION_BUDGET across them). Empty = leave the server as it is. The old file comes back if the
# backend does not come up healthy.
ENV_FILE="$REPO/backend/.env"
ENV_BACKUP=""
if [ -n "${WEB_CONCURRENCY_TARGET:-}" ]; then
  if ! [[ "$WEB_CONCURRENCY_TARGET" =~ ^[1-6]$ ]]; then
    echo "[deploy] PROD_WEB_CONCURRENCY=$WEB_CONCURRENCY_TARGET refused (1-6), staying on $PREV"
    git reset -q --hard "$PREV"
    exit 1
  fi
  CURRENT_WORKERS="$(grep -E '^WEB_CONCURRENCY=' "$ENV_FILE" | tail -1 | cut -d= -f2 || true)"
  if [ "$CURRENT_WORKERS" != "$WEB_CONCURRENCY_TARGET" ]; then
    ENV_BACKUP="$(mktemp)"
    cp -p "$ENV_FILE" "$ENV_BACKUP"
    # rewrite in place: the file keeps its owner and mode
    NEW_ENV="$( (grep -vE '^WEB_CONCURRENCY=' "$ENV_BACKUP" || true); echo "WEB_CONCURRENCY=$WEB_CONCURRENCY_TARGET")"
    printf '%s\n' "$NEW_ENV" > "$ENV_FILE"
    echo "[deploy] web server processes: ${CURRENT_WORKERS:-1} -> $WEB_CONCURRENCY_TARGET"
  fi
fi

restore_env() {
  if [ -n "$ENV_BACKUP" ]; then
    cat "$ENV_BACKUP" > "$ENV_FILE"
    rm -f "$ENV_BACKUP"
    echo "[deploy] backend/.env restored (web server processes back to ${CURRENT_WORKERS:-1})"
  fi
}

restart_backend
if ! backend_healthy; then
  echo "[deploy] backend unhealthy on $SHA; startup output:"
  systemctl status wros-backend --no-pager | head -5 || true
  (cd backend && timeout 60 "$VENV/bin/uvicorn" app.main:app --host 127.0.0.1 --port 8099 2>&1 \
    | grep -v "DATABASE_URL" | tail -40) || true
  echo "[deploy] rolling back to $PREV"
  git reset -q --hard "$PREV"
  restore_env
  restart_backend
  backend_healthy && echo "[deploy] rollback healthy" || echo "[deploy] rollback ALSO unhealthy"
  exit 1
fi
echo "[deploy] backend healthy"
rm -f "$ENV_BACKUP"
MAIN_PID="$(systemctl show -p MainPID --value wros-backend 2>/dev/null || true)"
if [ -n "$MAIN_PID" ] && [ "$MAIN_PID" != "0" ]; then
  echo "[deploy] web server processes running: $( (pgrep -P "$MAIN_PID" -f spawn_main || true) | wc -l) (supervisor $MAIN_PID; its multiprocessing helper not counted)"
fi

# Queue worker: ensure the watchdog exists, then stop the old worker (SIGTERM
# lets it finish its cycle); cron starts the new code within a minute.
( crontab -l 2>/dev/null | grep -v "wros-queue-worker.lock" | grep -v "wros-mail-sync.lock" | grep -v "wros-scheduled-jobs.lock" | grep -v "wros-db-backup.lock" || true; echo "$WORKER_CRON"; echo "$MAIL_SYNC_CRON"; echo "$JOBS_CRON"; echo "$BACKUP_CRON" ) | crontab -
pkill -u "$ME" -f "$WORKER_PATTERN" || true
echo "[deploy] queue worker restarting via cron"
