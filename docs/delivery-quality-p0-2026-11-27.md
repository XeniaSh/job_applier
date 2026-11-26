# P0 delivery quality and recommendation consistency — 2026-11-27

## Final RETAIN acceptance corrections

The three bounded acceptance corrections supersede the lifecycle/evidence limits
of the earlier implementation below. No additional audit, mass replay, LLM call,
production write, Telegram send or source integration was performed.

- **Changed descriptions:** the generic pipeline compares a valid saved SHA-256
  description hash. A different hash follows ordinary bounded analysis; an equal
  hash reuses the cached evaluation. Legacy seen entries without reliable hash
  evidence remain untouched. Failed analysis does not advance the saved snapshot,
  so the change is retryable. A failed send reuses the successful new analysis.
  Any existing delivery identity blocks resend, including Prepared/Applied/
  Skipped states; explicit Applied/Skipped history also blocks sending without
  a delivery row. New evidence can release a previously unsent RETAIN vacancy.
- **Habr persistence:** cached `analyze` and `_resolved` policy calculations both
  refresh the existing analysis cache when derived policy changes. Original
  technical evaluations stay preserved; unchanged refreshes do not rewrite the
  file. Existing pool/freshness/delivery checks and analysis bounds remain.
  The runtime delivery lookup recognizes any previous card and explicit
  Applied/Skipped history, so terminal jobs do not re-enter the pending batch.
- **Restriction evidence:** current feasibility records whether geographic and
  work-authorization restrictions are verified from explicit source wording,
  separately from unverified cached extraction flags. Plain country addresses do
  not prove an existing-rights requirement. Export-licensing country lists do not
  establish hiring restrictions or personal ineligibility. Verified English/
  Russian restrictions remain effective, including local-only Wise transfer
  conditions. Unverified flags keep CHECK_MANUALLY, but cannot veto protected
  CIS/Russian-speaking/Habr or NZ routes by themselves. A verified
  local-only restriction also remains RETAIN for NZ unless a supported alternative
  route is evidenced. A plain NZ location is not such a restriction. Non-priority routes
  without positive employment evidence remain RETAIN/UNKNOWN, with an explicitly
  unverified explanation. A genuine unrestricted worldwide route is preserved
  alongside an export-licensing notice. None of these fields proves personal
  citizenship, residence, authorization or visa eligibility.

Provenance defaults are backward compatible. Target/Habr caches round-trip the
new booleans; generic analysis snapshots carry the provenance summary. Target
diagnostics expose it; active delivery rendering labels unverified restriction
warnings. Old Telegram cards and original technical evaluations are not rewritten.

For Elastic 8259062's existing evidence, CHECK_MANUALLY/RETAIN remains appropriate
for the unconfirmed non-priority Spain employment route; its cached authorization
flag must not be treated as an explicit verified requirement. The earlier
40-case ledger remains the **earlier scenario**, not a newly repeated replay or
a claim that all of its restriction flags were source-verified.

Focused verification uses synthetic fixtures and isolated SQLite, covering
changed/unchanged hashes, sponsorship release, both failure retries, all prior
delivery states and explicit user decisions, both Habr refresh paths/no-op saves,
cache restart, CIS/NZ protection, actual restriction wording and provenance-aware
display. No full regression-suite run was performed. The previous lack of a
dedicated RETAIN inbox/status is unchanged and is outside these bounded fixes.
Recognition remains conservative and finite; unusual clauses can still need
manual confirmation. Existing technical IGNORE/domain/seniority protections are
not automatically overturned.

Verification: 139 focused tests pass (29 new lifecycle/evidence cases plus the
directly affected pipeline, Habr, feasibility, cache, selection, rendering and
Wise/Elastic integration regressions). Ruff and diff checks pass.

Independent consistency commit `55d1c59` is already applied to main as
`7321e8bc4fca11c5149f9790ea70e2669ff146ae`. Remaining order: `78e431c`,
`a7969f2`, then the focused RETAIN lifecycle/evidence correction commit containing
this addendum. No cache reset or bulk reanalysis flag is required.
Main compatibility was checked in an isolated archive of that main plus both
pending commits and this correction: all 25 affected files match the worktree;
31 focused lifecycle/evidence and Wise integration cases pass there. No refs or
main working-tree files were modified.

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
flags (not proven personal facts): Spain, hybrid, required local rights, visa/relocation **unknown** and location
restrictions. This old reason proves neither missing candidate rights nor an
explicit sponsorship refusal.

The recent policy changed unknown personal authorization from SKIP to
CHECK_MANUALLY. The current helper reproduces that change from the same cached
evaluation and matching description. Rediscovery used the new recommendation
**in memory only**; Prepare's identity lookup read the old stored SKIP. This
snapshot mismatch reproduces on **35/39** matched ATS cases. Prepare's protection
correctly explains the user's blocked message; it must remain intact.

