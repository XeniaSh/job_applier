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
