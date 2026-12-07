# Geography, relocation and sponsorship routing (2026-12-06)

All sources share `assess_application_feasibility` (evidence),
`recommend_application` (APPLY_NOW / CHECK_MANUALLY / SKIP) and
`select_delivery` (ROUTINE / RETAIN / SKIP). Priority markets
(`is_priority_market`): New Zealand locations, Russian-speaking/CIS employers,
and the Habr and HH sources. Candidate constraints (`config/candidate_constraints.yaml`):
requires visa sponsorship, open to relocation and to worldwide remote; no
country work rights are configured, so existing local work rights are never
assumed.

## Evidence (kept separate)

- **Sponsorship** (`scan_statement`): a refusal needs a negation near the term
  in the same clause ("unable to offer visa sponsorship", "applicants
  requiring sponsorship will not be considered", «визовая поддержка не
  предоставляется»). Conditional wording ("may be available"), application
  questions, missing information ("not specified", "no visa information"),
  export-licence wording and plain mentions are not offers or refusals. The
  sentence behind the value is kept as `sponsorship_evidence`.
- **Relocation**: the same rules; "no relocation assistance" is a refusal.
- **Local presence** (`local_presence_required`): "must be based/located in X"
  for an office, hybrid or unspecified role; relocation can satisfy it.
- **Restricted employment scope** (`geographic_restriction_verified`): "must
  already/currently be based in", residents-only, hiring limited to, remote
  within X, and "must be based in X" for a remote role.
- **Existing work rights** (`work_authorization_verified`): "must have existing
  / unrestricted working rights", "must be eligible to work in", permits.
- Headquarters, office addresses, equal-opportunity text and employer size are
  never evidence of sponsorship or eligibility; remote is not worldwide.

## Delivery reasons

| Reason | Disposition |
|---|---|
| Technical/core-role mismatch | SKIP |
| Explicit sponsorship refusal | SKIP (recommendation) or RETAIN |
| Verified work-authorization requirement | RETAIN |
| Country-restricted employment or remote scope | RETAIN |
| Local presence required and relocation explicitly not offered | RETAIN |
| Priority market; local presence required (relocation), sponsorship not stated | ROUTINE (CHECK_MANUALLY) |
| Priority/unspecified route | ROUTINE (CHECK_MANUALLY) |
| Non-priority location; sponsorship not stated (strong match: manual-review candidate) | RETAIN |

ROUTINE never confirms eligibility. Fresh analysis and cached entries use the
same rules: routing is recomputed from the stored description on every run.

## Target Companies unknown-sponsorship review lane (2026-12-07)

`app/company_watch/review_lane.py`, `TARGET_COMPANIES_REVIEW_DAILY_LIMIT`
(default 0 = disabled). A bounded route for vacancies held back only because
sponsorship or relocation is not stated ("Non-priority location; ..."):
STRONG match; no technical blocker or review point; no explicit sponsorship
refusal, work-rights requirement or restricted scope; no domain exclusion;
employment country from the vacancy's location (never headquarters) in
Australia, the United Kingdom, Canada, the EU/EEA, Switzerland, Singapore or
the United States; OPEN with availability confirmed within 24 hours; never
delivered, applied or skipped; analysed after the lane's activation time
(persisted on the first enabled run; historical cache entries have no analysis
time and never qualify). A separate daily ledger (`tc_review_quota`, same local
day as the LinkedIn lanes but independent of their quotas) is reserved before
each send and released when it fails; deferred candidates come back from the
cache on later days while open. Most recently published, then highest score,
first. Cards start with "Strong technical match. Visa sponsorship and employment
eligibility are not confirmed." and keep the normal actions. New Zealand,
worldwide-remote and explicitly supported vacancies keep their ordinary route.

## Targeted reconsideration of historical decisions

`python -m app reconsider-target-companies --limit N` (dry run by default) classifies every
listed Target Companies vacancy that has a stored analysis: **A** deterministic correction
with no LLM call (a language blocker that the current description, skills profile and verified
experience no longer produce, re-scored exactly from the stored score components; or a
routing change such as the review lane), **B** promising but needing one fresh analysis,
**C** mismatch or still excluded (specialist ML/data/trading/security roles, remaining
language or frontend gaps, domain, refusal, work rights, geography that would hold even a
strong result), **D** closed/stale (OPEN within 24 h required), **E** delivered, applied,
skipped or a repost. `--execute` needs explicit `--id` values or one `--rule`
(`language-blocker`, `skill-gap`, `stack`, `geography`) and is the explicit authorization for
historical vacancies: it uses the ordinary delivery path, the review lane's daily quota (the
activation boundary is never reset), records `reconsideration:<source>:<id>` audit entries
(CLAIMED, SENT, FAILED, ANALYZED), never sends twice and never writes the analysis cache.
Paid analysis needs `--allow-analysis`; a stored fresh analysis is reused. A CLAIMED or FAILED
record is ambiguous (Telegram may have delivered the card) and keeps its lane slot; it is retried
only with `--retry-interrupted`, after confirming in Telegram that no card arrived. Every Target
Companies send (hourly cycle and reconsideration) re-checks the delivery record and sends under
one inter-process lock (`<db>.target-delivery.lock`), so the two can never deliver a vacancy twice.
Before the Telegram request every Target Companies send persists a `TARGET_SEND_PENDING` claim
(placeholder delivery row, message id 0) that is never taken over automatically: a crash after
Telegram accepts the card cannot cause a re-send. An ambiguous error (timeout, unreadable response)
keeps it as `TARGET_SEND_UNCERTAIN` (a review-lane slot stays reserved); an explicit Telegram refusal
releases it for a later cycle. `resolve-target-delivery` lists unresolved claims; after checking the
chat, `resolve-target-delivery <source>:<id> --delivered [--message-id N]` records the card and
`--not-delivered` removes the claim so a later cycle may deliver it. The command runs under the same
delivery lock (an in-flight send is never shown or resolved). `--not-delivered` releases the vacancy's
review-lane slot only from today's ledger; an earlier day's ledger is never changed. Unresolved claims
never set the history `sent_at`, so they are not counted as delivered in `application-stats`.

## Repost and cross-title duplicate safeguard (Target Companies)

Before analysis, a listing is dropped when it is the same vacancy as one already delivered, applied
to or skipped: (1) exact repost: same board, employer, normalized title, location and exact stored
description hash; (2) cross-title equivalent, current listings only: same board, employer and
location, equivalent title ("Software Developer" = "Software Engineer", "Sr." = "Senior",
punctuation ignored; team, specialization, seniority and level words must match) and the same
description after removing only explicit recruitment/application-process lines ("Interested? Find
out more", "apply for just one role", EEO statements, `#LI-` tags). A line that also mentions
numbers, compensation, seniority, years, location, remote work, sponsorship or eligibility is kept.
The twin must be delivered/applied/skipped or a confirmed exact repost of such a vacancy. Nothing new
is persisted; matching works only while such a twin is still listed. Requisition ids or similarity
scores are never used; the cycle log reports `dropped_equivalent=`.
