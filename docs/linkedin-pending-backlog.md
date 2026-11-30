# LinkedIn pending backlog and UID-range recovery (2026-12-01)

## Defect

The regular `run` collected LinkedIn alert emails, saved the IMAP UID checkpoint
inside collection, then analyzed only the first 20 analyzable vacancies. The
remaining vacancies were neither marked seen nor stored, and the next cycle
fetched only newer UIDs. On 2026-12-01 about 30 of 51 new vacancies from UIDs
1683–1718 were dropped this way. Pre-analysis ordering was effectively email
order, so NZ cards had no protection from the cap. The pipeline also passed
`content_completeness="FULL"` for every LinkedIn card, bypassing the analyzer's
existing PARTIAL/MINIMAL handling.

## Guarantees

- Every extracted LinkedIn vacancy is written to `pending_vacancies` (in the
  existing `data/jobs.db`) in one transaction **before** the checkpoint is
  saved. If that write fails, the checkpoint stays where it was and the same
  messages are fetched again next cycle.
- `collect()` returns the due backlog, oldest first. The pipeline keeps its
  20-analysis limit. After delivery, each entry is either:
  - removed: analyzed, title/domain filtered, already seen, invalid identity or
    an in-cycle duplicate;
  - kept with capped backoff (15 min doubling to 6 h, never dropped): analysis,
    seen-check or Telegram send failure;
  - kept untouched: beyond the cycle limit.
- A crash anywhere before settlement leaves entries queued. On restart they are
  processed even if no new email arrived. Already-analyzed entries are then
  seen; with a matching cached evaluation they reuse it (no LLM call) and the
  existing delivery check prevents a second card.
- Identity is `(source, external_id)`. Re-extraction refreshes the snapshot and
  keeps queue position and retry state, so no duplicates are created.
- Before the cap, identifiable priority markets come first: NZ location,
  Russian-speaking/CIS target company, explicit Russian-speaking team, Habr.
  Then the existing employment-priority order applies, and oldest-first within
  a rank prevents new mail from starving the backlog. This is ordering only.
  Delivery, RETAIN and sponsorship policy are unchanged, and no eligibility is
  inferred from location. `is_priority_market` is the exact rule
  `select_delivery` already used, extracted so the two cannot drift.
- The analyzer receives the vacancy's real `content_completeness`; unknown
  values fall back to FULL. PARTIAL cards no longer report snippet-missing
  stack as candidate skill gaps.

## Migration and rollback

- Migration: the table is created automatically (`create table if not exists`)
  the first time the new code runs. No existing table or row is changed.
- Rollback: install the previous commit. Old code ignores `pending_vacancies`;
  any rows left there are simply not processed, which is the old behavior.
  The table may be left in place or dropped manually after the backlog drains.

## Installation

Stop Job Applier, apply the reviewed commit to the production checkout, then
start `run` normally. Recommended verification in the first cycles:

- a `Pending: source=linkedin-email backlog=N retrying=M` line appears while a
  backlog exists and disappears once it drains;
- with more than 20 new cards, the next cycles analyze the remainder without
  new email.

## Recovery of the 2026-12-01 batch (UIDs 1683–1718)

Run only after installation, with Job Applier stopped (the command refuses to
run while the lock is held):

```bash
# 1. Read-only preview: what would be queued (nothing is written).
uv run python -m app recover-linkedin-email-uids --first-uid 1683 --last-uid 1718 --dry-run

# 2. Queue still-unseen identities.
uv run python -m app recover-linkedin-email-uids --first-uid 1683 --last-uid 1718

# 3. Start the regular run; it drains the backlog at most 20 analyses per cycle.
```

The command reads only UIDs inside the range, never changes the checkpoint,
never analyzes and never sends. It queues only identities absent from
`seen_jobs`, so the 21 handled on Dec 1 are skipped, and repeating it adds
nothing. Expected output: `already_seen` ≈ 21 and `enqueued` ≈ 30. LinkedIn may
have re-sent some of those jobs in later alerts, which lowers `enqueued`.

Notes:

- With `LINKEDIN_EMAIL_MARK_AS_READ` enabled, the read flags those messages
  `\Seen` exactly like a regular cycle.
- If the mailbox UIDVALIDITY changed since Dec 1, the UIDs no longer identify
  the same messages; use a different range or skip recovery.
- Recovered non-NZ cards will most likely be RETAIN under the unchanged
  selection policy, so they produce no Telegram card. They become analyzed
  history, not deliveries.

## Remaining limitations

- Manual `collect-linkedin-email` / `send-linkedin-telegram` commands still use
  their own limit without the backlog and can drop overflow; `run` is fixed.
- If a process dies after `mark_seen` but before the history/prepare cache is
  written, the next cycle treats that entry as already seen and does not
  retry delivery. This narrow window existed before and is unchanged.
- A sustained flood of priority-market cards could delay non-priority entries,
  but they are never dropped.
- RETAIN visibility is unchanged and still pending a product decision.
