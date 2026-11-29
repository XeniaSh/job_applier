# Application statistics and history

This document describes the `9e2cd95` statistics baseline. The subsequent
[outcome extension](application-outcomes.md) adds explicit attempts, confirmations,
human-entered outcomes and future ATS Prepare observations. Its new evidence is
reported separately; the historical limitations below still apply to legacy data.

The supplied 348/199/41/0/1 figures are historical observations, not current
production measurements. No production inspection was necessary: the old CLI
computed `Applied timestamps in period / Prepared timestamps in period`.
Thus 41/1 produced 4100%, although most Applied identities could be outside the
Prepared population. Prepare requested instead counted **current status** plus
`first_seen_at`, mixing a stock with timestamp-based counts. Empty denominators
were misleadingly printed as 0%. History used COALESCE, allowing an older Applied
timestamp to hide a later Skip. UTC-offset strings were compared lexically and
future timestamps had no upper bound.

## Correct definitions and evidence limits

| Report concept | Meaning |
| --- | --- |
| Current statuses | Current `application_history` status per source + vacancy ID, all time within source/employer filters. Not chat-level delivery counts or past-period status reconstruction. |
| First milestones in period | Distinct identities with a valid retained first `first_seen_at`, `sent_at`, `prepared_at`, `applied_at` or `skipped_at` in the rolling UTC interval, both endpoints inclusive. First history recording is **not raw discovery**. |
| Cumulative retained milestones | Distinct identities with each retained first timestamp through report time. Not repeat events, attempts, or a full lifecycle log. |
| Applied marks | User-recorded first Applied timestamps. Not verified submissions. Current APPLIED among those marks is counted separately; Undo preserves the timestamp. |
| Cohort fractions | Denominator: identities whose first Sent/Prepared milestone is in period. Numerator: the **same identities** with the target milestone at/after that first milestone and through report time. Empty/missing denominator is n/a. Later observation is right-censored; fractions are documented lower bounds, not verified submission conversion. |
| Discovery/delivery decisions | First stored history analysis decision may be stale. Latest available cache recommendation and ROUTINE/RETAIN/SKIP disposition are separate **current snapshots**, never period events or terminal user Skip actions. Partial cache coverage is explicit. |
| Resume profiles | History recommendation, current cached recommendation, and latest successful prepared-package profile are evidence of different things. None identifies the resume submitted. Canonical legacy aliases are grouped read-only; all nine canonical IDs, including optional `ai_backend_ru`, are supported without opening PDFs. Unknown IDs remain visible. |
| Geography | Recorded location strings; NZ classification reuses the existing conservative location policy. Missing/mixed locations remain unknown. Employer headquarters, resume market and Russian language do not establish hiring geography. |

SQLite is read in one read-only transaction without storage/schema initialization.
An absent database is unavailable and is never created. Missing legacy columns
are unknown, not zero; missing/invalid/naive/future timestamp coverage is reported.
The cache is a separate read-only snapshot and is not atomic with SQLite.
On identity overlap, the current Target Companies cache takes precedence over
delivered-card snapshots; report provenance identifies the available cache sources.

There is **no complete event log**. History timestamps are first-write COALESCE
values; repeated Applied/Prepare actions and undone actions cannot be reconstructed.
The preparation table stores an overwritten latest attempt/package; its timestamp
can also accompany PREPARING/failure, so only its current PREPARED rows are shown
as package snapshots. Telegram delivery rows are per-chat, can be replaced, and
their Undo metadata is temporary. Explicit ATS browser Prepare does not reliably
write these historical package milestones. Cache policy observations are capped
and cannot serve as a complete event ledger.

Consequently exact prepare-request totals, submission totals within a period,
manual versus Prepare-assisted submission attribution, and actual submitted
resume profiles are **unavailable**. Prepared-before-Applied timestamps provide
sequence evidence only; missing Prepared does not prove manual application.
Get resume / Other profile do not change Prepared or Applied and record neither
a submission nor proof that the downloaded profile was used.

## Commands and installation

Install the accepted commit through the normal process. No migration, backfill,
history rewrite, reanalysis, cache reset, new flag or private resume change is
needed. Existing commands/filters remain; statistics default to 30 days and
history to all time. `--days 1`, `--days 7`, `--days 30` and `--all-time` work on
both. Other positive day counts remain supported.

```bash
uv run python -m app application-stats --days 7
uv run python -m app application-stats --all-time --group-by employer
uv run python -m app application-stats --days 30 --group-by nz
uv run python -m app application-stats --all-time --group-by recommended_resume
uv run python -m app application-history --days 30 --date-field applied_at
uv run python -m app application-history --all-time --status APPLIED
```

Groupings: `source`, `employer`, `geography`, `nz`, `recommended_resume`.
Both commands accept `--db-path` and `--json`; stats additionally accepts
`--analysis-cache`. History's default `activity` date is the latest **retained
milestone**, not the current-status change time. Selecting `applied_at` includes
valid recorded Applied timestamps regardless of current status; `--status APPLIED`
instead filters current state. Undated identities remain visible in all-time
default history, but cannot be placed in a period.

Synthetic example excerpt (three history identities, one extra cached RETAIN;
not production values):

```text
Current history identities (all time): 3
Current statuses (all time): {"APPLIED": 2, "SKIPPED": 1}
First recorded milestones IN PERIOD (distinct identities, not event totals):
  history_recorded: 1
  sent: 2
  prepared: 1
  applied_mark: 2
  skipped_mark: 1
  Sent -> Prepared: 50.0% (1/2)
  Sent -> Applied mark: 100.0% (2/2)
  Prepared -> Applied mark: 100.0% (1/1)
Actual submitted resumes / manual versus Prepare-assisted submissions: unavailable
```

## Smallest future data addition (not implemented)

An append-only event table in the existing SQLite database, written in the same
transaction as lifecycle changes: event ID, vacancy identity, occurred/recorded
UTC times, event kind, previous/new state, idempotency action ID and reversal
reference for Undo. Include explicit ATS Prepare requested/ready/failed events.
Decision observations need their own kind/policy version; do not backfill old
timestamps into invented events. At Applied confirmation, an application-attempt
ID and explicit user-confirmed method/actual resume ID are needed; a prepared or
downloaded profile must never fill those fields automatically.

For subsequent employer-response/interview tracking, attach response kind/time,
confirmation provenance and interview stage/scheduled time to that attempt ID,
with the employer/job identity snapshot. Uncertain legacy links/dates stay unknown.
No response tracking, schema changes or new event recording are included here.

Verification: **89 focused tests passed** on an isolated archive of main
`526a1d1277e12df5b121a232edb8b12a290641d3`; the standalone patch applies cleanly.
Ruff and whitespace checks passed. Tests use synthetic SQLite/cache/profile data;
no production reads/writes, live sends, private PDF access or full-suite run.
