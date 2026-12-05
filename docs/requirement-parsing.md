# Technical requirement parsing and skill matching (2026-12-06)

Deterministic rules applied after the LLM extraction, for every source
(LinkedIn, HH, Habr, Uzum, Target Companies). No relevance threshold,
geography or delivery policy is changed by them.

## Language clauses (`app/requirement_evidence.py`)

Each clause (line, `;` part or sentence) yields its programming languages with
three flags: preferred, alternative and required.

- **Optional markers apply only to the segment they mark.**
  - Leading: "(Bonus) …", "Bonus: …", "Nice to have: …", "Optional: …",
    «Будет плюсом …», «Желательно …».
  - Forward: "ideally …", "preferably …", «в идеале …».
  - Trailing: "… is a plus", "… would be advantageous / highly regarded",
    "… preferred", «… приветствуется».
  - A trailing marker after an explicit requirement ("Strong Java experience
    required, Kotlin is a plus") covers only the text after the last comma;
    the required part stays mandatory.
  - A heading on its own ("Nice to have:") makes the following lines optional
    until a requirements heading.
- **Alternatives** ("one of", "at least one … such as", "languages /
  technologies like", "e.g.", "X or Y") are satisfied by any supported member.
- **Open lists** ("Python, TypeScript or similar languages") and a single
  language given only as an example ("technologies like Python, AWS") are not
  must-haves.
- **Genuine requirements stay blockers:** "must have production Go", "strong
  skills in Python or Scala" (neither member supported), an explicitly
  required unsupported language.

Extracted non-language skills (AWS, MySQL…) become optional only when every
mention in the vacancy sits inside an example list of its own clause; a skill
also stated on its own ("Strong AWS skills are required") stays mandatory.

## Skill normalization (`app/requirement_matcher.py`)

`TECHNOLOGY_SYNONYMS` maps spelling variants to one canonical skill: REST /
REST API(s) / RESTful API(s) / RESTful services → `rest api`; Postgres →
`postgresql`; K8s → `kubernetes`; Apache Kafka → `kafka`; Spring Framework →
`spring`; Java Persistence API → `jpa`; RDBMS / relational database(s) →
`relational databases`. Generic words ("APIs", "database") are not REST or SQL
evidence. `SKILL_IMPLICATIONS` are one-way: Spring Boot ⇒ Spring, Hibernate ⇒
JPA, PostgreSQL/Oracle/MySQL ⇒ SQL and relational databases. General
experience never implies a specific product (relational databases ⇏ MySQL),
and an explicitly absent skill is never implied. Fresh analysis and the cached
policy replay use the same `candidate_present_skills()`.

Matching uses the public skills profile (`profiles/candidate_skills.yml`).
The private verified facts used for cover letters are not part of matching;
see the proposal below.

## Rejection explanations

A conflicting-stack rejection names the technologies found ("Required stack:
Python; no Java/JVM requirement was identified.") or says the primary stack is
unknown. The role title is never presented as a stack.

## Cached decisions

| Cached entry | Effect of these rules without new LLM calls |
|---|---|
| Requirement logic < 2 | Language blockers are recomputed from the stored description on every run; variant gaps ("rest apis") are dropped. |
| Requirement logic 2 | Stored blockers and decision are kept as analysed. |
| Stored IGNORE | Stays IGNORE (the replay only adds blockers). |
| Stored gaps, score, reason text | Kept; they come from the original extraction, which is not cached. |
| Delivered, applied or skipped | Always dropped before analysis; never sent again. |

Re-analysis otherwise happens only when the description hash changes.

## Proposal: targeted reconsideration (not implemented)

`reconsider-target-companies` with dry run by default:

1. Select entries by an exact rule, for example a stored "Mandatory
   implementation language is not evidenced: X" blocker that the current
   parser no longer reproduces from the stored description, or a stored gap
   that now canonicalizes to a present skill.
2. Keep only identities still listed in the latest run, never delivered, with
   no application history (automated rejections only; a manual Skip is
   recorded as delivered/skipped and is excluded).
3. Dry run prints each identity, the rule that matched and the number of LLM
   calls (one per identity).
4. `--apply --max N` marks at most N entries stale with an audit observation;
   the normal hourly run re-analyses them within the existing 30-per-run and
   10-per-employer limits.