The production snapshot had no per-entry decision/change timestamp or delivered recommendation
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

## Decision pipeline and confirmed selection defects

Target watchers normalize source/ID/URL, apply existing title/domain gates,
deduplicate delivery identities, rank and reuse hash-matched evaluations.
Technical matching is **deterministic**: the LLM extracts requirements, not the
numeric score. Mandatory skill weights come from the existing skills profile
(unknown weights default to 1); preferred requirements contribute 0.3 times their
weight. Percentage is matched weight / total weight. The 85/65 cutoffs remain
unchanged. JVM evidence, experience and role caps constrain the technical
decision. Feasibility, candidate constraints and seniority determine
APPLY_NOW/CHECK_MANUALLY/SKIP. Previously both positive labels were routinely
delivered, even for unresolved non-priority countries. Prepare independently
resolves the persisted recommendation and refuses SKIP. The diagnostic bucket
`llm_ignore` names a technical IGNORE; it does not establish a fresh LLM call.

Confirmed defects and corrections:

- **Weak technical fallback:** the matcher raised IGNORE to POTENTIAL whenever
  JVM evidence was absent, even without relevant backend responsibilities.
  Sparse fallback now needs positive backend/JVM evidence, an actually matched
  JVM skill and no critical blocker. FULL-card title promotion cannot rescue
  IGNORE or critical specialization mismatches. No global threshold was raised.
