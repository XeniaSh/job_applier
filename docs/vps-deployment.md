# VPS production deployment

Status (2026-12-02): **Job Applier runs in production on the VPS.** The MacBook
checkout is the local integration checkout only. The workflow rules
(environments, approvals, push) are in [agent-workflow.md](agent-workflow.md);
this document is the operational reference.

Server placeholders used below: `<vps-host>` (SSH target) and `<ssh-key>`
(the existing private key). The real values are private and are never
committed. A `~/.ssh/config` host alias is the simplest way to avoid typing
them.

## Production acceptance status

Completed:
- VPS migration (cutover 2026-12-02, commit `8f324be`): the VPS is the sole
  production environment.
- Browser-free Linux production deployment (Ubuntu 22.04, Python 3.13 via uv,
  systemd); no Playwright browsers installed.
- Dedicated non-root service account `jobapplier`.
- systemd service with resource limits; persistent 1 GiB swap
  (`vm.swappiness=10`).
- Target Companies discovery and ATS Prepare disabled independently
  (`TARGET_COMPANIES_ENABLED=false`, `APPLICATION_PREPARE_ENABLED=false`,
  `SMARTRECRUITERS_PREPARE_ENABLED=false`). LinkedIn's non-browser Prepare
  (LLM cover letter) remains available.
- LinkedIn, HH, Habr and Uzum discovery active.
- Target Companies Telegram chat authorization preserved for existing cards.
- Production database, IMAP checkpoints, delivery and application history,
  outcomes and Pacific/Auckland quotas preserved (identical logical content
  after transfer; checkpoints continued incrementally).
- Credential connectivity checks passed (Telegram `getMe`, Gmail IMAP login
  and folder `STATUS`, OpenRouter key status).
- Daily backups enabled and tested (initial and first scheduled archive,
  restore with `integrity_check`).
- Initial operational checks passed: 22 consecutive 5-minute cycles, no
  missed cycles, errors, Telegram conflicts or restarts; about 152 MiB service
  memory, 501 MiB available system RAM, no swap use.
- MacBook sleep no longer interrupts production discovery.
- Existing OpenVPN and Sing-box services operational with unchanged
  configuration and no restarts.

Evidenced on 2026-12-02 (production logs and database):
- Real vacancy delivery on the VPS: 4 HH saved-search alerts produced 12 HH
  CHECK_MANUALLY cards (deterministic title route), sent with 0 Telegram
  errors; the alerts were marked read after durable persistence.
- First real LLM analysis on the VPS: 9 LinkedIn vacancies analysed in one
  cycle (7 STRONG, 2 POTENTIAL, 0 errors). They were not delivered because the
  existing daily manual-review quota (5) was already used: 7 were kept as
  QUOTA_EXHAUSTED for a later day and 2 retained, as designed.
- Live Applied and Skip actions on new cards: 12 callbacks (6 Applied, 6 Skip)
  processed, 6 application attempts and their `applied` outcome events
  recorded.
- Standalone Cover letter generation after the Russian fix: confirmed by the
  user in Russian and English on the Sette «Java-разработчик» HH vacancy (the
  incident vacancy); no generation failures logged since the fix was deployed.

Open acceptance checks (not yet evidenced):
- Delivery of an LLM-analysed card on the VPS (pending the next quota day or a
  full-description vacancy).
- Live actions on existing Target Companies cards, and Undo.
- Get resume and Other profile.
- Cover letter regeneration (successful generations and regenerate presses
  are not logged, so this needs explicit user confirmation).
- Outcome tracking beyond the automatic `applied` event (interview, rejection,
  and similar outcome updates).
- Memory usage under a busy discovery batch (the 9-vacancy batch peaked at
  about 150 MiB, which is not yet a busy batch).
- 48-hour stability observation.

Resource limits and Target Companies reactivation are reviewed separately
after real production workloads have been observed.

## Server layout

| Path | Owner / mode | Contents |
|---|---|---|
| `/opt/job-applier` | `jobapplier`, 0750 | Service account home |
| `/opt/job-applier/app` | `jobapplier` | Detached checkout of an approved `origin/main` commit |
| `/opt/job-applier/app/.venv` | `jobapplier` | Locked production dependencies |
| `/opt/job-applier/app/data` | `jobapplier`, 0700 | SQLite database, JSON state, prepared files, lock |
| `/opt/job-applier/app/data/backups` | `jobapplier`, 0700 | Daily state archives (0600) |
| `/opt/job-applier/app/data/deploy-history.log` | `jobapplier` | Deployment and rollback points (written by `deploy.sh`) |
| `/opt/job-applier/app/.env`, `*.local.yaml` | `jobapplier`, 0600 | Private configuration |
| `/opt/job-applier/app/resumes` | `jobapplier`, 0700 / PDFs 0600 | Resume PDFs |
| `/opt/job-applier/bin/backup-state.sh` | `root`, 0755 | Installed copy of `deploy/bin/backup-state.sh` |
| `/opt/job-applier/.local/bin/uv` | `jobapplier` | uv 0.12.12; Python 3.13 managed by uv |
| `/etc/systemd/system/job-applier*.{service,timer}` | `root`, 0644 | Installed copies of `deploy/systemd/` |
| `/swapfile`, `/etc/sysctl.d/99-job-applier-swap.conf` | `root` | 1 GiB swap, `vm.swappiness=10` |

