# Research software engineering direction

Scientific software development, research computing and computational science roles, found through the
existing LinkedIn email discovery (saved-search alerts created by the user). Deterministic, no extra LLM
requests; Java, fintech and AI matching are unchanged for every vacancy that is not research.

## Detection (`app/research_roles.py`)

- **Title families** (enough on their own): Research Software Engineer/Developer/Engineering (and RSE),
  Scientific Software Engineer/Developer, Scientific Programmer, Scientific Application Developer, Scientific
  Python Developer, Research Computing (… ) Engineer/Developer/Specialist (including "Research Computing
  Support Engineer"), Computational Research Engineer, Research Infrastructure Engineer, Research Data
  Engineer, Astronomy/Science Software Engineer, and word-order variants such as "Software Engineer,
  Scientific Computing". Seniority words and academic grades may appear anywhere.
- **Ambiguous titles** (Research Engineer, Research Associate/Assistant/Fellow, Computational Scientist,
  Staff Scientist, Software Engineer (Research)): research only when a complete description shows software
  engineering work (research software, code, tests, version control, pipelines, APIs, databases, Python/Java/
  Fortran, reproducibility) and is not dominated by ML research. Without a description (title-only LinkedIn
  email cards) they are kept as **uncertain**: analysed, POTENTIAL at most, and the card says relevance is
  unconfirmed.
- **Never research**: purely academic positions (postdoc, PhD positions, lecturer, professor) and ML research
  (Research Scientist, ML/AI research, "Research Engineer, Machine Learning"). A research search alert alone
  never makes a vacancy research.

## Title gate (LinkedIn/Habr/Uzum)

Research titles are not rejected for Python, Support, Associate, Fellow or Staff (academic grades and
research-computing support are normal there). Principal/Distinguished, Head of/Director/Manager, intern,
graduate and junior wording still reject. Seniority for research titles (`research_seniority`) ignores
academic grades (Associate, Fellow, Staff, Grade/Level/Band N); explicit junior, intern, lead/manager and
principal keep their usual meaning.

## Matching (`compare_requirements(research=True)`)

- Java/JVM evidence is not required, the Java core-skill cap does not apply, and a research vacancy can be
  STRONG on scientific and software engineering requirements alone. Nothing forces POTENTIAL.
- Every verified-level rule still applies: academic or personal-project Python satisfies "experience with
  Python" but never commercial, years-based or advanced Python; unverified C++, MPI, CUDA, HPC and other
  specialisations stay missing skills, and an unverified mandatory implementation language is a blocker.
- Scientific skills count only through the private facts (academic level).

## Academic qualifications

| Vacancy states | Result |
|---|---|
| Completed PhD required, no alternative | **Held** (technical review point with the reason) |
| PhD preferred / desirable | No penalty; noted on the card |
| PhD or equivalent experience | No penalty; noted |
| Master's degree required | Noted: formal equivalence of the verified degree is unconfirmed (never claimed) |
| Master's or equivalent | Noted |
| Degree in a field matching the verified degree | Noted as matching |

The verified degree level and fields come from the private facts (`education[].level`, `education[].fields`).

## Delivery and quota precedence

LinkedIn cards are delivered by the first route that takes them; every later route skips identities already
delivered, so a vacancy is never sent twice and consumes at most one quota:

1. Ordinary route (STRONG with a supported route; no quota).
2. General manual-review lane (`LINKEDIN_MANUAL_REVIEW_DAILY_LIMIT`, explicit Java title evidence).
3. NZ review lane (`LINKEDIN_NZ_REVIEW_DAILY_LIMIT`, NZ POTENTIAL software titles) — unchanged.
4. **Research lane** (`LINKEDIN_RESEARCH_REVIEW_DAILY_LIMIT`, default 3, ledger
   `linkedin_research_review_quota`): research cards (any completeness) that none of the above delivered.
   NZ research vacancies first, then fresh before carry-over, STRONG before POTENTIAL. Excluded: domain,
   language, technical blockers, held qualification/review points, junior/intern/lead seniority,
   recommendation SKIP, confirmed sponsorship refusal or restricted employment. Quota-deferred cards stay in
   the prepare cache (`QUOTA_EXHAUSTED`, logged) for later days within the lookback window. A research card the
   NZ lane deferred for its own quota may be delivered by the research lane (one card, one quota).

Cards show the research direction, qualification notes, and that university or research employment does not
establish visa sponsorship. No salary filtering.

## Resume and cover letters

Specialisation `research`: `research_software` (international) or `research_software_nz` when registered in
`resume_profiles.local.yaml` (`specialization: research`). Until then the Java resume of the market is used
(`java_backend`, `java_backend_nz`), or the AI resume for predominantly AI roles, with a visible
"research fallback" note. No Russian research profile is planned (Russian applications use the fallback).
Standalone cover letters may use academic facts and education for research roles, at their verified level.

## Private facts (not in the repository)

Academic skills are listed on the academic fact's `technologies` (level academic), and the degree's
`level` / `fields` on the education entry. Shape (fictional values):

```yaml
education:
  - {en: "...", ru: "...", keywords: [...], level: specialist_diploma, fields: [geophysics]}
facts:
  - id: research-example
    kind: academic
    technologies: [python, fortran, scientific computing, numerical modelling, geophysics]
```

## Next discovery tasks (not implemented)

1. Society-RSE job RSS (`https://society-rse.org/?feed=job_feed`).
2. jobs.ac.uk email alerts (parser on the existing IMAP infrastructure).
3. EURAXESS email alerts.
4. Further sources based on observed results.
