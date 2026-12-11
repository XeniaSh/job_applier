# Salary estimate action (advisory)

Every vacancy card has a **💰 Salary** button. It replies with one copyable
figure only when it comes from the employer's stated salary or a verified
benchmark, with its source (and date), market range, period, gross/net basis,
seniority and confidence, plus **🌍 Изменить рынок** to correct the market.
Otherwise it says that reliable salary data is unavailable and suggests no
figure.

Examples of the copyable line (not real figures): `75,000 EUR gross/year`,
`26,000 PLN/month, B2B invoice excl. VAT`, `300,000 RUB (period not stated)`.

## Market resolution (`app/salary_market.py`, deterministic)

In order:
1. A market the user confirmed for this vacancy.
2. The structured vacancy location.
3. Employment-location statements in stored descriptions (the vacancy's own,
   one pasted for Cover letter, one pasted for Salary): "must be based in",
   "open to candidates in", "remote within", "Location:", Russian
   equivalents. Headquarters, offices, customers, "operates in" and other
   incidental mentions are ignored; "remote" alone is not worldwide.
4. Otherwise the input opens at once: "Укажите страну и, при необходимости,
   формат работы или вставьте описание вакансии." with Cancel only. Accepted:
   "Germany", "Германия", "Poland, B2B", "NZ, contractor, hourly", "UK,
   permanent", "Worldwide remote", "Europe remote", or a full description.
   Unclear input gets one short question (for example which of two countries).

Contract type (employment, B2B, contractor), period (hour, day, month, year)
and a stated part-time workload come from the input or the descriptions. An
unknown part-time workload gives a rate, never an invented monthly total.

## Estimate

1. Employer-stated compensation, shown as stated: a range gives a figure within
   it (middle to upper half); a single figure stays that figure; "from X" stays a
   minimum and "up to X" a maximum: no other bound is invented. Gross/net and the
   period are shown only when the employer states them. Confidence: high.
2. Verified benchmark (`config/salary_benchmarks.yaml`) for the market,
   specialization, seniority and contract type; never used for contractor,
   hourly, daily or part-time terms, and never a benchmark for another
   contract type. The reply names the source, its date, the market range and
   statistic, the gross/net basis, the seniority and the confidence.
3. Otherwise: "Reliable salary data is unavailable for <market> … No salary
   expectation is suggested." This includes worldwide and regional remote
   markets and every market without a verified benchmark (for example
   Kazakhstan).

No LLM or paid service is used. An LLM fallback existed until 2026-12-11; the
guesses it cached in `telegram_state` (`salary_estimate:…`) are left in place but
never read or shown.

## Input safety (`app/telegram/salary_input.py`)

Bound to chat, sender and vacancy with a unique token; plain messages and
replies to the prompt are accepted, split pastes are joined after 2.5 s;
replies to other messages are never taken; plain text goes to the most recently
prompted open input (Salary or Cover letter), never to both. The input is stored
and read back before any message is deleted; after a result the input, prompt
and status are deleted and the result stays. On failure the input is kept and
the next Salary press retries it; after a restart the next press finishes a
stored input.

Salary never affects filtering, routing, quotas, delivery, application status
or matching, and a user-provided market is never treated as work authorization
or sponsorship. Nothing is estimated during discovery.

## Selection

1. **Employer salary** first; employer figures are shown unchanged.
2. Employer-specific evidence: none is stored, so none is claimed.
3. **Market benchmark** for the vacancy's country (from its location; never the
   candidate's location), role family (`fintech_backend`, `ai_engineering`,
   `java_backend`, `backend`) and seniority stated in the title (Middle,
   Middle+, Senior; Lead shows the Senior range and Junior the Middle range,
   each with a note).
4. **Broader benchmark** (another role family or all levels), labelled
   approximate.

Seniority not stated in the title stays "not stated": an all-levels benchmark
is used when one exists; otherwise the range between the Middle and Senior
medians is shown and labelled as an assumption (confidence low).

Worldwide or unspecified remote, several matching countries, or an unknown
location: no market is assumed. Markets without verified data say so.
Hourly, part-time and project-based terms are flagged as not comparable with
full-time benchmarks. When the contract type is unknown and both exist, the
employment range is primary and the B2B range is shown as an alternative.

A benchmark suggestion is realistic and negotiable: from the market middle (median or
midpoint) towards, not at, the upper end (copy figure about one third of the
way from the middle to the top). It is not the candidate's minimum.

## Registry (verified 2026-12-04)

| Market | Role | Levels | Contract / basis | Source |
|---|---|---|---|---|
| Poland | Java | Middle, Senior | employment gross; B2B net invoice excl. VAT | [Bulldogjob Java report](https://bulldogjob.com/it-report/salaries/java), updated 2026-12-02 (medians of advertised bounds, last 30 days) |
| United Kingdom | Java | Senior; all levels | permanent, annual gross | [ITJobsWatch Senior Java Developer](https://www.itjobswatch.co.uk/jobs/uk/senior%20java%20developer.do) and [Java Developer](https://www.itjobswatch.co.uk/jobs/uk/java%20developer.do), 6 months to 2026-12-03 (p25–p75) |
| Russia | Java backend; backend | Middle, Senior | monthly total income incl. bonus; gross/net not stated | [Habr Career salary calculator](https://career.habr.com/salaries), rolling 6 months (p25–p75, user-reported) |
| New Zealand | Java | all levels | annual, advertised (some incl. superannuation) | [SEEK NZ Java Developer](https://www.seek.co.nz/career-advice/role/java-developer/salary) (range of main-centre averages; no date stated) |

Not covered (no verified source yet): Australia (SEEK showed an identical
figure for every region, judged unreliable), Kazakhstan, Uzbekistan, Germany,
Netherlands, Canada, United States, Singapore, UAE; fintech-specific and AI
engineering families everywhere (these get no figure; broader-benchmark
fallbacks inside a covered market are labelled approximate).

## Updating benchmarks

Quarterly, or when an estimate is reported stale (entries older than
`stale_after_days` show a warning; older than `expire_after_days` are not used):

1. Open the source page manually; copy only figures it states, with their
   statistic (percentiles, medians of advertised bounds, averages), period,
   contract type and gross/net basis.
2. Edit `config/salary_benchmarks.yaml` on agent-work: update `low`/`high`/
   `median`, `source_date` (as stated by the source, or `null`) and
   `verified_at`; add entries for new markets only with a real source.
3. Run `tests/test_salary_estimates.py` and install through the normal workflow.
   No scraping, paid APIs or LLM calls are involved.
