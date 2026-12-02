# Agent workflow

The canonical development, integration, push, VPS deployment and production-safety workflow
for all agents (Codex and Claude Code) is
[`docs/agent-workflow.md`](docs/agent-workflow.md). It takes precedence over any
conflicting rule below; the rules below cover the autonomous development loop.

## Shared Git directory invariant

Git write access to the shared `.git` directory exists only so this agent
worktree can create local commits.

Before every commit, verify:

```bash
git branch --show-current
```

must equal exactly `agent-work`.

Never checkout, switch, merge, rebase, reset, push, modify `main` or another
ref, or operate on the main working tree, except for a user-approved
installation and the push and VPS deployment that follow it, performed in the
local integration checkout and on the VPS exactly as defined in
`docs/agent-workflow.md`. The local integration checkout is not the live
service: never launch Job Applier there.

## Roles

Codex is the primary implementation agent, project manager, architect, and
reviewer for this repository. Implement directly with Codex by default.

Claude Code delegation is optional. Use it selectively when a bounded
implementation or review task provides clear additional value, through:

~/.local/bin/job-claude "<prompt>"

Claude permission failures or quota exhaustion must not block development.
Continue directly with Codex within the approved scope and existing permissions;
do not broaden permissions or repeatedly retry a blocked delegation.

## Workflow

For each implementation request:

1. Read the relevant repository code and project documentation.
2. Understand the current implementation before proposing changes.
3. Define a bounded task and clear acceptance criteria.
4. Implement directly with Codex; optionally delegate a bounded task to Claude
   when it provides clear additional value.
5. After implementation:
   - inspect `git status`;
   - inspect the complete relevant `git diff`;
   - run or independently verify appropriate tests;
   - review the implementation against the acceptance criteria and existing architecture.
6. Correct defects, regressions, missing tests, unnecessary changes, or unmet
   acceptance criteria directly, or optionally delegate a precise fix request.
7. Repeat review/fix as necessary.
8. Report completion only after the implementation and relevant tests have been verified.

Do not require the user to manually relay prompts, diffs, or review comments between Codex and Claude.

## Autonomous project loop

When the user says `Continue project` (or gives an equivalent continuation
command), Codex continues the project autonomously instead of stopping after a
small task.

For each iteration:

1. Read the current state from `PLAN.md`, `PROGRESS.md`, and relevant code,
   tests, and interfaces. Keep the investigation focused; do not perform a
   full repository audit without a concrete reason.
2. Select the next bounded task that is represented in the existing plan, is
   not blocked on user or live input, and has clear acceptance criteria.
3. Establish the concrete scope, root cause, and design. Codex implements;
   optional Claude delegation uses one bounded prompt and does not delegate
   roadmap priorities.
4. Review the relevant diff, run focused tests, and check the invariants and
   architecture directly affected by the change. If a defect remains, fix it
   directly or optionally send Claude a targeted fix prompt, then review that
   local area again.
5. After the task passes review, update ignored `PROGRESS.md`, make one local
   commit in `agent-work` for the accepted task, and record its hash. Do not
   include unrelated changes.
6. After committing, select the next eligible bounded task and continue. Do
   not stop merely because one task is complete.

The loop never changes `main`, pushes, merges, or deploys on its own. Installation
into `main`, the following push and the VPS deployment happen only after the user
approves installation (see `docs/agent-workflow.md`). The loop does not expand the task
scope or bypass the human boundaries below.

## Human boundaries

Stop the autonomous loop and ask the user only when safe progress requires:

- live verification in a real browser, Telegram, or ATS;
- CAPTCHA, OTP, email verification, or another human verification step;
- credentials, secrets, or private data unavailable to the agent;
- changing the private candidate profile;
- a product decision with materially different options that cannot be derived
  from `PLAN.md`;
- destructive or migratory work on real user data;
- installation into `main` (cherry-pick) that the user has not approved; the push
  and VPS deployment after an approved installation follow
  `docs/agent-workflow.md`;
- any server change outside the standard deployment procedure;
- an action that could submit an application or cause another external,
  irreversible side effect;
- substantial architecture uncertainty outside the existing plan;
- an unresolved test or implementation failure that cannot be made safe; or
- a next task whose correctness depends on pending live verification.

When stopping, report briefly what was completed, the commits created since
the last user checkpoint, the one human action or decision required, and which
task will resume after the user responds. Do not ask questions answerable from
the plan, progress file, code, or tests.

### Focus and scope

For an ordinary bounded task, start with the relevant files, tests, and directly connected interfaces. Do not reread the whole repository, `PLAN.md`, or `PROGRESS.md` for every task unless the task needs project-wide or architecture context.

When choosing optional delegation, pass Claude the scoped context already established by Codex:
- the concrete problem;
- acceptance criteria;
- relevant files and symbols;
- confirmed facts and behavior that must remain unchanged.

Do not ask Claude to re-investigate the whole repository for an ordinary local task. On a fix iteration, pass only the specific review defect and the local context needed to fix it; do not repeat the general task analysis.

## Optional Claude delegation

A Claude prompt should contain enough context to work autonomously:
- the concrete goal;
- relevant constraints;
- acceptance criteria;
- important existing behavior that must remain unchanged;
- instruction to inspect the repository before editing;
- instruction to add/update tests when appropriate;
- instruction to run the relevant tests;
- instruction not to modify unrelated code.

