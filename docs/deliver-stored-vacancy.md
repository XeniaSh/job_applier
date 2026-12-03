# deliver-stored-vacancy (targeted recovery of one stored vacancy)

A deliberately small, one-vacancy command for user-approved recovery. It is not
a replay framework: ordinary backlogs are left to the normal schedulers.

```bash
# Read-only preview (default)
python -m app deliver-stored-vacancy --source hh-email --id ru-140014326
# Send after approval
python -m app deliver-stored-vacancy --source hh-email --id ru-140014326 --send
# Vacancy-specific overrides (the value must repeat --id)
python -m app deliver-stored-vacancy --source habr --id 1000163829 --allow-potential-for 1000163829 --send
python -m app deliver-stored-vacancy --source linkedin-email --id 4494482053 \
  --allow-lead-for 4494482053 --allow-potential-for 4494482053 --send
```

- Sources: `hh-email`, `habr`, `linkedin-email`. The vacancy is rebuilt from its
  stored prepare-cache snapshot and evaluation; the stored description hash
  must reproduce, otherwise the command refuses. A legacy snapshot written
  before description hashes is accepted only when it has no description and
  its title, company, location and URL equal both the stored columns and the
  analysed text.
- Current deterministic safeguards are re-applied: domain policy, mandatory
  spoken-language guard, technical blockers, the current HH title route,
  seniority (intern/junior never overridable), recommendation vetoes and the
  current delivery route. Only `--allow-potential-for` (STRONG threshold) and
  `--allow-lead-for` (Lead/Tech Lead title) can relax a rule, and only for the
  named id.
- Rejected when already delivered to the chat, marked Applied/Skipped, or when
  stored source state reports it closed/expired (Habr detail state).
  Publication date and current availability are reported as unknown unless
  stored evidence exists; cards say so.
- Dry run opens the database read-only and sends nothing. A send claims the
  identity first (placeholder delivery row `RECOVERY_PENDING`, message id 0, in
  one IMMEDIATE transaction), then uses the normal delivery and history path,
  which replaces the claim with the real message id and records history status
  SENT.
- The normal delivery path uses the same ownership: every send first claims
  `SEND_PENDING` atomically and releases it on failure, so whichever sender
  claims first sends and the other sees a delivery row and skips, in both
  directions. A `SEND_PENDING` claim older than 10 minutes (sender died
  mid-send) may be taken over by the normal path, matching the previous retry
  behaviour; recovery claims are never taken over. Placeholder rows never set
  history `sent_at`/SENT, so application statistics do not count them.
- A definite Telegram failure (explicit Telegram error, or no connection) removes
  the claim (exit 1). An ambiguous outcome (timeout, network failure,
  unreadable response) keeps the claim as `RECOVERY_UNCERTAIN` (exit 3) and is
  never retried: check the chat; if the card is absent, remove the claim with
  `telegram-delete-delivery` before trying again.
- Never calls an LLM, the mailboxes or `getUpdates`; never changes checkpoints,
  discovery caches or quota ledgers. Exit codes: 0 eligible/sent, 1 not
  eligible/not sent, 2 invalid request, 3 ambiguous send.

## Limitations

- Not exactly-once. If the process crashes after Telegram accepted a normal
  send but before the delivery row was written, the stale `SEND_PENDING` claim
  is taken over after 10 minutes and the card can be sent again (accepted,
  pre-existing behaviour).
- A normal send makes one Telegram request with per-phase timeouts (connect 5 s,
  write 10 s, pool 5 s, 15 s without received data) and no retries, so it ends
  in about 35 s, well below the 10-minute takeover threshold. httpx has no
  single total deadline: only a server trickling a reply for more than 10
  minutes could outlive the claim.
