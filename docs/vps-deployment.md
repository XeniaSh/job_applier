# VPS deployment (phase 1, browser-free)

Status: **accepted approach; Stage 0 (feature switches) implemented. No server-side
infrastructure exists yet.** This document records the plan only; every server
step needs explicit user approval when it is carried out.

Goal: continuous vacancy discovery without depending on the MacBook staying
awake, on the existing paid VPS, with no additional spending.

## Infrastructure

- Existing Cherry Servers VPS, Amsterdam: Ubuntu 22.04, x86_64, 1 vCPU,
  957 MiB RAM (about 637 MiB available), 20 GB SSD (15 GB free), no swap.
- Existing OpenVPN and Sing-box services must remain operational and are never
  reconfigured, restarted or touched.
- Dedicated non-root service account (`jobapplier`, no login shell); the
  operator administers over the existing SSH key.
- Python 3.13 managed by uv (Ubuntu ships 3.10), `uv sync --frozen --no-dev`,
  systemd supervision. No Docker, Kubernetes, Redis, PostgreSQL, worker or web
  server.
- Browser-free: the Playwright Python package is installed with the locked
  dependencies but never imported in phase 1; **never run `playwright install`**.
- Existing SQLite persistence.
- No new inbound ports. Outbound only: `imap.gmail.com:993`,
  `api.telegram.org`, the configured LLM provider, `career.habr.com`,
  `people.uzum.com`.
- The VPS checks out approved `origin/main` commits (public repository over
  HTTPS, no deploy key) and never commits.

## Resource measurements (MacBook, 2026-12-02)

Running instance after about 3 hours: 104 MiB RSS, 133 MB physical footprint,
339 MB footprint peak (includes Target Companies cycles; loading the 9.5 MB
Target Companies cache alone adds about 67 MiB). App import 77 MiB; IMAP helper
subprocess about 26 MiB while a mailbox sync runs; about 3.5% of one core on
average. Expected browser-free Linux steady state 100-120 MiB and peak about
200-270 MiB with Target Companies disabled; confirm with Linux measurements
during the first 48 hours.

## Resource protection

Initial unit settings, adjusted after Linux measurements:

```ini
[Unit]
Description=Job Applier
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=900
StartLimitBurst=5

[Service]
User=jobapplier
Group=jobapplier
WorkingDirectory=/opt/job-applier/app
Environment=TZ=Pacific/Auckland PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/job-applier/app/.venv/bin/python -m app run --verbose
# SIGINT reaches the existing KeyboardInterrupt shutdown path, which cancels
# IMAP helpers and joins the pipeline thread.
KillSignal=SIGINT
KillMode=mixed
TimeoutStopSec=90
Restart=on-failure
RestartSec=30
MemoryHigh=300M
MemoryMax=400M
MemorySwapMax=256M
CPUQuota=60%
CPUWeight=50
IOWeight=50
Nice=10
OOMScoreAdjust=500
TasksMax=64
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
```

- Proposed 1 GiB swap file (`/swapfile`, mode 0600, `vm.swappiness=10`) so a
  memory spike is absorbed inside the Job Applier cgroup instead of triggering
  the global OOM killer near the VPN services.
- Automatic restart on failure with a start-rate limit.
- The application uses relative paths (`data/`, `resumes/`, `.env`), so
  `WorkingDirectory` must be the checkout.
- Daily quotas use the explicit `Pacific/Auckland` zone and do not depend on
  the host timezone; `TZ` only makes log timestamps readable.
- **No system-wide journald configuration changes for now.** Monitor
  `journalctl --disk-usage`; revisit only with approval.

## Phase 1 functionality

Enabled: LinkedIn, HH, Habr and Uzum discovery; general Telegram bot;
standalone cover letters; resume retrieval; application and outcome tracking;
existing statistics; non-browser actions on previously delivered Target
Companies cards.

Disabled: Target Companies discovery, ATS Prepare, interactive browser autofill.
Their implementation is preserved for later activation.

### Feature switches

| Setting | Default | Effect when `false` |
|---|---|---|
| `TARGET_COMPANIES_ENABLED` | `true` | No Target Companies discovery cycle: no config, cache or job-board access. `TELEGRAM__TARGET_COMPANIES_CHAT_ID` stays configured and authorized, so delivered cards keep Applied, Skip, Undo, Get resume, Other profile, Cover letter and outcome tracking. Logged once at startup. |
| `APPLICATION_PREPARE_ENABLED` | `true` | No `Prepare application` button on new cards from any ATS; Prepare callbacks from older cards are answered with "Application preparation is disabled in this deployment." in the request handler before any browser, profile or cache access. Logged once at startup. |
| `SMARTRECRUITERS_PREPARE_ENABLED` | `false` | Unchanged provider switch; effective only while `APPLICATION_PREPARE_ENABLED=true`. |

