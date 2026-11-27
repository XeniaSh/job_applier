# Uzum regular discovery

The [bounded pilot](uzum-discovery-pilot-2026-11-27.md) verified public HTML access:
71 unique postings and one promising Java IC opening, plus three primary ML/DS
roles unsuitable for backend-first AI integration. No internal `/api/` is used.

Regular discovery and the separately approved mixed Senior/Staff correction are
complete offline. Explicit alternative levels such as Senior/Staff or Senior or
Staff may reach manual stretch review for JVM/backend engineering roles. The
original title and STAFF_PLUS classification remain unchanged. Pure Staff,
Principal, the rank Senior Staff (without an alternative separator), junior and
management roles remain excluded. Technical, domain, geographic and candidate
constraint vetoes still apply; a non-SKIP mixed role is always CHECK_MANUALLY.
No useful Telegram delivery or hiring compatibility has been live-verified.

## Configuration and activation

Default is **off**. Source construction/fetching/state creation do not occur when
`UZUM_DISCOVERY_ENABLED=false`. After reviewing/installing the pilot, source and
mixed-title commits, opt in through the existing local configuration:

```dotenv
UZUM_DISCOVERY_ENABLED=true
UZUM_DISCOVERY_CONFIG_PATH=config/uzum_discovery.yaml
```

Restart using the normal service procedure. No cache reset, DB migration or
historical notification resend is needed. No production setting was changed by
development. Disable with the same flag set to false; retain existing state.

`config/uzum_discovery.yaml` controls the interval (default one hour), detail TTL
(six hours), public `search_query` values, max cumulative page 5, five new detail
GETs, ten-second request timeout, 45-second collection budget, one-second spacing
and source-local state directory (`data/uzum`). The source always respects robots
and canonical HTTPS Russian-page URLs. It does not authenticate, retry challenges
or follow redirects to other hosts. Public markup changes fail visibly.

The current measured supply implies **0–1 potential first-poll cards after normal
analysis**, not 71 deliveries. On a new source state at most five new full bodies
are fetched per poll; subsequent analysis uses the existing global batch limits.
Cached bodies do not consume this network budget or starve newer jobs. Only
current listing IDs are emitted. Listing failure emits no stale jobs; detail
failure leaves that job retryable after the normal interval. A closure/description
change inside the body TTL may not be detected until refresh; Open vacancy and
manual review remain necessary. No publication date or salary range is invented.

## Reused behavior

- Stable identity `uzum:<numeric id>`, canonical `people.uzum.com/career/ru/vacancies/<id>`;
  cross-query IDs merge. Only Russian pages are collected, avoiding translated
  alternate-ID duplication. The public pagination is cumulative and verified.
- Regular collectors, Russian-language full-description analysis, deterministic
  matching/domain exclusions, eligibility safeguards, batch ordering, SQLite seen
  snapshots and Telegram delivery identity checks are reused. Unchanged hashes
  reuse existing analysis; changed descriptions follow normal bounded analysis.
  Previously title-filtered mixed Senior/Staff identities without an evaluation
  can be reconsidered within the normal collection/batch limits, without a sweep
  or reset. Their next successful analysis is cached normally; explicit user
  decisions and delivery identities remain protected.
  Failed send retries reuse cached analysis. Applied/Skipped and existing cards
  prevent repeat delivery and early refetch. Failures stay independent of other
  collectors and appear in source-specific sanitized logs/counters.
- Employer group is `Uzum`; business-unit/legal entity details remain in the
  actual description/title and require confirmation. The reviewed company entry
  is manual metadata with CIS and Russian-posting signals. It does not launch an
  ATS watcher, promise a working language, or infer personal employment rights.
  Unknown cross-border arrangements remain CHECK_MANUALLY rather than rejection;
  explicit restrictions still apply. Existing generic worldwide remote detection
  and the LLM's evidence extraction remain unchanged.
- All four resume variants survive delivery/history/undo. Java versus AI and NZ
  selection still comes from the shared policy, not the employer country. No
  private candidate data was changed or copied.
- Telegram source code `uz`; Applied, Skip, Open and Undo use the existing
  workflow. No Prepare button/provider exists; forged preparation or artifact
  callbacks are rejected. Submission remains entirely manual.

The HTTP body cache stores parsed public vacancy fields, not page scripts,
application forms, cookies, resumes or candidate information. Corrupt state fails
visibly without deleting/resetting it. No new queue, scheduler, ATS adapter or
LLM scoring framework was introduced.

## Offline verification

Synthetic mock HTTP/SQLite checks cover source registration/default-off, interval,
TTL/restart, changed body retrieval, request budgets, cached-detail budget reuse,
failure isolation, robots/pagination/public-only access, domain-policy refresh,
generic analysis/delivery retries and deduplication, four resumes, callbacks/undo
and preparation rejection. The pilot and regular-source fixtures contain no
private configuration or production data. Existing Habr, Telegram and default-off
SmartRecruiters regressions are included. No full suite, live LLM analysis, live
Telegram delivery, application session or production activation ran.

Source-wiring verification: 37 Uzum tests pass, with 71 directly related existing
Habr/Telegram/SmartRecruiters cases passing in the focused regression run. Ruff
and diff checks pass. Including the mixed-title correction, 140 distinct focused
cases pass across the title/classification, pipeline, Uzum and seniority runs.
An offline title-only replay of the frozen 71-posting pilot changes exactly one
gate result: 1958, rejected to accepted for analysis, still STAFF_PLUS and manual
stretch. This is not an LLM score, delivery result or production outcome.

Compatibility was checked without changing Git refs or the main checkout: an
isolated archive of main `79e178c68d4667cc8421d448bc175ab2471987a8` accepts the
pilot, source and mixed-title patches cleanly; all 17 affected files matched the
agent worktree, and all 56 Uzum/mixed-title tests passed there. Install in order:
`f27ba43d10b79fa3be5a4aaad952c402572f11a2` (public pilot),
`dfb6563dc12d82c77f4bb8c86f371025f4840d33` (default-off source), then the
accompanying mixed Senior/Staff correction commit. The prior P0 fixes are already
present on that main revision and must not be cherry-picked again.
