# LinkedIn limited manual-review delivery (2026-12-01)

## Problem

LinkedIn alert emails carry only title, company and location. With no
description, the selection policy cannot find sponsorship, relocation or
worldwide-remote evidence, so every non-priority card is RETAIN and never
delivered. After the Dec 1 recovery, 17 STRONG LinkedIn analyses produced zero cards.

## Behavior

Ordinary ROUTINE, RETAIN and SKIP decisions are unchanged. After ordinary
delivery, each `run` cycle reconsiders recent undelivered LinkedIn RETAIN cards
from the existing prepare cache. It uses stored evaluations only (no LLM call)
and may send up to the daily limit as CHECK_MANUALLY cards in the existing
LinkedIn/email Telegram chat.

A card is eligible only if all of these hold:

- PARTIAL/MINIMAL LinkedIn card; the current policy is RETAIN, not ROUTINE.
  NZ/CIS/worldwide/relocation cards stay on the ordinary path and never use the
  quota.
- The title has explicit Java/Kotlin/JVM engineering evidence: a backend
  role, a Java-based AI role, or Java named as an accepted alternative in a
  full-stack title. QA/Android/front-end/mobile/DevOps/data titles and
  specialized domain titles are excluded. A Java software-engineering title
  that also names DevOps duties ("Software Engineer Java & DevOps") keeps its
  Java evidence (ranked with full-stack titles); a DevOps/SRE role title
  ("DevOps Engineer (Java)") stays excluded.
- No existing exclusion applies: domain policy, technical blockers or review
  points, technical IGNORE, excluded seniority (Junior/Intern/Lead/Head),
  missing required language, an explicitly mandatory unsupported spoken
  language (shared guard, below), explicitly unavailable sponsorship, or a
  source-verified geographic/work-authorization restriction.
- Not already delivered; not marked Applied or Skipped by the user.

An IGNORE whose only reason is information missing from the email card (for
example "No Java/Kotlin/JVM requirement is explicitly present") is shown as
POTENTIAL for an incomplete card whose title names Java. It never becomes STRONG,
and technical blockers still win. A complete description keeps its verdict.

Fresh cards (first discovered on the current quota day) are always considered
before carry-overs (first discovered on an earlier day). Within each group,
ranking, best first:
1. explicit Java/Kotlin backend or Java-based AI roles, before full-stack/alternative titles;
2. remote before office/hybrid with unknown relocation;
3. English titles before local-language titles;
4. STRONG before POTENTIAL;
5. direct employers before companies whose name explicitly marks a recruiter
   or aggregator (Jobgether, "... Recruitment", Randstad, ...; ordering only);
6. most recently discovered first.

First discovery is `application_history.first_seen_at`, which is written once
and never overwritten. It is not the publication date: a LinkedIn email does not
carry one, so publication stays unknown. A card without a history row counts
as a carry-over.

There is no minimum fill: generic titles without Java evidence stay RETAIN even
when slots remain.

Cards show `Employment route: CHECK_MANUALLY — description and employment
conditions are unavailable` and say that sponsorship, relocation and work rights
are unknown. An advertised remote location such as "Germany (Remote)" is shown as
"Advertised as remote (Germany (Remote)); permitted countries and worldwide
remote eligibility are unconfirmed". The card names no permitted country and
claims no worldwide remote unless a restriction or route is evidenced; cards with
an evidenced restriction are excluded. Office roles say relocation is unknown.

## Mandatory spoken languages (all routes)

