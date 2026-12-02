#!/bin/bash
# Deploy (or roll back to) an approved origin/main commit on the production
# server. Run as root on the server. See docs/vps-deployment.md.
#
#   deploy.sh [--dry-run] [--no-fetch] [--allow-storage-rollback] <commit>
#
# --dry-run                 checks and plan only; nothing is stopped or changed
# --no-fetch                do not fetch origin (use the refs already present)
# --allow-storage-rollback  permit moving back across app/storage changes; only
#                           after the schema compatibility was checked by hand
#
# Behaviour:
# - The target must be in origin/main history and the checkout must be clean.
# - Only non-runtime files changed (docs, tests, deploy, *.md): checkout only,
#   no restart.
# - Otherwise: graceful stop, verified pre-deployment backup, rollback point
#   recorded, checkout, dependency sync only when uv.lock/pyproject.toml
#   changed, start, health verification.
# - deploy/ changes are reported but never installed automatically.
# - If anything fails after the service was stopped but before the checkout or
#   dependencies change (for example the pre-deployment backup), the unchanged
#   version is started again and verified; the deployment is not continued.
#   Nothing is restored or rolled back automatically after a checkout change.
#
# Exit codes: 0 deployed (or nothing to do), 1 refused/failed (service state
# as reported), 2 usage, 3 failed before any change and the original service
# was recovered healthy, 4 recovery of the original service failed.
set -euo pipefail

APP_USER="${JOB_APPLIER_USER:-jobapplier}"
BASE="${JOB_APPLIER_BASE:-/opt/job-applier}"
APP="$BASE/app"
SERVICE="${JOB_APPLIER_SERVICE:-job-applier.service}"
UV="${JOB_APPLIER_UV:-$BASE/.local/bin/uv}"
BACKUP_SCRIPT="${JOB_APPLIER_BACKUP_SCRIPT:-$BASE/bin/backup-state.sh}"
WATCH_UNITS="${JOB_APPLIER_WATCH_UNITS:-openvpn-server@server sing-box}"
MIN_AVAILABLE_MB="${JOB_APPLIER_MIN_AVAILABLE_MB:-250}"
MIN_DISK_MB="${JOB_APPLIER_MIN_DISK_MB:-1024}"
START_TIMEOUT="${JOB_APPLIER_START_TIMEOUT:-90}"
SETTLE_SECONDS="${JOB_APPLIER_SETTLE_SECONDS:-5}"
MEMINFO="${JOB_APPLIER_MEMINFO:-/proc/meminfo}"
HISTORY="$APP/data/deploy-history.log"
# Paths whose changes never affect the running process.
NON_RUNTIME_RE='^(docs/|tests/|deploy/|\.github/|[^/]+\.md$|\.gitignore$|\.env\.example$|PROGRESS\.example\.md$)'

DRY_RUN=0 FETCH=1 ALLOW_STORAGE_ROLLBACK=0 TARGET=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --no-fetch) FETCH=0 ;;
    --allow-storage-rollback) ALLOW_STORAGE_ROLLBACK=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) TARGET="$1" ;;
  esac
  shift
done
[ -n "$TARGET" ] || { echo "usage: deploy.sh [--dry-run] [--no-fetch] [--allow-storage-rollback] <commit>" >&2; exit 2; }
[ "$(id -u)" -eq 0 ] || { echo "run as root (service control); git and uv run as $APP_USER" >&2; exit 2; }
# Commands run as $APP_USER inherit the working directory; root's (for example
# /root over SSH) is not accessible to it, which made the backup's retention
# step fail after the service had been stopped (2026-12-02).
cd /

