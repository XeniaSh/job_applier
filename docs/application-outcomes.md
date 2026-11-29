# Lightweight application outcomes

Application reporting baseline: `9e2cd95` (main equivalent `7cc7fe3`). Install
that first if absent, then outcome tracking `5a13c6afae49c04a0b2633fd59a312175d3eb789`,
then its final acceptance correction commit. Apply both before starting the service.
No new dependencies, secrets, flags or resume configuration changes are needed.
Restart the usual service after installation. Development used synthetic data
only; Telegram acceptance remains a user-run check.

## Workflow

After **Applied**, the archived card keeps Undo and gains **Outcome**.
Tap Outcome → Human reply, Positive / next stage, HR/Tech/Other scheduled or
completed, Rejection, Offer, or Withdrawn. A common update takes two taps;
subsequent updates use the same menu. It edits the small outcome message and
never resends the vacancy card. Automatic acknowledgements are not human replies.
Rejection defaults to unspecified origin; Human rejection explicitly confirms a
human response. Interview invitations and offers count as positive responses.

Resume used, Method, and Offer route are optional menu confirmations. Partial
autofill followed by manual completion is **Prepare-assisted**. The method and
actual submitted profile stay unknown until explicitly confirmed. Prepare,
recommended profiles and Get resume/Other profile do not establish either value.
All nine registered profile IDs can be confirmed, including optional unavailable
`ai_backend_ru`; this records a claim and does not read or require a PDF.

Undo last outcome/confirmation appends a correction; it does not delete events.
For older corrections, dates, notes or historical applications, use the CLI:

```bash
# Read only; shows attempt/event IDs. Source + ID are the existing vacancy identity.
uv run python -m app application-outcome SOURCE ID
# Explicitly links an existing Applied history; occurrence date is optional.
uv run python -m app application-outcome SOURCE ID human_response
uv run python -m app application-outcome SOURCE ID technical_interview --phase scheduled --scheduled-for 2026-12-04T10:00:00+13:00
uv run python -m app application-outcome SOURCE ID technical_interview --phase completed
uv run python -m app application-outcome SOURCE ID details --resume java_backend_nz --method prepare_assisted
uv run python -m app application-outcome SOURCE ID offer --viable yes --note 'Employment route confirmed'
uv run python -m app application-outcome SOURCE ID correction --correct-event 123
```

Use `--at TIMESTAMP` for a known occurrence date, `--applied-at TIMESTAMP` to
explicitly supply/correct the application date, `--attempt ATTEMPT_ID` for an
older attempt, and `--request-id UNIQUE_KEY` for retry-safe CLI recording. Dates
require a timezone; unknown occurrence dates stay null. `--resume unknown`,
`--method unknown`, `--viable unknown` clear confirmations without deleting history.
`applied` records an explicit application confirmation, even for an existing
preparation-only attempt. `applied --new-attempt` is only for a genuinely separate
application to the same vacancy. CLI outcome writes do not alter old delivery or
history statuses. `show`, stats and history remain strictly read only.

## Prepare tracking diagnosis and future coverage

The user reports 36 Applied marks, one newly retained Prepared milestone, and
zero prior Prepared timestamps in the production 30-day report. These are supplied
observations, not measurements taken by this task. Code inspection explains a
coverage gap: LinkedIn preparation packages write `application_preparations`
and the legacy history Prepared timestamp; Target Companies explicit ATS Prepare
uses a separate service and review handoff without writing those milestones.
The package table is an overwritten snapshot, not a browser activity ledger.
No structural source/ID mismatch was found: the ATS path uses the same original
identity. Individual historical identity problems cannot be ruled out from code.

The existing ATS result can be READY_FOR_REVIEW with required manual fields still
unresolved. NEEDS_MANUAL_INTERVENTION can also contain useful filled fields.
Neither should require every field to be automatic. No autofill algorithm or
gate was changed. The authorized Target Companies Telegram path now records:

| Event | Evidence |
| --- | --- |
| prepare_requested | Accepted Prepare dispatch, before runtime construction |
| prepare_started | Recommendation/lifecycle gates passed; runner invocation begins, not proof of browser launch |
| autofill_completed_manual | Returned/review-ready result with manual fields remaining; assistance evidence is recorded separately |
| autofill_completed_full | Returned/review-ready result with no reported manual fields remaining |
| preparation_manual_required | Intervention needed without evidence of filled fields, attachment or cover letter |
| preparation_failed | Gate/runtime/result failure, with a coded reason where available; any partial assistance evidence is retained |
| applied | Candidate's explicit Applied confirmation, never browser activity |
| details.method | Separate, optional candidate confirmation of manual/Prepare-assisted use |

Completion is persisted **before** review waiting/Telegram notification, and
deduplicated against the later return for that run. Browser launch alone is not
successful assistance. Typed filled-field counts, attachment/cover-letter success
provide evidence; field contents, labels and private filenames are not stored.
Recording failures are logged without changing the existing Prepare flow.
Coverage begins at installation. It covers this ATS runtime, not diagnostic CLI
autofill or a reconstruction of older package runs. Existing package milestones
remain separate; no old Prepared, request, outcome or method events are backfilled.

## Reporting

```bash
uv run python -m app application-stats --days 30 --mature-days 14 --group-by actual_resume
uv run python -m app application-stats --all-time --group-by market --json
uv run python -m app application-history --days 7 --date-field outcome_at --json
```

