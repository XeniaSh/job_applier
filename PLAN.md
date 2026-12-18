# JobApplier — Implementation Plan

## P0 — VPS production deployment (2026-12-02)

Completed: production migrated to the existing Cherry Servers VPS (cutover at
`8f324be`); the MacBook checkout is local integration only and its sleep no
longer interrupts discovery. Browser-free Linux deployment (Python 3.13 via uv,
`uv sync --frozen --no-dev --no-install-project`, no Playwright browsers) under
the dedicated `jobapplier` account with systemd resource limits (MemoryHigh
300M, MemoryMax 400M, MemorySwapMax 256M, CPUQuota 60%) and a persistent 1 GiB
swap. Target Companies discovery and ATS Prepare disabled independently
(Stage 0 switches); LinkedIn, HH, Habr and Uzum discovery active; Target
Companies chat authorization preserved. Database, checkpoints, history,
outcomes and quotas preserved; credential checks passed; daily verified
backups enabled; 22 clean initial cycles; OpenVPN and Sing-box unchanged.
Deployment files, deploy/rollback and backup-download tooling are versioned in
`deploy/`; the three-environment workflow is in `docs/agent-workflow.md`.

Evidenced since cutover: 12 HH cards delivered (0 Telegram errors), first
real LLM analysis (9 LinkedIn vacancies, 0 errors; held by the exhausted
daily manual-review quota as designed), and 12 live Applied/Skip actions with
attempts recorded; standalone Cover letter confirmed by the user in Russian
and English after the Russian fix. Open acceptance checks: delivery of an
LLM-analysed card; existing Target Companies card actions and Undo; Get
resume and Other profile; Cover letter regeneration; outcome updates beyond
`applied`; memory under a busy batch; 48-hour stability. Resource limits and Target Companies
reactivation will be reviewed after real workloads. See
[VPS production deployment](docs/vps-deployment.md).

## P1 — Vacancy delivery throughput (2026-12-03)

Installed after the zero-delivery diagnosis (infrastructure and collectors
healthy; the midnight reset spent the whole LinkedIn manual-review quota on
carry-overs, blocking 17 new STRONG cards). Production configuration:
`LINKEDIN_MANUAL_REVIEW_DAILY_LIMIT=20`,
`LINKEDIN_MANUAL_REVIEW_CARRYOVER_DAILY_LIMIT=5`.
- Fresh-first scheduling: vacancies first discovered on the current
  Pacific/Auckland day go first and may use every slot; carry-overs at most 5
  per day; no time-of-day rule; first discovery from
  `application_history.first_seen_at`; direct employers rank before named
  recruiters/aggregators.
- Shared mandatory spoken-language guard on every route (fixes the Mandarin
  Speaking NZ false positive); HH stack-only and spaced-hyphen AI titles;
  mixed Java/DevOps titles keep Java evidence.
- Observability: total and manual-review sends, fresh/carry-over split,
  quota blocks, backlog size/age, no-card email messages, reconsidered
  counter; `seen_jobs.seen_at` keeps the first value.
Deployed 2026-12-03 23:08 NZ (first cycle: 15 fresh cards, 0 errors).
NZ priority lane installed with `LINKEDIN_NZ_REVIEW_DAILY_LIMIT=5`: incomplete
NZ POTENTIAL cards with credible software-engineering titles, separate quota,
fresh first, "CHECK_MANUALLY — NZ priority; stack unknown."; NZ STRONG keeps
the ordinary route. Language guard: an optional language no longer cancels a
mandatory one in the same clause. First NZ lane cycle sent 5 cards (Halter,
Air New Zealand, Randstad, Xe.com, Workday; 0 errors).

Targeted recovery (2026-12-03): `deliver-stored-vacancy` installed (one stored
vacancy, current safeguards, vacancy-specific POTENTIAL/Lead overrides, normal
delivery path; see [docs](docs/deliver-stored-vacancy.md)), together with
symmetric send ownership: every normal send now claims `SEND_PENDING`
atomically before Telegram, so recovery and discovery cannot both send (not
exactly-once: a crash right after a successful send can still duplicate).
Recovered: HH ru-140014326 "Java Spring (Финтех)" (message 1107), Habr
1000163829 Yandex 360 B2B Java with the POTENTIAL override (1108), LinkedIn
4494482053 Datacom "Technical Lead – Java / Spring Boot" with the POTENTIAL and
Lead overrides (1109), and HH ru-139263957 "AI - разработчик" (1110), sent
after HH recovery cards gained the "current availability is unconfirmed"
notice (ru-140014326 was sent before that fix and lacks the explicit line).
All four approved recoveries are complete: no duplicates, no pending
reservations, checkpoints and daily quota ledgers unaffected. Technical debt: 322 full-suite
failures in the local development environment (browser autofill and missing
local `resume_profiles.yaml`), identical before and after this change. See
[policy and configuration](docs/linkedin-manual-review.md).

## P1 — Barcelona salary benchmarks (2026-12-14) — closed

Installed and accepted (bb3007e), then corrected: Blu Selection Barcelona Salary Guide 2026 (web page FAQ,
data last updated November 2026, observed 2026-12-14): Java Developer and AI Engineer, gross annual base
salary in the guide's 1–3, 4–7 and 8+ years-of-experience bands. The guide is Barcelona-only, so the
entries apply only when the vacancy location names Barcelona, never to the rest of Spain. An open-ended
minimum ("5+ years") selects the band containing the minimum. A bounded range selects a band only when it
falls within one; a range spanning several bands shows those bands without a copyable figure. With no
stated experience every band is shown for information, and title seniority is never mapped to a band.
Java-specific benchmarks (every market) are never used for named non-JVM stacks (Go, Python, .NET...) and
are only labelled informational proxies for Kotlin/Scala vacancies or backend vacancies naming no language.
The suggested figure is shown as a calculated expectation (source median, or range midpoint when none,
plus 35% of the distance to the top), never as a median. The source does not state the contract type, so the figures serve
employment vacancies (labelled) but never B2B, contractor, hourly or daily terms. Remote Barcelona roles
keep the figure with an approximate caveat. Employer-stated salary still comes first. The guide has no
Kotlin or generic-backend figures. Regression: Marfeel "Java Developer" (Barcelona, no description) now
shows the three Java bands instead of "unavailable". See [salary estimates](docs/salary-estimates.md).

## P1 — Language-agnostic HH vacancies (2026-12-13)

Installed: a capped CHECK_MANUALLY lane for generic engineering HH titles ("Разработчик", "Developer",
no stack named) from the saved searches in `config/hh_language_agnostic_searches.yaml` (by saved-search
ID or exact query text), labelled "Language-agnostic search match; actual stack unknown". It has its own
ledger with 2 cards per NZ day. Cards over the limit stay retained and are offered again on later days
while first seen within the 7-day manual-review window. Fresh cards come first; carry-overs use at most
one slot a day. No other quota is used. The search is provenance only. Generic titles from other
searches, title rejections, domain exclusions and candidate blockers are unchanged.
Full-description matching: an explicit "any object-oriented / any programming language" requirement is
met by verified Java/Kotlin and is STRONG-eligible without Java in the vacancy. An employer's own
language is not a gap unless prior experience is required. Technologies the employer only says it uses
are optional. Mathematics is supported by academic numerical modelling (general requirements only).
Generic networking is partial with application-level protocol evidence; low-level network programming
stays a gap. The MPL regression case is POTENTIAL (83.3%), accepted without threshold changes.
Pending (user): create the two saved searches on hh.ru and add their numeric IDs to `search_ids`. See
[HH email discovery](docs/hh-email-discovery.md).

## P1 — Salary estimates without LLM guesses; sourced benchmarks (2026-12-12)

Installed: the 💰 Salary action never calls an LLM. Order: the employer's stated salary (a single figure
or an open-ended range is never widened), then a verified benchmark, otherwise "reliable salary data is
unavailable" with no figure. Guesses cached by earlier versions are never read (not cleared). Unstated
seniority stays unknown and assumptions are labelled. Benchmarks record pay components, publication
versus observation dates, an ungraded level (never equated to Middle), a general software-development
family used only as a labelled fallback, and an optional confidence cap. A benchmark whose source does
not state gross/net (Habr Career, Russia) is market data for information only, without a copyable
figure. Permanent salaries are never converted into contractor, day or hourly rates. Added: Robert
Half 2026 NZ (Software Developer, Senior Software Developer, AI Engineer) and AU (Java Developer, Senior
Java Developer, AI Engineer) gross base salaries; Habr Career Russia Middle applied AI engineer (low
confidence); Russian Java and general-backend entries re-observed with the Russia filter. Kazakhstan, Uzbekistan and
contractor rates stay without estimates. See [salary estimates](docs/salary-estimates.md).

## P1 — Applied AI framework gaps and application language (2026-12-11)