`app/company_watch/language_requirements.py` is applied by `select_delivery`
(ordinary, NZ/CIS priority, Habr, Target Companies), by the manual-review
assessment and by the HH route. It excludes a vacancy only for an explicit
requirement of a spoken language other than English or Russian: a title naming
the language as part of the role ("Mandarin Speaking", "German-speaking",
"Japanese Bilingual") or a description clause tying it to a requirement
("Fluent Japanese required", "German C1 mandatory", "Native Korean speaker",
"свободный немецкий"). Optional wording ("a plus", "preferred", "optional",
"желательно"), alternatives satisfied by English or Russian ("English or
Mandarin"), company or location names and programming languages never exclude.
The decision reason names the language and the evidence. In a clause with
optional wording, only the optional part is ignored: "Fluent German required,
French a plus" still excludes, while "English or German required" does not.
A bare parenthetical such as "Java Developer (Japanese)" is ambiguous and never
excludes on its own; "(Japanese speaking)" does.

## Quota

- `LINKEDIN_MANUAL_REVIEW_DAILY_LIMIT` (default 5, 0 disables, max 50).
- `LINKEDIN_MANUAL_REVIEW_CARRYOVER_DAILY_LIMIT` (default unset, 0–50): the most
  daily slots carry-over cards may use. Unset keeps the previous behaviour
  (carry-overs may use the whole daily limit). Fresh cards may use every
  remaining slot. There is no time-of-day rule: eligible cards are sent in the
  normal discovery cycle, so carry-overs may go out right after the midnight
  reset, but never more than this cap. Recommended production values:
  daily limit 20, carry-over limit 5.
- `LINKEDIN_MANUAL_REVIEW_TIMEZONE` (default `Pacific/Auckland`, IANA name,
  validated at startup) defines the calendar day.
- `LINKEDIN_MANUAL_REVIEW_LOOKBACK_DAYS` (default 7, 1–30): how far back RETAIN
  cards are reconsidered, by prepare-cache time.

The ledger is one key (`linkedin_manual_review_quota`) in the existing
`telegram_state` table: `{"day", "identities", "carryover"}`. A ledger written
before carry-over tracking has no `carryover` list; all its identities then
count as carry-over, so the cap cannot be exceeded on the upgrade day. Each identity is reserved before sending and released
if the send fails, so restarts and crashes can never exceed the limit (a crash
can at most leave one slot unused). Unselected cards stay in the prepare cache
and are reconsidered on later days within the lookback.

## Restriction evidence correction

An extracted `location_restrictions` entry now counts as an unverified
restriction only if it states a limit (only, must, based in, within,
residents, citizenship, authorization, visa, permit, timezone/overlap, except,
or the Russian equivalents). An advertised office city ("london",
"офис в ташкенте"), a work mode ("hybrid", "он-сайт") or a worldwide phrase
("удалённая работа из любой точки мира") is not a restriction. An advertised
"<Country> (Remote)" is an advertised remote location. It is neither an
unverified restriction flag nor evidence of worldwide eligibility. Source-verified geographic and
work-authorization restrictions, extraction-only "work authorization required"
claims and genuine extracted limits are unchanged. This only changes warnings
and reasons; no ROUTINE/RETAIN/SKIP disposition changes because of it.

## Diagnostics

Each cycle logs a `DELIVERY <identity> decision=... reason="..."` line for every
analyzed or filtered item:

- `ROUTINE` (sent) or `ALREADY_DELIVERED`;
- `MANUAL_REVIEW` (sent) or `QUOTA_EXHAUSTED`;
- `RETAIN`, with the manual-review reason;
- `SKIP` (technical, seniority/language, domain or confirmed employment
  incompatibility);
- `BELOW_MIN_MATCH` or `ERROR`.

Manual-review cards for older reconsidered vacancies are logged too, followed
by a summary: `Manual review: day=... quota_used=N/5 ...`.

`uv run python -m app linkedin-manual-review-preview` prints today's selection
and every reconsidered vacancy's outcome without sending or using quota.

## Replay (copy of production DB, 2026-12-01, dry run)

- 31 recovered vacancies: 18 eligible (5 selected today, 13 waiting for quota),
  10 RETAIN (no Java evidence in a generic title), 2 SKIP (Junior Scalable
  Capital; Telenor tech lead), and 1 ordinary NZ route (Jobgether C++, below the
  STRONG threshold, no quota).
- Earlier 37 analyses: 12 eligible (all waiting for quota), 22 RETAIN, 1 SKIP
  (SITA Lead), and 2 ordinary NZ routes (Halter, ASB; POTENTIAL, below the
  threshold).
- Selected today after the acceptance correction: TaskVerse Java Developer
  (Germany remote), Exerizon AI Engineer (Java) (Warsaw remote), Orbis Senior
  Java Software Engineer (England remote), Deca People Senior Backend Developer –
  Java/Kotlin (Oslo remote), and Findr Java/AI (Germany remote).
- Patrianna (social casino/iGaming) was selected in the first replay. The domain
  guard matches exact employer identities from `config/discovery_policy.yaml`
  or self-descriptions in the vacancy text. Patrianna was not listed, and a
  LinkedIn card has no description, so neither check could fire. It is now
  listed as `Patrianna: [gambling]` and is SKIP.
- Tenth Revolution ".NET or Java | Full Stack" is eligible as POTENTIAL and
  ranks last of the eligible group.
- Jobgether Head of Trading Desk Platform (C++), NZ: the ordinary route is
  ROUTINE (NZ priority), but its stored POTENTIAL is below the STRONG delivery
  threshold (`BELOW_MIN_MATCH`). It has no Java title evidence, so it can never
  use manual review. Ordinary undeliverability depends on the STRONG threshold.
- Nov 25–26 rows: 31 already delivered; 26 lack a stored snapshot hash and are
  reported as insufficient data rather than reconstructed.
- Expected volume: about 44% of recent LinkedIn analyses are eligible, well
  above 5 per day, so expect exactly 5 additional cards per day. Better-ranked
  cards displace older, weaker ones within the 7-day lookback.

## Installation

Install after the backlog commits. No migration: the quota uses the existing
`telegram_state` table and selections are recorded in the existing prepare-cache
snapshot. Defaults apply without configuration. To disable, set
`LINKEDIN_MANUAL_REVIEW_DAILY_LIMIT=0`. Before starting `run`, check the
selection with `linkedin-manual-review-preview`.

Rollback: revert the commit. The quota key in `telegram_state` is ignored by
older code; cards already sent remain ordinary delivered identities.

## Limitations

- Employer domain exclusions for LinkedIn cards rely on the explicit employer
  list, because cards carry no self-description. Unlisted employers in excluded
  domains are not recognised until added to `config/discovery_policy.yaml`
  (Patrianna and RubyPlay are listed as gambling).
- Future enrichment, not implemented: TaskVerse and similar posters may publish
  vacancies for several underlying employers. Aggregator detection and resolving
  the real employer are not done, so domain checks and ranking see the poster.

- NZ/CIS POTENTIAL cards still follow the global STRONG threshold (unchanged).
- Prerequisite before any future lowering of the STRONG threshold: the ordinary
  NZ/CIS route does not apply the seniority (Lead/Head) or core-stack exclusions
  used by manual review. Jobgether "Head of Trading Desk Platform (C++)" is
  undeliverable today only because its POTENTIAL is below STRONG. Add ordinary-
  route seniority/technical filtering first.
- Rows without a stored description hash (before Nov 27) cannot be reconsidered.
- Ranking uses title, location and stored decision only; the real description
  may still reveal a mismatch. That is why cards are CHECK_MANUALLY.
- Reconsideration time is the prepare-cache refresh time, so a re-sent alert
  extends a vacancy's window.

## Cycle log lines (2026-12-04)

- `Telegram: ... sent=N errors=N manual_review_sent=N manual_review_errors=N total_sent=N`:
  `sent` counts ordinary deliveries only; `total_sent` includes manual review.
- `Manual review schedule: fresh_sent carryover_sent carryover_used=x/cap
  blocked_fresh blocked_carryover backlog backlog_oldest_days` (backlog = eligible
  cards held by the quota this cycle; age from first discovery).
- `linkedin-email: messages fetched parsed with_cards no_cards no_card_uids
  rejected_sender rejected_subject parse_errors extracted checkpoint=a->b`, once
  for every cycle that fetched email, so messages without job cards (alert
  renewal prompts, network emails) are visible.
- `<source>: extracted ... new=N ... reconsidered=N`: `new` counts identities
  never seen before; `reconsidered` counts seen identities routed again from a
  stored evaluation (no LLM). `seen_jobs.seen_at` now keeps the first time an
  identity was seen instead of being overwritten.

## NZ priority lane (2026-12-04; disabled by default)

`LINKEDIN_NZ_REVIEW_DAILY_LIMIT` (default 0 = disabled, max 50; recommended 5)
enables a separate CHECK_MANUALLY lane for incomplete LinkedIn cards in New
Zealand that the ordinary NZ route holds back because they are POTENTIAL (the
STRONG threshold is unchanged; NZ STRONG cards keep the ordinary route). It has
its own ledger (`linkedin_nz_review_quota`), is independent of the general
manual-review quota, sends fresh cards first and has no time-of-day rule.

Eligible only when all hold: NZ location; PARTIAL/MINIMAL card; POTENTIAL;
the title is a credible software role (software, backend, API, microservices,
integration, platform or full-stack together with engineer/developer;
generic "Software Engineer/Developer" accepted); no front-end-only, QA/test,
mobile, DevOps/SRE/infrastructure/network/cloud, data, embedded, management or
support title; no explicitly incompatible stack in the title (.NET, C#, C++,
Python, PHP, Go, Ruby, Node, Rust, Scala, ...); no mandatory unsupported
language; no excluded seniority (intern, junior, lead/manager/head); no
domain exclusion, technical blocker, recommendation veto or verified
employment restriction.

Cards show `Employment route: CHECK_MANUALLY — NZ priority; stack unknown.`
and state that the stack (including Java compatibility), requirements,
sponsorship and work rights are unknown. When Java is named in the title the
reason says "Java named in the title, compatibility unconfirmed"; otherwise
"stack unknown". Ranking: backend/API/integration/platform titles first, then
generic software and full-stack; direct employers before named recruiters;
most recently discovered first. Log lines: `NZ review: ...` and
`NZ review schedule: ...`; the Telegram summary adds `nz_review_sent`.