The repository copies in `deploy/` are identical to the installed files.
`deploy.sh` never installs them; changing installed units, timers or the
backup script is a separate, explicitly approved server change.

## Installation (fresh server)

As root, with the existing private SSH authentication:

```bash
useradd --system --user-group --home-dir /opt/job-applier --create-home --shell /usr/sbin/nologin jobapplier
install -d -o jobapplier -g jobapplier -m 0750 /opt/job-applier
install -d -o root -g root -m 0755 /opt/job-applier/bin
as() { runuser -u jobapplier -- env HOME=/opt/job-applier UV_PYTHON_PREFERENCE=only-managed "$@"; }
as git clone https://github.com/XeniaSh/job_applier.git /opt/job-applier/app
as git -C /opt/job-applier/app checkout --detach <approved-commit>
install -d -o jobapplier -g jobapplier -m 0700 /opt/job-applier/app/data /opt/job-applier/app/data/backups
as sh -c 'curl -LsSf https://astral.sh/uv/0.12.12/install.sh | env UV_NO_MODIFY_PATH=1 sh'
as /opt/job-applier/.local/bin/uv python install 3.13
cd /opt/job-applier/app && as /opt/job-applier/.local/bin/uv sync --frozen --no-dev --no-install-project --python 3.13
install -m 0755 deploy/bin/backup-state.sh /opt/job-applier/bin/backup-state.sh
install -m 0644 deploy/systemd/job-applier.service deploy/systemd/job-applier-backup.service \
  deploy/systemd/job-applier-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/job-applier.service
```

Swap (only after confirming no existing swap configuration):
`fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile`,
an `/etc/fstab` entry `/swapfile none swap sw 0 0`, and `vm.swappiness=10` in
`/etc/sysctl.d/99-job-applier-swap.conf`.

**`uv sync --frozen --no-dev --no-install-project`** installs exactly the
locked runtime dependencies. `--no-install-project` is currently necessary
because `job_vacancy_analyzer.egg-info/` is tracked in Git: installing the
project would rewrite those tracked files and leave the server checkout dirty,
which blocks clean detached checkouts of later commits (`deploy.sh` refuses a
dirty checkout). The service runs `python -m app` from the checkout directory,
so the package does not need to be installed. If the tracked `egg-info` is
removed from the repository later, this flag can be reconsidered.

**Never run `playwright install`** in phase 1: the Playwright Python package
is part of the locked dependencies but is never imported while ATS Prepare is
disabled, and no browser is needed.