Installed: in applied AI engineering roles an unverified FastAPI/Django/Flask is an ordinary gap
(POTENTIAL at most, never claimed) when Python meets the required strength; commercial or multi-year
Python, ML/model training and other stacks stay blockers, ordinary Python backend roles are unchanged.
Flattened bullet lists are split into separate requirement clauses (an open alternative in one item no
longer made a mandatory years-of-Python requirement optional). The application language follows the
employer's application, not the aggregator listing (`app/application_language.py`): explicit
requirement, verified original posting/form, original content, then the listing as an unverified
fallback. Habr "Откликнуться у компании" pages record the external application and posting country (the
robots-disallowed redirect is never followed); a Russian listing for a job outside Russian-language
countries assumes English, unverified and shown on the card; the resume switches between Russian and
international resumes of the same specialization. Cover-letter precedence: user choice, explicit
requirement, verified language, complete original vacancy, then pasted text (which improves only an
uncertain fallback). Get resume and Prepare follow the stored evaluation. See
[Habr Phase B](docs/habr-career-phaseb.md#application-language-2026-12-11).

## P1 — Habr Career coverage and POTENTIAL review (2026-12-10)

Installed after a read-only audit (collection, pagination, enrichment, freshness and
dedup worked; supply was filtered to Java titles and POTENTIAL had no path). Queries are
`Java, Kotlin, LLM, AI Engineer` (remote only). A Habr-only prefilter admits Java/Kotlin
titles, applied AI engineering titles without Java/"backend", and generic Software/Backend/
Full-stack titles with Java/Kotlin evidence; research, data science, vision, annotation,
incompatible languages, unrelated Python, QA, mobile, infrastructure and junior/lead stay
out; other sources keep the shared title filter. Relevant Habr POTENTIAL matches get
CHECK_MANUALLY cards (2 per day, existing `ManualReviewQuota`, reserve-before-send; only
analyses after activation, cached results without new LLM calls, no redelivery). Mandatory
multi-year/commercial Python stays a blocker, including spelled-out years; practical Python
satisfies a plain requirement. Detail-page waits are bounded to three polls. Poll, batch and
outcome logs give prefilter, cache, review, delivery and deferral counts. See
[Habr Phase B](docs/habr-career-phaseb.md#coverage-expansion-and-potential-review-2026-12-10).

## P1 — Standalone cover letters on Claude Sonnet 5.5 (2026-12-09)

Installed: standalone cover letters use `COVER_LETTER_LLM_MODEL`
(production: `anthropic/claude-sonnet-5.5` via OpenRouter; unset falls back to
`LLM_MODEL`). Vacancy analysis, resume selection, salary estimates and ATS
Prepare stay on `LLM_MODEL`. Claude requests use low reasoning effort
(reasoning is mandatory on OpenRouter for this model), no temperature, 2,048
output tokens and a strict JSON schema with `require_parameters`; one bounded
rewrite, same model, no fallback. Reasoning tokens, cost and finish reason are
logged. The standalone prompt was rewritten for natural, concrete letters and
no longer receives the profile's short-letter/greeting section. Factual
validator corrections: scope-specific durations, strict "more than N",
calendar years, employer names, natural closings, precise missing-skill
rewrite hint. Final evaluation (3 requests, $0.093): all complete, valid
JSON, 0 reasoning tokens, about $0.03 per letter. Live acceptance (real
letters in Telegram, Regenerate, PDF/DOCX of new letters) is user-run. See
[model selection](docs/standalone-cover-letter.md#model-selection-and-request-settings-2026-12-09).

## P1 — Application convenience: cover letter files and salary estimates (2026-12-04)

Installed: standalone cover letters export as PDF/DOCX from the stored letter
version (`standalone_cover_letters` in `jobs.db`, rendered on demand, no LLM;
PDF Cyrillic via `fonts-dejavu-core` on the VPS), and an advisory on-demand
💰 Salary action on every card (employer salary first, then a sourced,
versioned benchmark registry; no filtering, routing or quota effect). See
[cover letter export](docs/standalone-cover-letter.md) and
[salary estimates](docs/salary-estimates.md). Manual acceptance with real
vacancies is user-run.

## P1 — Tailored cover letters and simplified Telegram flow (2026-12-04)

Installed: standalone letters use a dedicated prompt and validator with
verified private career facts (`candidate_facts.local.yaml`, ignored; synthetic
example committed): employment periods (total experience = their union),
verified titles, domain/employment/leadership durations, education, and
technology levels (commercial, limited, familiarity, personal project,
academic, proof of concept), allowed links and "do not claim" statements.
Generic letters were caused by missing career facts plus the short Prepare
rules; ATS Prepare is unchanged. The cover letter is generated automatically
4 s after a pasted description (split pastes supported); the description is
stored before the pasted messages are deleted; restart and failure keep it.
The tracked `candidate_profile.md` was not changed: the standalone prompt
overrides its short-letter preference. Live acceptance (real letters and
Telegram cleanup) is user-run.

## Follow-up — deploy.sh and ignored private files (recorded 2026-12-04)

Not implemented. During the 2026-12-04 deployment the private
`candidate_facts.local.yaml` had to be moved out of the VPS checkout
temporarily because `deploy.sh` refuses any `git status --porcelain` output.
Likely cause, to confirm: the file was installed while the deployed commit's
`.gitignore` did not yet ignore it (it showed as untracked); once the ignore
rule was deployed the checkout was clean with the file in place. Investigate
and document the procedure for introducing new private files (ignore rule
deployed first, or an explicit allowlist) without weakening the safety check.

## P1 — Simplified Salary reply and immediate description input (2026-12-04)

Installed: 💰 Salary answers with one copyable expectation (amount, currency,
period, compensation type only when known): employer's stated salary first,
then the verified benchmark, then at most one approximate LLM estimate (only
on the button press, currency fixed by the country, cached 30 days per
vacancy). Unknown market or hourly/part-time terms get a brief reply with no
invented currency. Cover letter without a description opens the description
input immediately (only "Generate without description" and "Cancel"; the
redundant Paste button is gone, older callbacks still work). Live acceptance
is user-run.

## P1 — Target Companies reactivation and efficiency (2026-12-05)

Installed: `TARGET_COMPANIES_ENABLED=true` on the VPS (configuration only;
ATS Prepare and SmartRecruiters Prepare stay disabled, no browser processes).
67 employers via Greenhouse/Ashby/Lever/Datacom/Wise; the first runs analysed
60 new vacancies and delivered none (all rejected or held back by existing
rules). Efficiency changes:
- Independent cadence: `TARGET_COMPANIES_INTERVAL_SECONDS` (default 3600),
  persisted attempt time, non-overlapping; email polling stays at 5 minutes
  (one email cycle per hour still waits for the Target Companies run, which
  shares the pipeline thread).
- Memory: no leak; glibc retained ~50-90 MiB after the Greenhouse JSON peak.
  `malloc_trim(0)` after each run returns it; the hourly peak itself remains.
- Greenhouse checks the title before converting HTML (CPU 21 s -> 5 s per run,
  identical results).

## P1 — Requirement parsing and skill matching fixes (2026-12-06)

Installed for all sources (see [requirement parsing](docs/requirement-parsing.md)):
optional markers ("(Bonus)", "ideally", "is a plus", "advantageous",
"preferred", "optional", Russian equivalents) cover only the segment they
mark; "technologies like", "e.g.", "at least one" are alternatives; open
lists ("or similar languages") and single example languages are not
must-haves; extracted skills mentioned only inside example lists become
optional; genuine required languages still block. REST/RESTful API(s),
Postgres, K8s, Apache Kafka, Spring Framework, JPA and RDBMS variants map to
one skill with one-way implications (Spring Boot => Spring, PostgreSQL/
Oracle/MySQL => SQL and relational databases); generic "APIs" is not REST
evidence. Conflicting-stack rejections name the technologies or say the stack
is unknown. Thresholds, geography, routing, quotas and delivery unchanged; no
cache entries were invalidated and nothing is re-sent. Items 1-3 of the
backlog below are resolved for new analyses and legacy (logic < 2) cache
replays. Follow-up fix (2026-12-06): "e.g."/"i.e." no longer end a sentence, so
"(e.g. Java, Python)" stays an example list (a cached Wise ML platform vacancy had
been moved from RETAIN to SKIP by a false Python blocker; never delivered).

Remaining limitations:
- logic-v2 cached blockers, stored IGNORE decisions, gaps, scores and reason
  texts are not recomputed without fresh analysis (targeted reconsideration
  below; dry-run estimate 2026-12-06: 18 identities with a stale language
  blocker, 18 LLM calls);
- a trailing optional marker splits off the required part only when that part
  has a requirement word (required, must, strong…) followed by a comma;
- matching uses the public skills profile, not the private verified facts.

## P1 — Salary market resolution and interactive input (2026-12-06)

Installed (see [salary estimates](docs/salary-estimates.md)): the Salary button
resolves the compensation market deterministically from a user-confirmed
market, the structured location, or employment-location statements in stored
descriptions (vacancy, Cover letter paste, Salary paste); headquarters,
offices, customers and incidental mentions are ignored, and "remote" alone is
not worldwide. An employer-stated salary is shown even without a market.
Otherwise the market input opens at once (Cancel only) for a country/region
with contract and period ("Poland, B2B", "NZ, contractor, hourly", "Worldwide
remote") or a pasted description; one short question when ambiguous. Input
sessions are bound to chat, sender and vacancy, debounced, stored before
deletion, cleaned up after the result, retried after failure and recovered
after restart; Salary and Cover letter inputs never consume each other.
Estimates: employer figure, a verified benchmark of the same contract type,
or one cached LLM request (currency fixed by the market, USD/EUR labelled
conventions for worldwide/regional remote); B2B invoice amounts and
contractor rates are never shown as take-home pay; part-time monthly totals
only from a stated workload. Cache per vacancy, market, contract, period and
workload; "🌍 Изменить рынок" corrects the market. Advisory only.
Remaining: no regional or contractor-rate benchmarks (model estimates);
about 35 countries plus 5 regions recognised; part-time days per week are not
converted. Follow-up fix (2026-12-06): contract type and pay period are read from
descriptions only in explicit compensation wording ("B2B SaaS" or "monthly active
users" no longer count); short manual replies keep the flexible reading. Live
acceptance during normal applications is user-run.

## P1 — Verified candidate experience in vacancy matching (2026-12-06)

Installed (see [requirement parsing](docs/requirement-parsing.md)): deterministic
matching reads verified technology levels from the private candidate facts
(the cover-letter source; the LLM analysis prompt never sees candidate data and
is unchanged). Requirement strength (awareness, general, hands-on, commercial,
years, advanced) decides yes / partial / no per level: practical personal or
academic experience counts unless commercial, years or advanced experience is
required; limited and proof of concept are partial; familiarity only
satisfies awareness; nothing verified stays a gap. Technology-specific years
are never inferred from total experience (only core skills, up to the verified
total). Non-JVM stack rules count only genuine mandatory requirements; roles
accepted through verified experience are capped at POTENTIAL. Missing or
invalid facts keep the previous behaviour. No thresholds, geography, quotas or
caches changed. Read-only evaluation: 134 legacy cached replays change blockers
but stay SKIP; 22 logic-v2 identities (plus 18 from the parser fix, partly
overlapping) are an upper-bound candidate set for the targeted reconsideration.

## P1 — Geography, relocation and sponsorship evidence (2026-12-06)

Installed (see [geography routing](docs/geography-routing.md)): sponsorship and
relocation statements are read with negation and conditions in the same
clause (refusals are never offers; "may be available", questions, missing
information and export-licence wording are neither); "must be based in X" for
an office/hybrid role is local presence (relocation can satisfy it), while
"must already/currently be based in", residents-only, remote-within and
remote-role presence stay restricted scopes; existing/unrestricted working
rights are work-authorization requirements. Delivery reasons name the
evidence (technical mismatch, explicit refusal, work-rights requirement,
restricted scope, local presence, sponsorship not stated). Priorities, quotas,
thresholds and domain exclusions are unchanged; no new delivery lane.

## P1 — Vacancy availability and resume profile fallback (2026-12-06)

Installed. Availability (see [vacancy availability](docs/vacancy-availability.md)):
OPEN / CLOSED / EXPIRED / UNKNOWN / TEMPORARILY_UNAVAILABLE from complete,
successful Target Companies board responses already fetched by discovery
(no extra requests, no LLM, no schema change); two consecutive absences close
a vacancy, failed/partial/truncated, empty or mass-disappearance responses never
count; explicit closure wording and passed deadlines keep listings out of
analysis and delivery; deliver-stored-vacancy refuses CLOSED/EXPIRED; LinkedIn,
HH, Uzum stay UNKNOWN; Habr keeps its detail state. Resume profiles: only
registered profiles are recommended; a missing variant (e.g. ai_backend_ru)
uses the closest registered one (same specialization in the preferred resume
language first), consistently on cards, Get resume and Cover letter, also for
cached recommendations; the cover letter language stays independent; unknown
ids and missing PDFs still require manual choice; Other profile unchanged.

## Target Companies: Elastic disabled (2026-12-08)

Installed: Elastic's entry in `config/target_companies.yaml` is `watcher_type: manual` without `ats`,
so no watcher collects it (roles frequently require hands-on distributed storage, low-level indexing and
storage performance work). History, application records and deduplication state are kept; Elastic
vacancies from LinkedIn/HH or other sources are not blacklisted. Re-enable by restoring
`ats`/`watcher_type: greenhouse`.

## P1 — Target Companies review lane and repost safeguard (2026-12-07)

Installed and activated with `TARGET_COMPANIES_REVIEW_DAILY_LIMIT=5` (see
[geography routing](docs/geography-routing.md)): STRONG matches held back only
because sponsorship/relocation is not stated, in AU, UK, CA, EU/EEA, CH, SG or US
(employment location, not headquarters), OPEN with availability confirmed within
24 hours, never delivered/applied/skipped, analysed after the persisted activation
time; separate daily ledger independent of the LinkedIn 20 / 5 / 5 quotas; cards
state that sponsorship and employment eligibility are not confirmed. Historical
cache entries never qualify. Repost safeguard (both Target Companies routes, before
analysis): same board, employer, normalized title, normalized location and exact
stored description hash as an identity already delivered, applied to or skipped,
with a substantial description; requisition id or title/location alone never
merges vacancies; ambiguous cases are kept. At installation it matched five open
listings: the confirmed Wise reposts 744000165084109 (of 744000161282560) and
744000165084100 (of 744000162085909), plus Wise Contacts (Tallinn), Wise for
Enterprise (London) and Affirm International Payments (Remote UK).

## P1 — Targeted reconsideration of historical Target Companies decisions (2026-12-07)

Installed: operator command `reconsider-target-companies` (see
[geography routing](docs/geography-routing.md)). Dry run by default; `--limit`
(1–10) mandatory; `--execute` needs explicit `--id` values or one `--rule` and is
the explicit historical authorization (the review lane's activation boundary is
unchanged for the hourly cycle); availability, repost, delivery, domain, technical
and geography policies apply; the review lane's daily quota of 5 is shared;
`reconsideration:<source>:<id>` audit records; paid analysis only with
`--allow-analysis`, never repeated; the analysis cache is never written. Ambiguous
(CLAIMED/FAILED) sends are never retried automatically, and every Target Companies
send runs check-send-record under one inter-process lock.
Audit of 2026-12-07 (908 listed analysed vacancies): A 5, B 11, C 657, D 0, E 235.
Approved batches: A without analysis — Wise Fraud Handling (Budapest), Wise GBP
(Tallinn), Robinhood Developer Infrastructure (Menlo Park; developer tooling,
not trading), ClickHouse Cloud Operator UK only; B with at most five paid
analyses — Xero Operations (Auckland), GitLab Trusted Agentic Development
(Poland), Chime Jade, Stripe Core Technology (US remote), Affirm CIAM (US remote).
Excluded: both confirmed Wise London reposts, ClickHouse Cloud Operator US, Okta
Bengaluru, the six other group B candidates, additional postings of the same role
and every other historical vacancy unless separately approved.

## P1 — Durable Target Companies send claims (2026-12-07)

Installed: every Target Companies send (hourly, review lane, reconsideration) persists a
`TARGET_SEND_PENDING` placeholder before the Telegram request, inside the inter-process
delivery lock, so a crash after Telegram accepts a card can never re-send it. Ambiguous errors
keep `TARGET_SEND_UNCERTAIN` (review-lane slot kept); explicit refusals release the claim for a
later cycle. Operator command `resolve-target-delivery` (list; `--delivered [--message-id]` or
`--not-delivered` after checking the chat) runs under the same lock; `--not-delivered` releases
only today's lane slot. Unresolved claims are not counted as delivered in `application-stats`.
Next: a read-only Target Companies title census (authorized) to measure title-filter false
negatives before any filter change; then observe real application outcomes.

## P1 — Target Companies title-filter recall (2026-12-07)

Installed (see [title prefilter](docs/target-companies-title-filter.md)): census-confirmed
families for every employer (Software Developer, Software Development Engineer except in Test,
Application Developer/Engineer, Product Engineer, Member of Technical Staff, plain "Engineer"
titles with optional seniority/level/team, applied-AI engineer titles), never Lead titles or
specialist/customer-facing/other-occupation engineering; contextual department words (support,
finance, people, marketing, HR, talent, legal); API/Integration titles only with backend-integration
and without customer-facing description evidence; Member of Technical Staff is not the Staff level.
Census replay (9,842 listings): accepted 978 -> 1,049 (+71, none removed); expected one-off
analysis ~71 vacancies (~$0.21) through normal hourly discovery within the existing budgets
(30 per cycle, 10 per employer). Pending: first cycles analysing the newly admitted vacancies.
Next priority: observe real application outcomes (Outcome button) rather than expanding features.

## P1 — Cross-title duplicates, NZ-first analysis and worldwide-remote evidence (2026-12-07)

Installed: (1) cross-title duplicate suppression for current listings (equivalent titles:
Software Developer = Software Engineer, Sr. = Senior; same board, employer, location and
description after removing only explicit recruiter boilerplate; twin delivered/applied/skipped
or its exact repost; nothing persisted; log `dropped_equivalent`). Confirmed case: Wise for Banks
Developer II = delivered Engineer II; Cash Management Developer (Senior I band) stays distinct.
(2) Analysis selection ranks the vacancy's own NZ employment location first regardless of
sponsorship (budgets, fairness and delivery ordering unchanged). (3) Worldwide remote is derived
from employment statements only; product slogans, visions, perks and relocation offers (Figma,
Roblox, Lyft, Stripe, Okta, Wise wording) and country-scoped remote no longer count; Supabase and
Canonical global statements still do. LLM-extracted remote types are unchanged.

## P1 — Research software engineering direction (2026-12-07)

Installed (see [research software](docs/research-software.md)): research/scientific software titles
and ambiguous research titles with software-engineering descriptions (title-only cards stay
uncertain and POTENTIAL); academic grades are not commercial seniority; research matching needs no
Java/JVM evidence and may be STRONG, while verified levels still apply (academic Python is never
commercial or years-based; unverified C++/MPI/CUDA/HPC stay gaps); mandatory PhD without an
equivalent route is held, preferred/equivalent PhD and Master's equivalence are noted, never
claimed; `research_software` / `research_software_nz` resume specialisation with java/ai fallback
(no PDFs registered yet); separate research lane, 3 cards/day (`linkedin_research_review_quota`),
after the ordinary route, the general manual-review lane and the NZ lane (NZ first; one card and one
quota per vacancy). Private facts gained academic skills and the degree level/field (VPS and Mac
copies synchronized). The user creates the LinkedIn research alerts separately.

Academic research false positives (2026-12-18, installed): a title-only Research Fellow card in ion
channel simulations reached the research lane as an "uncertain" ambiguous title. Academic titles
named by a scientific topic or grade without software wording, and descriptions with research
outputs but no software engineering duties, are now rejected; a mandatory PhD (also "about to
complete") rejects instead of holding; mandatory specialised scientific experience outside the
verified degree fields rejects ambiguous/academic roles and is held on explicit RSE titles.
Bare Research Fellow/Associate titles stay uncertain; engineering-for-research titles stay open
with a card note that ML/GPU/domain requirements are unverified.

Next research discovery tasks (not implemented):
1. Society-RSE job RSS (`https://society-rse.org/?feed=job_feed`).
2. jobs.ac.uk email alerts.
3. EURAXESS email alerts.
4. Additional sources based on observed results.

## Technical backlog — Full test-suite failures (recorded 2026-12-13)

Not investigated or fixed; recorded from one full-suite run on 2026-12-13 (330 failed, 4106 passed).
- Confirmed baseline (19, non-browser): the identical test IDs fail on the earlier clean commit
  a4f5b7f with the same file set: `company_watch/test_eligibility_conflicts.py` (6),
  `test_run_cli.py` (5), `test_resume_selector.py` (3), `test_smartrecruiters_wise_integration.py`
  (2), `test_telegram_state_reconcile.py` (1), `company_watch/test_xero_discovery.py` (1),
  `test_export_nz_funnel.py` (1).
- Unverified (311, browser): Playwright tests under `tests/application/autofill/` (SmartRecruiters,
  Greenhouse, Ashby, Lever, React controls, resume upload and others). They never load the changed
  modules, but no full-suite comparison against a clean commit was made. They appear order- and
  timing-dependent ("Sync API inside the asyncio loop" in combined runs). `test_lever_adapter.py`
  passes alone, but failed when combined with `test_ashby_adapter.py`.

## P1 backlog — Target Companies unknown-sponsorship review lane (approved in principle 2026-12-06)

Not implemented or activated. Separate daily cap of 5, independent of the
LinkedIn quotas. Eligible: strong technical match; sponsorship or relocation
eligibility uncertain; no explicit incompatible work-authorization
requirement; no explicit sponsorship refusal where sponsorship is required; no
prohibited domain; no genuine mandatory technical mismatch; never delivered,
applied or manually skipped. Countries of interest (this lane only):
Australia, United Kingdom, Canada, EU/EEA countries, Switzerland, Singapore,
United States. New Zealand keeps its priority policy. The country list never
restricts worldwide-remote vacancies or vacancies with explicit sponsorship or
relocation; other countries keep the existing routing. Review cards state that
sponsorship or employment eligibility is unconfirmed.

Retained vacancies recorded for targeted reconsideration (check availability
first; geography-only changes need no fresh LLM analysis; not delivered
automatically): Wise Cash Management (London), Wise for Banks (London), Wise
GBP (Tallinn), Robinhood Developer Infrastructure (Menlo Park, subject to the
domain exclusions). Okta Senior Software Engineer (Bengaluru) stays retained.

## P1 backlog — Private candidate eligibility overlay (recorded 2026-12-06)

Not implemented. An ignored private configuration overlay for changeable
candidate information: current physical location, verified work
authorization by country, sponsorship requirements, relocation and remote
preferences. Work authorization is never assumed from citizenship, physical
presence, visitor status or foreign remote employment; unknown stays
unknown. Private eligibility data never goes into public configuration,
prompts, fixtures or logs.

## P1 backlog — Candidate experience levels in vacancy matching (recorded 2026-12-06)

Not implemented. The commercial-only matching proposal was not accepted. The
private verified candidate facts should become one consistent source of
candidate experience for vacancy analysis, deterministic matching and cover
letters, without flattening experience levels and without putting private
details into public code, prompts, fixtures or history. Desired policy:
- commercial: full practical experience;
- limited commercial: partial match or review point, never an automatic
  absence;
- working personal projects: valid practical experience unless the vacancy
  explicitly requires commercial experience;
- academic: valid practical experience within its verified scope;
- proof of concept: partial practical match;
- familiarity only: not hands-on experience;
- no experience: genuine gap.
Distinguish general practical experience from explicit requirements for
commercial experience, production ownership, advanced expertise or a minimum
number of years; this matters most for AI engineering, AI automation and
Python roles.

## P1 backlog — Other follow-ups (recorded 2026-12-06)

Not implemented:
- targeted reconsideration of affected cached vacancy decisions (dry run,
  exact identities, automated rejections only, excludes delivered/applied/
  manually skipped, explicit maximum, LLM call estimate, existing 30/10
  limits; see the proposal in docs/requirement-parsing.md);
- further refinement of optional-requirement scope;
- geography and sponsorship routing review.

## P1 backlog — Target Companies false negatives (recorded 2026-12-05)

Not implemented; audit by vacancy identity in the 2026-12-05 report. Keep
separate from eligibility/geography policy changes.
1. `language_clauses` parser defects (deterministic):
   - "- (Bonus) Experience with Rust" read as required (Partly Senior
     Software Engineer NZ ×2 replayed to SKIP);
   - "technologies like Python, Kotlin, AWS…" not read as alternatives
     (Affirm Card Integrations, International Accelerator);
   - "ideally with exposure to C#" read as required (Xero AI Harness);
   - "Python, TypeScript or similar languages" read as two required
     languages (Xero Operations).
2. REST alias gap: "REST APIs", "RESTful APIs", "REST", "apis" are not mapped
   to the profile's `rest api` (Roblox IAM, Partly). Also review generic
   extracted gaps (distributed systems, API design, relational databases)
   against verified facts without inventing experience.
3. Misleading rejection message: "Primary stack points to «senior software
   engineer»" uses `role_type` (often the job title) as the stack name
   (Instacart, Wolt Go roles, Okta). Decisions there are mostly genuine.
4. LLM extraction treats illustrative lists ("technologies like AWS, MySQL")
   as mandatory gaps (lowers scores; Affirm).
5. Targeted cache reconsideration: parser fixes reach only cached entries
   with requirement logic < 2 (blockers replayed from the description);
   logic-v2 blockers and stored IGNORE decisions are never recomputed, and
   re-analysis happens only on a description change. Proposal: a dry-run-first
   command selecting entries by an exact rule (blocker no longer reproduced,
   gap now aliased), restricted to still-listed, never delivered and never
   applied/skipped identities; apply marks them stale with an audit note under
   an explicit `--max`, and normal runs re-analyse them within the 30/10
   limits. No bulk reconsideration.
6. Possible later work: Greenhouse peak memory (full HTML for title-passing
   jobs only), cached policy replay CPU (39-47 s per run), a separate
   Target Companies thread so email cycles are never delayed.
Policy questions for the user (not defects): lead-title exclusion of
Datacom "Technical Lead – Java / Spring Boot"; "Must be based in Auckland"
treated as a local-rights restriction above the NZ priority rule; strong
Java matches in non-priority locations (Wise London/Tallinn, Wolt Helsinki)
held back without explicit sponsorship or relocation evidence.

## P1 backlog — Salary benchmark expansion (recorded 2026-12-04)

Not implemented. Initial coverage (Poland, United Kingdom, Russia, New
Zealand) is accepted but incomplete. Expand only with verified recent salary
guides, reliable market reports or explicit advertised compensation, in this
order:
1. New Zealand: Middle and Senior backend, permanent annual base salary and
   hourly contractor rates.
2. Australia: permanent and contract compensation.
3. Germany and the Netherlands.
4. Kazakhstan and Uzbekistan.
5. Canada, United States, Singapore and UAE.
6. AI engineering, LLM integration and AI automation roles.
7. Fintech backend where reliable differentiated data exists.
Never invent values or present broad software-engineering benchmarks as
Java-specific figures. Also:
- unknown seniority stays explicitly unknown; Middle+ only as a labelled
  estimation assumption;
- a convenient way to request estimates for previously delivered vacancies
  without mass-editing or redelivering Telegram cards;
- keep base salary, total compensation, employment gross salary and
  contractor invoice rates explicitly distinct.

## P1 backlog — Cover letter quality (recorded 2026-12-02)

Not implemented. Generation works in Russian and English; the content is
correct but generic. Improve quality without weakening the safeguards:
- use more relevant, verified candidate achievements from the profile instead
  of generic skill summaries;
- tailor the letter to the specific vacancy requirements when a description
  is available;
- keep natural Russian phrasing and the configured grammatical gender;
- avoid mixed-language job titles in English letters (for example a Russian
  vacancy title inside an English letter);
- improve experience wording without sacrificing factual accuracy (see the
  Russian experience wording backlog item below);
- include natural openings and closings where appropriate;
- keep factual validation and prompt-injection protection for vacancy text;
- avoid excessive length and generic AI-sounding phrases.
Validate with mocked LLM responses and synthetic vacancies; any paid sample
generations need explicit approval.

## Backlog — Russian experience wording validator (recorded 2026-12-02)

Not implemented. The cover-letter validator accepts only the exact Russian
phrase «около семи лет» (and "around/approximately seven years" in English).
Future targeted improvement: accept semantically equivalent written and
numeric formulations (for example «около 7 лет», «примерно семь лет»,
«почти семь лет») when they are consistent with the candidate's factual
experience in the profile, while still rejecting understated or overstated
durations ("6 years", «более десяти лет»), exact dates and fabricated
experience. Context: the 2026-12-02 Russian cover letter incident (fixed in
`1581a34` by informing the model of grammatical gender and exact wording).

## P1 — Standalone cover letter generation (2026-12-02)

Implemented locally: `✉️ Cover letter` on every delivered card (LinkedIn, HH,
Habr, Uzum, Target Companies), independent of ATS Prepare. Explicit action only;
reuses the shared prompt/validator, candidate profile and resume registry. For
incomplete vacancies the user pastes the description as a reply (linked to the
vacancy) or generates from title/employer/location with an explicit notice; no
invented requirements, no scraping. Copyable output, regenerate, RU/EN and
another profile. Split long pastes are collected until Generate; cancel/replace
supported. Installed 2026-12-02. Russian letters fixed on 2026-12-02
(`48c59fa`: grammatical gender sent to the model, rule-specific retry
guidance, classified failure logging and messages; production uses
`CANDIDATE_GRAMMATICAL_GENDER=female`). Russian and English generation
confirmed live by the user on 2026-12-02; regeneration not yet confirmed. See
[interaction and limitations](docs/standalone-cover-letter.md).

## P1 — HH saved-search email discovery (2026-12-01)

Implemented locally, off by default (`HH_EMAIL_ENABLED=false`): user-authorized
HH saved-search emails (hh.ru/hh.kz) from a configurable folder (`HH Jobs`),
replacing the discontinued applicant API. Read-only IMAP (EXAMINE + BODY.PEEK),
own checkpoint/UIDVALIDITY, bounded 2-day bootstrap, durable backlog before the
checkpoint, shared limit and source floor. Deterministic title-only route (no
LLM): relevant Java/Kotlin/JVM and named AI engineering roles become HH
CHECK_MANUALLY cards in the general discovery chat; generic titles RETAIN;
QA/mobile/sales/analysis/junior/management/incompatible-stack titles SKIP.
HH is a source-level priority lane; no remote, location or eligibility is
inferred, and the LinkedIn quota is untouched. Shared fix: disabled
mark-as-read now really leaves mail unread. Replay of the five observed alerts:
29 unique, 11 CHECK_MANUALLY, 2 RETAIN, 16 SKIP after acceptance corrections
(WHITEBIRD crypto exchange excluded; Java desktop RETAIN). Label setup and live
verification are user-run. See [design, preview and bootstrap](docs/hh-email-discovery.md).

## P0 — Useful LinkedIn delivery for incomplete cards (2026-12-01)

Implemented locally: bounded CHECK_MANUALLY delivery of recent undelivered
LinkedIn RETAIN cards with explicit Java/Kotlin/JVM title evidence, at most 5
per configurable local day (`LINKEDIN_MANUAL_REVIEW_*`), with the ledger in
existing `telegram_state`. Stored evaluations only (no LLM), 7-day lookback, no
resend, Applied/Skipped preserved; existing domain, technical, seniority,
language and confirmed-employment exclusions still apply. ROUTINE/RETAIN/SKIP
and NZ/CIS routes are unchanged and use no quota. Advertised office city, work
mode and country remote are no longer unverified restrictions; verified ones are
kept. Final delivery decisions are logged per item. Replay: 30 eligible
(18 of the 31 recovered), 5 per day. Acceptance correction: Patrianna listed as
gambling in the existing domain policy; advertised remote no longer labelled
country-only. Future enrichment (not implemented): aggregator posters such as
TaskVerse hide the underlying employer. RubyPlay listed as gambling. Prerequisite
for any future lowering of the STRONG threshold: add seniority/technical filtering
to the ordinary NZ/CIS route (Jobgether C++ Head role is blocked only by STRONG).
Installation and live card review are user-run. See [policy, replay and configuration](docs/linkedin-manual-review.md).

## P0 — LinkedIn discovery data loss (2026-12-01)

Implemented locally: extracted LinkedIn vacancies are persisted to a durable
`pending_vacancies` backlog in `jobs.db` before the IMAP checkpoint moves; `run`
drains it oldest-first under the unchanged 20-analysis limit, acknowledges only
handled entries, keeps failures with capped backoff and survives restarts.
Identifiable NZ/CIS/Habr priority markets are ordered before the cap (ordering
only; no eligibility inference). The analyzer now receives the real
content_completeness. Bounded UID-range recovery queues still-unseen identities
without checkpoint, analysis or Telegram side effects. RETAIN/delivery policy,
scoring and caches are unchanged. Installation, the Dec 1 UID 1683–1718
recovery and live backlog verification remain user-run. See
[guarantees, recovery and rollback](docs/linkedin-pending-backlog.md).

## P1 — Resume registry and independent Telegram retrieval (2026-11-27)

Implemented offline: configurable market/language/specialization metadata,
Java/fintech/AI × international/NZ/RU IDs, backward-compatible original four IDs
and cached choices, optional Russian AI, explicit missing-profile handling.
Standalone authorized Get resume/Other profile controls use existing delivery
identities, validated configured PDFs and cached recommendations without Prepare,
LLM/browser calls or lifecycle writes. Discovery-only Habr/Uzum supported through
the same handler as ATS. User supplies PDFs/private configuration; live Telegram
acceptance pending. See [registry and migration](docs/resume-registry-and-retrieval.md).
Local BFT diagnostics complete: one-way basic SQL foundation from known
PostgreSQL/Oracle, Maven left unconfirmed, unsupported cached restriction claims
presented as unresolved questions. Verified restrictions/policy unchanged. Latest
production extraction was unavailable in existing sanitized evidence, so no
historical score change is claimed. See [bounded diagnostics](docs/resume-bft-diagnostics-2026-11-27.md).
No HH integration or global policy audit in this task.

## P1 — Datacom New Zealand discovery (2026-11-29)

Local default-off Datacom public Workable discovery is implemented through the
existing Target Companies pipeline. Pilot: 181 location rows / 72 shortcodes,
34 NZ identities; three backend review candidates, no backend AI opening identified.
Java contracts require integration expertise and have unconfirmed employee/visa
routes; the Tauranga full-time developer role does not state permanence or visa
support. Unknown eligibility stays manual; accreditation is not sponsorship.
No shared policy or Prepare adapter changes. Activation pending installation and
`DATACOM_DISCOVERY_ENABLED=true`; preserve private resumes/cache/history.
See [pilot and activation](docs/datacom-discovery.md).

## P1 — Uzum discovery pilot (2026-11-27)

Bounded read-only pilot complete: 71 unique public vacancies; four full detail
pages; one promising worldwide-remote Java IC opening (1958, Senior/Staff), three
primary ML/DS openings. Supported mechanism: rendered public ru HTML and the UI's
cumulative `page` parameter; disallowed internal `/api/` was not called.
Regular source wiring is implemented offline and disabled by default, reusing
the generic analysis/cache/delivery flow. See [Uzum discovery](docs/uzum-discovery.md).
The user separately approved the narrow mixed Senior/Staff title-gate correction:
manual stretch review, unchanged title/STAFF_PLUS, pure Staff/Principal/management
still excluded. That correction is implemented and tested offline. A frozen
71-title replay changes only 1958 to eligible for analysis/manual stretch, not a
confirmed delivery. 140 focused cases pass across related test runs. Unknown
cross-border arrangements remain manual, not a source blocker. Production
activation and live delivery acceptance remain pending user installation/review.
No Prepare adapter or unrelated employer research.
Prior P0 work remains independent.

## P1 — Application statistics correctness (2026-11-29)

Corrected CLI reports separate current identity status, first retained milestones,
current cached RETAIN/SKIP decisions and matched identity cohorts. Rolling UTC
1/7/30-day/all-time reports and source/employer/location/NZ/recommended-profile
breakdowns are read-only, with no schema initialization. Actual submission totals,
complete lifecycle events, application method and submitted resume remain unknown
where not recorded; Get resume never counts as Prepared/Applied. No history or
policy rewrites. Synthetic regressions cover cohorts, Undo, legacy gaps and nine
resume IDs. Minimal future event/attempt data is identified, not implemented.
See [report definitions and example](docs/application-reporting.md).

## P1 — Lightweight application outcomes and Prepare evidence (2026-11-30)

Implemented locally: additive stable attempts and append-only outcome/correction
records; authorized Applied → Outcome menu, optional actual profile/method/offer
route confirmations, historical CLI updates, matched response/interview/offer
cohorts with recent/mature separation. Unknowns remain unknown; Get resume and
Prepare do not establish submitted profile, method or submission. No backfill,
history rewrite, scoring/source change, production writes or live sends.

Bounded Prepare diagnosis: Target Companies ATS review handoff did not write the
separate package/legacy Prepared milestone, explaining missing evidence without
proving historical method. New request/start/manual-or-full completion/failure
observations are recorded before review waiting; partial autofill counts as
assistance. Later Applied promotes the same attempt; confirmed method is separate.
See [workflow, evidence limits, migration and rollback](docs/application-outcomes.md).
Offline focused verification passes, including an isolated current-main patch
check; live acceptance remains user-run after installation.

Final acceptance correction: preserve a provable legacy Applied-token association
on explicit linking/Undo, reverse only its unique attempt, retain independent
applications and all events, and leave ambiguous metadata unresolved. Dated draft
fallback stages now match cohorts; voided diagnostics respect source/employer
filters. No new schema/backfill or latest-outcome semantics change. Install the
original outcome commit followed by its acceptance correction before activation.
107 focused synthetic regressions pass on isolated current main with both patches.
Deferred: subsequent-attempt Prepare association, post-completion handoff failure
classification, and existing Undo transaction concerns pending concrete evidence.

HH roadmap correction: current registration-form evidence supplied by the user
states job-seeker API access ended December 15, 2025. This **supersedes all older
HH registration/access-pending and RU/KZ/UZ pilot instructions in this plan**.
No registration action or alternative access investigation is pending. HH remains
outside regular discovery. See [current HH access status](docs/hh-access-status.md).
Five HH saved-search email alerts are configured. HH email discovery is now
implemented and installed (2026-12-01), see the P1 HH saved-search email
discovery section above; it runs only when `HH_EMAIL_ENABLED=true`.

Follow-up backlog only, from supplied production observations: Uzum 1958 worldwide
remote still shows unverified restriction warnings; career-growth text appears as
a warning; Datacom Java/MuleSoft may require missing MuleSoft/CloudHub specialization;
LinkedIn IMAP timed out while other collectors continued. No fixes/audit for those
observations are included in outcome tracking.

## P0 — Delivery quality and recommendation consistency (2026-11-27)

Current approved priority: read-only recent-production audit, then separate
consistency and selection-policy commits. No production writes, cache resets,
mass LLM analysis, live Telegram or applications. Existing four resumes/domain
policy/Prepare protection remain. See [P0 evidence](docs/delivery-quality-p0-2026-11-27.md).
Consistency is implemented locally: persist changed derived policy before sending,
refresh delivered identities without resend, guard the send boundary, preserve
SKIP and remove stale Prepare controls on blocked callbacks. Selection/scoring
is locally complete: core language/specialization guards, OR/preferred
requirements, independent delivery retention and warning corrections. Final
delivery diagnostics also preserve existing recommendation vetoes. Forty-case
read-only replay: 38 retained, two SKIP; six prior NZ manual cases and 11/12
conditional Habr JVM controls remain deliverable. See evidence limits in the P0
report. Offline regressions pass; production installation/outcome verification
is pending. No activation, reanalysis, cache reset or historical resend.

Final RETAIN acceptance corrections are locally complete: known changed-description
hashes re-enter bounded analysis; failure keeps the old snapshot retryable;
unchanged hashes reuse cached analysis. Delivery identities and explicit
Applied/Skipped decisions survive reconsideration. Habr persists refreshed policy
from both cache paths, with no-op writes avoided. Source-verified geographic/work
authorization requirements are distinguished from unverified extraction flags;
the latter stay manual and do not override protected CIS/NZ delivery. See the
RETAIN corrections addendum in the P0 report. Selection installation/review is
still pending; the independently approved consistency fix is already on main.

This plan compares `PRODUCT_SPEC.md` with the implementation. Historical task
entries retain their original scope; current status was reconciled against
code, recent commits and the NZ audit on 2026-10-27. See `PROGRESS.md` for exact
test results and supervised acceptance. It is the work queue for development.

Do not start from a blank architecture.
Prefer extending working code over rewriting it.
Never combine unrelated tasks into one implementation change.
Implement exactly one PLAN task at a time. A new task is a new iteration, but not necessarily a new agent run.

---

## How to use this plan

1. Read `PRODUCT_SPEC.md`, `AGENTS.md`, this file, and local `PROGRESS.md` if it exists.
2. Pick the first `todo` task whose dependencies are `done` and that is not blocked.
3. Implement only that task. Do not start a second task before this one is verified.
4. Run the verification listed on the task.
5. Mark the task done **only if verification succeeds**. If verification fails, fix it or stop with a genuine blocker; do not mark it done.
6. Update local gitignored `PROGRESS.md` (current task, last verified task, status).
   If it is missing, copy `PROGRESS.example.md` and reconstruct state from this plan
   and the repository. Never commit `PROGRESS.md`.
7. Then select the next eligible `todo` task and continue automatically.
8. Do **not** stop merely because one task is complete.

Continue until one of these is true:

- all currently allowed tasks are complete;
- a genuine blocker requires user input;
- required credentials or manual interaction are unavailable;
- continuing would require a forbidden or destructive action.

Blocked or later-stage tasks stay skipped until their dependencies and policy allow them (for example Stage 2 until Stage 1 CLI is verified, Workday until requested, auto-submit until explicitly enabled).

---

## Current capability and acceptance checkpoint — 2026-11-26

- **Search strategy changed by the user:** Russian-speaking/CIS-first viable
  employment now supersedes the international-first source roadmap. Target
  Senior/Middle+ Java/Kotlin backend (~7+ years) and substantive AI-backend work;
  Russian/English teams, legitimate remote-from-abroad arrangements, protected
  NZ visa-supported opportunities and accepted supported relocation. Avoid
  gambling, defense, adult entertainment and speculative-trading businesses.
  Nationality, temporary location, residence, work rights and employer location
  are separate facts. See [employment strategy](docs/employment-discovery-strategy-2026-11-26.md).
  This is research/planning approval only: no production filter/source change,
  new collector, cache replay or application-history modification is authorized.
- Greenhouse, Lever and Ashby have runtime discovery, resolver, Telegram Prepare
  routing and autofill implementations. SmartRecruiters has verified standalone
  read-only discovery and a completed Wise pilot. TASK-094 adds Wise-only regular
  discovery with manual employer-site applications; the user now reports Wise
  cards delivered in production. TASK-095 form evidence is complete
  (`docs/smartrecruiters-form-inspection.md`); Stage 1/2 and Wise-only Stage 3
  registration and challenge detection are complete and verified offline.
  `SMARTRECRUITERS_PREPARE_ENABLED` defaults to **false**: no Prepare buttons,
  old Prepare callbacks or registered resolver/adapter routes are available
  while disabled. Discovery, analysis, deduplication and vacancy delivery remain
  operational with either flag value. All Prepare functionality is retained.
  Live acceptance and further SmartRecruiters feature work are **paused by the
  user** on an external anti-bot restriction. Ordinary Chrome opened a form after
  human CAPTCHA verification; the test Chromium showed “Access is temporarily
  restricted.” Multiple Wise vacancies were gated; sampled GH/Lever/Ashby forms
  opened. No new browser experiments, anti-bot diagnosis or production activation
  are authorized. See `docs/smartrecruiters-live-acceptance.md` and
  `docs/smartrecruiters-stage3.md` for evidence and resumption conditions.
  Workday has no collector; HH remains CLI-only.
- TASK-097 (same employer-facing resume basename, separate per-profile dirs):
  locally verified (110 focused tests, Ruff and diff checks); private PDF
  migration and supervised live acceptance remain pending (README Resume Setup).
  GH/Lever no longer accept a same-basename attachment after a failed/no-op
  write. Four profile keys and selection rules are unchanged.
- Four resume variants and their shared selection/attachment path are implemented
  (`23de715`); Greenhouse completed-widget verification is implemented (`1a7b24a`).
  Preserve all four variants. Local automated tests do not replace outstanding
  supervised attachment/Prepare acceptance noted in `PROGRESS.md`.
- Bounded Telegram notification retry and deterministic failed-handoff cleanup
  are implemented. Ordinary Done reviewing was user-verified; failure-path and
  duplicate/stale-callback live acceptance remain distinct pending checks.
- Lifecycle test fixtures are now self-contained (`f4a17af`, 2026-11-26): the
  five known failures are repaired with a synthetic local overlay in a temporary
  working directory, retaining the real profile loader and original assertions.
  Production behavior is unchanged; 76 focused regressions pass.
- Discovery diagnosis and provider counters are implemented. The 2026-10-26 NZ
  audit joined public feeds to a user-run sanitized export: all nine baseline NZ
  title passes have analysis; no starvation established for those identities.
  Halter's one-title correction (`4e7f5d9`) is locally verified; subsequent
  production admission/analysis remains unmeasured. No cache replay is planned.
- Greenhouse country correction is accepted locally: phone dialing country is
  manual, residence verification uses only committed local state and checks
  persistence after blur. Other requires that question's explicit instruction.
  Forty-seven focused country tests pass; full supervised Prepare acceptance is
  pending. Uncertain values and unconfirmed clearing remain manual.
- TASK-098 (accepted locally; supervised Prepare pending): modern Greenhouse phone
  dialing-country picker is now filled from the configured international phone
  only (calling code resolved from the control's own displayed options; shared,
  missing or non-international codes stay manual; blur-persisted own-display
  proof plus exact sibling phone digits and a final paired-control recheck).
  Codex verified 204 focused checks, Ruff and diff checks. Supersedes the "phone dialing country
  is manual" note above for that case; TASK-091 status stays historical. See
  `docs/greenhouse-country-control-evidence.md`; supervised no-Submit smoke
  check pending.
- TASK-090..092 and TASK-094 have completed their local iterations. TASK-095
  Stages 1–3 and challenge detection are complete offline; live acceptance is
  blocked/paused and Prepare is default-off. TASK-096 salary autofill is locally
  verified. TASK-093's provisional 20-case audit is complete with data limits;
  the revised Russian-speaking/CIS/eligibility research extension is documented,
  with corrections and new-source implementation awaiting approval. Automated completion,
  supervised acceptance and production activation are separate checkpoints.
- No automatic submission, CAPTCHA bypass, Workday/HH expansion, broad refactor,
  production cache reset or whole-backlog reanalysis is authorized in this phase.

## Repository snapshot

### Stack

- Python CLI (`typer`), Python `>=3.13`
- Settings: `pydantic` / `pydantic-settings`, `.env`
- HTTP: `httpx`
- YAML: `PyYAML`
- PDF generation: `fpdf2`
- Tests: `pytest`, `respx`
- Lint: `ruff`
- Persistence: SQLite at `data/jobs.db`; `data/target_company_analysis_cache.json` (durable JSON, not SQLite)
- Browser automation: Playwright (`BrowserSession`, Stage 1 Greenhouse autofill). Production runs headed by default; `BrowserSession(headed=False)` exists and is used by tests. Lazy-imported so ordinary collection/analysis does not require it.
- No LangChain or extra databases. Historical auto-submit code exists behind a
  default-false flag; this approved phase permits no automatic submission.

### Historical coverage audit — 2026-09-18 (not current capability)

The repository contains no persisted historical `dropped_unsupported_form`
events, and the local SQLite database currently has zero
`target_company:*` rows in `vacancy_prepare_cache`, `application_history`, or
`telegram_deliveries`. Therefore actual unsupported-form frequency cannot be
ranked from local runtime data without running the target-company collectors.
Future cycles now emit one existing-runtime-log diagnostic per drop with
provider, source company, source, external ID, deterministic form-family
reason, and URL host/path; no vacancy description or candidate data is logged.

Live Lever verification subsequently confirmed collection/delivery for Qonto,
but both tested Qonto prepares failed at LeverAdapter DOM recognition with
`UNSUPPORTED_FORM`. Resolver/source dispatch is locally correct; a safe adapter
fix requires the actual Qonto page shape, so recognition remains unchanged
until a supervised live run supplies that evidence. The configured Finom site
`pnlfin` also returned HTTP 404 from the existing Lever watcher; no replacement
identifier is derivable from local project evidence, and the watcher records
that company error without blocking other Lever companies.

The deterministic configuration inventory is 30 companies: 8 Greenhouse, 2
Lever (Qonto — `https://jobs.lever.co/qonto`, Finom —
`https://jobs.eu.lever.co/pnlfin`), 1 Ashby (TravelPerk / Perk —
`https://jobs.ashbyhq.com/Perk`), 2 SmartRecruiters-labelled entries (Canva —
`https://careers.smartrecruiters.com/canva`, Wise — `https://wise.jobs/Jobs`),
1 Teamtailor (TradingView — `https://tradingview.teamtailor.com/jobs`), and
16 custom/manual/ambiguous entries. The current `run` path now watches
Greenhouse and Lever; Ashby/SmartRecruiters watchers remain standalone, and
only Lever has a local autofill adapter.

Recommendation: once runtime evidence is available, prioritize the next
provider by observed unsupported count. On architecture fit alone, Lever is
the safest next coverage task because it has two configured companies, an
existing watcher, resolver, and fixture-tested adapter; wiring that vertical
slice into Target Companies is preferable to guessing at a heterogeneous
custom family. The bounded Lever vertical slice is now implemented; Ashby,
SmartRecruiters, custom, and other providers remain out of scope until runtime
evidence supports a next task.

Entry point:

```bash
uv run python -m app <command>
```

Main modules:

| Area | Path | Role |
|---|---|---|
| CLI | `app/cli.py`, `app/__main__.py` | Commands and `run` loop. `cli.py` is large; new features should not be dumped into it. |
| Config | `app/config.py`, `.env.example` | Environment settings |
| Collectors | `app/collectors/` | LinkedIn email, HH, generic Greenhouse |
| Target Companies | `app/company_watch/` | Config, Greenhouse watcher, prefilter, feasibility, recommendation |
| Analysis | `app/vacancy_analyzer.py`, `app/requirement_matcher.py`, `app/title_rules.py` | LLM extract + deterministic scoring |
| Telegram | `app/telegram/` | Bot API, cards, callbacks, destinations |
| Application prep | `app/application/` | LinkedIn cover letter + resume package |
| Storage | `app/storage/` | Seen jobs, IMAP checkpoint, Telegram/history/prepare cache |
| Profiles | `candidate_profile.md`, `profiles/`, `config/candidate_constraints.yaml`, `resume_profiles.yaml` | Analysis/prep inputs, not autofill profile |

### Existing CLI commands

`review`, `collect-hh`, `collect-linkedin-email`, `collect-greenhouse`, `collect-target-companies-greenhouse`, `analyze-target-companies-greenhouse`, `send-linkedin-telegram`, `prepare-telegram-applications`, `autofill`, `run`, Telegram debug/cache/history commands, IMAP preview/list/reset.

`autofill SOURCE EXTERNAL_ID` (`app/application/autofill/cli.py`) is the diagnostic-only Stage 1 Greenhouse autofill entry point. It is intentionally ungated: it does not call `PrepareApplicationService`, does not consult recommendation or `application_history`/`APPLIED`, and blocks the terminal on builtin `input()` (Enter/Ctrl+C) instead of a Telegram button.

---

## Already exists — do not rewrite

These product capabilities already work. Schedule only additive tasks, not replacements.

### A. LinkedIn / current discovery

- IMAP collection of LinkedIn job-alert emails (`app/collectors/linkedin_email_collector.py`)
- HTML parsing with fallbacks (`linkedin_email_parser.py`)
- Title prefilter (`title_filter.py`, `title_rules.py`)
- Normalization to `NormalizedVacancy` with `source=linkedin-email`
- Dedup via `SeenJobsStorage` (`source + external_id`)
- LLM extraction + deterministic matcher (`VacancyAnalyzer`, `requirement_matcher.py`)
- Decisions: `STRONG_MATCH`, `POTENTIAL_MATCH`, `IGNORE`
- Telegram cards, Skip / Prepare / Applied / Open vacancy
- Prepare package: cover letter + resume selection + Telegram delivery
- SQLite delivery state, application history, prepare cache, resume `file_id` cache
- Background `run` loop with lock file, callback polling, prepare worker, aux-message cleanup

### B. Target Companies

- Config: `config/target_companies.yaml` + loader (`company_watch/config_loader.py`)
- Greenhouse watcher reuses shared Greenhouse HTTP helpers
- Source format: `target_company:greenhouse:<board>`
- Stable `external_id` from ATS job id / URL fallback
- Title-only include/exclude prefilter; empty include list does not filter
- `known_hiring_locations` and relocation/language metadata are not hard filters
- Per-company error isolation
- Analysis: existing vacancy analyzer + seniority + feasibility + `APPLY_NOW` / `CHECK_MANUALLY` / `SKIP`
- Analysis cache: `data/target_company_analysis_cache.json`
- Wired into `run` when `TELEGRAM__TARGET_COMPANIES_CHAT_ID` is set
- Separate Telegram destination; no fallback to LinkedIn chat
- Target Company Greenhouse cards expose explicit **Prepare application** (`prepapp:tcg.<board>:<id>` → `PrepareApplicationService` with `PrepareIntent.EXPLICIT`). LinkedIn **🛠 Prepare** is unchanged. Generic Greenhouse still has no prepare button.
- Target Companies delivery gate (TASK-085): vacancies whose Greenhouse-discovered apply URL is not the canonical `*.greenhouse.io/.../jobs/<id>` shape (custom-domain embeds, e.g. Elastic-style) are dropped from candidate selection before analysis (`is_canonical_greenhouse_hosted_url`, `app/application/autofill/greenhouse_url.py`) rather than delivered or persisted as `SKIP`; they are simply re-evaluated next cycle. No company is blacklisted by name.

### C. Shared / supporting

- Shared `NormalizedVacancy` model
- Generic Greenhouse collector (`source=greenhouse`, `GREENHOUSE_BOARDS`) — separate from Target Companies
- HH collector CLI (`source=hh`) — not in `run`
- Centralized Telegram destinations (`app/telegram/destinations.py`)
- Callback source codes: `li`, `gh`, `tcg.<board>`
- Resume profiles YAML + LLM resume selector for LinkedIn prepare
- Candidate constraints YAML for Target Companies recommendations
- `.env.example`, `.gitignore` for `.env` / `data/` / resume PDFs
- `.cursorignore` for `.env`, resume binaries, SQLite, `data/`

### D. Stage 1 Greenhouse autofill (Stage 1A–1P)

- Structured `CandidateProfile` YAML (`candidate_profile.example.yaml` tracked, `candidate_profile.local.yaml` gitignored overlay) — ATS-independent, explicit-only (no legal/citizenship inference from location or relocation willingness)
- `DefaultVacancyResolver`: live Greenhouse board refetch by `target_company:greenhouse:<board>` + external id; other sources fail as unsupported
- Playwright `BrowserSession` (headed by default in production; `headed=False` is supported and used by tests): no `submit()` method anywhere in the adapter surface. Production Stage 1 always builds its result via the `stage1_autofill_result` factory, which discards any caller-supplied `submit_performed` and hardcodes `False`; `Stage1AutofillResult`'s validator likewise coerces `True` back to `False`. The plain `AutofillResult` model itself has no such guard, so this is a factory/subclass guarantee, not a property of every `AutofillResult` instance.
- `GreenhouseAdapter`: form recognition, CAPTCHA/Cloudflare/login challenge detection (→ `NEEDS_MANUAL_INTERVENTION`, no bypass), field discovery, fill + read-back for text/select/radio/checkbox/file-upload/React controls (including React multi-select persistence and the Cover Letter "Enter manually" editor)
- Question mapping/classification (`SUPPORTED_DETERMINISTIC` / `UNKNOWN_REQUIRED` / `UNKNOWN_OPTIONAL` / `SENSITIVE_OPTIONAL` / `UNSUPPORTED`) covering identity, links, resume, phone (country-code vs national number), academic level, tech-stack top-N, gender (`_gender_value` never reads `sensitive.gender`: required Gender always selects a non-disclosure option, optional Gender is always left untouched), relocation/office/hybrid willingness, employee-relationship/prior-affiliation defaults, application-source preference, newsletter/SMS policy, privacy/data-transfer acknowledgements, cover letter (deterministic mapping only; cover letter and unknown-question answers below are LLM-generated, not deterministic)
- Optional LLM-generated answers for unknown custom questions (`ApplicationAnswerGenerator`): always marked `generated`, always needs-review, never for legal/sensitive/factual-personal questions. Choice-type answers (select/radio/combobox/multiselect with real options) are matched against those visible options only; eligible free-text questions instead get a generated free-text answer, which is still flagged for manual review, not auto-submittable
- `AutofillService.run`: resolve → profile → resume → browser → adapter → result orchestration; result renderer (`render_autofill_summary`) and PII-safe logging (`log_autofill_result`)
- Fixture-only test suite (`tests/fixtures/autofill/`, `tests/application/autofill/`); no live Greenhouse in pytest
- Manual smoke-test runbook (`docs/autofill_smoke.md`); two real Greenhouse smoke tests already completed and reported by the user (Agoda `7044713`, Adyen `7342887` — submitted, do not reuse)

### E. Stage 2 Telegram → Prepare → Autofill

- `app/application/prepare_application.py` (`PrepareApplicationService`, `PrepareIntent`): gates on `application_history` `APPLIED` (blocks every intent) then on recommendation (`SKIP` always blocked, `CHECK_MANUALLY` only via `EXPLICIT`, `APPLY_NOW` allowed for both), then calls `AutofillService.run`. Diagnostic CLI `autofill` does not consult this gate.
- Target Company Greenhouse **Prepare application** button → `run_explicit_application_prepare` → recommendation from `TargetCompanyAnalysisCache.get_by_identity` → `PrepareApplicationService.prepare(..., intent=EXPLICIT)`
- `AutofillFailureReason` (`UNSUPPORTED_FORM`, `BROWSER_SETUP_FAILED`, `VACANCY_RESOLVE_FAILED`, `PROFILE_LOAD_FAILED`, `RESUME_RESOLUTION_FAILED`, `UNEXPECTED_ERROR`) drives safe, actionable Telegram failure/manual-intervention text; raw exception text never reaches Telegram
- `ReviewSessionRegistry` (`app/application/autofill/review_session.py`): per-run session id, Telegram/ATS-agnostic; browser stays open until the Telegram **"Done reviewing"** button (`revdone:<session_id>`) is tapped for that specific session (calls `registry.mark_done`), or `run` shutdown's best-effort `close_all()`/`wait_all_discarded()`. A failed `on_ready` Telegram send is caught so it cannot skip the browser handoff. Manually closing the Chromium window itself does not call `mark_done` and does not release `wait_for_done()` — the worker thread stays blocked until a delivered "Done reviewing" tap or process shutdown. See open items in Stage 1Q below.
- "Done reviewing" (or the diagnostic CLI's terminal Enter/Ctrl+C) only closes that browser session; it never submits and never writes `application_history`. `✅ Applied` remains a separate, always-manual Telegram card action.

---

## Gaps vs PRODUCT_SPEC

### Done — Stage 1 autofill, Stage 2 Telegram wiring, Stage 3 LLM answers

Everything listed below was the "main remaining work" as of 2026-09-10 and is now implemented and tested (fixtures + two real live Greenhouse smoke tests; see section D/E above and `PROGRESS.md`):

- Structured Candidate Profile YAML (`example` + `local`)
- Autofill layer (`AutofillService`, result model, field classification)
- Playwright / headed browser session
- Greenhouse ATS adapter (discover, fill, upload, read-back, React controls, challenge detection)
- Submit guard (no `submit()` anywhere in the adapter surface; `submit_performed` is force-`False`)
- CLI `autofill SOURCE EXTERNAL_ID` (diagnostic-only, ungated)
- Vacancy resolver for autofill by `source + external_id`
- CAPTCHA / login handoff (`NEEDS_MANUAL_INTERVENTION`, no bypass)
- Autofill summary UX + PII-safe logging
- Autofill tests on fixtures; no live Greenhouse in pytest
- Manual smoke-test runbook, exercised live twice by the user (Agoda, Adyen)
- Stage 2: Telegram **Prepare application** → `PrepareApplicationService` → `AutofillService`, session-identified browser review handoff, safe failure/manual-intervention text
- Stage 3: optional LLM-generated answers for unknown custom questions, always needs-review

### Incomplete — keep, do not replace

- `PreparationService` supports only `linkedin-email` cover-letter/resume packages. Target Companies uses `PrepareApplicationService` (TASK-078/079) plus Telegram **Prepare application** (TASK-037..039) with `PrepareIntent.EXPLICIT`. These remain two separate mechanisms; do not merge them.
- `application_answers` in the LinkedIn `PreparationService` (not the Stage 1 autofill answer generator) is a no-op placeholder.
- `data/prepared/` retention (TASK-049) is a fixed 14-day age rule for LinkedIn cover-letter artifacts only; there is no CLI command to trigger cleanup on demand.
- Lever/Ashby/SmartRecruiters watchers exist (`app/company_watch/watchers/`, TASK-042..044).
  Greenhouse, Lever and Ashby are wired into runtime discovery and Prepare.
  SmartRecruiters standalone pagination, posting details, canonical public URLs
  and deduplication are locally verified; its Wise read-only pilot is complete.
  TASK-094 enables Wise alone in regular discovery; SmartRecruiters Prepare is
  unavailable. `custom` / `manual` entries have no generic
  watcher. Per-site unsupported forms still require evidence;
  do not infer universal form coverage from an implemented ATS adapter.
- Generic Greenhouse jobs in `run` are delivered to the LinkedIn Telegram destination. This matches “current discovery”, not Target Companies.
- HH exists as CLI-only collection (`OQ-007`), not part of `run`.
- Root `candidate_profile.md` is tracked in Git and may contain personal search context. Do not relocate unless requested (`OQ-010`).
- Telegram failed-handoff cleanup/retry is locally implemented and fixture-verified;
  live failure-path acceptance remains pending. Ordinary Done reviewing has a
  user-reported successful live check; do not equate that with duplicate/stale
  or failed-send verification.

### Intentionally later

- TASK-046: Lever and bounded Ashby adapters are implemented; SmartRecruiters and
  Workday autofill remain out of scope. Per-provider live acceptance is separate.
- TASK-047: policy computation is implemented; it is not a remaining todo.
- Workday (`OQ-006`), including TASK-045 — blocked on an explicit user request

TASK-048 (auto-submit execution) is done: an explicit user request enabled it, gated behind `AUTO_SUBMIT_ENABLED` (default `false`) plus the TASK-047 policy — see the TASK-048 entry below.

---

## Implementation constraints for later agents

- Do not modify LinkedIn collection, matcher, Telegram routing, or Target Companies watcher unless a task names that module.
- Put autofill under `app/application/` (or `app/application/autofill/`), not inside collectors.
- Reuse `build_greenhouse_http_client`, `fetch_greenhouse_board_jobs`, `greenhouse_job_to_normalized`.
- Do not add submit capability in Stage 1.
- Do not read `candidate_profile.local.*`, `.env`, resume PDFs, or production SQLite unless the task requires it.
- Use synthetic resume fixtures in tests.
- Do not add live Greenhouse to the ordinary pytest suite.
- Keep changes small: one task, then tests, then the next eligible task.

Suggested default for unspecified product questions, until the user overrides them:

| Open question | Default for Stage 1 |
|---|---|
| OQ-001 vacancy resolve | Live Greenhouse API refetch via existing helpers; fail if the job is gone |
| OQ-002 application URL | Use Greenhouse `absolute_url` as the page to open |
| OQ-003 profile files | Add YAML for autofill; do not replace markdown/skills/constraints |
| OQ-004 browser lifetime | Headed browser; CLI blocks until Enter/Ctrl+C; then close |
| OQ-005 resume | Candidate Profile `default_resume` path; optional `--resume` later if needed |
| OQ-009 Playwright | Fail CLI with setup instructions if browser binaries are missing |

Record any deviation in local `PROGRESS.md` (never commit that file).

---

## Task order

```text
TASK-001 AGENTS.md Stage 1 exception
    ↓
TASK-002 ignore local profile files
    ↓
TASK-003..006 structured Candidate Profile
    ↓
TASK-007 AutofillResult models
    ↓
TASK-008..011 vacancy resolve
    ↓
TASK-012..015 mapping / classification (no browser)
    ↓
TASK-016..018 Playwright session
    ↓
TASK-019..028 Greenhouse adapter + submit guard
    ↓
TASK-029..035 AutofillService + CLI + logging + integration test
    ↓
TASK-036 manual smoke runbook
    ↓
TASK-051 website ≠ GitHub
    ↓
TASK-052 reusable custom questions
    ↓
TASK-040..041 short LLM answers (brought forward)
    ↓
TASK-053 Greenhouse cover letter Enter manually
    ↓
TASK-054..061 Stage 1H live-smoke React/policy fixes
    ↓
TASK-062..068 Stage 1I third smoke-test follow-ups
    ↓
TASK-069..072 Stage 1J fourth smoke-test follow-ups
    ↓
TASK-073..074 Stage 1K academic level + seniority gating
    ↓
TASK-075 Stage 1L Adyen cross-company Greenhouse smoke
    ↓
TASK-076 Stage 1M office/hybrid + required privacy acknowledgements
    ↓
TASK-077 Stage 1N privacy checkbox interaction / live Adyen remaining gap
    ↓
TASK-078 recommendation → prepare/autofill orchestration
    ↓
TASK-079 application_history APPLIED gate on PrepareApplicationService
    ↓
TASK-037..039 Stage 2 Telegram
    ↓
TASK-080 GitLab unanswered required questions
    ↓
TASK-081 GitLab primary language / OSS / current-location visa
    ↓
TASK-082 GitLab primary-language fill / current-location sponsorship diagnostics / optional gender
    ↓
TASK-083..084 Stage 1P Telegram review handoff + safe failure text
    ↓
TASK-085 Stage 1Q Target Companies unconfirmed-form delivery gate
    ↓
TASK-086 Stage 1Q on_ready exception-safety fix (real live-E2E bug)
    ↓
(Stage 3 LLM remaining polish, if any)
    ↓
TASK-042..046 Stage 4 additional ATS
    ↓
TASK-047..048 Stage 5 auto-submit
    ↓
TASK-049 generated-artifact retention
    ↓
TASK-050 optional vacancy snapshot (only if live resolve is insufficient)
```

---

## Stage 0 — Make autofill implementable

### TASK-001 — Allow Stage 1 autofill in agent instructions

- **Status:** done
- **Depends on:** none
- **Goal:** Update `AGENTS.md` so later agents may implement Stage 1 autofill and Playwright, while auto-submit, Workday, and unrelated rewrites remain forbidden.
- **Area:** `AGENTS.md`
- **Acceptance criteria:**
  - Stage 1 Greenhouse autofill is explicitly in scope.
  - Playwright is allowed as the browser dependency.
  - Auto-submit, CAPTCHA bypass, and Workday remain forbidden unless separately requested.
  - Existing “do not wire unrelated systems” rules remain.
- **Verification:** Read the updated `AGENTS.md`. No application code change. No tests required.

### TASK-002 — Protect local candidate profile files

- **Status:** done
- **Depends on:** none
- **Goal:** Ensure `candidate_profile.local.*` cannot be committed and is ignored by coding agents.
- **Area:** `.gitignore`, `.cursorignore`
- **Acceptance criteria:**
  - `candidate_profile.local.yaml` / `candidate_profile.local.*` are gitignored.
  - `.cursorignore` includes the same pattern.
  - Existing ignores for `.env`, resume binaries, and `data/` remain.
- **Verification:** Inspect ignore files. Do not create or read a real local profile.

---

## Stage 1A — Structured Candidate Profile

### TASK-003 — CandidateProfile schema

- **Status:** done
- **Depends on:** none
- **Goal:** Add a Pydantic model for the ATS-independent structured profile.
- **Area:** new module under `app/application/` or `app/profile/` (do not put fields in the Greenhouse adapter)
- **Acceptance criteria:**
  - Covers identity, professional links, employment, work eligibility, application files, sensitive/voluntary data.
  - Sensitive fields are optional and default to unset / do-not-fill.
  - Work authorization is country-specific and explicit; location does not imply authorization.
  - Extra unknown YAML keys fail validation or are explicitly ignored in one documented way.
- **Verification:** Unit tests for valid payload, missing required identity fields, and “location set but no country authorization”.

### TASK-004 — Example profile YAML

- **Status:** done
- **Depends on:** TASK-003
- **Goal:** Add synthetic `candidate_profile.example.yaml` that is safe for Git and agents.
- **Area:** repository root (or `config/`, but document the path in code)
- **Acceptance criteria:**
  - Values are clearly fake.
  - File loads into the TASK-003 model.
  - Includes `requires_visa_sponsorship` and at least one country-specific eligibility field so mapping tests have data.
- **Verification:** Loader/schema test using the example file.

### TASK-005 — Profile loader (example + local overlay)

- **Status:** historical implementation done; unsafe fact inheritance superseded by TASK-090
- **Depends on:** TASK-004
- **Goal:** Load Candidate Profile from example, overlaying `candidate_profile.local.yaml` when present.
- **Current contract:** See TASK-090. The historical overlay acceptance below
  must not be used to restore synthetic candidate facts into runtime loading.
- **Area:** profile loader module
- **Acceptance criteria:**
  - Runtime prefers local file when it exists.
  - Tests use example / tmp synthetic files only.
  - Missing example file fails with a clear error.
  - Invalid YAML fails with a clear error.
  - Loader does not log email/phone.
- **Verification:** Tests with tmp_path files: example only, local overlay, missing file, invalid YAML.

### TASK-006 — Profile policy tests

- **Status:** done
- **Depends on:** TASK-005
- **Goal:** Lock the “no silent legal inference” rule.
- **Area:** tests for profile helpers / mapping-ready profile
- **Acceptance criteria:**
  - Location/country alone does not produce a work-authorization answer.
  - `requires_visa_sponsorship` is used only when explicitly set.
  - Unset sensitive fields are not treated as answers.
- **Verification:** Focused unit tests only.

---

## Stage 1B — Autofill domain and vacancy resolve

### TASK-007 — Autofill result and field models

- **Status:** done
- **Depends on:** none
- **Goal:** Add `AutofillResult`, statuses, and field classification types.
- **Area:** `app/application/autofill/` models
- **Acceptance criteria:**
  - Statuses: `READY_FOR_REVIEW`, `NEEDS_MANUAL_INTERVENTION`, `FAILED` (names may match spec).
  - Field classes: `SUPPORTED_DETERMINISTIC`, `UNKNOWN_REQUIRED`, `UNKNOWN_OPTIONAL`, `SENSITIVE_OPTIONAL`, `UNSUPPORTED`.
  - Result includes source, external_id, application_url, filled/unresolved/sensitive/unsupported, warnings, `resume_uploaded`, `submit_performed`.
  - Stage 1 construction always sets `submit_performed=False`.
- **Verification:** Model unit tests.

### TASK-008 — VacancyResolver interface

- **Status:** done
- **Depends on:** TASK-007
- **Goal:** Define `resolve(source, external_id) -> ResolvedVacancy` without Telegram.
- **Area:** autofill vacancy lookup module
- **Acceptance criteria:**
  - Input is `source + external_id`.
  - Output includes at least title, company, url/application_url, source, external_id.
  - Unsupported source returns a typed error / `FAILED`, not a guessed vacancy.
  - No Telegram client import.
- **Verification:** Unit test for unsupported source.

### TASK-009 — Greenhouse Target Company resolver

- **Status:** done
- **Depends on:** TASK-008
- **Goal:** Resolve `target_company:greenhouse:<board>` + job id via existing Greenhouse helpers.
- **Area:** autofill resolver + `app/collectors/greenhouse_collector.py` reuse
- **Acceptance criteria:**
  - Parses board from source.
  - Uses `fetch_greenhouse_board_jobs` / `greenhouse_job_to_normalized` (or a small shared fetch-by-id helper if adding one is smaller than filtering the board list).
  - Returns normalized vacancy and application URL.
  - Missing job → clear failure, no exception leak from CLI later.
  - Does not use `GREENHOUSE_BOARDS` collector path.
- **Verification:** Mocked HTTP/respx test: found job, missing job, bad source.

### TASK-010 — Application URL for Greenhouse

- **Status:** done
- **Depends on:** TASK-009
- **Goal:** Define application URL as Greenhouse `absolute_url` (OQ-002 default).
- **Area:** resolver
- **Acceptance criteria:**
  - `application_url` is the job `url` from `NormalizedVacancy`.
  - Empty URL is a resolve failure.
- **Verification:** Included in TASK-009 tests.

### TASK-011 — Resolve does not parse Telegram

- **Status:** done
- **Depends on:** TASK-009
- **Goal:** Prove lookup uses internal source + id only.
- **Area:** tests
- **Acceptance criteria:**
  - Test constructs resolve from strings only; no formatter/card HTML involved.
- **Verification:** Unit test.

---

## Stage 1C — Mapping and classification (no browser)

### TASK-012 — Resume path resolution

- **Status:** done
- **Depends on:** TASK-005
- **Goal:** Choose the resume file for Stage 1 from the structured profile default.
- **Superseded behavior:** The shared four-variant `resume_profiles.yaml` policy
  now selects the actual PDF. The profile default is schema compatibility only;
  never restore it as a fifth resume or a runtime fallback.
- **Area:** autofill resume helper
- **Acceptance criteria:**
  - Uses profile default resume path.
  - Missing file is a clear error / result warning, not a crash inside the adapter.
  - Tests use a tiny synthetic fixture file, not real `resumes/*.pdf`.
  - Does not read PDF bytes in tests.
- **Verification:** Unit tests with tmp files.

### TASK-013 — Standard question mapping

- **Status:** done
- **Depends on:** TASK-006, TASK-007
- **Goal:** Map known Greenhouse-style questions to explicit profile fields only.
- **Area:** autofill question mapper
- **Acceptance criteria:**
  - Sponsorship question maps to `requires_visa_sponsorship` when set.
  - Work-authorization-in-country-X maps only when that country is explicit in the profile.
  - Salary / “why this company” / free text stay unknown.
  - No LLM calls.
- **Verification:** Table-driven unit tests.

### TASK-014 — Field classifier

- **Status:** done
- **Depends on:** TASK-013
- **Goal:** Classify a discovered field into the spec categories.
- **Area:** autofill classifier
- **Acceptance criteria:**
  - Identity/contact/links/resume/explicit eligibility → `SUPPORTED_DETERMINISTIC` when profile has the value.
  - Required custom/unknown → `UNKNOWN_REQUIRED`.
  - Optional unknown → `UNKNOWN_OPTIONAL`.
  - Gender/ethnicity/disability/veteran → `SENSITIVE_OPTIONAL` and not filled.
  - Unrecognized control → `UNSUPPORTED`.
- **Verification:** Unit tests per class.

### TASK-015 — Classifier does not guess

- **Status:** done
- **Depends on:** TASK-014
- **Goal:** Empty profile eligibility leaves work-auth questions unresolved.
- **Area:** tests
- **Acceptance criteria:**
  - Profile without country authorization never classifies that question as deterministic.
- **Verification:** Unit test.

---

## Stage 1D — Browser session

### TASK-016 — Add Playwright dependency

- **Status:** done
- **Depends on:** TASK-001
- **Goal:** Add Playwright after confirming it is not already a dependency.
- **Area:** `pyproject.toml`, lockfile
- **Acceptance criteria:**
  - Playwright is declared (runtime or an explicit extra/dev group — prefer runtime if CLI autofill needs it).
  - No LangChain / Celery / new database added.
  - README or command help can wait until TASK-030; a short comment in `PROGRESS.md` is enough here.
- **Verification:** `uv lock` / `uv sync` succeeds. Import playwright in a trivial test or command.

### TASK-017 — BrowserSession lifecycle

- **Status:** done
- **Depends on:** TASK-016
- **Goal:** Wrap Playwright: headed Chromium, open URL, keep context, close on explicit shutdown.
- **Area:** `app/application/autofill/browser.py` (name may vary)
- **Acceptance criteria:**
  - Can open a local fixture HTML file.
  - Close is explicit; no submit helper.
  - Missing browser binaries produce a clear error.
  - No process leak in unit tests (always close in `finally`).
- **Verification:** Test against a local HTML fixture using Playwright; skip/fail clearly if browsers are not installed, without calling live Greenhouse.

### TASK-018 — Keep-open handoff contract

- **Status:** done
- **Depends on:** TASK-017
- **Goal:** Encode OQ-004: after fill, session stays open until CLI wait returns.
- **Area:** BrowserSession + a small wait helper
- **Acceptance criteria:**
  - `keep_open=True` does not close in the service success path.
  - A `close()` path exists for tests and CLI shutdown.
  - Tests mock the wait; they must not hang.
- **Verification:** Unit tests with a fake/mocked session.

---

## Stage 1E — Greenhouse adapter

Use HTML fixtures under `tests/fixtures/autofill/`. Do not hit live Greenhouse in pytest.

### TASK-019 — Greenhouse application form fixtures

- **Status:** done
- **Depends on:** none
- **Goal:** Add a Greenhouse-like HTML fixture with identity fields, resume upload, sponsorship question, one unknown required question, and one sensitive optional question.
- **Area:** `tests/fixtures/autofill/`
- **Acceptance criteria:**
  - Fixture is local HTML, no network.
  - Includes text inputs, a select or radio, file input, checkbox if practical.
- **Verification:** Fixture file exists and is referenced by later tests.

### TASK-020 — Recognize Greenhouse application page

- **Status:** done
- **Depends on:** TASK-017, TASK-019
- **Goal:** Adapter reports whether the page looks like a Greenhouse application form.
- **Area:** Greenhouse adapter
- **Acceptance criteria:**
  - Fixture page → recognized.
  - Unrelated HTML → `UNSUPPORTED_FORM` / `FAILED`, not a crash.
- **Verification:** Fixture tests.

### TASK-021 — Discover form fields

- **Status:** done
- **Depends on:** TASK-020
- **Goal:** List fields with label, type, required, options, current value.
- **Area:** Greenhouse adapter
- **Acceptance criteria:**
  - Uses label / accessible name / name / stable ATS metadata when possible.
  - Returns enough data for classification.
- **Verification:** Fixture discovery test.

### TASK-022 — Fill text and textarea

- **Status:** done
- **Depends on:** TASK-021, TASK-014
- **Goal:** Fill supported text fields and read them back.
- **Area:** Greenhouse adapter
- **Acceptance criteria:**
  - First/last/email/phone/URL fields fill when classified deterministic.
  - Read-back matches what was filled.
- **Verification:** Fixture test.

### TASK-023 — Fill select / dropdown

- **Status:** done
- **Depends on:** TASK-022
- **Goal:** Fill select by visible option / value without guessing.
- **Area:** Greenhouse adapter
- **Acceptance criteria:**
  - Known option is selected.
  - Missing option → unresolved, not a random first option.
- **Verification:** Fixture test.

### TASK-024 — Fill radio and checkbox

- **Status:** done
- **Depends on:** TASK-023
- **Goal:** Fill boolean / choice controls from explicit mapping only.
- **Area:** Greenhouse adapter
- **Acceptance criteria:**
  - Sponsorship yes/no radio or select works from profile.
  - Unmapped checkbox is left untouched.
- **Verification:** Fixture test.

### TASK-025 — Resume upload

- **Status:** done
- **Depends on:** TASK-012, TASK-021
- **Goal:** Attach the resume file input.
- **Area:** Greenhouse adapter
- **Acceptance criteria:**
  - File input receives the synthetic fixture path.
  - Result marks `resume_uploaded=True` only after read-back shows a file.
- **Verification:** Fixture test with a tiny local file.

### TASK-026 — Read-back validation

- **Status:** done
- **Depends on:** TASK-022, TASK-025
- **Goal:** After fill, inspect DOM/values/required empties/browser validation messages.
- **Area:** Greenhouse adapter / validator
- **Acceptance criteria:**
  - Successful Playwright fill is not enough; validator uses read-back.
  - Empty required unknown field appears in `unresolved_required_fields`.
- **Verification:** Fixture test.

### TASK-027 — CAPTCHA / login / challenge detection

- **Status:** done
- **Depends on:** TASK-020
- **Goal:** Detect challenge pages and return `NEEDS_MANUAL_INTERVENTION`.
- **Area:** Greenhouse adapter
- **Acceptance criteria:**
  - Fixture with captcha/login/challenge markers does not attempt fill/submit.
  - No bypass logic.
- **Verification:** Fixture test.

### TASK-028 — Submit guard

- **Status:** done
- **Depends on:** TASK-021
- **Goal:** Stage 1 adapter/service must not click Submit or call form submit.
- **Area:** adapter + tests
- **Acceptance criteria:**
  - Public adapter API has no `submit()` method, or it is absent from Stage 1 service.
  - Integration test asserts submit control was not clicked and `submit_performed is False`.
  - Fixture may include a Submit button that must remain unclicked.
- **Verification:** Fixture test with a click spy / event listener on the submit button.

---

## Stage 1F — Service, CLI, UX

### TASK-029 — AutofillService orchestration

- **Status:** done
- **Depends on:** TASK-009, TASK-014, TASK-018, TASK-026, TASK-028
- **Goal:** Orchestrate resolve → profile → resume → browser → adapter → result. No collector/Telegram/SQLite writes required.
- **Area:** `AutofillService`
- **Acceptance criteria:**
  - One vacancy per call.
  - Adapter owns selectors; service owns profile/policy.
  - `submit_performed` is always false.
  - Browser remains open on success when `keep_open=True`.
  - Failures return `FAILED` / `NEEDS_MANUAL_INTERVENTION` rather than crashing the process when reasonably catchable.
- **Verification:** Service test with fake adapter + fake resolver, plus one fixture integration after TASK-033.

### TASK-030 — CLI `autofill`

- **Status:** done
- **Depends on:** TASK-029
- **Goal:** Add `uv run python -m app autofill SOURCE EXTERNAL_ID`.
- **Area:** new small CLI module imported from `app/cli.py` or `app/__main__.py` (avoid growing `cli.py` further if a sub-app is easy)
- **Acceptance criteria:**
  - Parses `target_company:greenhouse:<board>` and external id.
  - Does not send Telegram.
  - Does not write SQLite unless a later task explicitly needs it.
  - Exits non-zero on resolve/profile/browser setup failure.
- **Verification:** Typer CLI test with fakes; no live network.

### TASK-031 — Console summary

- **Status:** done
- **Depends on:** TASK-030
- **Goal:** Print filled / needs review / unsupported / resume / Submit NOT PERFORMED.
- **Area:** autofill renderer + CLI
- **Acceptance criteria:**
  - Matches the product summary shape.
  - Does not print full email/phone values (labels only, or masked).
- **Verification:** Renderer unit test.

### TASK-032 — PII-safe autofill logging

- **Status:** done
- **Depends on:** TASK-029
- **Goal:** Log source, id, domain, adapter, field labels/classes, outcomes; never full PII/secrets.
- **Area:** autofill logging helpers
- **Acceptance criteria:**
  - Helper redacts email/phone/address.
  - Tests assert redaction.
- **Verification:** Unit tests.

### TASK-033 — Fixture integration test

- **Status:** done
- **Depends on:** TASK-029, TASK-028, TASK-025
- **Goal:** Greenhouse-like fixture → known fields filled, resume uploaded, unknown required detected, submit not performed.
- **Area:** `tests/application/autofill/` (path may vary)
- **Acceptance criteria:**
  - One end-to-end test against local HTML.
  - No live Greenhouse.
  - Asserts the four outcomes in the spec.
- **Verification:** `uv run pytest` on the new test file.

### TASK-034 — Autofill errors stay out of the main pipeline

- **Status:** done
- **Depends on:** TASK-030
- **Goal:** Autofill is a separate CLI path; `run` / collectors / Telegram are unchanged.
- **Area:** CLI wiring review + a small regression test if needed
- **Acceptance criteria:**
  - `run` does not import Playwright at module import if that would slow or break collection (lazy import is acceptable).
  - No collector calls AutofillService.
- **Verification:** Grep/unit assertion that collectors do not import autofill; existing Target Companies / LinkedIn tests still pass.

### TASK-035 — Sensitive optional fields remain empty

- **Status:** done
- **Depends on:** TASK-033
- **Goal:** Fixture sensitive field is not filled even if a value exists in profile, unless an explicit fill policy is set (Stage 1: never fill).
- **Area:** classifier + integration test
- **Acceptance criteria:**
  - Demographic/voluntary control stays at default.
- **Verification:** Fixture assertion.

### TASK-036 — Manual smoke-test runbook

- **Status:** done
- **Depends on:** TASK-030
- **Goal:** Document a real Greenhouse Target Company smoke test without automating live Greenhouse in pytest.
- **Area:** `docs/` (short runbook) or a section in `PROGRESS.md` / `docs/COMMANDS.md`
- **Acceptance criteria:**
  - Lists: pick source+id, run CLI, confirm fields, confirm resume, confirm no submit, confirm browser stays open.
  - Does not instruct bypassing CAPTCHA.
  - Marks visual confirmation as a user step (spec items 18–19).
- **Verification:** Document exists. Do not run live smoke unless the user asks.

---

## Stage 2 — Telegram → Autofill

Do not start until Stage 1 CLI is verified.

### TASK-037 — Telegram Autofill action for Target Company Greenhouse

- **Status:** done
- **Depends on:** TASK-033, TASK-078, TASK-079
- **Goal:** Add a Telegram action that starts autofill for `target_company:greenhouse:*` using stored source+id. Call `PrepareApplicationService` with `PrepareIntent.EXPLICIT`; do not call AutofillService from Telegram directly.
- **Area:** `app/telegram/`, CLI callback handling
- **Acceptance criteria:**
  - Action appears only for supported Target Company Greenhouse sources.
  - LinkedIn Prepare behavior is unchanged.
  - Routing uses `TelegramDestination`, not scattered source checks.
  - Calls `PrepareApplicationService` with `PrepareIntent.EXPLICIT` and injects `TelegramDeliveryStorage` as the lifecycle lookup. APPLIED vacancies surface `Application already submitted`; Telegram does not reimplement the gate.
- **Verification:** Button/callback tests similar to existing `source_supports_prepare` tests.

### TASK-038 — Telegram action uses internal vacancy resolve

- **Status:** done
- **Depends on:** TASK-037, TASK-009
- **Goal:** Callback loads vacancy via VacancyResolver, not card text.
- **Area:** callback handler
- **Acceptance criteria:**
  - Handler passes source+external_id to resolver.
  - No HTML/card parsing for autofill inputs.
- **Verification:** Handler unit test with fake resolver.
- **Implementation note:** Telegram does not import VacancyResolver or Greenhouse. It passes `source + external_id` into `PrepareApplicationService`; `AutofillService.run` resolves the vacancy. Recommendation is loaded with `TargetCompanyAnalysisCache.get_by_identity` (durable JSON, survives restart). Missing recommendation is `UNKNOWN` and fail-closes in the application layer.

### TASK-039 — Target Companies callback tests

- **Status:** done
- **Depends on:** TASK-038
- **Goal:** Cover destination chat, compact `tcg.<board>` source, and failure answer to the user.
- **Area:** `tests/test_telegram_*.py` style tests
- **Acceptance criteria:**
  - Wrong chat rejected.
  - Resolve failure does not crash poller.
- **Verification:** Existing Telegram test patterns.

---

## Stage 3 — LLM-assisted custom questions

### TASK-040 — Generated answers with policy/confidence

- **Status:** done
- **Depends on:** TASK-033
- **Goal:** Optional generation for unknown custom questions, never silently treated as deterministic.
- **Area:** autofill + LLM client
- **Acceptance criteria:**
  - Generated answers are marked generated and require review unless a later policy says otherwise.
  - Stage 5 auto-submit must still treat them as needing review unless explicitly permitted.
  - Answers are 1–3 short sentences and may only use candidate/job facts already present.
  - Legal/sensitive/factual-personal questions are never sent to the LLM.
  - For select/radio/multi-select, LLM output is matched against real options; no option → unresolved.
- **Verification:** Unit tests with fake LLM.
- **Note:** Brought forward from Stage 3 by the Agoda 7044713 smoke test. Still not auto-submittable.

### TASK-041 — Review handling for generated answers

- **Status:** done
- **Depends on:** TASK-040
- **Goal:** Surface generated answers in the summary as needs-review.
- **Area:** result renderer / AutofillResult
- **Acceptance criteria:**
  - Generated required answers do not flip status to auto-submittable.
  - Summary lists generated answers separately from deterministic fills.
- **Verification:** Unit tests.

---

## Stage 4 — Additional ATS

Watchers belong in `app/company_watch/watchers/`. Autofill adapters belong in the autofill layer. Do not combine both in one task.

### TASK-042 — Lever Target Company watcher

- **Status:** done
- **Depends on:** none (discovery-only; do not block on autofill)
- **Goal:** Collect Lever companies from `target_companies.yaml` into `NormalizedVacancy`.
- **Area:** `app/company_watch/watchers/`
- **Acceptance criteria:** Same watcher rules as Greenhouse: per-company errors, source `target_company:lever:<slug>`, title filters, no SQLite/Telegram.
- **Verification:** Watcher tests mirroring `tests/company_watch/watchers/test_greenhouse_watcher.py`.
- **Note:** Do not wire into `run`/Telegram in the same change unless a follow-up task exists.

### TASK-043 — Ashby Target Company watcher

- **Status:** done
- **Depends on:** none
- **Goal:** Same as TASK-042 for Ashby.
- **Area:** company_watch watchers
- **Acceptance criteria:** Analogous to TASK-042.
- **Verification:** Focused watcher tests.

### TASK-044 — SmartRecruiters Target Company watcher

- **Status:** verified — TASK-092 pilot complete; TASK-094 adds Wise-only runtime discovery, supervised production acceptance pending
- **Depends on:** none
- **Goal:** Same as TASK-042 for SmartRecruiters.
- **Area:** company_watch watchers
- **Acceptance criteria:** Analogous to TASK-042.
- **Verification:** Focused watcher tests.

### TASK-045 — Workday Target Company watcher

- **Status:** blocked
- **Depends on:** explicit user request (`OQ-006`)
- **Goal:** Workday watcher.
- **Area:** company_watch watchers
- **Acceptance criteria:** Not started until requested.
- **Verification:** n/a

### TASK-046 — Additional autofill adapters

- **Status:** implemented for Lever and bounded Ashby; additional ATS not implemented
- **Depends on:** TASK-033 and the matching watcher
- **Goal:** Add autofill adapters only after Greenhouse Stage 1 is done, one ATS per iteration.
- **Area:** autofill adapters
- **Acceptance criteria:** Same Stage 1 behavior: no submit, fixture tests, profile isolation.
- **Verification:** Per-adapter fixture tests.

---

## Stage 5 — Safe auto-submit

### TASK-047 — Auto-submit policy

- **Status:** done
- **Depends on:** TASK-033, TASK-041
- **Goal:** Compute `AUTO_SUBMIT_SAFE` vs `NEEDS_REVIEW` from AutofillResult without submitting.
- **Area:** autofill policy module
- **Acceptance criteria:**
  - Any unresolved required, generated-unpermitted, captcha, validation error, or unsupported required control → `NEEDS_REVIEW`.
  - Policy is deterministic.
- **Verification:** Unit tests.

### TASK-048 — Auto-submit execution

- **Status:** done
- **Depends on:** TASK-047 and an explicit user request to enable submit
- **Goal:** Submit only when policy is `AUTO_SUBMIT_SAFE`.
- **Area:** autofill service
- **Acceptance criteria:**
  - Default remains no submit until this task is explicitly executed.
  - `submit_performed` is true only after a real successful submit path.
- **Verification:** Fixture tests; still no live Greenhouse in pytest.
- **Implementation notes (2026-09-17):** `app/application/autofill/submit.py` adds
  `attempt_auto_submit`, gated on all of: `AUTO_SUBMIT_ENABLED` config flag
  (default `false`), `evaluate_auto_submit_policy(result)` returning
  `AUTO_SUBMIT_SAFE`, no challenge detected immediately before the click, a
  successful Submit-button click, and a post-submit confirmation read-back.
  `GreenhouseSubmitAdapter`/`LeverSubmitAdapter` live in this new module, not
  on `GreenhouseAdapter`/`LeverAdapter` — those keep having no `submit` method
  (see the existing `not hasattr(adapter, "submit")` tests). Also fixed
  `AutofillService._fill_open_page` calling `stage1_autofill_result(...,
  submit_performed=True)`: the factory already forced it back to `False`, but
  the call site is now consistent with "Stage 1 never submits". Manual-review
  browser handoff is unchanged and still runs after a successful auto-submit,
  since post-submit steps (e.g. email verification) still need a human.

---

## Housekeeping (do not mix into Stage 1 adapter work)

### TASK-049 — Generated artifact retention

- **Status:** done
- **Depends on:** none
- **Goal:** Prevent unbounded growth of `data/prepared/` without deleting `resumes/*.pdf`.
- **Area:** application preparation / cleanup
- **Acceptance criteria:**
  - Durable resumes are untouched.
  - Rebuildable cover-letter artifacts have a documented retention rule (age, or overwrite in place — choose one and test it).
- **Verification:** Unit tests on a tmp artifacts dir.

### TASK-050 — Optional vacancy snapshot store

- **Status:** deferred — no demonstrated target-company live-resolver failure requiring it
- **Depends on:** TASK-009 proven insufficient (job gone / need offline resolve)
- **Goal:** Persist enough vacancy fields for autofill without using Telegram as storage.
- **Area:** storage (schema change only in this dedicated task)
- **Acceptance criteria:**
  - Lookup by source+external_id.
  - No Telegram parsing.
  - Do not start this task during Stage 1 unless live resolve is blocked.
- **Verification:** Storage tests.

---

## Stage 1G — Live Greenhouse smoke-test follow-ups (Agoda 7044713)

Do not hardcode Agoda selectors or vacancy-specific answers. Extend mapping, profile, and the Greenhouse adapter generically.

### TASK-051 — Website / Blog / Other is not GitHub

- **Status:** done
- **Depends on:** TASK-013
- **Goal:** GitHub fills only GitHub-specific fields. Website/Blog/Other uses an explicit website/portfolio URL only.
- **Area:** question mapper + CandidateProfile website helper
- **Acceptance criteria:**
  - GitHub/LinkedIn are never used as a website fallback.
  - A GitHub or LinkedIn URL stored in `professional_links.website` is not used for Website/Blog/Other.
  - Missing explicit website → unresolved, even if required.
- **Verification:** Mapper unit tests.

### TASK-052 — Reusable custom questions from structured profile

- **Status:** done
- **Depends on:** TASK-003, TASK-013
- **Goal:** Answer standard reusable application questions from explicit CandidateProfile data only.
- **Area:** CandidateProfile schema, example YAML, question mapper, option matching
- **Acceptance criteria:**
  - Reuse `years_of_experience` (optional `years_of_relevant_experience` override).
  - Explicit fields for academic level, tech stack, field of interest, relocation destinations, employee relationship, privacy consent.
  - Multi-select chooses at most N options that exist in both the profile and the form.
  - Conditional employee-relationship details stay empty when the answer is No.
  - No legal/sensitive inference.
- **Verification:** Profile + mapper unit tests; Greenhouse-like fixture for select/multi-select/relocation/relationship.

### TASK-053 — Greenhouse cover letter via Enter manually

- **Status:** done
- **Depends on:** TASK-022
- **Goal:** Reuse existing cover-letter generation. On Greenhouse, prefer Enter manually, wait for the editor, insert text, read it back.
- **Area:** extracted cover-letter helper, Greenhouse adapter, AutofillService
- **Acceptance criteria:**
  - LinkedIn prepare still uses the same generation path.
  - No cover letter → field unresolved, autofill continues.
  - Submit is not performed.
  - Read-back must confirm the React/textarea value.
- **Verification:** Adapter fixture test with mocked cover-letter text; LinkedIn prepare tests still pass.

---

## Stage 1H — Second live smoke-test follow-ups (Agoda 7044713)

Do not hardcode Agoda selectors or vacancy-specific answers. Represent answers as generic CandidateProfile / application-policy data. Greenhouse only owns React interaction and read-back.

### TASK-054 — Phone country code vs national number

- **Status:** done
- **Depends on:** TASK-022
- **Goal:** If an intl-tel widget has a country selector, select the country there and fill the phone input with the national number only. Strip a known calling code from a stored `+998...` value. Do not strip digits when the calling code is unknown. Read-back must contain the prefix exactly once.
- **Area:** `app/application/autofill/phone.py`, Greenhouse adapter
- **Verification:** Unit tests for `+998` vs national form; fixture with Uzbekistan selector.

### TASK-055 — React multi-select persistence

- **Status:** done
- **Depends on:** TASK-023
- **Goal:** Selecting the next Greenhouse React multi-select option must not replace previous chips. Respect max count (top 3). Use only technologies from CandidateProfile that exist as visible options. After each selection, wait and read chips; success only if all previously selected values remain.
- **Verification:** Fixture where Java, Kotlin, and Spring Boot are chosen sequentially and all three remain.

### TASK-056 — Boolean False maps to visible No

- **Status:** done
- **Depends on:** TASK-023
- **Goal:** Semantic booleans are not HTML `true`/`false` unless those are the visible options. True → Yes / Yes,...; False → No / No,.... React dropdowns: open → click visible option → wait → read back the visible label. If it did not persist, report unresolved.
- **Verification:** Fixture Yes/No React selects for relocation and employee relationship.

### TASK-057 — Generic relocation willingness policy

- **Status:** done
- **Depends on:** TASK-052
- **Goal:** `application_policy.relocation.willing: true` answers relocation-willingness questions YES, including “based in X or open to relocate to X”. No destination whitelist. Does not imply current residence, work authorization, or visa status.
- **Verification:** Mapper tests for Bangkok OR-relocate, unlisted city, and generic “open to relocation”.

### TASK-058 — Undeclared relationships and prior affiliations default to No

- **Status:** done
- **Depends on:** TASK-052
- **Goal:** Ordinary employee-relationship and named prior-affiliation questions answer No unless the profile records otherwise. Explicit `prior_affiliations` (e.g. Deloitte associated: false) is matched by organization name in the question. Conditional follow-ups stay empty and are not unresolved when inactive. Not used for legal, criminal, demographic, or sensitive questions. LLM must not invent these answers.
- **Verification:** Mapper + React fixture for relationship No, Deloitte long-form No, inactive employee name.

### TASK-059 — Truthful application-source preference

- **Status:** done
- **Depends on:** TASK-013
- **Goal:** “How did you hear about us/this job?” uses an ordered preference: Company Website / Careers Website / Careers Page / Direct Application, then LinkedIn, then Other. Never Employee Referral, Recruiter, Agency, Event, University. Match only options present on the form; otherwise unresolved.
- **Verification:** Mapper tests plus React fixture with mixed allowed/forbidden options.

### TASK-060 — Cover letter Enter manually + cover_letter_filled

- **Status:** done
- **Depends on:** TASK-053
- **Goal:** Detect the Cover Letter section, click Enter manually (not Attach), wait for the editor, reuse existing cover-letter generation, fill through Playwright, read back, set `cover_letter_filled`.
- **Verification:** React/Greenhouse fixture: Enter manually → editor → text survives read-back. Service reports `cover_letter_filled`.

### TASK-061 — Centralized React interact / read-back

- **Status:** done
- **Depends on:** TASK-054, TASK-055, TASK-056
- **Goal:** For Greenhouse React controls: detect type, interact like a user, wait for option/editor state, read visible state, compare to the intended semantic value, only then mark filled. No generic sleep-and-hope. Multi-select: expected set ⊆ chips. Single select: visible label matches. Text: input value matches. Phone: prefix once.
- **Area:** `app/application/autofill/react_controls.py`
- **Verification:** Covered by TASK-054..060 fixture tests.

---

## Stage 1I — Third live smoke-test follow-ups (Agoda 7044713)

Do not hardcode Agoda selectors or vacancy-specific answers. CandidateProfile / ApplicationPolicy / question overrides own the answers. Greenhouse only discovers, interacts, and verifies visible state.

### TASK-062 — Cover letter generation complies with validation

- **Status:** done
- **Depends on:** TASK-060
- **Goal:** Reuse existing cover-letter generation. Prompt the model to write a concise letter with normally 1–2 core technologies (not a stack dump). Keep the existing validator cap (do not weaken it). If the first draft fails validation, the retry user message must include the validation reason so the second attempt can correct it.
- **Area:** `prompts/create_cover_letter.md`, `app/llm_client.py`
- **Verification:** Mocked LLM tests: too-many-technologies retry includes the reason; a short valid letter passes. No live LLM.

### TASK-063 — Strict tech-stack matching (Java ≠ JavaScript)

- **Status:** done
- **Depends on:** TASK-055
- **Goal:** Multi-select uses only technologies explicitly listed in CandidateProfile that exist as visible options. “Top 3” means at most 3, not exactly 3. Identifier-safe matching: Java must not select JavaScript. After each selection, read chips back; previous selections must remain.
- **Verification:** Fixture with JavaScript available but absent from skills → Java + Kotlin only.

### TASK-064 — Explicit gender autofill

- **Status:** done
- **Superseded policy:** TASK-071/current mapper leaves optional gender blank and
  uses a listed non-disclosure option for required gender. Do not restore the
  historical direct-demographic-fill behavior described below.
- **Depends on:** TASK-014
- **Goal:** If CandidateProfile has an explicit gender value, map it to the matching visible option and fill it. Do not default to Prefer not to disclose. Other sensitive fields stay unfilled unless `fill_sensitive_fields` is true. Required gender with an explicit value is not unresolved merely because it is sensitive.
- **Verification:** Mapper + React/native select fixture; read-back of the visible label.

### TASK-065 — Newsletter No / SMS Yes application policy

- **Status:** done
- **Superseded default:** TASK-072/current model defaults SMS updates to No.
  The historical Yes requirement below is not the current application policy.
- **Depends on:** TASK-013
- **Goal:** Optional/required recruitment-newsletter / other-job-opening questions default to No. SMS/text interview-update questions default to Yes. Configurable on ApplicationPolicy, not Agoda wording.
- **Verification:** Mapper tests + React Yes/No read-back.

### TASK-066 — Reusable question overrides

- **Status:** done
- **Depends on:** TASK-052
- **Goal:** Explicit per-question answers (match on question text contains) for facts that are not universal, e.g. engineering blog = Yes, applied in the past 6 months = No. LLM must not invent these. Adapter stays generic.
- **Verification:** Mapper tests with synthetic override YAML; LLM eligibility false.

### TASK-067 — Current country/region and generic prior employment

- **Status:** done
- **Depends on:** TASK-058
- **Goal:** “In which country/region are you currently based?” maps from CandidateProfile country (location, not citizenship/authorization). Ordinary “presently employed by [company group]” questions default to No via undeclared-affiliation policy. Map to the visible negative option.
- **Verification:** Mapper + React fixture read-back.

### TASK-068 — React live-option fill for source / skills / cover letter persist

- **Status:** done
- **Depends on:** TASK-059, TASK-062, TASK-063
- **Goal:** At fill time, inspect live visible options (How did you hear, tech stack, gender, country). Cover Letter: Enter manually → wait until editor is visible/ready → Playwright fill → wait for React persist → read-back before `cover_letter_filled`.
- **Verification:** Existing cover-letter fixture plus TASK-063; source still selects Company Website when present.

---

## Stage 1J — Fourth live smoke-test follow-ups (Agoda 7044713)

Reuse TASK-062..065 rather than duplicating them. The fourth live run showed TASK-063 persistence working (Java+Kotlin) and TASK-065 React SMS clicks working, but the **desired answers and remaining failures changed**.

Do not hardcode Agoda selectors. CandidateProfile / ApplicationPolicy / question overrides own answers. Greenhouse only discovers, interacts, and verifies visible state.

### TASK-069 — Cover letter pipeline: generation + Cover Letter section Enter manually

- **Status:** done
- **Depends on:** TASK-062, TASK-060
- **Goal:** Trace the full cover-letter path. Generation must retry with the validation reason (do not weaken the 4-area cap). Autofill must locate the Cover Letter **section** (not `#cover_letter` file input, not Resume's Enter manually), click Enter manually there, wait for the editor, fill, and confirm persisted read-back. Each failing stage must be logged (`generation never invoked`, validation rejected, Enter manually not found, editor missing, React cleared).
- **Area:** `app/application/autofill/cover_letter.py`, `greenhouse.py`, `service.py`, `prompts/create_cover_letter.md`, `app/llm_client.py`
- **Verification:** Fixture with Resume Enter manually **and** Cover Letter Enter manually plus a `#cover_letter` file input. Generated text lands in the cover-letter editor only. Missing Enter manually and React-cleared editor are reported as those stages. Mocked generation retry still includes the validation reason.

### TASK-070 — Top-N truthful tech-stack selection at fill time

- **Status:** done
- **Depends on:** TASK-063
- **Goal:** For questions that request top N, intersect the **full** CandidateProfile professional stack with **live** visible options, rank by profile order, and select up to N truthful matches. Do not pre-filter against incomplete discovery-time options (that dropped Spring Boot). Do not pad with JavaScript or any skill absent from the profile.
- **Verification:** >=3 truthful live matches → exactly 3 chips; only 2 profile matches → 2 chips; JavaScript present but not in profile → not selected; chips persist.

### TASK-071 — Gender demographic policy: prefer not to disclose

- **Status:** done
- **Depends on:** TASK-064
- **Goal:** ApplicationPolicy selects Prefer not to disclose (or a semantic equivalent) for demographic gender questions. This overrides filling Female from `sensitive.gender`. Not Agoda-specific. Not sent to the LLM. Required gender with a non-disclosing option counts as answered after read-back.
- **Verification:** Mapper + React/native fixture read-back of Prefer not to disclose even when `sensitive.gender` is Female.

### TASK-072 — SMS recruitment updates default to No

- **Status:** done
- **Depends on:** TASK-065
- **Goal:** ApplicationPolicy `sms_interview_updates` defaults to No. Newsletter remains No. Relocation Yes, employee relationship No, prior affiliation No, source preference, current location, and question overrides are unchanged.
- **Verification:** Mapper + React Yes/No read-back. Existing SMS=Yes tests updated.

---

## Stage 1K — Academic level + seniority gating (Agoda 7044713)

Do not hardcode Agoda selectors. Education is CandidateProfile / ATS-independent. Greenhouse only maps the semantic degree onto a visible option and verifies read-back. Seniority/recommendation policy stays in the existing company-watch models; the Greenhouse adapter does not decide vacancy fit.

### TASK-073 — Awarded academic level is master's-equivalent, not Diploma or Doctorate

- **Status:** done
- **Depends on:** TASK-052
- **Goal:** Highest *awarded* degree is an ATS-independent token (`MASTERS`). Russian specialist / equivalent maps to master's. Completed postgraduate / aspirantura without an awarded doctorate does not become doctorate. Greenhouse maps `MASTERS` onto the visible option "Master's Degree", waits for React state, reads the label back, and reports filled only if that label persists. Diploma must not be selected via substring aliases such as "ma".
- **Area:** `candidate_profile.py`, `options.py`, Greenhouse adapter, example YAML
- **Verification:** Specialist/master-equivalent → Master's Degree; postgraduate without doctorate still Master's; awarded doctorate → Doctorate Degree; bachelor → Bachelor's Degree; Diploma is not an accidental fallback. Fixture read-back of "Master's Degree".

### TASK-074 — SKIP vacancies stay out of autonomous application; manual autofill CLI remains

- **Status:** done
- **Depends on:** none (audit of existing recommendation/seniority; gate already existed at Telegram send)
- **Goal:** Confirm Lead Software Engineer titles (including Agoda 7044713) are `LEAD_MANAGER` / `SKIP`. Staff/Principal remain stretch `CHECK_MANUALLY`. Senior IC can be `APPLY_NOW` when otherwise eligible. The normal autonomous workflow must not auto-apply/autofill SKIP vacancies. Explicit `autofill SOURCE EXTERNAL_ID` must still run for a SKIP smoke-test vacancy. Do not put this gate in the Greenhouse adapter.
- **Area:** `application_recommendation.allows_autonomous_application_workflow`, Target Companies send path, autofill CLI isolation tests
- **Verification:** Lead title SKIP and not Telegram-sent; Senior sent when eligible; AutofillService/CLI do not consult recommendation.

---

## Stage 1L — Cross-company Greenhouse smoke (Adyen)

Do not hardcode Adyen selectors or vacancy-specific answers. The goal is to prove Stage 1 Greenhouse autofill is reusable, not Agoda-specific.

### TASK-075 — Second live Greenhouse smoke: Adyen Unified Platform

- **Status:** done
- **Depends on:** TASK-074 (Agoda Stage 1 smoke passed sufficiently)
- **Goal:** Select a live Adyen Greenhouse IC vacancy, audit the adapter for company-specific coupling, run fixture tests, and give the user an exact CLI command. Do **not** run the live headed browser from the agent.
- **Area:** `PROGRESS.md`, `docs/autofill_smoke.md`; no adapter change unless leakage is found
- **Selected vacancy:** `Software Engineer (Java) - Unified Platform` / `target_company:greenhouse:adyen` / `7342887` (Amsterdam, ordinary IC, cached recommendation `APPLY_NOW`). Ranked above Senior Financial Products `7573921` (`CHECK_MANUALLY`) because it is the only current Adyen `APPLY_NOW` Java IC role.
- **Acceptance criteria:**
  - Agoda/Booking/Deloitte/engineering-blog answers are not hardcoded in the Greenhouse adapter.
  - CandidateProfile / ApplicationPolicy / question overrides remain the answer owners.
  - Cover-letter generation uses the resolved vacancy context.
  - User runs `uv run python -m app autofill target_company:greenhouse:adyen 7342887` and does not click Submit.
- **Verification:** Static coupling audit + existing autofill/policy/Playwright fixture tests. Live visual confirmation is a user step.

### TASK-076 — Office/hybrid policy + required privacy acknowledgement checkboxes
TASK-077 — Greenhouse privacy checkbox interaction (label-backed / React)

- **Status:** done
- **Depends on:** TASK-075 (Adyen live form remaining gaps)
- **Goal:** Fill office/hybrid attendance questions Yes from generic ApplicationPolicy, and auto-check only required application/recruitment privacy acknowledgements (including Point of Data Transfer / Acknowledge/Confirm). Do not auto-check marketing, SMS, legal certifications, or work-authorization declarations. Greenhouse only discovers, clicks, waits, and verifies visible/checked state.
- **Area:** `ApplicationPolicy`, question mapper, acknowledgement classifier, Greenhouse checkbox interaction / read-back
- **Acceptance criteria:**
  - Office/hybrid willingness (N days in office, hybrid schedule, onsite at the job location) maps to the visible Yes option. Not Amsterdam/Adyen-specific.
  - Office policy does not imply current location or work authorization.
  - Required privacy/data-transfer/privacy-notice acknowledgements are checked only when classified as safe application-privacy and read-back `checked=true`.
  - Newsletter / talent-pool / SMS remain No / unchecked.
  - Unknown legal declarations (criminal, certify-true-and-complete) stay unresolved.
  - Click is not treated as success; Playwright checked/visible state is.
- **Verification:** Mapper unit tests + Playwright fixture with office Yes/No, Point of Data Transfer checkbox, newsletter, SMS, and unsafe legal checkboxes. Do not run the live Adyen browser from the agent.

---

### TASK-077 — Greenhouse privacy checkbox interaction (label-backed / React)

- **Status:** done
- **Depends on:** TASK-076 (office/hybrid Yes verified live; Point of Data Transfer still unchecked)
- **Goal:** The required privacy acknowledgement is discovered, classified, and actually checked in the browser. Do not change ApplicationPolicy. Fix generic Greenhouse checkbox interaction and read-back for hidden/styled/label-backed controls. If it fails again, the CLI summary must show a privacy acknowledgement diagnostic block.
- **Area:** Greenhouse checkbox discovery context, `react_controls` checkbox strategies, autofill summary diagnostics
- **Acceptance criteria:**
  - Ancestor question copy (not only `fieldset` / `.field` / `[class*=question]`) is used so `Acknowledge/Confirm` inherits Point of Data Transfer / Applicant Privacy Notice context.
  - Interaction tries user-like strategies: visible option text, associated label, `role=checkbox`, then `locator.check()` only for a real enabled checkbox. Click is not success; `input.checked` or `aria-checked="true"` after React settle is.
  - A realistic fixture matches a visually hidden `question_*[]` checkbox plus label-backed Acknowledge/Confirm, including React reverting programmatic `.check()`.
  - Newsletter remains unchecked. No Submit. No Adyen-specific selectors.
- **Verification:** Playwright fixture tests + mapper/option unit tests. Do not run the live Adyen browser from the agent.

---

## Stage 1O — Connect recommendation to application preparation

Do not polish individual Greenhouse forms here. Do not click Submit. Do not
wire Telegram UI in the same change.

### TASK-078 — Prepare Application orchestration from a recommended vacancy

- **Status:** done
- **Depends on:** TASK-029, TASK-074, TASK-075
- **Goal:** Connect discovery/recommendation to AutofillService with recommendation safety. Manual `autofill SOURCE EXTERNAL_ID` stays an ungated diagnostic path.
- **Area:** `app/application/prepare_application.py` (application/domain). Do not put this gate in the Greenhouse adapter or Autofill CLI.
- **Acceptance criteria:**
  - `prepare_application(vacancy)` / `PrepareApplicationService.prepare` reuses the same `AutofillService.run` contract as the CLI.
  - `APPLY_NOW` may enter prepare/autofill for autonomous or explicit intent.
  - `CHECK_MANUALLY` does not auto-proceed; it may proceed only with `PrepareIntent.EXPLICIT`.
  - `SKIP` is blocked from both autonomous and explicit product prepare paths.
  - Manual CLI `python -m app autofill SOURCE EXTERNAL_ID` does not consult this gate.
  - Greenhouse adapter has no recommendation logic.
  - No auto-submit; no Telegram button in this task.
- **Verification:** Focused unit tests with a fake AutofillService. No live browser.

### TASK-079 — Block APPLIED vacancies in PrepareApplicationService

- **Status:** done
- **Depends on:** TASK-078
- **Goal:** Product prepare/autofill must consult canonical `application_history` and refuse vacancies that are already APPLIED. Diagnostic CLI `autofill SOURCE EXTERNAL_ID` stays ungated.
- **Area:** `app/application/prepare_application.py`, `TelegramDeliveryStorage.get_history_status`. Do not put this gate in Telegram, Greenhouse, or Autofill CLI.
- **Acceptance criteria:**
  - Lookup is `(source, external_id)` via the existing history repository method, injected like `AutofillRunner`.
  - APPLIED blocks for APPLY_NOW and CHECK_MANUALLY, AUTONOMOUS and EXPLICIT.
  - APPLIED does not reach AutofillService. Blocked reason is `Application already submitted`.
  - SENT / FOUND / PREPARED / SKIPPED / missing row do not add extra lifecycle blocks in this task.
  - Same `external_id` under a different `source` is not a false APPLIED block.
  - Manual CLI autofill does not consult recommendation or application history.
  - No Telegram UI. No Greenhouse fill changes. No schema change.
- **Verification:** Focused unit tests with a fake AutofillService plus tmp SQLite history lookup. No live browser.

### TASK-080 — Fill remaining GitLab Greenhouse required questions from known facts

- **Status:** done
- **Depends on:** TASK-052, TASK-054..061
- **Goal:** Fill four previously unanswered required Greenhouse questions when CandidateProfile/policy already has the facts: current country of residence, location-derived “located in X or Y?”, explicit employment/post-employment restrictions, and prior employment/consulting affiliation wording.
- **Area:** `CandidateProfile` / `ApplicationPolicy`, semantic mapper in `questions.py`, option parsing, Greenhouse boolean-choice fill/readback. No GitLab-specific adapter selectors. No auto-submit. Do not infer citizenship, work authorization, or location from relocation willingness.
- **Acceptance criteria:**
  - “What is your current country of residence?” maps from `identity.country`.
  - “Are you located in the UK or Poland?” is a generic location-derived yes/no from current residence only.
  - Employment-agreement / post-employment-restriction questions use an explicit profile fact; unset does not invent an answer; unrelated criminal/background/export-control/certify questions stay unanswered.
  - “Have you previously worked at or consulted for …?” uses the existing prior-affiliation policy (default No).
  - Greenhouse adapter has no company-name special case.
- **Verification:** Focused mapper, profile, option, and Playwright React-control tests. No live GitLab browser in this task.

### TASK-081 — Primary language, open-source links, GitLab username, current-location visa

- **Status:** done
- **Depends on:** TASK-080
- **Goal:** Fill remaining GitLab required professional questions from explicit profile facts, and stop answering current-location visa/sponsorship questions from an unrelated destination visa option such as Netherlands HSM.
- **Area:** CandidateProfile professional links / employment / country-specific `requires_sponsorship`, semantic mapper, sponsorship option matching. No GitLab-specific adapter selectors. No auto-submit. Do not infer citizenship from residence.
- **Acceptance criteria:**
  - Primary programming language/framework uses the strongest explicit language (Java), not a stack dump.
  - Open-source project links use only explicit `open_source_urls`; missing URLs stay unresolved; GitHub/website are not invented substitutes.
  - GitLab username fills only when explicit; optional absence is not an error.
  - “sponsorship for a visa to remain in your current location” is not answered from global/NL destination sponsorship policy.
  - Generic relocation questions still use the existing relocation policy.
- **Verification:** Focused mapper, profile, option, live-choice, and Playwright tests. No live GitLab browser.

### TASK-082 — GitLab primary-language fill, current-location sponsorship diagnostics, optional gender

- **Status:** done
- **Depends on:** TASK-081
- **Goal:** Make an explicit `employment.primary_programming_language` value reach a required free-text primary language/framework control; keep current-location sponsorship unresolved without an Uzbekistan-specific fact and explain why; leave optional Gender untouched while required Gender still selects a non-disclosure option.
- **Area:** Semantic mapper, Greenhouse text/React fill + readback, autofill summary notes. No GitLab-specific adapter selectors. No auto-submit. Do not answer current-location sponsorship from the global flag or a Netherlands fact.
- **Acceptance criteria:**
  - Required free-text “primary programming language and/or framework” fills Java from CandidateProfile and survives React interaction/readback.
  - Current-location sponsorship with residence Uzbekistan does not consume a Netherlands country-specific fact; missing Uzbekistan fact stays unresolved with reason `current-location sponsorship requires country-specific fact for Uzbekistan`.
  - Optional Gender remains untouched; required Gender selects Prefer not to disclose / Decline to self identify / equivalent. Requiredness comes from discovered field metadata (`required` / `aria-required`), not label guessing. Actual `sensitive.gender` is never filled.
  - Existing required Agoda Gender* behavior still works.
- **Verification:** Focused mapper, classifier, option, summary, live-choice, and Playwright React-control tests. No live GitLab browser.

---

## Stage 1P — Telegram-triggered browser review handoff + safe failure text

An audit of the already-completed Stage 2 Telegram → Prepare → Autofill wiring
(TASK-037..039, TASK-078, TASK-079) found two real gaps not previously
tracked: the browser handoff used builtin `input()` even for the
Telegram-triggered background thread, and FAILED/NEEDS_MANUAL_INTERVENTION
detail was collapsed into a bare "Preparation failed." string before
reaching Telegram. This stage fixes both without touching the underlying
Stage 2 wiring, ATS adapter, or any recommendation/lifecycle gate.

### TASK-083 — Session-identified browser review handoff for Telegram

- **Status:** done
- **Depends on:** TASK-037..039
- **Goal:** Replace the terminal-`input()` browser handoff for the
  Telegram-triggered prepare path with an explicit Telegram "Done reviewing"
  action, keyed by an opaque per-run session id, so multiple concurrent
  preparations never share stdin and closing one session never closes
  another.
- **Area:** `app/application/autofill/review_session.py` (new,
  Telegram/ATS-agnostic registry), `app/application/explicit_prepare_runtime.py`
  (injectable `wait_for_review`), `app/telegram/client.py` (Done-reviewing
  button + callback-data helpers), `app/cli.py` (`_dispatch_target_company_application_prepare`
  wiring, `_handle_review_done_callback`, shutdown-time `close_all()` /
  `wait_all_discarded()`). Diagnostic CLI (`app/application/autofill/cli.py`)
  is untouched and keeps the original `input()` handoff.
- **Acceptance criteria:**
  - Telegram-triggered `AutofillService.run` never calls builtin `input()`.
  - The browser stays open (no `session.close()`) until "Done reviewing" is
    tapped for that specific session id.
  - Two concurrent preparations get independent session ids; closing one
    never touches the other's browser.
  - A duplicate "Done reviewing" tap, or one for an unknown/already-closed
    session, answers gracefully (no exception, no hang).
  - `run` shuts down cleanly: pending sessions are signaled and given a
    bounded grace period to close before the process exits.
  - No auto-submit; no new code path can click Submit.
- **Verification:** `tests/application/autofill/test_review_session.py`,
  `tests/application/autofill/test_review_handoff.py`,
  `tests/test_telegram_target_company_prepare.py` (Done-reviewing cases),
  `tests/application/autofill/test_pipeline_isolation.py` (submit-capability
  scan), `tests/application/autofill/test_cli.py` (diagnostic CLI unchanged).

### TASK-084 — Safe Telegram text for autofill failure / manual intervention

- **Status:** done
- **Depends on:** TASK-037..039
- **Goal:** Stop collapsing `FAILED` results into a bare "Preparation
  failed." and `NEEDS_MANUAL_INTERVENTION` into a bare "Manual review
  needed." Map a coded `AutofillFailureReason` (not raw exception text) to a
  concise, safe, actionable Telegram message, and surface the known
  CAPTCHA/Cloudflare/login challenge token when present.
- **Area:** `app/application/autofill/models.py` (`AutofillFailureReason`,
  `AutofillResult.failure_reason`), `app/application/autofill/service.py`
  (sets the reason on every FAILED path), `app/telegram/application_prepare.py`
  (`format_application_prepare_failed_text`, challenge label in
  `format_application_prepare_completed_text`).
- **Acceptance criteria:**
  - `UNSUPPORTED_FORM` explains that automatic filling is not supported for
    this ATS/form yet.
  - Browser setup failure (including a missing Chromium install) explains
    that browser setup failed, without leaking the raw Playwright exception
    text.
  - A generic/unexpected error never leaks exception class names or message
    text into Telegram; that detail stays in `logger.exception` /
    `log_autofill_result`.
  - A detected security challenge names the challenge type
    (CAPTCHA / Cloudflare / login) when known, and stays generic-but-safe for
    an unrecognized token.
  - Unresolved-required-field count summary is unchanged (not regressed).
  - CLI diagnostic summary output (`render_autofill_summary`) is unchanged.
- **Verification:** `tests/test_application_prepare_formatting.py`,
  `tests/application/autofill/test_service.py` (failure_reason per
  exception type).

---

## Stage 1Q — Target Companies delivery gate + real live-E2E bugfix (2026-09-15/16)

An audit of the already-wired Telegram → Prepare → Autofill pipeline found one
more Target Companies delivery gap (unconfirmed-form embeds), and the user's
first live Telegram "Done reviewing" smoke test found one real bug in the
already-shipped TASK-083 review handoff. This stage fixes both. Two related
items surfaced by this audit are recorded as open below, deliberately without
a task number or a prescribed fix.

### TASK-085 — Target Companies delivery gate for unconfirmed Greenhouse forms

- **Status:** done
- **Depends on:** none (audit of existing Target Companies candidate selection)
- **Goal:** Stop selecting Target Companies vacancies whose Greenhouse-discovered apply URL is not Greenhouse's own canonical hosted job-board shape (custom-domain embeds, e.g. Elastic-style), so `AutofillService` does not run against a page `GreenhouseAdapter.recognize` has not been confirmed to handle. Per `greenhouse_url.py`'s own docstring, a non-canonical URL is *unconfirmed*, not *unsupported* — the embed could still work; the check simply cannot tell without loading the page in a browser.
- **Area:** `app/application/autofill/greenhouse_url.py` (new, pure — `is_canonical_greenhouse_hosted_url`, no browser/LLM/network), `_run_target_companies_cycle` candidate-selection loop (third pre-selection drop, alongside `_target_company_already_delivered` / `_is_unchanged_cached_skip`)
- **Acceptance criteria:**
  - Only `NormalizedVacancy.url` (already known from discovery) is inspected; no extra fetch.
  - Non-canonical-shape vacancies are dropped from that cycle's candidates before analysis/delivery — not persisted as `SKIP`, not delivered, no recommendation recorded. Re-evaluated next cycle.
  - New `dropped_unsupported_form` counter on `_TargetCompaniesCycleResult`, logged in the existing "Target companies: ..." summary line.
  - No company is blacklisted by name; the check is generic to any non-`*.greenhouse.io/.../jobs/<id>` apply URL.
  - `greenhouse.py`/adapter recognition, LinkedIn delivery, and recommendation policy are unchanged.
- **Verification:** Unit tests for `is_canonical_greenhouse_hosted_url` plus a `_run_target_companies_cycle` test asserting the drop and counter.

### TASK-086 — `on_ready` exception-safety fix (real live-E2E bug, Adyen Senior Java Engineer)

- **Status:** done
- **Depends on:** TASK-083, TASK-084
- **Goal:** Fix a real bug the user hit on their first live Telegram "Done reviewing" smoke test: a failed `on_ready` Telegram send (transient network error) let the exception propagate out of `AutofillService.run` before the real browser handoff (`complete_browser_handoff`/`wait_for_review`) was ever entered, so the browser stayed open (nothing called `session.close()`) but the caller's `finally: registry.discard(session_id)` still removed the review-session entry — the next "Done reviewing" tap then answered `NOT_FOUND` for a browser that was genuinely still open.
- **Area:** `app/application/autofill/service.py` (`AutofillService.run`)
- **Acceptance criteria:**
  - The `on_ready(result)` call is wrapped in try/except; a failed notification is logged (`on_ready notification failed for ...; continuing browser handoff`) and never skips `complete_browser_handoff`.
  - A failed notification never causes premature discard of the registry entry while the browser is genuinely open. (The entry still stays registered until `mark_done`/`close_all`; `ReviewSessionRegistry.wait_for_done` does not itself monitor whether the browser process is still running, so a manually closed Chromium window is not detected as such — see the still-open `on_ready` notification-failure gap in `PROGRESS.md`.)
  - No change to the diagnostic CLI's `input()`-based handoff.
- **Verification:** New real-lifecycle test (`tests/test_review_session_real_lifecycle.py`) drives the actual production wiring (`build_prepare_application_service`, not a hand-rolled fake) with only browser/LLM/network faked, so it exercises the same path that failed live. Full suite re-run (see `PROGRESS.md` Build/test status).
- **Note:** The real Adyen/Agoda outcomes referenced in `PROGRESS.md` (successful autofill, manual Submit, email verification) are the user's own reports from the live session, not independently re-verified by an agent.

### Acceptance follow-up from this historical audit

1. Ordinary Done reviewing was subsequently user-verified on Adyen 8075150.
   Duplicate/stale callbacks and failed-send behavior have automated coverage
   but remain unverified in a supervised live session.
2. Bounded notification retry and deterministic failed-handoff cleanup are
   implemented in `app.cli` (`_send_with_bounded_retry`, `_notify_review_ready`,
   `on_ready`). Do not reopen this as an unimplemented retry feature. Manually
   closing Chromium still does not itself signal Done reviewing.

---

## Explicitly out of scope unless requested

- Rewriting LinkedIn parser, matcher, or Telegram prepare flow
- Merging Target Companies into `GREENHOUSE_BOARDS`
- Using `known_hiring_locations` as a hard filter
- Automatic final application submission unless `AUTO_SUBMIT_ENABLED=true` is explicitly set (TASK-048; default remains off)
- CAPTCHA / Cloudflare / OTP bypass
- Reading real `candidate_profile.local.*`, resume PDFs, or production DB in agent work
- Relocating `candidate_profile.md` (`OQ-010`)
- Promoting HH into `run` (`OQ-007`)
- Web UI
- Workday before an explicit request

## Stage 6 — Top-of-funnel discovery expansion

This is the next product priority after the current Lever milestone. The goal
is to determine why vacancy volume is low and materially expand discovery
coverage without weakening candidate-fit filtering or application safety.

### TASK-087 — Discovery volume diagnosis and coverage inventory

- **Status:** done — provider diagnosis/diagnostics plus 2026-10-26 NZ audit and sanitized runtime join
- **Depends on:** none
- **Goal:** Measure the current discovery funnel by source (configured,
  reachable, parsed, title-filtered, analyzed, delivered) and identify the
  first coverage gap that can be fixed safely from local evidence.
- **Area:** collectors / company-watch runtime diagnostics
- **Acceptance criteria:**
  - Read-only diagnostics use existing runtime boundaries and do not expose
    candidate PII or vacancy descriptions in logs.
  - Existing collection, filtering, deduplication, and delivery behavior is
    unchanged.
  - The result identifies a bounded next coverage task rather than guessing a
    provider from static configuration alone.
- **Verification:** Focused collector/runtime tests and log-safety checks.
- **Evidence:** `docs/nz-discovery-audit.md`, diagnostic commit `53073d3`,
  production-evidence report `eea1c96`, and the prior provider-cycle counters.
  Unpersisted historical per-cycle counts remain unavailable, not zero. This
  limitation does not justify a production cache reset or backlog replay.

### TASK-088 — First evidence-backed discovery coverage expansion

- **Status:** done (2026-09-19; Wolt Greenhouse source)
- **Depends on:** TASK-087
- **Goal:** Implement the highest-value bounded discovery expansion identified
  by TASK-087, reusing existing collector interfaces and preserving the
  generic backend-stack mismatch filter.
- **Area:** one collector or company-watch source family per iteration
- **Acceptance criteria:** Defined by TASK-087 evidence; no application
  submission or ATS autofill behavior changes.
- **Verification:** Focused fixture and collector/runtime regression tests.

Implemented by adding Wolt through the existing target-company configuration;
no source-specific runtime branch or filter exception was added. Acceptance
recheck: 236 public-board jobs mapped, 12 passed the configured title filter,
and all 12 had canonical Greenhouse application URLs. Go backend titles may
pass the deliberately broad title filter but remain subject to the generic
backend-stack mismatch analysis. Focused config/watcher/prefilter/runtime tests:
59 passed; Ruff and diff checks passed.

### TASK-089 — Target-company source funnel diagnostics

- **Status:** done (2026-09-19)
- **Depends on:** TASK-087, TASK-088
- **Goal:** Preserve provider-level counts through the recurring target-company
  cycle so future low-volume diagnosis does not require private database access
  or ad-hoc public-board probes.
- **Area:** target-company runtime result/logging
- **Acceptance criteria:** For each runtime-supported provider (Greenhouse,
  Lever and Ashby), expose value-free counts for configured companies, raw fetched jobs,
  title-prefilter pass, watcher errors, post-gate candidates, selected,
  analyzed, and sent. Do not log vacancy titles, descriptions, URLs, candidate
  data, or error response bodies. Existing aggregate counters, filtering,
  deduplication, selection, analysis, and delivery behavior remain unchanged.
- **Verification:** Focused recurring-cycle tests covering both providers,
  empty/error cases, and log safety.

Implemented with a typed per-provider funnel on the cycle result and one
counts-only log line for each of Greenhouse and Lever. The diagnostics preserve
the existing aggregate line and report configured, raw fetched,
title-prefilter-pass, watcher-error, post-gate, selected, analyzed, and sent
counts. No vacancy/candidate content or error payload is included. Focused
cycle tests: 27 passed; Ruff and diff checks passed.

The paragraph above records the original two-provider implementation. Current
runtime code also carries Ashby provider funnels and recommendation-outcome
counts. Historical test totals are not a claim of a new full-suite run.

---

## Stage 7 — Approved bounded safety, evidence and discovery phase

Approved by the user on 2026-10-27. Follow this order, as separate iterations
with focused tests/review and main-compatible commits where applicable. Report
TASK-090 findings before proceeding to TASK-091. Never access the private
candidate profile or production data outside the agent worktree. Human-run
sanitized diagnostics may supply missing evidence. Keep all four resumes,
manual Submit, existing caches and the drained-backlog behavior intact.

### TASK-090 — Prevent synthetic example facts entering runtime profiles

- **Status:** done locally — synthetic audit, implementation and focused automated review accepted 2026-10-27
- **Goal:** Material candidate facts come only from explicitly configured local
  data, never from missing overrides in the synthetic example.
- **Area:** shared structured profile loader, focused tests and loading docs.
- **Acceptance criteria:**
  - Missing/disabled private profile or missing mandatory identity fails safely
    before browser startup; optional missing facts remain unknown/manual.
  - Example citizenship, authorization, sponsorship, residence, education,
    experience, salary, links, demographic data and factual policy answers
    cannot backfill a partial local profile.
  - Explicit local values, including false, zero, empty lists and nullable null,
    remain authoritative. Do not blacklist legitimate countries or values.
  - Retain only non-factual technical example defaults needed for compatibility;
    do not change shared four-resume selection or established model policy defaults.
  - Invalid YAML/schema errors and logs never expose raw profile contents.
  - Use synthetic temporary profiles only; never read/modify private data.
- **Automated verification:** Loader/model/policy and missing-answer mapping
  regressions, failure-before-browser coverage, Ruff and diff checks.
  Final focused run: 267 tests passed, including four-resume combinations;
  loaded-profile mapping smoke confirmed six missing material answers remain
  unresolved. No full-suite rerun or real browser/ATS execution.
- **Supervised acceptance:** Production private-profile completeness/factual
  attestation is not established by synthetic tests; any missing explicit facts
  must be supplied by the user, not filled by the agent.

### TASK-091 — Greenhouse country combobox evidence and confirmed correction

- **Status:** accepted locally — automated verification passed; supervised Prepare acceptance pending
- **Depends on:** TASK-090 findings reported; rendered evidence for the failing control.
- **Goal:** Fix only a demonstrated selection/clearing/verification defect.
- **Acceptance criteria:** Distinguish phone dialing-country from residence;
  capture only relevant control/listbox/committed-state evidence; correct values
  persist and unrelated controls cannot confirm them. If a country is absent,
  Other is allowed only when that question explicitly instructs it. Otherwise
  keep it manual. Clear stale selections only through evidenced scoped behavior,
  or retain a prominent manual-correction warning. No Submit/challenge bypass.
- **Automated verification:** Focused fixtures matching the observed control,
  negative read-back/clearing cases and connected service regressions.
- **Supervised acceptance:** Separate no-submit visual check of the affected
  control after local verification; fixture success alone is insufficient.
- **Evidence and local acceptance (2026-10-27/28):** Public blank forms inspected
  for Elastic 8315564, Stripe 8301379/6176758 and Asana 8319678. The generic
  Country control is a phone dialing-country picker, retained as manual;
  Stripe residence has separate, explicit Other instructions. The fix rejects
  typed search, placeholders, sibling confirmation, hidden/unreadable state and
  reverted values. Both ordinary and Other selections must survive blur and a
  bounded settle window. Unproven clearing keeps the manual-correction warning;
  no automatic keyboard clear was added. Thirty-two country fake-DOM and fifteen
  real-browser tests pass, including service manual-field/no-submit coverage.
  See `docs/greenhouse-country-control-evidence.md` for evidence, compatibility
  checks, the unrelated pre-existing diagnostic failure and supervised steps.
  No real candidate Prepare acceptance is claimed. Stop at this iteration's
  report; SmartRecruiters is a separate next iteration.

### TASK-092 — One-employer read-only SmartRecruiters discovery pilot

- **Status:** complete — bounded read-only Wise pilot; Wise-only production follow-up approved and implemented under TASK-094
- **Depends on:** TASK-091 checkpoint; a currently verified public employer board.
- **Goal:** Complete and measure the standalone watcher for one employer before
  deciding whether its yield merits production integration.
- **Acceptance criteria:** Bounded pagination; full job details; public posting
  URLs instead of API refs; stable source/ID and deduplication; meaningful
  Java/Kotlin/backend or software-engineering AI-integration evidence. Distinguish
  raw matches, title passes, relevant roles and unknown/explicitly incompatible
  eligibility. Do not infer sponsorship from employer identity or AI integration
  from coding-tool mentions. Read-only output only, no real LLM call for every
  raw record, cache writes, Telegram sends, Prepare adapter or runtime wiring.
- **Automated verification:** Mocked HTTP pagination/detail/normalization,
  deduplication/error cases and existing non-SmartRecruiters regressions.
- **Acceptance checkpoint:** Review measured pilot yield before any production
  wiring; Workday and HH remain outside this phase.
- **Observed yield (2026-10-28):** Wise public API: 417 rows/unique posting IDs,
  five pages, 49 title matches with full details (54 GETs); no errors, duplicates
  or bound truncation. Manual review: 34 Java/JVM backend postings, including two
  substantive Java + AI integrations. Among the 34, one explicitly offers
  relocation/visa support, five have explicit local/relocation/sponsorship
  restrictions, and 28 leave the policy unknown. Other 15 matches remain separate.
  No NZ posting was present in the 417 raw records. Personal eligibility and
  new-to-user counts were not established.
- **Verification:** 63 focused SmartRecruiters/script tests and 61 existing
  GH/Lever/Ashby/prefilter regressions passed; Ruff/diff checks passed. Corrected
  code and isolated script replayed the saved public snapshot with all 49
  identities, URLs, locations and descriptions unchanged; no additional live
  scan. See `docs/smartrecruiters-wise-pilot.md` for the full reviewed inventory,
  limitations and a Wise-only integration recommendation. No production config,
  scheduler, cache/DB, Telegram, Prepare, application or scoring changes.
- **Human checkpoint:** The pilot was reviewed and Wise-only production discovery
  was authorized separately under TASK-094. TASK-093 scoring evaluation remains
  a separate, unstarted iteration.

### TASK-094 — Wise-only SmartRecruiters production discovery

- **Status:** locally complete — focused regression and isolated integration
  verification pass; first supervised production acceptance pending.
- **Authorization:** Explicit user approval following the completed TASK-092
  pilot. Only Wise may enter the existing regular target-company pipeline;
  Canva and other SmartRecruiters boards remain disabled.
- **Acceptance criteria:** Preserve watcher pagination/details, canonical public
  URLs and stable identities; normal title/stack/seniority/location/language and
  eligibility assessment; existing analysis-cache, SQLite deduplication and
  Telegram delivery semantics. Unknown sponsorship stays unknown; explicit
  refusals must not become positive signals. Local/visa-transfer-only wording
  requires manual review without erasing confirmed work-rights restrictions.
  No SmartRecruiters Prepare/submission, private-data changes or other-provider
  behavior changes. Preserve all four resume variants and auto-submit disabled.
- **Implementation:** Wise board/title configuration and explicit runtime board
  allowlist; existing watcher and analysis/delivery pipeline; compact Telegram
  callbacks with no Prepare capability. Narrow Wise-only verification corrects
  explicit refusals and local/visa-transfer conditions without rescanning them
  into positive signals or losing work-rights restrictions. Unknown sponsorship
  and manual employer-site instructions remain visible in rendered cards.
- **Automated verification:** 117 distinct focused/regression tests passed,
  including eight integration tests using real watcher/Telegram client with
  mocked HTTP and isolated config, SQLite and analysis cache. Synthetic funnel:
  10 listed, seven title matches/analyzed, three deliveries. Repeated polling and
  simulated restart suppress duplicates; failed sends retry from cached analysis.
  Refusal, unknown, conditional, work-rights, stack and seniority cases, real YAML,
  canonical URLs, callback gates and truncated card sections are covered. Ruff
  and diff checks pass. One pre-existing LinkedIn harness worker warning concerns
  its missing temporary resume-profile fixture; no unrelated Prepare change.
- **Supervised checkpoint:** Follow `docs/wise-production-discovery.md`. Keep
  production DB/cache, use one process and `AUTO_SUBMIT_ENABLED=false`; inspect
  Wise-only funnel/cards and subsequent-poll/restart deduplication. No production
  collection, job-model analysis, live Telegram sends or applications were run
  during implementation. Existing `Software Engineer I` seniority limitation
  remains for the separate scoring evaluation. Stop after this iteration's report.

### TASK-095 — Evidence-backed Wise/SmartRecruiters Prepare Application

- **Status:** form evidence complete. Stage 1 (Wise-only, page one, unregistered
  `app/application/autofill/smartrecruiters.py` + `smartrecruiters_url.py`) is
  accepted locally (2026-11-25): 22 URL checks and 64 offline browser checks
  passed across focused runs, plus 143 existing regressions; Ruff/diff checks pass.
  Opt-in Stage 2 is locally verified (2026-11-25): bounded verified Next/Back,
  separate Wise mappings, explicit salary-band judgement, candidate/answer/resume
  persistence checks and accurate partial outcomes. 389 distinct focused checks
  pass across relevant runs; Ruff/diff checks pass. Resume proof is still UI-only;
  recreated or unavailable widgets stay manual. One old Ashby notice-period
  assertion is confirmed stale against unchanged code; no unrelated repair.
  Stage 3 is implemented and verified offline (2026-11-26), directly by Codex:
  strict Wise-only button/callback/default provider routing, fresh same-numeric-ID
  public-detail resolver, bound browser entry, complete two-stage preparation and
  existing session-specific review handoff. Eligible existing SENT cards can use
  normal reconciliation; no resends or cache resets. Partial/challenge/resume
  outcomes are explicit and Submit is always blocked for SmartRecruiters.
  58 new checks, 107 existing browser checks and focused provider/salary/phone/
  Telegram/discovery/IMAP regressions pass; Ruff/diff checks pass. Five older
  review-lifecycle fixtures previously lacked a candidate overlay; Task A
  (`f4a17af`) now supplies synthetic inputs without weakening assertions or
  changing production behavior. Current-main plus approved
  Stage 1/2 compatibility is checked separately without launcher changes.
  Offline implementation is complete. Live acceptance and further feature work
  are now PAUSED by the user: ordinary Chrome works after manual CAPTCHA, but
  the test Chromium remains temporarily restricted. The default-false
  SMARTRECRUITERS_PREPARE_ENABLED flag blocks buttons, stale Prepare callbacks
  and registered routing while preserving Wise discovery/delivery. Do not run
  more access experiments or enable the flag until the explicit resumption
  conditions in `docs/smartrecruiters-live-acceptance.md` are met. Existing Done
  callbacks remain available to release already-owned review sessions.
  STOP after maintenance verification/report; no production activation or next
  roadmap implementation is authorized. See `docs/smartrecruiters-stage1.md`,
  `docs/smartrecruiters-stage2.md` and `docs/smartrecruiters-stage3.md`.
- **Historical (superseded) blocker:** the first attempt was blocked on rendered
  form evidence, now captured; the notes below describe that earlier state.
- **Inspection:** Existing source-aware resolvers/adapters and the shared
  AutofillService answer, four-resume and review lifecycle were inspected.
  Public Wise posting `744000156787429` returned HTTP 200. Its public application
  link is produced by `ONECLICKDATA` and the posting's public JavaScript.
  The actual oneclick application URL returned HTTP 403 with a CAPTCHA/anti-bot
  document; the posting HTML itself contains no application form.
- **Human boundary:** No CUA browser is connected (`listBrowsers: []`), including
  after the user selected Connect a browser and after a later recheck. No
  challenge solving/bypass, alternate application endpoint, candidate entry,
  resume upload or submission was attempted. Sanitized inspection notes are in
  ignored `data/smartrecruiters-prepare-evidence/report.md`; raw challenge data
  must not be committed.
- **Acceptance criteria:** Inspect the actual rendered blank form, then add only
  evidenced support through existing Prepare/resolver/adapter/review components.
  Enable a Telegram action only for supported vacancies; verify supported
  factual fields and the selected PDF from the four configured variants. Leave
  ambiguous/unsupported/challenged controls manual. Preserve Done reviewing,
  manual Submit and existing providers. Focused tests and a separate standalone
  commit follow only when support is established.

### TASK-096 — Desired-salary autofill across existing ATS adapters

- **Status:** locally complete; supervised real-candidate form acceptance pending.
- **Implementation:** One deterministic shared salary resolver runs before the
  existing fill fast-return for Greenhouse, Lever and Ashby. It uses an applicable
  configured preference, otherwise a single explicit published-range midpoint,
  otherwise an explicitly reviewed, sourced, dated matching benchmark. No real
  benchmark figures or exchange rates are supplied or fetched. An existing
  disabled salary block opts out; an absent block permits published fallback.
- **Safety:** Own-label currency/period/gross-net proof, no conversions, exact
  configured location scopes, date freshness, current/prior-pay exclusion,
  ambiguous/component/scaled-amount manual fallback and strict numeric read-back.
  Missing units never inherit sibling context or example profile facts. Chosen
  amount/units/safe source/date appear in logs and field notes. Submission,
  four-resume, candidate facts and nonsalary flows are unchanged.
- **Verification:** Focused resolver/service tests cover all three ATS sources
  with offline fakes and the real Ashby adjustment hook. Shared question/service
  and profile-loader regressions pass. The isolated Ashby local-currency salary
  browser fixture passes. A broader browser run exposed an unrelated existing
  location assertion, reproduced with the original salary guard; its failed
  cleanup also caused an event-loop cascade. No unrelated adapter fix was made.
  Ruff and diff checks pass; exact counts are recorded in `PROGRESS.md`.
- **Acceptance:** See `docs/salary-autofill.md`. Supervise an existing supported
  ATS Prepare, review chosen amount, units and evidence, then Done reviewing
  without Submit. TASK-095 now has verified form evidence and a separate local
  Stage 1 adapter; screening and production integration remain separate stages.

### TASK-099 — Bounded IMAP runtime reliability

- **Status:** accepted locally (2026-11-25); supervised production restart pending.
- **Scope:** A silent IMAP TLS peer blocked the whole regular cycle (including
  all ATS discovery). Real IMAP operations now run in one supervised short-lived
  helper under a hard total deadline (default 75s + ~2s reap), with a 30s socket
  timeout, no in-cycle retries, sanitized errors, and no partial result or
  checkpoint write on failure. `LINKEDIN_EMAIL_ENABLED=false` skips only regular
  run email discovery. Per-source collect start/done/failed logs with
  `elapsed_ms` cover email and each ATS watcher. No filter, resume, ATS Prepare,
  salary, discovery-selection or provider changes.
- **Details and restart procedure:** `docs/imap-runtime-reliability.md`.
- **Verification:** 60 new reliability/privacy checks and 89 existing regression
  checks pass; Ruff and diff checks pass. One existing worker-shutdown fixture
  fails without its temporary resume configuration, reproduced with the
  unchanged pre-fix worker; it is excluded from the final regression run.
  Helpers are reaped on deadline/cancellation, have an independent child
  deadline, and return no incomplete batch. Classification diagnostics omit
  private subject previews. Production data and the live process are untouched.

### TASK-093 — Isolated evaluation of historical scoring/filter decisions

- **Status:** provisional 20-case research audit complete (2026-11-26), with
  explicit user approval of the available-data limits. No recommendations
  implemented; numeric score calibration remains unsupported by the export.
- **Depends on:** TASK-092 pilot checkpoint, per the user's approved order.
- **Goal:** Validate 15–20 representative historical vacancies against reviewed
  relevance/eligibility labels, keeping evidence separate from production state.
  Revised priority: viable Russian-speaking/CIS cross-border employment and NZ
  sponsorship, not international employer prestige or raw match volume. The old
  cohort remains historical; fresh Habr/Uzum controls are not invented past scores.
- **Acceptance criteria:** Include suitable Java/backend, meaningful AI
  integration, irrelevant stacks, generic software/platform titles, senior IC
  versus management, unknown sponsorship versus refusal/existing rights, and
  known misleading lead-warning evidence. Use sanitized persisted decisions and
  public vacancy descriptions; isolated output. Report disagreement causes and
  bounded fixes rather than automatically loosening filters or promoting matches.
  No production cache modification or whole-backlog replay.
- **Automated verification:** Deterministic scoring/reason regression cases for
  any accepted correction; bounded model use only if necessary and documented.
- **Acceptance checkpoint:** Human-reviewed labels and model uncertainty must be
  explicit; the evaluation is not proof of visa eligibility or ATS success.
- **Results:** [Scoring audit](docs/vacancy-scoring-audit-2026-11-26.md): ten
  persisted NZ decisions plus ten prior manually reviewed Wise pilot cases;
  separate fresh remote controls are not called historical scores. Only four
  old NZ description hashes match today's sampled text. Confirmed issues:
  explicit Senior titles overridden by generic Engineer I (12/49 pilot titles),
  ordinary architecture triggering misleading lead diagnostics, and two
  raw-text AI-resume evidence/scope edge cases. Actual numeric scores,
  historical resume choices and broad false-positive/negative rates remain
  unknown. No threshold/filter changes, LLM calls or cache replay.
- **Revised-strategy extension:** shared synthetic replays confirm country-limit
  conflict can become worldwide/APPLY_NOW, and relocation cash can override
  UNLIKELY/no-sponsorship into APPLY_NOW. Recommend scoped conflict corrections
  without manufacturing country authorization or erasing Wise safeguards. Extend
  future fixtures for Russian abroad/region/contract/resident/timezone wording,
  prohibited industries and missing descriptions. Keep F1 Senior/Engineer I high
  priority and all four resume rules unchanged; implementation needs approval.

## Deferred and historical tasks

TASK-045 Workday and HH promotion are not authorized in this phase. TASK-050
remains deferred pending a demonstrated live-resolver need. TASK-047/048 exist
locally, but auto-submit stays disabled/manual; no enablement or submission is
part of this phase. SmartRecruiters Prepare live work is paused and its rollout
flag remains false; TASK-095 documents the evidence/resumption boundary.
General architecture changes are not approved.
Historical task acceptance describes its original milestone;
later corrections and current supervised acceptance notes take precedence.

## Maintenance and research checkpoint — 2026-11-26

- **Task A done:** standalone fixture-only commit `f4a17af93e280803adf4c7452a1c0eb87c9239f3`;
  76 tests pass. Its patch also applies independently to current main
  `715279fe9cba35597eef21b3bfb98fdab111f9c3`; application code matches the tested
  branch, and the fixture is the only difference in the focused test files.
- **Task B research done with limits:** the provisional audit above is complete;
  it is not a 20-record production-score accuracy estimate. Recommendations
  require separate approval before code, scoring or filter changes.
- **Task C research done:** [Discovery expansion analysis](docs/discovery-expansion-analysis-2026-11-26.md).
  Effective coverage is 67 runtime sources after catalog merging. Refreshed
  six-board NZ sample: 142 location-metadata matches, nine title passes, not
  142 backend opportunities. Datacom's documented public Workable feed has 77
  unique jobs/34 NZ identities and two reviewed Java contracts; Xero now has an
  Ashby feed, with conditional NZ remote/AI roles. Endava has a small reviewed
  international JVM subset. EROAD/Westpac Workday public search/detail is
  technically feasible, but few reviewed JVM IC opportunities and one separate
  tenant's 429 limit immediate scope. Discovery does not require Prepare.
- No production source activation, scoring/filter modification, cache reset,
  new application/browser session, candidate/private configuration access or
  bulk LLM reanalysis occurred in this phase. SmartRecruiters Prepare remains
  paused and default-off. Do not start another implementation from this report.

## Recommended next implementation priorities — approval required

### Approved first implementation phase — locally complete

The user authorized eligibility conflicts, Senior/Engineer I, configurable
domain exclusions and minimal delivery prioritization, with separate commits.
Strategy documentation is committed separately (`2a8356e`). Eligibility conflict
corrections (`c051928`, final wording regression `929421d`) are verified. Explicit limits
cannot promote worldwide/APPLY_NOW; moving money cannot replace required visa
support. Unknown country rights stay manual, including the Wise transfer/right
fixture; explicit refusals stay rejected. See
[implementation notes](docs/discovery-policy-implementation.md). All four approved
implementation tasks are locally complete. No production activation or Habr/HH
collector is authorized.

Seniority is also verified locally: explicit Senior/Engineer I precedence fixed,
with manager/staff/junior/intern guards retained (`0c1de68`). Public-title replay:
12/49 Wise labels JUNIOR=>SENIOR, 37 unchanged; all ten historical NZ titles
unchanged. 70 focused tests pass. Controlled fixed-technical-evaluation replay:
11 Wise recommendations SKIP=>CHECK_MANUALLY; the twelfth retains explicit visa
refusal. These are not historical production-score or lost-notification counts.

Domain exclusions (`bff5d65`) are implemented with `config/discovery_policy.yaml`:
five configurable categories and approved exact Exness/Binance/Coinbase mappings.
Target and regular email/Greenhouse pipelines gate before analysis/delivery,
including cached positive target records. Missing custom policy preserves legacy
behavior; malformed policy fails visibly. Ordinary fintech is retained. Domain,
runtime and pipeline regressions pass. No collector or production activation occurs.

Minimal ordering and cache-policy refresh (`286325b`) are implemented. Supported
Russian/CIS worldwide remote and NZ visa opportunities precede other supported
remote/relocation routes, then unclear international roles; A/B/C metadata is a
secondary tie-breaker. No new quotas/queue or unknown-as-rejection policy. Cards
show manual confirmation versus vacancy-side support. Target cached scores/CVs
are reused while current derived policy is recomputed in memory before SKIP
pruning and delivery, with zero LLM calls or cache-file writes on hits. Normal
discovery only: no history replay/resends.

Final verification: 127 ordering/cache/runtime/formatting tests, 303 provider/
config/four-resume/IMAP/Telegram regressions, and 87 core eligibility/Wise tests
after the final geographic wording correction pass. Runs overlap; counts are
not a unique total. One existing missing-resume-config worker-fixture warning is
documented, not hidden. No full suite or live acceptance was run. Patches apply
to an isolated archive of current main `715279f`, with affected files compared
against the tested worktree; main and production data remain untouched.

Habr **Phase A and Phase B are implemented locally**, with production activation
default-off. The user's revised acceptance supersedes the earlier stop: unknown
geography is CHECK_MANUALLY, not a source-integration blocker. Reused the saved
335-raw/191-unique cohort without repeating RSS research; public textual enrichment
gives 11/12 FULL and one PARTIAL. Regular discovery uses bounded queries/interval,
source-local detail/technical cache and persisted initial batch cap three per hour,
shared analysis/eligibility/domain/history/Telegram mechanisms, and manual-only
cards/actions. No Habr Prepare path or broad AI/Python admission change.
No real LLM, production DB/cache writes, live Telegram or application sessions.
[Phase B measurements, tests, activation and limitations](docs/habr-career-phaseb.md).
The public QSOFT/AGIMA cases have substantive AI duties but mandatory Python/
production-integration gaps under versioned candidate facts; separate audit-only
labeling is proposed, not automatic acceptance. HH/larger architecture remain unapproved.

The proposals below are the strategy baseline; the approved subset above now
takes precedence. Larger schema/queue work still requires separate approval.

The revised [employment strategy](docs/employment-discovery-strategy-2026-11-26.md)
supersedes the earlier Datacom/Xero/Endava-first international expansion order.
Effort ranges are estimates, not vacancy/interview forecasts. None of these
remaining recommendations is authorized for production by this report. The
first three rows below record the accepted employment-policy phase. Habr regular
integration is now locally complete under revised acceptance, with default-off
rollout and an estimated 0–3 initial cards conditional on actual technical matches.

| Priority | Bounded task | Practical value / gap | Estimated effort |
| --- | --- | --- | --- |
| Done locally | Shared eligibility conflict correction | Limits defeat worldwide marketing; moving assistance cannot replace a required visa. Unknown/manual and supported alternative routes preserved | Richer country/contract schema remains separate |
| Done locally | Explicit Senior versus generic Engineer I precedence | 12/49 Wise title corrections; genuine junior/manager/staff guards preserved | No bulk replay/resend |
| Done locally | Explicit domain policy and minimal batch priority | Configured exclusions, supported-route tiers and current cache-policy refresh; no blanket fintech ban | Global queue, digest or quotas not implemented |
| Done locally; activation pending review | Habr Career RSS discovery | Bounded enrichment and regular integration; unknown geography/manual cards, stable cache/history dedup, persisted initial cap. 11/12 full descriptions | Production activation and outcome observation remain separate; no Prepare |
| 5 | HH supported access and data normalization, then regular-run promotion | Current CLI-only client lacks host/area/work-format parameters and newer metadata; unauthenticated probe 403. Registered API access first, no workaround; preserve dedup/history and polling | 0.5 day access feasibility; 1–2 days client/normalizer; 2–3 days regular integration after access |
| 6 | Employer/source outcome attribution and manual response/interview tracking | Existing stats do not measure response/interview rates; do not invent low-performing companies from totals. Additive design only, preserve application history/undo | 0.5–1 day sanitized aggregate design; 1–2 days minimal event tracking after approval |
| 7 | Small employer pilots: Uzum, then verified Russian-speaking JVM teams | Current Uzum worldwide-remote Java lead; actual entity/country/Senior scope needs confirmation. Prefer verified existing ATS over new custom breadth | 0.5–1 day existing-ATS pilot; 1–3 days custom source per employer |
| Parallel NZ lane | Datacom and Xero | Prior concrete evidence retained; not deferred until all CIS sources are exhausted. Datacom Java/API contracts; Xero low-cost Ashby/AI breadth with scope/geography checks | Datacom 1–2 days pilot; Xero 0.5–1 day; runtime integration separate |

Immediate manual-source value: review current Uzum and a small Habr/getmatch
shortlist; no automatic application or recruiter message. The bounded
code corrections to seniority and eligibility are now complete locally.
Habr now supplies a manual shortlist and a default-off regular integration;
country/contract qualification remains part of reviewing individual vacancies.
HH reuse is conditional on legitimate API access. getmatch/Geekjob
supported-input validation and LinkedIn manual email alerts can complement this;
Telegram scraping/LLM aggregation and LinkedIn site automation are not proposed.

No blanket fintech ban. Explicit domain-policy exclusions now cover approved
speculative-trading/crypto-exchange identities and vacancy-level evidence. Unknown
eligibility gets bounded manual attention; exact caps need a separate product
decision. Preserve explicitly feasible remote/NZ/relocation exceptions and all
history. Company delivery concentration/response rankings remain unmeasured
without a sanitized employer-level join. Outcomes should be measured on mature
application cohorts using human responses, screens, interviews and viable offers.

F2 lead-warning and F3/F4 AI evidence fixes remain separate bounded follow-ups.
Endava and EROAD/Workday move below this revised employment roadmap. No new
SmartRecruiters Prepare browser work, submission, cache reset or broad refactor.


## P1 — Xero New Zealand discovery (2026-11-29)

Locally integrated through existing Ashby configuration: live feed 200, 117
normalized postings, 23 NZ metadata matches, four NZ engineering ads reviewed.
Two Xero-only title phrases admit three backend/AI ads; no current NZ Java/Kotlin
opening. C#/.NET and production-AI experience gaps still need normal technical
review; unknown sponsorship remains CHECK_MANUALLY if technically suitable.
No accreditation-based sponsorship inference or shared policy/adapter changes.
Sixty focused tests pass. Activation pending normal installation/restart with
existing Target Companies settings; no production writes or resume changes.
See [pilot and activation](docs/xero-discovery.md).
HH stays independently paused on approved API access.
