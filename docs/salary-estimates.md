# Salary estimate action (advisory)

Every vacancy card (LinkedIn, HH, Habr, Uzum, Target Companies) has a
**💰 Salary** button. It replies with one realistic, negotiable expectation to
enter into an application form, as a copyable line, for example
`75,000 EUR gross/year`, and one short line saying where it comes from.

Order:
1. **Employer's stated salary** (HH notification or salary text in the
   description): the figure stays within the stated range; gross/net is shown
   only when the employer states it.
2. **Verified market benchmark** from `config/salary_benchmarks.yaml` for the
   vacancy's country, specialization, seniority and contract type.
3. **Approximate AI estimate** only when neither exists and the vacancy's
   country is known: exactly one LLM request (no retry, ~120 output tokens),
   currency fixed by the country and validated, labelled "Approximate",
   cached per vacancy for 30 days in `telegram_state`
   (`salary_estimate:<source>:<id>`); later presses reuse it.

If the market cannot be determined (worldwide or unknown location) or the
terms are hourly/part-time/project-based, the reply says so briefly: no
currency or compensation type is invented. Estimates never affect filtering,
routing, quotas or delivery.

## Selection

1. **Employer salary** first; employer figures are shown unchanged and the
   suggestion stays within them (middle to upper end).
2. Employer-specific evidence: none is stored, so none is claimed.
3. **Market benchmark** for the vacancy's country (from its location; never the
   candidate's location), role family (`fintech_backend`, `ai_engineering`,
   `java_backend`, `backend`) and seniority (Middle, Senior, or Middle+ when
   not stated: between the Middle and Senior medians).
4. **Broader benchmark** (another role family or all levels), labelled
   approximate. Lead roles show the Senior range with a note.

Worldwide or unspecified remote, several matching countries, or an unknown
location: no market is assumed. Markets without verified data say so.
Hourly, part-time and project-based terms are flagged as not comparable with
full-time benchmarks. When the contract type is unknown and both exist, the
employment range is primary and the B2B range is shown as an alternative.

The suggestion is realistic and negotiable: from the market middle (median or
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
engineering families everywhere (fallbacks are labelled approximate).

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
