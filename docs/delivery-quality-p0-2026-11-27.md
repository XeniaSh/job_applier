# P0 delivery quality and recommendation consistency — 2026-11-27

## Scope and evidence

Production `data/jobs.db` was opened with SQLite `mode=ro`, `query_only=ON` and a
read transaction; no runtime storage/schema writer was used. Target analysis JSON
was read without saving. The bounded sample is the 40 most recent distinct
delivered identities, including the three reported jobs: 39 ATS and one Habr.
No private candidate overlay/PDF, credentials, browser or Telegram message was
accessed. Diagnostics omit chat/message IDs and contact strings. Evidence remains
ignored under `data/p0-quality-20261127/`. No production writes/resets, live sends,
applications or LLM calls occurred.

All 39 public ATS descriptions match original cached description hashes. Hashes
were calculated before contact redaction; redacted copies differ bytewise. Frozen
cached technical evaluations support policy replay, not new scores. Habr has a
delivery-analysis snapshot; the 39 target deliveries do not. There is no append-only
delivery/recommendation event table. The sample contains 12 Elastic, seven Affirm
and three Samsara deliveries, among others: a recent burst, not an interview/
conversion cohort. It cannot measure false-negative prevalence or response rates.

## Elastic: confirmed inconsistency

Identity: `target_company:greenhouse:elastic:8259062`.
Canonical URL: `https://job-boards.greenhouse.io/elastic/jobs/8259062`.

| Persisted fact | UTC |
| --- | --- |
| Earliest history / first_seen_at | 2026-11-26 21:42:04.094199 |
| Delivery row sent_at | 2026-11-26 21:42:04.401267 |
| History sent_at | 2026-11-26 21:42:04.407759 |

These correspond to 2026-11-27 10:42:04 Auckland. Earliest history is not proof of
an earlier raw collection event. One delivery row/source-ID/canonical history URL
was found, with no alternate prepare-cache URL identity. No duplicate send is
established; delivery rows upsert latest state, so overwritten earlier sends cannot
be ruled out. Similar Elastic titles with different posting IDs are not evidence
that this exact vacancy was resent.

Stored technical evaluation: STRONG_MATCH, 85.8%. Stored recommendation: SKIP,
`local work authorization required without visa/relocation support`. Extracted
facts: Spain, hybrid, required local rights, visa/relocation **unknown** and location
restrictions. This old reason proves neither missing candidate rights nor an
explicit sponsorship refusal.

The recent policy changed unknown personal authorization from SKIP to
CHECK_MANUALLY. The current helper reproduces that change from the same cached
evaluation and matching description. Rediscovery used the new recommendation
**in memory only**; Prepare's identity lookup read the old stored SKIP. This
snapshot mismatch reproduces on **35/39** matched ATS cases. Prepare's protection
correctly explains the user's blocked message; it must remain intact.

The cache has no per-entry decision/change timestamp or delivered recommendation
snapshot. File mtime does not date this entry. We cannot reconstruct when the old
SKIP was first computed or invent historical recommendation transitions.

## Consistency correction

Changed derived policy is persisted before delivery, without LLM or cache reset.
Unchanged hits remain read-only. Matching cached policies refresh before the
already-delivered drop, retaining identity/history without another vacancy send.
The actual delivery boundary independently rejects missing/SKIP recommendations
and delivered identities. Prepare's SKIP/lifecycle gate is unchanged. A future
blocked SKIP callback best-effort removes that card's Prepare control, retaining
manual actions; no proactive live edits or sends were performed.

Future target sends save a prepared snapshot in the existing prepare-cache table:
public text, evaluation, recommendation and hash. A prepared snapshot alone is not
a confirmed delivery. New bounded recommendation observations are explicitly
timestamped when observed; they do not reconstruct old events.

Synthetic regressions cover identity lookup/no-op hits, changed delivered policy
without resend, direct send-boundary SKIP rejection and blocked-card markup. The
prior test requiring stale disk policy was strengthened to require persisted
identity recommendations and unchanged technical evaluations under the new task.

Selection/scoring fixes and final replay results follow in the next checkpoint.
