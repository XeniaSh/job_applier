# Uzum discovery pilot — 2026-11-27

**Continuation:** following the user's request to continue, independent regular
source wiring was implemented default-off; see [Uzum discovery](uzum-discovery.md).
The source access/yield below remains the original read-only measurement. The
user separately approved a narrow mixed Senior/Staff correction, now implemented
offline. A frozen title-only replay changes only 1958 to eligible for analysis
and manual stretch review, retaining STAFF_PLUS. This is independent of the HTTP
collector and does not justify accepting pure Staff/management roles. The
historical measurements and pre-correction results below are preserved.

## Outcome

Public access is technically suitable. One genuinely promising JVM IC opening
is still listed: **1958, Senior/Staff Java Engineer (Uzum Market)**. It explicitly
offers worldwide remote work. At the original pilot checkpoint, the generic
discovery title gate rejected every title containing Staff, including this mixed
Senior/Staff title. There were **zero admissible JVM/backend-AI openings** in the
measured listing under those rules. This was a policy-path blocker, not proof that the
Java opening is unsuitable for the candidate and not an eligibility rejection.

The original task prohibited global scoring/eligibility changes. At this pilot
checkpoint the work stopped
after the bounded read-only pilot: no regular collector, source registration,
Telegram buttons, Prepare adapter or production activation was added. Installing
an idle regular source would not create a viable application opportunity.
Unknown cross-border arrangements were **not** used as a reason to stop.

## Supported public access

