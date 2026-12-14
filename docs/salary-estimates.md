# Salary estimate action (advisory)

Every vacancy card has a **💰 Salary** button. It replies with one copyable
figure only when it comes from the employer's stated salary or a verified
benchmark whose gross/net basis the source states, with its source
(publication and observation dates), market range, period, gross/net and pay
basis, benchmark role and level, seniority and confidence, plus
**🌍 Изменить рынок** to correct the market. A verified benchmark whose source
does not state gross/net (Habr Career, Russia) is shown as market data for
information only, without a copyable figure. Otherwise it says that reliable
salary data is unavailable and suggests no figure.

Examples of the copyable line (not real figures): `75,000 EUR gross/year`,
`120,000 AUD gross base/year` (a base-salary benchmark),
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
   contract type: permanent salaries are never converted into contractor, B2B,
   daily or hourly rates. The reply names the source, its publication date (or
   edition, when no exact date is stated) and the date the figures were
   observed, the market range and statistic, the gross/net basis, what the
   figures pay (base salary, total income including bonuses, advertised
   salaries), the benchmark's role family and level, the vacancy seniority and
   the confidence.
   - When the source does not state gross/net, the same context is shown as
     **market data for information only** and no copyable figure is produced;
     gross/net is never inferred.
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
4. **Broader benchmark**, labelled approximate: another role family, an
   all-levels benchmark, or an **ungraded** one (the source's role title has no
   level, e.g. Robert Half "Java Developer"; it is never equated to Middle).
   Fallback families: Java → backend → general software development;
   backend → general software development → Java; applied AI → backend →
   general software development. `software_development` (a general "Software
   Developer" title) is only ever a labelled fallback; ML developer data is
   never used for applied AI engineering.
5. **Stack.** The Java family's sources are all Java-specific. A vacancy that
   names a non-JVM stack (Go, Python, .NET, Node.js and similar; the title
   decides first) never gets them. A Kotlin or Scala vacancy without Java, or a
   backend vacancy that names no language, sees them only as a labelled
   **informational proxy**, with no copyable figure.

**Locality and experience bands.** An entry may cover only part of a country
(`locality`, e.g. Barcelona): it is used only when the vacancy location names
that locality, never for the rest of the country (a "Spain (Remote)" or Madrid
vacancy gets no Barcelona figure, and the reply says so). A remote vacancy in
the locality keeps the figure with an approximate caveat. A source split by
years of experience (`experience_band`) is never translated into Middle or
Senior. An open-ended requirement ("5+ years of experience", "at least 5
years", "опыт от 5 лет", "al menos 4 años") is a minimum: the band containing
the minimum is used (the reply says more experienced candidates may fall in a
higher band). A bounded range ("3–5 years", "от 3 до 5 лет") selects a band only
when it falls within one; a range spanning several bands shows those bands
with no copyable figure. Medium confidence applies only when nothing else is
approximate. When the vacancy states no experience, every band is shown as
market information and no copyable figure is given; title seniority is not
mapped to a band. A
salary benchmark whose source does not state the contract type serves an
employment vacancy (labelled) but never B2B, contractor, hourly or daily terms.

Seniority not stated in the title stays "not stated": an all-levels or
ungraded benchmark is used when one exists; otherwise the range between the
Middle and Senior medians is shown and labelled as an assumption (confidence
low). Confidence is medium only for an exact market, role family and graded
level without other caveats; an entry may cap it at low (small sample).

Worldwide or unspecified remote, several matching countries, or an unknown
location: no market is assumed. Markets without verified data say so.
Hourly, part-time and project-based terms are flagged as not comparable with
full-time benchmarks. When the contract type is unknown and both exist, the
employment range is primary and the B2B range is shown as an alternative.

A benchmark suggestion is realistic and negotiable: from the market middle (median or
midpoint) towards, not at, the upper end (copy figure about one third of the
way from the middle to the top). It is not the candidate's minimum. The reply
shows the calculation as a **calculated expectation**, never as a source
statistic or a median. The anchor is the source's median when it reports one,
otherwise the midpoint of its range. The copy figure is the anchor plus 35% of
the distance to the top, and the negotiation range runs from the anchor to 60%
of the way to the top. Example: Barcelona Java Developer, 4–7 years, €40,000–€60,000
with no median → anchor €50,000 → €50,000 + 0.35 × €10,000 = €53,500;
negotiation range €50,000–€56,000. A figure within an employer's range is
labelled as calculated in the same way.

## Registry (observed 2026-12-04, 2026-12-12 and 2026-12-14)

| Market | Role | Levels | Contract / basis | Source |
|---|---|---|---|---|
| Poland | Java | Middle, Senior | employment gross; B2B net invoice excl. VAT; advertised salaries | [Bulldogjob Java report](https://bulldogjob.com/it-report/salaries/java), published 2026-12-02, observed 2026-12-04 (medians of advertised bounds, last 30 days) |
| United Kingdom | Java | Senior; all levels | permanent, annual gross, advertised salaries | [ITJobsWatch Senior Java Developer](https://www.itjobswatch.co.uk/jobs/uk/senior%20java%20developer.do) and [Java Developer](https://www.itjobswatch.co.uk/jobs/uk/java%20developer.do), 6 months to 2026-12-03 (p25–p75) |
| Russia | Java backend | Middle, Senior | monthly total income incl. bonus; gross/net not stated → information only | [Habr Career calculator, Russia filter](https://career.habr.com/salaries?skills%5B%5D=1012&spec_aliases%5B%5D=backend&locations%5B%5D=ct_444), observed 2026-12-12 (p25–p75, user-reported; Senior n=341, Middle n=433) |
| Russia | backend (all stacks) | Middle, Senior | as above → information only | [Habr Career calculator, Russia filter](https://career.habr.com/salaries?spec_aliases%5B%5D=backend&locations%5B%5D=ct_444), observed 2026-12-12 (p25–p75, user-reported; Senior n=1,766, Middle n=2,667) |
| Russia | applied AI engineer (LLM apps and agents) | Middle only | as above → information only; confidence capped at low (n=40) | [Habr Career calculator, Russia filter](https://career.habr.com/salaries?spec_aliases%5B%5D=ai_engineer&locations%5B%5D=ct_444), observed 2026-12-12 |
| New Zealand | Java | all levels | annual, advertised (some incl. superannuation) | [SEEK NZ Java Developer](https://www.seek.co.nz/career-advice/role/java-developer/salary) (range of main-centre averages; no date stated) |
| New Zealand | general software development; applied AI engineer | Software Developer (ungraded), Senior Software Developer; AI Engineer (ungraded) | permanent, annual gross base salary excl. bonuses, benefits and KiwiSaver | Robert Half 2026 Salary Guide ([Software Developer](https://www.roberthalf.com/nz/en/job-details/software-developer), [Senior Software Developer](https://www.roberthalf.com/nz/en/job-details/senior-software-developer), [AI Engineer](https://www.roberthalf.com/nz/en/job-details/ai-engineer)), national p25/p50/p75 from placement data, sample size and exact publication date not stated, observed 2026-12-12 |
| Spain — **Barcelona only** | Java Developer; AI Engineer (applied AI) | 1–3, 4–7, 8+ years of experience | annual gross base salary (equity and benefits excluded); employment type not stated | [Blu Selection Barcelona Salary Guide 2026](https://www.bluselection.com/employers/barcelona-salary-guide-2026), FAQ figures on the web page; data "last updated November 2026", exact publication date not stated; Barcelona placement data (client offers and candidate expectations) cross-checked against public benchmarks where thin; sample size not stated; observed 2026-12-14 |
| Australia | Java; applied AI engineer | Java Developer (ungraded), Senior Java Developer; AI Engineer (ungraded) | permanent, annual gross base salary excl. bonuses, benefits and superannuation | Robert Half 2026 Salary Guide ([Java Developer](https://www.roberthalf.com/au/en/job-details/java-developer), [Senior Java Developer](https://www.roberthalf.com/au/en/job-details/senior-java-developer), [AI Engineer](https://www.roberthalf.com/au/en/job-details/ai-engineer)), as above |

Not covered (no verified source yet): Kazakhstan (Habr Career has small
samples, shown in RUB with an undocumented currency conversion), Uzbekistan,
Germany, Netherlands, Spain outside Barcelona, Canada, United States, Singapore, UAE; contractor, day
and hourly rates in every market (the Hays contractor guides are gated);
fintech-specific families everywhere; Senior applied AI in Russia (13
responses); Kotlin-specific and generic backend figures for Barcelona (the guide
states none; Kotlin vacancies see the Java figures only as an informational proxy).
These get no figure; broader-benchmark fallbacks inside a covered
market are labelled approximate.

## Updating benchmarks

Quarterly, or when an estimate is reported stale (entries older than
`stale_after_days` show a warning; older than `expire_after_days` are not used):

1. Open the source page manually; copy only figures it states, with their
   statistic (percentiles, medians of advertised bounds, averages), period,
   contract type, gross/net basis and pay components. Record `unspecified`
   when the source does not state them; never infer them.
2. Edit `config/salary_benchmarks.yaml` on agent-work: update `low`/`high`/
   `median`, `source_date` (the publication date stated by the source, or
   `null` with `source_edition` naming the edition) and `verified_at` (the
   date you observed the figures); add entries for new markets only with a
   real source. Use `ungraded` for a role title without a level, and
   `confidence: low` for a small sample.
3. Run `tests/test_salary_estimates.py` and install through the normal workflow.
   No scraping, paid APIs or LLM calls are involved.