log() { printf '[deploy %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { log "STOP: $*"; exit 1; }
as_app() { runuser -u "$APP_USER" -- env HOME="$BASE" UV_PYTHON_PREFERENCE=only-managed "$@"; }
git_app() { as_app git -C "$APP" "$@"; }

# Start the service and verify health: startup line, active state, database.
start_and_verify() {
  local since started=0
  since="$(date '+%F %T')"
  systemctl start "$SERVICE" || true
  for _ in $(seq 1 "$START_TIMEOUT"); do
    if journalctl -u "$SERVICE" --since "$since" -o cat --no-pager | grep -q "Job Applier started."; then started=1; break; fi
    [ "$(systemctl is-active "$SERVICE" || true)" = failed ] && break
    sleep 1
  done
  sleep "$SETTLE_SECONDS"
  START_STATE="$(systemctl is-active "$SERVICE" || true)"
  log "service=$START_STATE restarts=$(systemctl show -p NRestarts --value "$SERVICE") $(systemctl show -p MemoryCurrent,MemoryHigh,MemoryMax,MemorySwapMax,CPUQuotaPerSecUSec "$SERVICE" | tr '\n' ' ')"
  journalctl -u "$SERVICE" --since "$since" -o cat --no-pager | grep -E "Lock file created|disabled|Job Applier started|Traceback|Error|rror:" | head -20 || true
  START_QUICK="$(as_app "$APP/.venv/bin/python" -I -c "import sqlite3; print(sqlite3.connect('file:$APP/data/jobs.db?mode=ro', uri=True).execute('PRAGMA quick_check').fetchone()[0])" 2>&1 || true)"
  log "database quick_check=$START_QUICK"
  for unit in $WATCH_UNITS; do log "watch $unit: $(systemctl is-active "$unit" || true) restarts=$(systemctl show -p NRestarts --value "$unit")"; done
  [ "$started" -eq 1 ] && [ "$START_STATE" = active ] && [ "$START_QUICK" = ok ]
}

# PHASE=stopped_unchanged only between our graceful stop and the checkout.
PHASE=preflight
record_abort() {
  echo "$(date -u +%FT%TZ) from=$CURRENT_SHA to=$TARGET_SHA mode=aborted-before-change recovered=$1" \
    | as_app tee -a "$HISTORY" >/dev/null 2>&1 || true
}
recover_unchanged() {
  local rc=$?
  [ "$rc" -ne 0 ] && [ "$PHASE" = stopped_unchanged ] || return 0
  trap - EXIT
  log "RECOVERY: deployment failed after the service was stopped and before any checkout or dependency change; restarting unchanged production $(short "$CURRENT_SHA")"
  if [ "$(git_app rev-parse HEAD 2>/dev/null || true)" != "$CURRENT_SHA" ]; then
    record_abort no
    log "RECOVERY FAILED: checkout no longer at $(short "$CURRENT_SHA"); service left stopped; manual intervention required"
    exit 4
  fi
  if start_and_verify; then
    record_abort yes
    log "RECOVERY OK: unchanged production $(short "$CURRENT_SHA") is running and healthy; deployment of $(short "$TARGET_SHA") was NOT performed"
    exit 3
  fi
  record_abort no
  log "RECOVERY FAILED: unchanged production $(short "$CURRENT_SHA") is not healthy (service=$START_STATE quick_check=$START_QUICK); manual intervention required"
  exit 4
}
trap recover_unchanged EXIT

# 1. Commit verification
[ "$FETCH" -eq 1 ] && git_app fetch --quiet origin
[ -z "$(git_app status --porcelain)" ] || die "checkout has local changes; never commit or edit on the server"
TARGET_SHA="$(git_app rev-parse --verify --quiet "${TARGET}^{commit}")" || die "unknown commit: $TARGET"
git_app merge-base --is-ancestor "$TARGET_SHA" origin/main || die "$TARGET is not in origin/main history"
CURRENT_SHA="$(git_app rev-parse HEAD)"
short() { git_app rev-parse --short "$1"; }
log "current=$(short "$CURRENT_SHA") target=$(short "$TARGET_SHA") origin/main=$(short origin/main)"
if [ "$CURRENT_SHA" = "$TARGET_SHA" ]; then log "already deployed; nothing to do"; exit 0; fi

DIRECTION=forward
if git_app merge-base --is-ancestor "$TARGET_SHA" "$CURRENT_SHA"; then DIRECTION=rollback; fi
CHANGED="$(git_app diff --name-only "$CURRENT_SHA" "$TARGET_SHA")"
RUNTIME_CHANGED="$(printf '%s\n' "$CHANGED" | grep -Ev "$NON_RUNTIME_RE" | grep -v '^$' || true)"
NEEDS_SYNC=0; printf '%s\n' "$CHANGED" | grep -qE '^(uv\.lock|pyproject\.toml)$' && NEEDS_SYNC=1
STORAGE_CHANGED="$(printf '%s\n' "$CHANGED" | grep -E '^app/storage/' || true)"
DEPLOY_CHANGED="$(printf '%s\n' "$CHANGED" | grep -E '^deploy/' || true)"
log "direction=$DIRECTION files_changed=$(printf '%s\n' "$CHANGED" | grep -c . || true) runtime_changed=$(printf '%s\n' "$RUNTIME_CHANGED" | grep -c . || true) dependency_sync=$NEEDS_SYNC"
[ -n "$DEPLOY_CHANGED" ] && log "NOTE: deploy/ changed; installed units/scripts are NOT updated by this script:" && printf '  %s\n' $DEPLOY_CHANGED
if [ -n "$STORAGE_CHANGED" ]; then
  log "storage code changed:"; printf '  %s\n' $STORAGE_CHANGED
  if [ "$DIRECTION" = rollback ] && [ "$ALLOW_STORAGE_ROLLBACK" -ne 1 ]; then
    die "rollback crosses app/storage changes; verify that the older code accepts the current schema, then rerun with --allow-storage-rollback. Never restore an old database over newer state."
  fi
fi

# 2. Health and resources
ACTIVE="$(systemctl is-active "$SERVICE" || true)"
AVAIL_MB="$(awk '/MemAvailable/ {print int($2/1024)}' "$MEMINFO")"
DISK_MB="$(df -Pm "$APP" | awk 'NR==2 {print $4}')"
log "service=$ACTIVE restarts=$(systemctl show -p NRestarts --value "$SERVICE") mem_available=${AVAIL_MB}MiB disk_free=${DISK_MB}MiB"
for unit in $WATCH_UNITS; do log "watch $unit: $(systemctl is-active "$unit" || true) restarts=$(systemctl show -p NRestarts --value "$unit")"; done
[ "$AVAIL_MB" -ge "$MIN_AVAILABLE_MB" ] || die "available memory ${AVAIL_MB}MiB < ${MIN_AVAILABLE_MB}MiB"
[ "$DISK_MB" -ge "$MIN_DISK_MB" ] || die "free disk ${DISK_MB}MiB < ${MIN_DISK_MB}MiB"

if [ -z "$RUNTIME_CHANGED" ]; then
  log "only non-runtime files changed: checkout without restart"
  [ "$DRY_RUN" -eq 1 ] && { log "dry-run: no changes made"; exit 0; }
  git_app -c advice.detachedHead=false checkout --quiet --detach "$TARGET_SHA"
  echo "$(date -u +%FT%TZ) from=$CURRENT_SHA to=$TARGET_SHA mode=no-restart" | as_app tee -a "$HISTORY" >/dev/null
  log "deployed $(short "$TARGET_SHA") without restart (service=$(systemctl is-active "$SERVICE" || true))"
  exit 0
fi
[ "$DRY_RUN" -eq 1 ] && { log "dry-run: would stop, back up, checkout$( [ $NEEDS_SYNC -eq 1 ] && echo ', sync dependencies'), start; no changes made"; exit 0; }

# 3. Graceful stop and verified pre-deployment backup
if [ "$ACTIVE" = active ] || [ "$ACTIVE" = activating ]; then
  log "stopping $SERVICE (SIGINT, graceful)"; systemctl stop "$SERVICE"
fi
[ "$(systemctl is-active "$SERVICE" || true)" != active ] || die "service did not stop"
if [ "$ACTIVE" = active ] || [ "$ACTIVE" = activating ]; then PHASE=stopped_unchanged; fi  # we stopped it
[ ! -e "$APP/data/job_applier.lock" ] || die "lock file still present after stop"
BACKUP_LINE="$(as_app env JOB_APPLIER_APP="$APP" "$BACKUP_SCRIPT")" || die "pre-deployment backup failed; not deploying $(short "$TARGET_SHA")"
log "$BACKUP_LINE"
ARCHIVE="$(printf '%s' "$BACKUP_LINE" | grep -oE 'job-applier-state-[0-9TZ]+\.tgz')"

# 4. Rollback point, checkout, dependencies (no automatic recovery from here on)
PHASE=changing
echo "$(date -u +%FT%TZ) from=$CURRENT_SHA to=$TARGET_SHA mode=restart direction=$DIRECTION backup=$ARCHIVE" | as_app tee -a "$HISTORY" >/dev/null
git_app -c advice.detachedHead=false checkout --quiet --detach "$TARGET_SHA"
if [ "$NEEDS_SYNC" -eq 1 ]; then
  log "dependencies changed: uv sync --frozen --no-dev --no-install-project"
  (cd "$APP" && as_app "$UV" sync --frozen --no-dev --no-install-project --python 3.13)
fi

# 5. Start and verify
if ! start_and_verify; then
  die "deployment of $(short "$TARGET_SHA") is unhealthy. Previous commit $(short "$CURRENT_SHA"), backup $ARCHIVE. Inspect logs; roll back with: deploy.sh $(short "$CURRENT_SHA") (state written since start is kept; do not restore the backup blindly)"
fi
PHASE=done
log "deployed $(short "$TARGET_SHA") (previous $(short "$CURRENT_SHA"), backup $ARCHIVE)"