Private configuration and state are then restored as described in
[Disaster recovery](#disaster-recovery-after-total-vps-loss) before
`systemctl enable --now job-applier.service job-applier-backup.timer`.

## systemd service and resource limits

`deploy/systemd/job-applier.service` runs `python -m app run --verbose` as
`jobapplier` from the checkout (relative paths `data/`, `resumes/`, `.env`).

| Setting | Value | Purpose |
|---|---|---|
| `MemoryHigh` / `MemoryMax` | 300M / 400M | Throttle, then cap the service's memory |
| `MemorySwapMax` | 256M | Bound swap use by the service |
| `CPUQuota` / `CPUWeight` / `IOWeight` | 60% / 50 / 50 | Keep CPU and I/O for the VPN services |
| `Nice` / `OOMScoreAdjust` | 10 / 500 | Lower priority; killed first under global pressure |
| `TasksMax` / `UMask` | 64 / 0077 | Bounded processes; private files by default |
| `KillSignal=SIGINT`, `KillMode=mixed`, `TimeoutStopSec=90` | | Graceful shutdown through the application's KeyboardInterrupt path, which cancels IMAP helpers and joins the pipeline thread |
| `Restart=on-failure`, `RestartSec=30`, start limit 5 per 15 min | | Automatic recovery |
| `TZ=Pacific/Auckland` | | Readable log timestamps; quotas use the explicit `Pacific/Auckland` zone regardless |

No inbound ports are opened. Outbound: Gmail IMAP (993), Telegram, OpenRouter,
`career.habr.com`, `people.uzum.com`, plus GitHub and PyPI for updates.
Never change journald, firewall, routing, SSH daemon, OpenVPN or Sing-box
configuration as part of Job Applier work.

## Standard deployment procedure

Used for every approved application update (see the authorization rules in
[agent-workflow.md](agent-workflow.md)).

On the Mac:
1. Integrate the approved commits into local integration `main`.
2. Run the publication checks on the outgoing commits.
3. Push to `origin/main` (fast-forward only).

On the VPS, from the local integration checkout at the pushed commit:

```bash
# 4-6: connect, verify the commit and health without changing anything
ssh -i <ssh-key> root@<vps-host> 'bash -s -- --dry-run <commit>' < deploy/bin/deploy.sh
# 7-13: deploy
ssh -i <ssh-key> root@<vps-host> 'bash -s -- <commit>' < deploy/bin/deploy.sh
```

`deploy/bin/deploy.sh` performs steps 4-14:
- fetches `origin`; requires a clean checkout and a target in `origin/main`
  history;
- reports direction (forward/rollback), changed files, whether runtime files
  or dependencies changed, and any `deploy/` or `app/storage/` changes;
- checks service state, available memory (default ≥ 250 MiB), free disk
  (≥ 1 GiB) and the OpenVPN/Sing-box units;
- **only non-runtime files changed** (docs, tests, `deploy/`, `*.md`):
  advances the checkout without touching the service;
- otherwise: graceful `systemctl stop`, confirms the lock was released, runs
  the backup script (SQLite online backup + `integrity_check`), appends the
  previous commit, target and backup name to `data/deploy-history.log`,
  checks out the target, runs `uv sync --frozen --no-dev --no-install-project`
  **only if `uv.lock` or `pyproject.toml` changed**, starts the service, waits
  for `Job Applier started.`, and verifies service state, restart count,
  resource limits, startup log lines, database `quick_check` and the VPN
  units;
- if anything fails after the graceful stop but **before** the checkout or
  dependencies change (for example the pre-deployment backup), the unchanged
  version is started again and verified, the deployment is not continued, and
  the run exits with code 3 (recovered) or 4 (recovery failed; manual
  intervention required); the attempt is recorded in `deploy-history.log` as
  `mode=aborted-before-change`;
- an unhealthy start after the checkout is never recovered automatically: it
  stops (exit 1) with the previous commit, the backup name and the rollback
  command. Databases are never restored automatically.

15. Report the deployed commit, previous commit, backup, health and the VPN
    service status. Then watch the first cycle:
    `journalctl -u job-applier -f`.

Documentation-only changes are pushed without restarting production; running
`deploy.sh` for them only advances the checkout.

### Rollback

```bash
grep . /opt/job-applier/app/data/deploy-history.log | tail -5   # previous commit and backup
ssh -i <ssh-key> root@<vps-host> 'bash -s -- --dry-run <previous-commit>' < deploy/bin/deploy.sh
ssh -i <ssh-key> root@<vps-host> 'bash -s -- <previous-commit>' < deploy/bin/deploy.sh
```

- A rollback is an ordinary deployment of the previous commit: the current
  state is backed up first and **kept**; state written by the newer version
  stays in the database.
- `deploy.sh` refuses to roll back across `app/storage/` changes. Check by
  hand that the older code accepts the current schema (added tables/columns
  are usually tolerated; renamed/removed columns or changed meanings are not)
  before using `--allow-storage-rollback`. If compatibility cannot be
  established, stop and report.
- Never restore an old database over newer production state. Restoring a
  backup is a separate, explicitly approved operation (below).

## Backups

`deploy/bin/backup-state.sh` (installed as `/opt/job-applier/bin/backup-state.sh`,
run by `job-applier-backup.service` as `jobapplier`):

| Included | Excluded |
|---|---|
| `data/jobs.db` (all tables: backlog, IMAP checkpoints, deliveries, application history, attempts and outcomes, Telegram state and quotas, preparations, analysis and resume caches), copied with the SQLite online backup API and verified with `PRAGMA integrity_check` | `.env`, `.env.*` |
| `data/habr/`, `data/uzum/` JSON state | `resume_profiles.local.yaml`, `candidate_profile.local.yaml` |
| `data/target_company_analysis_cache.json` | `resumes/` PDFs |
| `data/prepared/` (prepared cover letters, PDF and TXT) | `data/deploy-history.log`, lock file, older backups |

- Schedule: `job-applier-backup.timer`, daily at **04:00 server local time**
  (the server's zone is `Europe/Vilnius`, so about 15:00-16:00 in
  Pacific/Auckland depending on daylight saving), plus a random delay of up to
  10 minutes; `Persistent=true` catches up after downtime.
- Retention: archives older than 14 days are deleted after each successful
  backup. Each archive is about 2 MB.
- Archives are `job-applier-state-<UTC timestamp>.tgz`, mode 0600, in
  `data/backups/` (0700). They are git-ignored by name anywhere in the
  repository as well as by the ignored `data/` directory.
- The backup runs safely while the service is running (online backup).
  On-demand: `systemctl start job-applier-backup.service`, result in
  `journalctl -u job-applier-backup.service`.

### Download backups to the Mac (on demand)

From the local integration checkout:

```bash
JOB_APPLIER_SSH_TARGET=root@<vps-host> JOB_APPLIER_SSH_KEY=<ssh-key> deploy/bin/pull-backups.sh
```

It downloads only archives not already present into `data/vps-backups/`
(git-ignored, 0700), verifies each archive's database with
`PRAGMA integrity_check` before keeping it (0600), never overwrites or deletes
local archives, and refuses any destination inside the repository that Git
would not ignore. Run it weekly and before risky operations; prune old local
archives by hand. No paid storage or extra service is used.

### Integrity verification

```bash
t=$(mktemp -d) && tar -xzf <archive> -C "$t" && \
python3 -c 'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("PRAGMA integrity_check").fetchone()[0])' "$t/jobs.db"; rm -rf "$t"
```

### Restore (explicit approval required)

Only when the live database is lost or corrupted, accepting the loss of state
written after the archive was taken:

1. `systemctl stop job-applier.service`.
2. Preserve the current state: copy `data/jobs.db` and the JSON state to a
   dated directory under `data/backups/` (even if damaged).
3. Extract the chosen archive into a temporary directory and verify it.
4. As `jobapplier`, copy `jobs.db`, `habr/`, `uzum/`,
   `target_company_analysis_cache.json` and `prepared/` into `data/`
   (mode 0600, directories 0700).
5. Start the service and check that the IMAP checkpoints continue
   incrementally and nothing is re-delivered unexpectedly. Mail processed
   after the archive was taken may be processed again; deliveries are
   deduplicated against the restored history only.

## Disaster recovery after total VPS loss

1. Provision a server and repeat [Installation](#installation-fresh-server)
   at the last deployed commit (the latest `origin/main` commit reported as
   deployed).
2. Restore runtime state from the newest archive in the Mac's
   `data/vps-backups/` (see Restore). The loss window is the time since that
   archive was downloaded; the daily VPS backups are lost with the server.
3. Restore private configuration, which the daily backups deliberately do not
   contain, from the local integration checkout on the Mac:
   - `.env.migrated-to-vps` → `.env` on the server. It is the pre-migration
     copy: re-apply the VPS settings (`TARGET_COMPANIES_ENABLED=false`,
     `APPLICATION_PREPARE_ENABLED=false`,
     `SMARTRECRUITERS_PREPARE_ENABLED=false`) and keep a single
     `LINKEDIN_EMAIL_MARK_AS_READ` entry with the value production uses;
   - `resume_profiles.local.yaml`, `candidate_profile.local.yaml` and the
     eight `resumes/` PDFs (directory layout preserved).
   Transfer as one `tar` stream over SSH, verify checksums, set ownership to
   `jobapplier`, files 0600 and directories 0700.
4. Run the credential checks (Telegram `getMe`, IMAP login and `STATUS`, LLM
   key status; never `getUpdates`), then enable the service and backup timer.

Keep the Mac copies current: whenever private configuration or a resume file
is changed on the VPS, apply the same change to the Mac copy (or the
reverse), otherwise disaster recovery restores outdated configuration.

## Monitoring

```bash
systemctl status job-applier --no-pager
systemctl show job-applier -p NRestarts,MemoryCurrent,CPUUsageNSec
journalctl -u job-applier -f
journalctl -u job-applier --since "-1h" | grep -E "Timing:|Telegram:|rror|onflict"
cat /sys/fs/cgroup/system.slice/job-applier.service/memory.events
grep VmHWM /proc/$(systemctl show -p MainPID --value job-applier)/status
free -m; swapon --show
systemctl list-timers job-applier-backup.timer; ls -lh /opt/job-applier/app/data/backups/
systemctl show openvpn-server@server sing-box -p ActiveState,NRestarts
```

Ubuntu 22.04's kernel has no cgroup `memory.peak`; the main process high-water
mark (`VmHWM`) and `memory.events` (`high`, `max`, `oom_kill`) are the
available peak indicators.

## Resume registry changes

Get resume, Other profile and Cover letter reload `resume_profiles.local.yaml`
and check the PDF on every action. The analyzer's resume selection and the
prepared-card Resume PDF path map read the registry once at startup, so a
change to the registry *contents* takes full effect only after a restart
(which needs approval as a private configuration change). Replacing a PDF at
an unchanged path needs no restart.