- **Pinterest [8230778](https://www.pinterestcareers.com/jobs/8230778/sr-security-software-engineer-security-operations/):**
  cached POTENTIAL, 9.7% (1/10.3), generic CI/CD overlap and cloud-security gaps.
  The posting centers on AWS security architecture, Terraform/IaC and governance;
  US-based applicants only, without relocation assistance. Technical and
  employment issues are independent. The old fallback let it remain manual;
  broad lead warnings obscured the mismatch. Core security engineering is now
  decisive when the effective skills profile does not evidence it. Cached
  sponsorship=no is not independent proof of a public visa-refusal sentence;
  no relocation is not the same claim.
- **Reddit [8106246](https://job-boards.greenhouse.io/reddit/jobs/8106246):**
  Java satisfies the alternative language requirement. New extraction supports
  mandatory/preferred OR groups; old flat lists are corrected from high-confidence
  clauses, including the actual semicolon-introduced list. A separately required
  language remains mandatory. Original mandatory/preferred inventories were not
  persisted, so the precise 86.4% denominator cannot be recalculated. Incorrect
  C++/Go/Python gaps are removed and that legacy percentage is withheld with an
  explanation, rather than replaced with an invented score. Its duties develop
  messaging infrastructure itself: Kafka application usage does not prove that
  experience. This becomes a technical review hold, independently of US remote
  restrictions.
- **Habr [Extyl 1000167904](https://career.habr.com/vacancies/1000167904):**
  delivered STRONG 85% (37.4/44), despite required CFT platform knowledge in the
  title and mandatory section. Generic Java/SQL overlap cannot establish that
  specialization. A narrow evidence-based guard yields IGNORE/SKIP when that
  capability is not evidenced; ordinary banking/payments and incidental mentions
  of a client's platform remain unaffected.
- **Core languages and ML:** mandatory Go/C++/Python cannot be offset by Java,
  Kafka or Kubernetes overlap. Preferred languages stay preferred; Java OR Go
  remains compatible. Primary production ML/model engineering requires evidence
  beyond Java backend LLM API integration. The latter remains supported.
- **Warnings:** full-time employment and ordinary healthcare benefits are
  suppressed in new/legacy display paths. Eligibility, sponsorship and exceptional
  contract warnings survive. Architecture/mentoring alone no longer means Lead;
  explicit lead/management evidence remains. Description warnings no longer
  incorrectly cite the title section.

No candidate experience or legal status was added. Nationality, residence, phone,
temporary location and employer office were not used to infer work rights.
Elastic's public export-control clause does not itself establish missing personal
authorization or an explicit sponsorship refusal; its cached required-rights flag
must not be mistaken for verified personal ineligibility.

## Delivery policy: retain unknowns without routine noise

The small shared helper records three dimensions using existing evaluation and
feasibility objects: technical MATCH/REVIEW/MISMATCH, vacancy-side employment
SUPPORTED/UNKNOWN/RESTRICTED, and ROUTINE/RETAIN/SKIP delivery. These are diagnostic
dimensions, not a new scoring system or application permission.

RETAIN means preserved for low-priority/manual inspection, **not confirmed
ineligibility**. Explicit country/local-rights limits without evidenced alternatives
and non-priority locations with unknown sponsorship/relocation no longer produce
routine cards. CHECK_MANUALLY remains the recommendation for unresolved personal
compatibility; it is no longer synonymous with routine delivery.

Explicit worldwide remote, evidenced sponsorship and supported international
relocation remain candidates for routine delivery, subject to existing gates.
Local-only visa transfers do not prove a general alternative. Relocation cannot
override visa refusal or required existing rights. Generic remote never proves
worldwide eligibility. Relevant Russian-speaking/CIS priority lanes and Habr keep
unknown cross-border arrangements manual and deliverable; NZ keeps unknown
sponsorship manual. Explicit restrictions remain separate. An unspecified vacancy
location is not guessed to be a non-priority country.

Derived selection is saved in the existing target cache. Logs count `retained`
and `retained_cached` separately from SKIP. Existing target diagnostic text/JSON
exposes selection and technical blockers/review points. A final existing
recommendation veto (for example excluded Lead) also records SKIP while retaining
its independent technical MATCH/REVIEW dimension; it cannot appear ROUTINE in
diagnostics. This is retention in
existing state, not a new queue, quota or review inbox. Company/country priority
metadata remains in the existing target configuration.

## Bounded before/after evaluation

Per-case ledger: [replay](delivery-quality-p0-replay-2026-11-27.md).

| Cohort / comparison | Result |
| --- | --- |
| 39 hash-verified ATS caches: stored label vs pre-P0 current policy | 35 SKIP → CHECK; four CHECK unchanged |
| Same 39: pre-P0 current policy vs fixed selection | Pinterest CHECK → SKIP; 38 CHECK retained without routine delivery |
| Recent Habr Extyl: saved technical evaluation + reconstructed policy | STRONG → IGNORE; reconstructed CHECK → SKIP |
| Combined 40-case routine-delivery scenario | 40 before → 0 after; 38 RETAIN, two SKIP |
| Prior 12 Habr JVM controls, conditional STRONG technical assumption | 11 CHECK/ROUTINE; Extyl SKIP |
| Prior ten NZ categorical cases, no new score | Six existing CHECK cases remain deliverable; three IGNORE and one excluded Lead stay SKIP |

The 40→0 result reflects a concentrated already-delivered burst, with restrictive
cached geographic flags on all 39 ATS jobs. It is **not** an estimate of future
production yield, precision, recall or application outcomes. No Telegram sends,
historical rewrites or removals occurred. Label changes compare reproducible
policies, not invented past delivery snapshots. Habr technical-assumption and NZ
categorical controls have explicitly different evidence; neither is a new LLM
assessment. Habr controls are not 11 guaranteed applications. Incomplete IRLIX
text and unknown end-client/contract arrangements still need manual review.

False-negative risks remain: legacy geographic flags can be over-extracted;
original LLM requirement inventories are absent. Unusual formatting can evade
the narrow OR/preferred parser. Generic overlap cannot prove engine/compiler or
mobile specialization; the sampled Android role warrants role review and is held
by geography, not relabeled as proven technical SKIP. Missing specialist evidence
does not prove personal incapacity. Technical review holds can contain genuine
stretch opportunities.

There is **no confirmed false-negative reversal** in this delivered-only sample.
The earlier Halter Field Operations/People Ecosystem boundary cases remain
unresolved as recorded in TASK-093; no old IGNORE was promoted on guessed facts.

## Verification and installation

The combined focused regression set passed 828 cases across selection,
company-watch/provider/cache, pipeline, Telegram/Prepare, Habr, resume and title
tests. Six later boundary/observation/semicolon/Elastic-resolver/missing-profile/
final-veto cases passed in narrow runs: 834 unique cases. One existing worker fixture emits a missing
`resume_profiles.yaml` thread warning; it was not masked or fixed by changing
production behavior. Ruff passes changed code and new/touched policy tests;
two pre-existing E731 lambda findings remain in unrelated sections of
`test_vacancy_analyzer.py`. No full suite or live test ran.

No new flag or global threshold configuration is needed. Installation uses the
existing skills, constraints, company-priority/domain configuration and all four
resumes. SmartRecruiters Prepare stays default off. Nothing was installed,
restarted or activated by this task.

After review, apply consistency first, selection second and the narrow final
recommendation-veto diagnostic correction third, then the normal
installation/restart procedure. Do not use `--refresh-cache`, remove seen state
or reset caches. Normally encountered hash-matched target entries refresh derived
policy without LLM, including delivered identities; unchanged state is not
rewritten. Legacy technical evaluations remain preserved. New generic snapshots
carry a description hash so matching seen entries can refresh without reanalysis;
legacy seen entries without matching evidence stay untouched. Habr keeps its
existing hash cache and bounded backlog. No historical resend or proactive old
card edit occurs. Blocked SKIP callbacks best-effort remove only stale Prepare
controls; explicit Prepare continues to enforce SKIP.

Compatibility is verified against main `cb8304d44505ea87abda7e058d41c78c9828d927`
in an isolated archive with patches, without moving/modifying refs (204 focused
integration tests passed there, plus the final exact Elastic resolver regression).
Only the three
P0 commits are required there; older Habr/policy/SmartRecruiters work is already
installed. Unrelated launcher/research commits are excluded.
