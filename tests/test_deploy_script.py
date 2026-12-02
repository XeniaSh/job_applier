"""Synthetic regression tests for deploy/bin/deploy.sh (stubbed systemd/runuser; no server, data or secrets)."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
DEPLOY = REPO / "deploy" / "bin" / "deploy.sh"
BACKUP = REPO / "deploy" / "bin" / "backup-state.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("git") is None,
                                reason="requires bash and git")

STUBS = {
    "id": '#!/bin/bash\n[ "$1" = -u ] && { echo 0; exit 0; }; exec /usr/bin/id "$@"\n',
    # Like runuser, the target user inherits the working directory; refuse an
    # inaccessible one (the 2026-12-02 /root failure).
    "runuser": '#!/bin/bash\nwhile [ "$1" != -- ]; do shift; done; shift\n'
               'if ! [ -x "$PWD" ] || ! [ -r "$PWD" ]; then echo "cannot access working directory $PWD" >&2; exit 1; fi\n'
               'exec "$@"\n',
    "systemctl": '#!/bin/bash\nS="$STATE"; echo "systemctl $*" >> "$S/calls"\n'
                 'case "$1" in\n'
                 '  is-active) st=$(cat "$S/svc_${2%%.*}" 2>/dev/null || echo active); echo "$st"; [ "$st" = active ];;\n'
                 '  show) if [ "$*" = "${*%--value*}" ]; then echo "MemoryCurrent=1"; else echo 0; fi;;\n'
                 '  stop) echo inactive > "$S/svc_job-applier"; rm -f "$APP/data/job_applier.lock";;\n'
                 '  start) if [ -e "$S/fail_start" ]; then echo failed > "$S/svc_job-applier"; else echo active > "$S/svc_job-applier";'
                 ' echo 1 > "$APP/data/job_applier.lock"; echo "Job Applier started." >> "$S/journal"; fi;;\n'
                 'esac\n',
    "journalctl": '#!/bin/bash\ncat "$STATE/journal" 2>/dev/null; true\n',
    "uv": '#!/bin/bash\necho "uv $*" >> "$STATE/calls"\n',
    "failing-backup": '#!/bin/bash\necho "synthetic backup failure" >&2; exit 1\n',
}


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


class World:
    def __init__(self, tmp: Path):
        self.tmp, self.base = tmp, tmp / "base"
        self.app, self.state, self.stub = self.base / "app", tmp / "state", tmp / "stub"
        for d in (self.state, self.stub, self.base / "bin"):
            d.mkdir(parents=True)
        for name, body in STUBS.items():
            (self.stub / name).write_text(body)
            (self.stub / name).chmod(0o755)
        origin, work = tmp / "origin.git", tmp / "work"
        subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
        _git(work, "config", "user.email", "t@example.invalid")
        _git(work, "config", "user.name", "t")
        (work / ".gitignore").write_text(".venv\ndata/\n")
        (work / "app" / "storage").mkdir(parents=True)
        (work / "docs").mkdir()
        self.commits = {}
        for name, files in (("c1", {"app/main.py": "v1", "app/storage/db.py": "s1", "uv.lock": "l1"}),
                            ("c2", {"docs/notes.md": "d2"}),
                            ("c3", {"app/main.py": "v3"}),
                            ("c4", {"app/storage/db.py": "s4", "uv.lock": "l4"})):
            for path, text in files.items():
                (work / path).write_text(text)
            _git(work, "add", "-A")
            _git(work, "commit", "-qm", name)
            self.commits[name] = _git(work, "rev-parse", "--short", "HEAD")
        _git(work, "remote", "add", "origin", str(origin))
        _git(work, "push", "-q", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(origin), str(self.app)], check=True, capture_output=True)
        self.checkout("c1")
        (self.app / ".venv" / "bin").mkdir(parents=True)
        (self.app / ".venv" / "bin" / "python").symlink_to(sys.executable)
        (self.app / "data" / "habr").mkdir(parents=True)
        (self.app / "data" / "habr" / "discovery.json").write_text("{}")
        import sqlite3
        with sqlite3.connect(self.app / "data" / "jobs.db") as db:
            db.execute("create table t(x)")
            db.execute("insert into t values (1)")
        shutil.copy(BACKUP, self.base / "bin" / "backup-state.sh")
        (self.tmp / "meminfo").write_text("MemTotal: 980000 kB\nMemAvailable: 600000 kB\n")
        self.set_service("active")
        (self.app / "data" / "job_applier.lock").write_text("1")

    def checkout(self, name):
        _git(self.app, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", self.commits[name])

    def head(self):
        return _git(self.app, "rev-parse", "--short", "HEAD")

    def set_service(self, state):
        (self.state / "svc_job-applier").write_text(state + "\n")

    def service(self):
        return (self.state / "svc_job-applier").read_text().strip()

    def calls(self):
        p = self.state / "calls"
        return p.read_text() if p.exists() else ""

    def history(self):
        p = self.app / "data" / "deploy-history.log"
        return p.read_text() if p.exists() else ""

    def run(self, *args, script=DEPLOY, cwd=None, lock_cwd=False, **env):
        environ = {**os.environ, "PATH": f"{self.stub}:{os.environ['PATH']}", "STATE": str(self.state),
                   "APP": str(self.app), "JOB_APPLIER_BASE": str(self.base), "JOB_APPLIER_USER": "synthetic",
                   "JOB_APPLIER_UV": str(self.stub / "uv"), "JOB_APPLIER_MEMINFO": str(self.tmp / "meminfo"),
                   "JOB_APPLIER_MIN_DISK_MB": "1", "JOB_APPLIER_START_TIMEOUT": "2",
                   "JOB_APPLIER_SETTLE_SECONDS": "0", "JOB_APPLIER_WATCH_UNITS": "vpn-a vpn-b", **env}
        command = ["bash", str(script), *args]
        if lock_cwd:
            # Like an SSH session in /root: the shell is already inside a directory
            # that the service user cannot access.
            command = ["bash", "-c", 'cd "$1" && chmod 000 . && shift && exec "$@"', "_", str(cwd), *command]
            cwd = cwd.parent
        return subprocess.run(command, cwd=cwd or self.tmp, env=environ, capture_output=True, text=True, timeout=120)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_successful_code_deployment_is_unaffected(world):
    result = world.run(world.commits["c3"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert world.head() == world.commits["c3"] and world.service() == "active"
    assert "systemctl stop" in world.calls() and "systemctl start" in world.calls()
    assert "RECOVERY" not in result.stdout and "uv sync" not in world.calls()
    assert "mode=restart direction=forward backup=job-applier-state-" in world.history()
    assert list((world.app / "data" / "backups").glob("job-applier-state-*.tgz"))


def test_dependency_change_syncs_and_docs_only_change_does_not_restart(world):
    assert world.run(world.commits["c2"]).returncode == 0
    assert world.head() == world.commits["c2"] and "systemctl stop" not in world.calls()
    assert "mode=no-restart" in world.history()
    assert world.run(world.commits["c4"]).returncode == 0
    assert "uv sync --frozen --no-dev --no-install-project" in world.calls()


def test_runs_from_inaccessible_ssh_working_directory(world):
    locked = world.tmp / "root-like"
    locked.mkdir()
    old_script = world.tmp / "deploy-before-fix.sh"
    old_script.write_text(subprocess.run(["git", "-C", str(REPO), "show", "8d50717:deploy/bin/deploy.sh"],
                                         check=True, capture_output=True, text=True).stdout)
    if os.geteuid() == 0:
        pytest.skip("root can access any directory")
    try:
        # The pre-fix script inherits the inaccessible directory and fails.
        before = world.run(world.commits["c3"], script=old_script, cwd=locked, lock_cwd=True)
        assert before.returncode != 0 and world.head() == world.commits["c1"]
        assert "cannot access working directory" in before.stderr + before.stdout
        locked.chmod(stat.S_IRWXU)
        world.set_service("active")
        result = world.run(world.commits["c3"], cwd=locked, lock_cwd=True)
    finally:
        locked.chmod(stat.S_IRWXU)
    assert result.returncode == 0, result.stdout + result.stderr
    assert world.head() == world.commits["c3"] and world.service() == "active"


def test_backup_failure_restarts_unchanged_service_and_does_not_deploy(world):
    result = world.run(world.commits["c3"], JOB_APPLIER_BACKUP_SCRIPT=str(world.stub / "failing-backup"))
    out = result.stdout
    assert result.returncode == 3, out + result.stderr
    assert "STOP: pre-deployment backup failed" in out
    assert "RECOVERY OK" in out and f"deployment of {world.commits['c3']} was NOT performed" in out
    assert world.head() == world.commits["c1"] and world.service() == "active"
    calls = world.calls()
    assert calls.index("systemctl stop") < calls.index("systemctl start")
    assert "uv " not in calls
    assert "mode=aborted-before-change recovered=yes" in world.history() and "mode=restart" not in world.history()


def test_failed_recovery_is_reported_explicitly(world):
    (world.state / "fail_start").touch()
    result = world.run(world.commits["c3"], JOB_APPLIER_BACKUP_SCRIPT=str(world.stub / "failing-backup"))
    assert result.returncode == 4, result.stdout + result.stderr
    assert "RECOVERY FAILED" in result.stdout and "manual intervention required" in result.stdout
    assert world.head() == world.commits["c1"] and world.service() == "failed"
    assert "mode=aborted-before-change recovered=no" in world.history()


def test_service_that_was_not_running_is_not_started_on_backup_failure(world):
    world.set_service("inactive")
    result = world.run(world.commits["c3"], JOB_APPLIER_BACKUP_SCRIPT=str(world.stub / "failing-backup"))
    assert result.returncode == 1 and "RECOVERY" not in result.stdout
    assert "systemctl start" not in world.calls() and world.head() == world.commits["c1"]


def test_failure_after_checkout_is_not_auto_recovered(world):
    (world.state / "fail_start").touch()
    result = world.run(world.commits["c3"])
    assert result.returncode == 1 and "RECOVERY" not in result.stdout
    assert world.head() == world.commits["c3"]  # never silently rolled back
    assert f"roll back with: deploy.sh {world.commits['c1']}" in result.stdout


def test_rollback_across_storage_changes_requires_explicit_flag(world):
    world.checkout("c4")
    result = world.run(world.commits["c3"])
    assert result.returncode == 1 and world.head() == world.commits["c4"]
    assert "systemctl stop" not in world.calls()
    assert world.run("--allow-storage-rollback", world.commits["c3"]).returncode == 0
    assert world.head() == world.commits["c3"] and "direction=rollback" in world.history()
