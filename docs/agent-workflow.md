# Agent workflow: development, integration, deployment and synchronization

This is the canonical workflow for every coding agent in this repository,
including Codex and Claude Code. `AGENTS.md` and `CLAUDE.md` reference this
file. Update the rules here only; do not maintain diverging copies.

## Environments

| Environment | Location | Branch / checkout | Purpose |
|---|---|---|---|
| Development | Mac, `~/Projects/agents/job_applier` | `agent-work` | Inspection, implementation, tests, local commits |
| Local integration | Mac, `~/Projects/personal/job_applier` | `main` | Receives approved commits; pushes to `origin/main` |
| Live production | VPS, `/opt/job-applier/app` | detached checkout of an approved `origin/main` commit | The running Job Applier service |

**Development**
- All development, implementation, testing and local commits happen here.
  Before every commit, verify that `git branch --show-current` prints exactly
  `agent-work`.
- No production credentials or private data.

**Local integration**
- Approved commits are cherry-picked here and pushed to `origin/main`.
- This checkout is **no longer the live production service**. Never launch
  Job Applier here (`python -m app run`, or anything that polls Telegram or the
  mailboxes). A local start would compete with production for the same bot
  and mailbox state.
- Preserve the ignored `.env.migrated-to-vps`, `resume_profiles.local.yaml`,
  `candidate_profile.local.yaml` and `resumes/`: they are the recovery source
  for the private configuration (see `docs/vps-deployment.md`). Never rename
  `.env.migrated-to-vps` back to `.env` without an approved migration back.
- Not a development workspace: no edits or experiments; run tests here only to
  verify an integration.

**Live production**
- The VPS runs Job Applier under the dedicated `jobapplier` account through
  systemd (`job-applier.service`), with the resource limits, swap and daily
  backups documented in `docs/vps-deployment.md`.
- Deploy only approved commits that are already in `origin/main`, using
  `deploy/bin/deploy.sh`. Never edit or commit in the VPS checkout.
- Use the existing private SSH authentication. Never print, copy or commit
  private keys, server addresses from private notes, or credentials.

## Authorization

**Agents may independently:**
- inspect the repository;
- implement assigned tasks within their approved scope;
- run appropriate focused tests;
- create local commits on `agent-work`.

**User approval of an implementation and its installation authorizes the whole
routine sequence, without separate push or deployment requests:**
1. cherry-pick the approved commits into local integration `main`, resolving
   conflicts while preserving unrelated changes;
2. update `PLAN.md` to reflect the installed state;
3. run the publication checks below and push `main` to `origin/main`;
4. deploy the pushed commit to live production with the standard deployment
   procedure (`docs/vps-deployment.md`), including the graceful service stop,
   pre-deployment backup, start and health verification it performs;
5. if that deployment is unhealthy, roll back to the previously deployed
   commit with the same procedure, provided the rollback does not cross
   storage/schema changes; otherwise stop and report.

**Documentation-only changes** (no runtime files changed) are integrated and
pushed without restarting production. The VPS checkout may be advanced with
`deploy/bin/deploy.sh`, which never restarts the service when only
non-runtime files changed.

**Additional explicit approval is always required for:**
- server changes unrelated to the approved deployment, including installing
  or changing systemd units, timers, swap, packages and the backup schedule or
  retention (changes under `deploy/` are not installed by `deploy.sh`);
- destructive operations, database resets, restoring a database backup, or
  clearing caches;
- private configuration changes (`.env`, resume registry, candidate profile,
  resume files) on any environment;
- infrastructure upgrades (OS, Python, uv, systemd changes, reboots);
- VPN, firewall, routing or SSH daemon modifications (the existing OpenVPN and
  Sing-box services must never be reconfigured or restarted);
- migrating production back to the Mac.

Never start the Mac production instance without an explicitly approved
migration back that first transfers the latest VPS production state.

## Git synchronization

- Push `main` after each successfully integrated and approved task. Do not let
  accepted but unpushed commits accumulate. Intermediate `agent-work` commits
  are not pushed.
- `origin` is `XeniaSh/job_applier`, an **intentionally public portfolio
  repository** that the user shares with recruiters. It must stay public at
  its current URL; never change its visibility. Every pushed commit is public.
- Before every push:
  1. The local integration working tree is clean, on branch `main`.
  2. `origin` is the intended repository (`git remote get-url origin`).
     Never print credentials or tokens.
  3. Run `git fetch origin`. `origin/main` must be an ancestor of `main`
     (`git merge-base --is-ancestor origin/main main`), so the push is a
     normal fast-forward.
  4. Check every outgoing commit (`git log origin/main..main`, plus file names
     and diffs) for genuinely sensitive information: credentials, tokens,
     contact details, private configuration (`.env`, local profile and resume
     registries), actual resumes, databases, backup archives, raw personal
     correspondence, the production server address and private key paths.
     Never print matched sensitive values.
- Prefer synthetic fixtures and examples in new development. Sanitized public
  vacancy examples, generic search queries and technical diagnostics (for
  example IMAP UIDs or replay counts) are acceptable in this repository and are
  not publication blockers by themselves. Deployment files use generic,
  documented parameters (for example `/opt/job-applier`, `jobapplier`).
- Stop and report instead of pushing on remote divergence, unexpected
  commits or files, or genuinely sensitive content.
- Never force-push, rewrite published history, or push `agent-work` without
  explicit user authorization.

## Production safety

- Preserve production databases, IMAP checkpoints, caches, backups, private
  configuration (`.env`, `resume_profiles.local.yaml`, candidate profile) and
  resume files on the VPS, and the private recovery copies on the Mac.
- Never commit credentials, private resumes, databases, backup archives, raw
  emails, personal tracking tokens or private configuration. Email fixtures
  must be sanitized and use a non-`.eml` extension (`*.eml` stays ignored);
  `.env.*` (except `.env.example`) and `job-applier-state-*.tgz` stay ignored.
- Never copy sensitive production files into the development checkout.
  Downloaded backups go only to the ignored `data/vps-backups/` of the local
  integration checkout.
- Change production configuration only when the user explicitly asks, and
  only the named keys.
- Never run two production instances against the same Telegram bot and
  mailbox state. Never call Telegram `getUpdates` outside the running service.
- Do not bypass permission controls. If an action is denied, ask for
  authorization instead of trying a workaround.
- Make no unrelated changes during integration or deployment.

## Verification and reporting

- Prefer focused tests proportional to the change. Avoid unnecessary full test
  suites, broad audits, subagents and repeated reviews.
- Report:
  - implementation commits (on `agent-work`);
  - integrated commits (on `main`);
  - test results;
  - push status (pushed range, local/remote state);
  - deployment result (deployed commit, previous commit, pre-deployment
    backup, service health, VPN service health);
  - limitations;
  - outstanding live acceptance checks.
- Keep the stages distinct:
  - **implementation**: committed and tested on `agent-work`;
  - **integration**: cherry-picked into local `main` and pushed;
  - **deployment**: the pushed commit running on the VPS;
  - **production acceptance**: verified live by the user, or in a run the user
    authorized.