- [Public listing](https://people.uzum.com/career/ru/vacancies) renders cards in
  ordinary HTML, with canonical numeric vacancy IDs and complete detail pages.
- The public UI's published `page` query parameter is cumulative: base page
  renders 15 cards; `?page=5` renders all 71 at this snapshot. The pilot verifies
  the later page contains the first page's IDs before trusting this behavior.
  It requests at most the first and bounded final page per query. Pagination
  changes fail explicitly rather than silently skipping intermediate jobs.
- The public UI also exposes `search_query`; bounded multi-query parsing and
  ID deduplication are supported. The measurement used one unfiltered query.
- [robots.txt](https://people.uzum.com/robots.txt) permits public pages and
  disallows `/api/` and `/monitoring/`. The site's client references an internal
  `/api/` search endpoint; **no request was made to it**. No authentication,
  browser fingerprint changes, CAPTCHA handling or access workaround was used.
- There is no verified, documented public vacancy API/RSS contract here. The
  usable interface is the site's rendered HTML and published UI URLs. CSS module
  prefixes/markup can change; parser failures require inspection. Hidden Next/RSC
  payloads and application forms are deliberately excluded from extraction.

## Measured yield

The reusable measurement made **7 GETs**: robots, two public listing pages and
four detail pages. Earlier focused inspection used eight direct GETs (the same
public listing/details, robots and one referenced public JS asset). No LLM calls,
production DB/cache access or Telegram messages occurred. Raw public evidence is
ignored at `data/uzum-pilot/2026-11-27.json`; it is not committed.

| Measurement | Result |
| --- | --- |
| Advertised / unique postings | 71 / 71 |
| Raw cumulative card observations | 86 |
| Overlap | 15 (17.4% of observations), caused by cumulative pagination, not 15 duplicate jobs |
| Java titles | Two: one mixed Senior/Staff IC and one TeamLead/Engineering Manager |
| Potential JVM IC openings | One; zero separate Kotlin-titled openings |
| AI/ML descriptions inspected | Three; all primarily production ML/DS, not suitable backend-first AI integration |
| Detail success | 4/4 complete textual bodies; no errors |
| Explicit worldwide remote among inspected jobs | 4/4; employment entity/permitted contracting countries unverified |
| Existing domain exclusions on inspected descriptions | None |
| Admissible source candidates under unchanged title/role rules | Zero |

These are discovery observations and source-based reviews, not production scores,
LLM decisions, delivered vacancies, actual candidate eligibility or hiring odds.

| Opening | Evidence and assessment |
| --- | --- |
| [1958 — Senior/Staff Java Engineer](https://people.uzum.com/career/ru/vacancies/1958) | Product/platform Java 11+, Spring Boot, six years, Kafka/PostgreSQL and Kotlin in the stack; highload backend duties. Tashkent metadata plus explicit worldwide remote. Strong practical lead for manual review, with Senior IC versus Staff expectations, payroll entity and country compatibility still to confirm. No numeric salary. |
| [3688 — Middle+ ML engineer, Pricing](https://people.uzum.com/career/ru/vacancies/3688) | Three years commercial ML/DS, Python, model training/validation and pricing optimization. Worldwide remote does not compensate for primary ML specialization. |
| [3728 — Senior ML engineer, CVM](https://people.uzum.com/career/ru/vacancies/3728) | Production uplift modeling, experiment/causal work, Python and ML system design; primarily ML/DS. Not a backend-oriented LLM API integration role. |
| [3668 — Senior ML engineer, Search](https://people.uzum.com/career/ru/vacancies/3668) | Four years ML/DS with production ranking/retrieval, Python, PyTorch and model deployment. LLM-related work appears inside that larger specialist scope; Kafka/Elasticsearch overlap does not establish the required experience. |

The other Java title is explicitly TeamLead/Engineering Manager and is excluded
by existing management/seniority rules. Go/PHP backend, QA, mobile, non-engineering
and junior roles were not promoted to JVM opportunities. The pilot uses a wider
**inspection selection** for four descriptions, clearly separate from runtime
delivery eligibility; it never bypasses the runtime title rejection.

## Original blocker and proposed next step (historical)

For the exact 1958 title:

- `classify_title_match`: STRONG_MATCH with explicit Java/engineering evidence.
- `classify_seniority`: STAFF_PLUS; existing constraints define Staff as a stretch.
- `evaluate_title`: REJECT, `Above target seniority`, negative marker `staff`.
- `_analyze_pipeline_items` applies that title gate before analysis, so a newly
  registered generic source would never analyze/deliver this opening.

Do not strip Staff from the title or infer that the employer will accept a
lower level. The smallest next task is a separately approved decision on mixed
Senior/Staff titles: whether explicit alternative Senior scope should reach
manual stretch review, while pure Staff/Principal and management protections
remain intact. This is **outside this task's no-global-policy-change boundary**.
After that decision, a small regular collector can reuse these parsers and the
existing generic pipeline/cache/delivery infrastructure. No new ATS/Prepare
integration is needed. Estimated remaining source wiring: about half a day;
the policy decision/fix is separate. No additional employers need researching.

## Verification and use

Focused synthetic tests cover canonical URLs/unsafe links, public cumulative
pagination, cross-query deduplication, body/form separation, truthful absent
metadata, unchanged Staff rejection, robots denial, HTTP 403, layout changes,
request/detail/time limits and configuration bounds. Seventeen tests pass; Ruff
and diff checks pass. No full suite or live Telegram/browser acceptance ran.
The standalone patch applies cleanly to current main
`79e178c68d4667cc8421d448bc175ab2471987a8`; all five touched files matched an
isolated main archive after applying it, and the same 17 tests passed there.
No checkout, ref change, merge or deployment was performed.

The pilot is standalone and does not read candidate configuration, resumes,
credentials, production databases or delivery caches. It outputs public evidence
only when explicitly requested; existing output files are not overwritten:

```bash
.venv/bin/python scripts/pilot_uzum.py --output data/uzum-pilot/new-measurement.json
```

Default limits: max public page 5 (up to 75 cumulative cards), five detail GETs,
10-second request timeout, 45-second collection budget and at least one second
between request starts. No retries after access denial. Publication dates and
salary amounts are not rendered in the parsed DOM, so no values are invented.
HTML contains additional unversioned hydration data, but the pilot does not rely
on it. Only Russian URLs are fetched; translated pages/linked alternate IDs are
not counted as extra openings. Tashkent is a vacancy location, not a candidate
residence or authorization fact. Group label Uzum does not identify the legal
contracting entity. Broad compensation marketing is not a salary range.

At this pilot-only checkpoint there was **no regular-source activation setting**:
Phase B stopped at the policy blocker. The pilot commit alone cannot
activate discovery, trigger LLM analysis, send Telegram messages or submit anything.
The subsequent default-off integration and approved correction are documented in
[Uzum discovery](uzum-discovery.md).