Existing 1/7/30-day/all-time periods still work. Legacy current statuses, first
milestones and decision snapshots retain their definitions. New rates use the
**same tracked, non-voided application attempts whose Applied dates are in the
period**, with recorded follow-up through report time. Repeated stage updates
count once per attempt. Unknown application dates are excluded, not assigned to
today. Prepare-only attempts are excluded from application denominators. Prepare
stage totals instead use recording time in the period, with observed assistance
and user-confirmed method shown independently.

Mature (default at least 14 days old) and recent cohorts are separate; this is an
observation-age cutoff, not a claim that an employer must have replied by then.
Missing outcomes mean no recorded response/unknown, never confirmed rejection.
Scheduled interviews count as invitations, not completed interviews. Viable offers
require explicit candidate confirmation. Source/employer/recorded market/actual
confirmed resume/method breakdowns carry their denominators and mature counts.
Market uses recorded location evidence, never employer accreditation or resume ID.

New Applied marks create a stable attempt atomically with the existing mark.
Prepare creates an unapplied attempt that the later Applied mark promotes using
the same identity. Applied Undo voids that mark/attempt while preserving events;
a later separate mark creates another attempt. Existing applications are linked
only on an explicit Outcome/CLI action. Their retained first Applied timestamp is
labeled `legacy_first_mark`, not a newly invented historical event. Undated legacy
links remain undated. Unlinked legacy history is reported separately: selectively
linking successful older applications can bias rates. Small descriptive samples
cannot establish statistically reliable or causal resume effectiveness.

True time to first response requires an explicitly supplied application date and
known occurrence dates for the recorded human responses. The report separately
labels delay from application/confirmation to first **recorded** response, which
includes recording lag. It cannot recover an earlier unrecorded response.

Synthetic CLI excerpt (three tracked applications; **not production**):

```text
Recorded application-attempt cohorts (mature at 14 days):
  all: 3 attempts; no recorded human response 1; awaiting/unknown 1
    recorded human_response: 2/3 (66.7%)
    recorded positive_response: 1/3 (33.3%)
    recorded technical_interview_completed: 0/3 (0.0%)
    recorded offer: 1/3 (33.3%)
    recorded viable_offer: 1/3 (33.3%)
    Scheduled, not completed: hr_screen=0, technical_interview=1, other_interview=0
  mature: 2 attempts; no recorded human response 1; awaiting/unknown 1
  recent: 1 attempts; no recorded human response 0; awaiting/unknown 0
Time to first response (explicitly dated, days): {"dated_attempts": 1, "median": 2.0}
```

## Storage, migration and rollback

Normal writable storage startup adds only `application_attempts`,
`application_outcomes` and their indexes to the existing SQLite database. No
historical rows are rewritten or copied. Read-only reporting can inspect an
unmigrated database and reports outcome tracking unavailable. New writes append
events; corrections reference superseded event IDs. Callback request keys and
menu revisions prevent duplicates/stale writes. Applied/Undo and their attempt
changes share transactions. Optional CLI application-date corrections are events,
not changes to the legacy history.

The acceptance correction adds **no schema migration or startup backfill**. On an
explicit legacy link or valid Undo, it associates a mark only when one Applied
delivery has a valid Undo token, its timestamp matches the retained first Applied
timestamp, and one eligible legacy-linked attempt matches that date. Explicit
application/date confirmations are not borrowed; missing metadata, conflicting
chats, duplicate legacy links or an already-owned token leave the association
unresolved. This conservative limit can leave ambiguous old attempts unreversed;
it must not guess which independently confirmed application to void.

An observed association uses the existing `applied_action_id` field and appends a
`linked` observation with the mark's token/chat/time, recorded now with no historical
occurrence timestamp. Earlier events and history timestamps stay intact. Existing
unbound links created by the original commit are checked at the next explicit
link/Undo, never scanned or reconstructed at startup. Undo reverses the uniquely
associated attempt even if a separate application is now current; repeated Undo
does not append another reversal. Already-cleared metadata cannot be reconstructed.

The correction also derives the fallback stage from the effective application
date, keeping dated drafts consistent with cohorts. Explicit outcomes retain the
existing latest-recorded semantics. Source/employer filters now apply to the
voided-attempt diagnostic as well as the surrounding report.

Use the existing backup procedure before installation and keep the database with
these tables. Roll back application code through the normal deployment procedure
to the statistics baseline if necessary; **leave both new tables intact**. Older
code ignores them. No down migration, drops, reset or historical replay is needed.
Actions made while running older code will have unknown outcome/Prepare coverage;
they are not reconstructed on upgrade. No production migration was run here.

Local acceptance: 203 distinct focused synthetic checks across storage, cohorts,
Telegram, lifecycle, resume retrieval and Prepare handoff. The patch applies to
isolated main `7cc7fe3` without the old HH checkpoint commit; 202 checks passed
there before the final Applied retry guard, whose 59 affected checks pass on a
fresh final main archive after the correction. Ruff and diff checks pass. Live user acceptance: Applied →
Outcome → Human reply; confirm Method optionally; undo that outcome; verify
history and stats. No live messages or browser automation ran during development.

Accepted follow-ups, deferred: Prepare association with subsequent application
attempts; separating post-completion handoff failure from autofill failure; the
existing Undo transaction concern pending concrete evidence. None is implemented
by the acceptance correction. Live acceptance remains pending after installation;
no additional local acceptance blocker is known after the focused regressions.

Acceptance correction verification: 107 focused synthetic tests pass after applying
the original implementation then the correction to isolated main `7cc7fe3`.
Coverage includes new/original-version legacy links, independent confirmations,
repeated Telegram Undo, ambiguous associations, event/schema preservation, draft
date projection and filtered diagnostics. No full suite or production access.
