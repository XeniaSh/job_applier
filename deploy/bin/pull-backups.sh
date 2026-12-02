#!/bin/bash
# Download production runtime-state backups to an ignored local directory and
# verify each new archive (SQLite integrity_check). Runs on the Mac (bash 3.2).
#
#   JOB_APPLIER_SSH_TARGET=<ssh-alias-or-user@host> deploy/bin/pull-backups.sh [destination]
#
# Optional: JOB_APPLIER_SSH_KEY=<private key path>, JOB_APPLIER_REMOTE_BACKUPS
# (default /opt/job-applier/app/data/backups). The default destination is
# data/vps-backups/ in this checkout (git-ignored). Destinations inside the
# repository that git would not ignore are refused. Existing local archives
# are never overwritten or deleted.
set -euo pipefail

TARGET="${JOB_APPLIER_SSH_TARGET:?set JOB_APPLIER_SSH_TARGET to an SSH host alias or user@host}"
REMOTE_DIR="${JOB_APPLIER_REMOTE_BACKUPS:-/opt/job-applier/app/data/backups}"
REPO="$(cd "$(dirname "$0")/../.." && pwd -P)"
DEST="${1:-$REPO/data/vps-backups}"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=20"
[ -n "${JOB_APPLIER_SSH_KEY:-}" ] && SSH_OPTS="$SSH_OPTS -i $JOB_APPLIER_SSH_KEY"

umask 077
created=0
[ -d "$DEST" ] || { mkdir -p "$DEST"; created=1; }
DEST="$(cd "$DEST" && pwd -P)"
case "$DEST/" in
  "$REPO"/*)
    # The directory itself must be ignored (independent of the archive-name
    # ignore pattern), so nothing downloaded there can be committed.
    if ! git -C "$REPO" check-ignore -q --no-index "$DEST/pull-backups-directory-probe"; then
      [ "$created" -eq 1 ] && rmdir "$DEST"
      echo "refusing $DEST: this directory is not git-ignored" >&2
      exit 2
    fi
    ;;
esac
chmod 700 "$DEST"

# shellcheck disable=SC2086
REMOTE_LIST="$(ssh $SSH_OPTS "$TARGET" "ls -1 '$REMOTE_DIR'" | grep -E '^job-applier-state-[0-9]{8}T[0-9]{6}Z\.tgz$' || true)"
[ -n "$REMOTE_LIST" ] || { echo "no backup archives found on the server" >&2; exit 1; }

PY="$(command -v python3)"
new=0 present=0 failed=0
for name in $REMOTE_LIST; do
  if [ -e "$DEST/$name" ]; then present=$((present + 1)); continue; fi
  # shellcheck disable=SC2086
  scp -q -p $SSH_OPTS "$TARGET:$REMOTE_DIR/$name" "$DEST/.$name.partial"
  check="$(mktemp -d)"
  if tar -xzf "$DEST/.$name.partial" -C "$check" jobs.db 2>/dev/null \
     && [ "$("$PY" -I -c 'import sqlite3,sys; print(sqlite3.connect("file:"+sys.argv[1]+"?mode=ro", uri=True).execute("PRAGMA integrity_check").fetchone()[0])' "$check/jobs.db")" = ok ]; then
    mv "$DEST/.$name.partial" "$DEST/$name"
    chmod 600 "$DEST/$name"
    new=$((new + 1))
    echo "downloaded and verified: $name ($(du -h "$DEST/$name" | cut -f1))"
  else
    rm -f "$DEST/.$name.partial"
    failed=$((failed + 1))
    echo "VERIFICATION FAILED, not kept: $name" >&2
  fi
  rm -rf "$check"
done
echo "destination=$DEST new=$new already_present=$present failed=$failed"
[ "$failed" -eq 0 ]