The switches are independent: Target Companies discovery can be re-enabled
with Prepare still disabled (cards then carry every action except Prepare).
LinkedIn `🛠 Prepare` is LLM cover-letter preparation, not ATS browser
autofill, and is unaffected. Re-enabling Target Companies on the VPS raises the
expected peak toward 340-400 MB; raise `MemoryMax` (for example to 500M) first.

Effective configuration:

```dotenv
# MacBook (unchanged behaviour; the keys can be omitted)
TARGET_COMPANIES_ENABLED=true
APPLICATION_PREPARE_ENABLED=true

# VPS phase 1
TARGET_COMPANIES_ENABLED=false
APPLICATION_PREPARE_ENABLED=false
SMARTRECRUITERS_PREPARE_ENABLED=false
```

## State preservation and migration inventory

Transfer (about 18 MB): `data/jobs.db` (all tables: pending backlog, LinkedIn
and HH IMAP checkpoints, delivery and application history, attempts and
outcomes, Telegram state and daily quotas, preparations, analysis and resume
caches), `data/habr/*.json`, `data/uzum/*.json`,
`data/target_company_analysis_cache.json` (needed by existing Target cards and
future reactivation), `data/prepared/`, `.env`, `resume_profiles.local.yaml`,
`candidate_profile.local.yaml` and `resumes/` (eight PDFs, directory layout
preserved).

Do not transfer: `.venv/`, `.tools/`, `data/backups/`, older database copies,
`data/debug/`, `data/job_applier.lock`, `.DS_Store`, `__pycache__`,
`*.egg-info`, `PROGRESS.md`.

No macOS absolute paths were found in code, configuration, private YAML files
or database rows. Private files are never copied into the development
checkout or committed; `.env.*` (except `.env.example`) is git-ignored.

- Consistent SQLite copies only: stop the instance, then
  `sqlite3 data/jobs.db ".backup <snapshot>"` and `PRAGMA integrity_check`.
- Transfer as one archive stream over SSH (`tar` preserves modification times,
  which the Telegram resume cache uses), verify checksums, then restrict
  permissions (`.env` and private YAML 0600, `data/` and `resumes/` 0700).
- Daily local VPS backups (systemd timer, SQLite online backup API, integrity
  check, JSON state included, 14-day retention), plus **periodic off-server
  backups** (for example a pull to the MacBook).

## Single active instance

Never run two production instances against the same Telegram bot and mailbox
state (`getUpdates` conflicts; both would mark mail read and advance
checkpoints).

- Before the cutover, VPS checks use only Telegram `getMe`, never
  `getUpdates`, and no text generation from the LLM provider.
- During the cutover, the MacBook production `.env` is renamed to the
  git-ignored `.env.migrated-to-vps` (mode 0600 preserved), so an accidental
  start on the MacBook fails immediately. Reversible; performed only when the
  cutover is explicitly approved.

## Staged migration

0. Feature switches (this stage), installed and pushed after approval.
1. Prepare the VPS while the MacBook keeps running: record a baseline (memory,
   failed units, VPN service status, routes), create the account, swap and
   checkout, install dependencies, verify outbound access, and install the unit
   without starting it.
2. Cutover: stop the MacBook instance, make the consistent copy, transfer,
   rename the MacBook `.env`, apply the VPS switch values, verify resume paths.
3. Start on the VPS and verify: lock acquired, the four collectors listed,
   Target Companies reported disabled, IMAP checkpoints continuing from the
   saved UIDs, no Telegram conflicts, card actions, quota continuity. Monitor
   memory and VPN health for 48 hours.

## Updates and rollback

- Update: fetch, confirm the approved `origin/main` commit, back up, stop,
  record the previous commit, `git checkout --detach <sha>`,
  `uv sync --frozen --no-dev`, start, verify logs. Code rollback: the same with
  the recorded commit, restoring the pre-update backup if a schema change is
  involved.
- Migration rollback: stop and disable the VPS service, make a consistent
  copy of the **latest VPS state**, transfer it back to the MacBook (keeping
  the MacBook's pre-migration `data/` as a dated copy), restore the MacBook
  `.env` name and start the MacBook instance. Never restart the MacBook on its
  old database: checkpoints would move backwards and state recorded on the VPS
  would be lost.

After the migration, `docs/agent-workflow.md` must be updated so that
installation means pushing to `origin/main` followed by a VPS deploy, and the
"stop Job Applier first" rule applies to the VPS.