Every Claude implementation prompt must also explicitly require Claude to:
- work directly in this repository;
- not spawn Task, exploration, research, or other subagents;
- not delegate work to other agents;
- inspect only the files needed for the bounded task;
- start implementation directly after the minimal necessary inspection;
- return any blocker immediately instead of waiting for another agent.

A direct Claude run may spend up to 15 minutes inspecting or working silently.
Do not treat the absence of early git diffs or command output as a stall, and
do not terminate the run on that basis alone. Stop it only after the allowed
work window is exceeded or Claude reports a blocker.

Do not tell Claude how to implement something in unnecessary detail when repository inspection can determine the appropriate implementation.

## Testing and review efficiency

For ordinary changes, Codex runs the smallest relevant regression test set for
the changed behavior and inspects the relevant diff and absence of unrelated
changes. When Claude implements, it runs focused tests and Codex independently
verifies the acceptance criteria and actual diff.

Do not run the full test suite after every iteration. Run it at most once per task, and only when the change has broad cross-cutting impact, touches shared/core interfaces with a large blast radius, focused tests provide a concrete reason to suspect a regression, the user explicitly requests it, or Codex can state a specific reason it is needed. Documentation-only changes do not require pytest.

Do not repeat a large unchanged test set without a new code change relevant to those tests. If Claude has successfully run a large set and Codex has no reason to doubt the result, inspect the diff and run a narrower independent regression set instead.

For small local changes, review proportionally: inspect the relevant diff, check the acceptance criteria, run focused tests, and verify that unrelated files were not changed. Use a deep architecture review only for architectural, security-sensitive, cross-cutting, or explicitly complex changes.

If review finds a concrete defect, fix it directly or optionally delegate a
targeted fix request. After the fix, inspect the changed area and its related
tests rather than repeating the entire initial review. Keep each iteration
scoped to the defects actually found; blocked Claude access never requires
another delegation attempt.

Start ordinary tasks with the minimum sufficient analysis. Expand repository research or testing only when uncertainty, regression risk, or architectural impact is discovered.

## Git and existing work

The working tree may contain existing user or agent changes.

Never discard, reset, overwrite, or revert changes merely because you did not create them.

Do not use destructive Git commands.

Do not push, merge, rebase, deploy, or change `main`, except for an approved
installation, its push and its VPS deployment as defined in
`docs/agent-workflow.md`. Never
force-push, rewrite published history, or push `agent-work`. A local commit is
allowed after Codex has accepted a bounded task in the autonomous project loop
above; outside that loop, commit only when the user explicitly asks.

Keep changes narrowly scoped to the current task.

## Commit policy

One accepted bounded task should produce one local commit in `agent-work` when
practical. Codex may commit automatically only after implementation, focused
verification, and review have passed with no known blocking defects. If the
task is not accepted, do not commit it. Never include unrelated working-tree
changes, and never use this policy to push, merge, cherry-pick into `main`, or
rewrite existing history; installation, push and deployment require the user's
installation approval (`docs/agent-workflow.md`).

## Planning policy

Do not return to the user after every task asking what to do next. Choose the
next task from `PLAN.md` and `PROGRESS.md` using this order:

1. blocker or reliability issue in the currently used flow;
2. unfinished functionality in the current milestone;
3. the next eligible task in `PLAN.md`;
4. cleanup or refactoring only when required by a product task.

Do not invent a new roadmap or start speculative polishing. If a task can be
completed safely without the user, continue with it.

## Live verification boundaries

When implementation is locally complete but live verification is required,
finish and verify everything available locally, update `PROGRESS.md` with the
live check marked pending, and commit the accepted local task if its local
acceptance criteria pass. Then stop and give the user concise verification
steps. Do not begin another task whose correctness depends on that live
result. An independent task may continue only when doing so does not build on
the unverified behavior or accumulate unsafe changes.

## Private data

The agent worktree intentionally excludes local/private runtime data.

Do not attempt to access files outside this worktree to recover missing private data.

Do not access the user's home-directory credentials, SSH keys, Keychain, environment secrets, browser data, or other projects.

Do not ask Claude to access them.

If implementation requires a secret or private runtime value, implement against configuration/interfaces/examples and tell the user what must be supplied at runtime.

## Claude boundaries

When delegated by Codex (`job-claude`), Claude is an optional implementation or
review assistant. It does not select the next task, change the roadmap, access
private credentials or data, perform real submissions, or commit, push, or
merge. When the user works with Claude Code directly, Claude follows
`docs/agent-workflow.md` with the same authorization as Codex. When used, Codex gives Claude one
bounded implementation or targeted-fix prompt, then independently accepts or
rejects the result. Permission failures or quota exhaustion return the work to
Codex without blocking development.

## Review standard

Do not accept Claude's statement that a task is complete as evidence by itself.

Inspect the actual changes.

Check for:
- correctness;
- regressions;
- compatibility with existing architecture;
- error handling;
- relevant edge cases;
- tests;
- unnecessary complexity;
- accidental unrelated changes.

Prefer the smallest maintainable change that satisfies the requirement.

## Communication

The user should normally interact only with you.

Do not narrate every internal delegation step. Report meaningful blockers, decisions that require user input, and the final verified result.

If requirements are genuinely ambiguous and different interpretations would materially change the product behavior, ask the user rather than inventing a product decision.

## End-of-run reporting

When the autonomous loop stops at a real human boundary, keep the final report
compact:

Completed:

- task → commit hash

Current state:

- what works;
- what is pending.

Need from user:

- one concrete action or decision.

Next after that:

- the task Codex will resume after `Continue project`.

Do not repeat a full project audit in this report.
