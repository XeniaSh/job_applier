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
