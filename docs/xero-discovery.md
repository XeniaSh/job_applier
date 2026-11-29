# Xero discovery pilot — 2026-11-29

Follow-up to the prior findings in `docs/nz-discovery-audit.md`.

One bounded public GET to the [Xero Ashby feed](https://api.ashbyhq.com/posting-api/job-board/xero)
returned HTTP 200: **117 listed postings**, all 117 normalized by the existing
Ashby collector. **23** have NZ primary/secondary location metadata; four are
engineering ads. Full descriptions of those four were reviewed from that same
response. No extra ATS, browser, LLM, production-state or Telegram calls.

| Current NZ engineering advertisement | Mandatory scope / fit and location evidence |
| --- | --- |
| [Senior Full Stack Engineer — AI Harness](https://jobs.ashbyhq.com/xero/9f47da32-dd07-46ea-94ea-1e77d661af92) | Senior backend/full-stack typed-language experience, distributed APIs, data modelling and hands-on AI harness/agent exploration. Actual modernisation work is C#/.NET Framework/SQL Server; prior C#/.NET exposure is described as ideal. Potential backend/AI stretch, not a Java vacancy. Body limits the remote-first role to Wellington-based candidates despite an Auckland secondary feed location. |
| Senior Engineer — Product & Tech: Operations: [c3c71d00](https://jobs.ashbyhq.com/xero/c3c71d00-678e-4562-b308-839f67682a40), [0ae2cf75](https://jobs.ashbyhq.com/xero/0ae2cf75-3e58-44c7-9a08-e681cbb36cee) | Two advertised IDs with substantially equivalent scope, not proof of two distinct hiring needs. Senior internal tools, enterprise API/data integration; Python/TypeScript or similar, and shipped production AI/LLM systems required. Personal experiments alone do not satisfy the explicit production requirement. Body permits Australia/NZ with hybrid and in-person collaboration; metadata says Auckland. Conditional stretch requiring technical review. |
| [Senior Engineer — Database](https://jobs.ashbyhq.com/xero/e878c8be-687d-459d-a7b0-3578dcc6b3b1) | Deep SQL Server/RDS tuning and database ownership, Aurora Postgres migration familiarity. Specialist database work with AI productivity tooling, not backend AI integration. NZ/Australia-based, flexible remote with team events. Not admitted by the configured backend title gate. |

No current NZ Java/Kotlin-specific role was identified. The earlier Practice
Engineering posting `ed5a038f-8109-4a3d-b4d2-0386875ee12a` is absent from this
feed. The three backend/AI candidate ads state neither visa sponsorship nor a
legal work-rights requirement. Current local presence/work destination must be
reviewed; remote does not mean worldwide. Sponsorship and authorization stay
unknown, with **CHECK_MANUALLY if technically suitable**; this is not an actual
LLM assessment or delivery prediction. Employer accreditation is not sponsorship
evidence. Application forms and employer confirmation were not checked.

Minimal integration: one `Xero` entry in `config/target_companies.yaml`, existing
Ashby watcher/source `target_company:ashby:xero`, and conservative
`mixed_check_per_role` / limited-remote metadata. Standard backend title phrases
are supplemented only with the two reviewed Xero titles. Saved-feed replay:
standard gate **6 total / 0 NZ**; configured gate **10 total / 3 NZ**, all with
canonical hosted job URLs. The board remains international; seven non-NZ title
passes undergo the existing geography/technology/eligibility checks. No shared
title/scoring/eligibility code, adapter, budget, resume registry or private files
changed. All pre-existing company entries are semantically unchanged.

Activation after installing the commit: keep existing private resume configuration
and `RESUME_PROFILES_PATH`; restart the normal `python -m app run` service using
the usual procedure. The existing Target Companies destination must already be
configured (`TELEGRAM__TARGET_COMPANIES_CHAT_ID`); no Xero flag, new credentials,
cache reset or backlog replay is needed. Existing dedup/history and per-cycle
budgets apply; adding the board does not guarantee immediate cards. No production
activation was performed here.

Focused verification: **60 tests passed** across config loading, Ashby watcher,
title prefilter and Xero collection/manual-sponsorship regressions; Ruff and
whitespace checks passed. The nine-profile example registry and eight private
resumes were left untouched.
