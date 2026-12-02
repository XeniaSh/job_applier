#!/bin/bash
# Consistent Job Applier state backup: SQLite online backup API + integrity
# check, JSON state and prepared artifacts; 14-day retention.
set -euo pipefail
APP="${JOB_APPLIER_APP:-/opt/job-applier/app}"
DEST="$APP/data/backups"
DB="$APP/data/jobs.db"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
[ -f "$DB" ] || { echo "no database at $DB; nothing to back up" >&2; exit 1; }
umask 077
mkdir -p "$DEST"
TMP="$(mktemp -d "$DEST/.tmp-XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
"$APP/.venv/bin/python" -I - "$DB" "$TMP/jobs.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=60)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
result = dst.execute("PRAGMA integrity_check").fetchone()[0]
src.close()
dst.close()
if result != "ok":
    sys.exit(f"integrity_check failed: {result}")
PY
files=()
for f in habr uzum target_company_analysis_cache.json prepared; do
  [ -e "$APP/data/$f" ] && files+=("$f")
done
tar -czf "$TMP/state.tgz" -C "$TMP" jobs.db -C "$APP/data" "${files[@]}"
mv "$TMP/state.tgz" "$DEST/job-applier-state-$STAMP.tgz"
find "$DEST" -maxdepth 1 -name 'job-applier-state-*.tgz' -mtime +13 -delete
echo "backup ok: job-applier-state-$STAMP.tgz ($(du -h "$DEST/job-applier-state-$STAMP.tgz" | cut -f1))"
