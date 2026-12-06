# Vacancy availability (2026-12-06)

`app/company_watch/availability.py`; no extra requests, no LLM calls, no schema
change. Availability is separate from relevance, geography, application and
delivery status and manual Skip; history is never deleted.

| State | Evidence |
|---|---|
| OPEN | present in a complete, successful board response |
| CLOSED | explicit wording ("no longer accepting applications", «вакансия закрыта»), or absent from 2 consecutive complete board responses |
| EXPIRED | an explicit application deadline in the posting has passed |
| UNKNOWN | no reliable evidence, including a first absence (removal candidate) |
| TEMPORARILY_UNAVAILABLE | the board's latest attempt failed after its last success |

## Sources

- **Target Companies** (Greenhouse, Ashby, Lever, Datacom, Wise/SmartRecruiters):
  watchers report every job id of a complete, successful board response
  (before the title filter) as `seen_ids`. A failed request (403, 404 board,
  429, 5xx, timeout, malformed payload) or a truncated SmartRecruiters listing
  reports nothing, so vacancies are never closed by a failure. Tracked
  identities are the title-matched listings plus cached analyses, stored per
  board in `telegram_state` (`availability:<source>`). Explicitly closed or
  expired listings are not analysed or delivered.
- **Habr**: the existing detail state (structured deadline) is unchanged.
- **LinkedIn, HH** (email alerts), **Uzum**: no reliable availability evidence;
  availability stays UNKNOWN and ordinary discovery is unchanged.
- **Stored-vacancy recovery** (`deliver-stored-vacancy`): a Target Companies
  vacancy recorded CLOSED or EXPIRED is refused; UNKNOWN keeps the previous
  behaviour and the "availability unconfirmed" notice.

Publication age is not availability: an old posting is not expired without an
explicit deadline. Historical reconsideration requires recent positive
evidence (`reconsideration_status`: OPEN and confirmed within 24 hours);
anything else is reported as unverifiable, closed or expired.
