# Agent workflow: development, installation and synchronization

This is the canonical workflow for every coding agent in this repository,
including Codex and Claude Code. `AGENTS.md` and `CLAUDE.md` reference this
file. Update the rules here only; do not maintain diverging copies.

## Working directories

| Checkout | Path | Branch | Purpose |
|---|---|---|---|
| Development | `~/Projects/agents/job_applier` | `agent-work` | Inspection, implementation, tests, local commits |
| Production | `~/Projects/personal/job_applier` | `main` | Running Job Applier; receives approved commits only |

- Do all development, implementation, testing and local commits in the
  development checkout. Before every commit there, verify that
  `git branch --show-current` prints exactly `agent-work`.
- Production is not a development workspace. Do not edit, experiment or run
  tests there, except to verify an installation.

## Authorization

**Agents may independently:**
- inspect the repository;
- implement assigned tasks within their approved scope;
- run appropriate focused tests;
- create local commits on `agent-work`.

**After the user approves installation of a task, agents may:**
- verify that Job Applier is stopped before changing production application
  code (no `python -m app` process and no `data/job_applier.lock`). If it is
  running, ask the user to stop it and wait; never stop or restart it
  yourself;
- cherry-pick the approved commits into production `main`;
- resolve installation conflicts while preserving unrelated changes;
- update production `PLAN.md` to reflect the installed state;
- verify the installation and configuration compatibility without exposing
  secrets;
- push the installed, approved `main` commits to `origin/main` after the
  synchronization checks below. A normal push after an approved installation
  needs no separate approval.

Documentation-only installations do not require stopping Job Applier. An
ordinary `git push` never requires stopping it.

## Git synchronization

- Push production `main` after each successfully installed and approved task.
  Do not let accepted but unpushed commits accumulate. Intermediate
  `agent-work` commits are not pushed.
- `origin` is `XeniaSh/job_applier`, an **intentionally public portfolio
  repository** that the user shares with recruiters. It must stay public at
  its current URL; never change its visibility. Every pushed commit is public.
- Before every push:
  1. The production working tree is clean, on branch `main`.
  2. `origin` is the intended repository (`git remote get-url origin`).
     Never print credentials or tokens.
  3. Run `git fetch origin`. `origin/main` must be an ancestor of `main`
     (`git merge-base --is-ancestor origin/main main`), so the push is a
     normal fast-forward.
  4. Check every outgoing commit (`git log origin/main..main`, plus file names
     and diffs) for genuinely sensitive information: credentials, tokens,
     contact details, private configuration (`.env`, local profile and resume
     registries), actual resumes, databases, and raw personal correspondence.
     Never print matched sensitive values.
- Prefer synthetic fixtures and examples in new development. Sanitized public
  vacancy examples, generic search queries and technical diagnostics (for
  example IMAP UIDs or replay counts) are acceptable in this repository and are
  not publication blockers by themselves.
- Stop and report instead of pushing on remote divergence, unexpected
  commits or files, or genuinely sensitive content.
- Never force-push, rewrite published history, or push `agent-work` without
  explicit user authorization.

## Production safety

- Preserve production databases, IMAP checkpoints, caches, private
  configuration (`.env`, `resume_profiles.yaml`, candidate profile) and resume
  files.
- Never commit credentials, private resumes, databases, raw emails, personal
  tracking tokens or private configuration. Email fixtures must be sanitized
  and use a non-`.eml` extension (`*.eml` stays ignored).
- Never copy sensitive production files into the development checkout.
- Change production configuration only when the user explicitly asks, and
  only the named keys.
- Do not bypass permission controls. If an action is denied, ask for
  authorization instead of trying a workaround.
- Make no unrelated changes during installation.

## Verification and reporting

- Prefer focused tests proportional to the change. Avoid unnecessary full test
  suites, broad audits, subagents and repeated reviews.
- Report:
  - implementation commits (on `agent-work`);
  - installed commits (on `main`);
  - test results;
  - push status (pushed range, local/remote state);
  - limitations;
  - outstanding live acceptance checks.
- Keep three stages distinct:
  - **implementation**: committed and tested on `agent-work`;
  - **installation**: cherry-picked into production `main` and pushed;
  - **production acceptance**: verified live by the user, or in a run the user
    authorized.
