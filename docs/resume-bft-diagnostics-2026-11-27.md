# BFT local diagnostics and resume verification — 2026-11-27

Scope: the existing saved public text of Habr BFT vacancy `1000165768`, the
repository's configured skills loader/profile and deterministic synthetic
regressions. No production DB/cache, private candidate overlay or PDF was opened,
no LLM was called and no live Telegram message was sent. The latest delivered
production evaluation is not in the available sanitized P0 snapshot; its exact
extracted skill list and timestamps cannot be independently reconstructed here.
The user's observed card is the incident report, not invented cached telemetry.

## Confirmed local causes and corrections

The saved complete vacancy text asks for practical Maven experience and SQL/NoSQL
databases (PostgreSQL/Cassandra). It advertises a ТК РФ employment contract;
this wording alone does not establish existing work authorization, citizenship,
residence or allowed remote-work countries.

`build_analyzer` uses `load_candidate_skills`, whose default is
`profiles/candidate_skills.yml`. The available configured profile records
PostgreSQL/Oracle experience and SQL optimization; it does not record Maven.
`compare_requirements` previously used an exact/alias-normalized present-skill set,
so a standalone extracted `SQL` requirement could be reported missing despite
known relational database experience. A synthetic comparison reproduces this.

The correction adds a one-way **basic SQL** foundation for known PostgreSQL,
Postgres or Oracle, respecting an explicit SQL absence. It does not alias SQL to
all databases, infer SQL optimization, infer NoSQL, add Maven, change experience
years or rewrite the candidate profile. Maven remains missing unless explicitly
configured. The actual production profile/extraction may differ from this
available checkout; no undocumented Maven experience is assumed.

The presentation path could prefix an unsupported cached warning with
“Unverified cached restriction” while retaining its original assertion “Explicit
geographical restrictions”. This reproduces the contradictory wording described
by the user. Unsupported location/contract claims now say that hiring countries
and contract entity require confirmation, without repeating an unsupported
assertion as fact. Unverified work-authorization claims are also stated as
questions needing confirmation. The overall warning says **some** cached flags
are unverified, allowing verified geography and unknown authorization to coexist
accurately. Verified source restrictions remain intact. No feasibility,
recommendation or delivery-selection rule was changed.

Final resume review also strips structured Company/Location/URL metadata before
detecting posting language, so a long Cyrillic employer name alone cannot select
a Russian PDF. Financial duty bullets remain separate from optional-domain
bullets. These two focused resume-selection guards do not alter eligibility or
technical scoring.

| Local scenario replay | Before | After |
| --- | --- | --- |
| Required basic SQL, known PostgreSQL/Oracle | SQL missing | SQL matched |
| Required Maven, no configured Maven evidence | Maven missing | Maven still missing |
| BFT-style ТК РФ wording plus cached country restriction | Unverified prefix plus “Explicit” assertion | Country/entity compatibility needs confirmation |
| Verified US-only remote plus unverified authorization | Verified restriction plus potentially misleading blanket wording | US-only restriction preserved; authorization explicitly unverified |

These are bounded deterministic scenarios using existing evidence, not production
outcome metrics or a fresh analysis of the live vacancy. Cached numeric scores
are not mass-recomputed. New analyses use the SQL foundation; existing stored
recommendations/analyses retain their values until the normal changed-description
analysis path or a separately authorized targeted refresh. Card presentation
updates on ordinary new rendering/explicit reconciliation, not an unsolicited
notification resend or bulk edit.

## Verification and installation

Registry/retrieval checks cover every profile, identical basenames/distinct paths,
old cached identifiers, configured custom metadata, missing optional RU AI,
missing PDFs/configuration, authorization, delivered-identity binding, safe profile
tokens, paginated menus, ATS cache fallback and no lifecycle mutation. Existing
resume policy, validation/upload cache, analyzer, preparation, Telegram callbacks,
undo/reconciliation, Habr/Uzum and SmartRecruiters default-off checks pass.
Real ATS upload verification is not weakened.

Local focused runs: the final 61 new registry/retrieval cases pass, alongside
existing registry/policy/PDF validation and analyzer regressions.
158 focused source/Telegram/undo/ATS cases passed, 124 preparation/Telegram/flag
cases passed, and 34 ATS handoff/real lifecycle cases passed. Counts overlap;
they are not an aggregate total. The initial UI assertion updates explicitly add
the new controls while retaining all Prepare restrictions. The first patch was
also verified against an isolated archive of main
`1302abf856edfc388ff4321cd6376f91e72976bf`: clean apply, 23 affected files matched,
87 focused cases passed there. No main checkout/ref changes were made.

The BFT correction passes 86 focused matcher/provenance/presentation cases;
an additional 45 analyzer/UX cases pass (counts overlap). The combined patches
apply cleanly in an isolated archive of the main revision above; all 27 affected
files matched the agent worktree and **211 focused cases passed** there. Only
documentation was updated after that verification.
No full test suite or production activation was run. Apply the resume commit
`973e72c08eab5b7f88efddc0eb091b3c41ba4eb7`, then this diagnostic correction.
Current main already includes Uzum and the prior P0 fixes; do not replay those or
the unrelated launcher commits. Follow the [private profile migration and manual
Telegram acceptance steps](resume-registry-and-retrieval.md).
