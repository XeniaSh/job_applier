# HH saved-search email discovery (2026-12-01)

HH applicant API access ended on 2025-12-15. Discovery now uses the user's own
HH saved-search notification emails (hh.ru and hh.kz). There is no API use, no
vacancy-page fetching and no browser automation.

## Email format (observed 2026-12-01)

- HTML only. Each vacancy has a title link `https://hh.<site>/vacancy/<id>?…`,
  an optional salary line and one `Employer, City[, м. Metro…]` line.
- `vss` (saved-search ID) appears in the vacancy links and in `List-Unsubscribe`
  (`…/autosearch-unsubscribe.xml?…&vss=…`). The query is shown as `Ваш запрос: …`.
- Not available: description, remote status, experience, publication date.
- Personal tokens (`email_hash`, `hash`) and tracking parameters are in every
  link. The parser rebuilds `https://<site>/vacancy/<id>` and keeps nothing
  else. Tokens never reach the backlog, logs, analysis or Telegram.

## Pipeline

1. **Collect** (`app/collectors/hh_email_collector.py`).
   - Uses the LinkedIn IMAP account with folder `HH_EMAIL_FOLDER`.
   - Searches server-side for mail `FROM "hh.ru"` or `"hh.kz"`.
   - Accepts only messages whose `List-Unsubscribe` header contains
     `autosearch-unsubscribe` and whose body has a vacancy link. Confirmation
     codes and employer replies are rejected from headers, before the body is
     read.
2. **Parse** (`app/collectors/hh_email_parser.py`).
   - Extracts ID, title, employer, city, metro, salary (amounts, printed
     currency, ISO code only when unambiguous: `som` gets none), clean URL,
     saved-search ID and query.
   - The notification time is stored as `notified_at`, never as a publication
     date (`published_at` stays empty).
3. **Persist.** Unique vacancies go into `pending_vacancies` in one transaction,
   then the HH checkpoint moves. The same vacancy from several searches is one
   entry, with every saved search kept as metadata.
4. **Route** (`app/company_watch/hh_route.py`): deterministic, title-only, no LLM.
   - **SKIP:**
     - existing domain policy;
     - QA/AQA/SDET/testing;
     - sales, product, business/system analysis;
     - mobile-only;
     - junior/intern;
     - explicit leadership (руководитель, тимлид, team/tech lead, head of);
     - incompatible core stack without JVM (PHP, Python, .NET, 1С/Битрикс,
       data science, …);
     - candidate hard blockers;
     - an explicitly mandatory unsupported spoken language in the title
       ("Japanese speaking"), via the shared language guard.
   - **CHECK_MANUALLY**, ranked:
     - Java/Kotlin/JVM backend;
     - Java full-stack and Java architect;
     - titles made only of two or more JVM stack terms without a role word
       ("Java Spring (Финтех)", "Kotlin / Spring Boot"); a single "Java" or any
       other role word (teacher, analyst, ...) does not qualify;
     - named AI/LLM engineering roles (AI Engineer, LLM Engineer, Applied AI
       Engineer, AI Developer, AI-инженер, also with a spaced or typographic
       hyphen: "AI - разработчик"). This is the secondary direction.
   - **RETAIN:** engineering titles without JVM or AI evidence, for example
     "Backend Developer (gamedev)", and Java desktop roles (secondary, not
     delivered through the HH lane). Gamedev is not treated as gambling.
   - **Language-agnostic lane (capped CHECK_MANUALLY):** a generic engineering
     title ("Разработчик", "Программист", "Software Developer", no stack named)
     from a saved search listed in `config/hh_language_agnostic_searches.yaml`
     becomes CHECK_MANUALLY, labelled "Language-agnostic search match; actual
     stack unknown". At most `HH_LANGUAGE_AGNOSTIC_REVIEW_DAILY_LIMIT` (default
     2) such cards are delivered per NZ day, from their own ledger
     (`hh_language_agnostic_review_quota`), reserved before the send and
     released on failure. Further cards that day are retained. Java, AI,
     research, Habr and LinkedIn quotas are not used. The same title from any
     other search stays RETAIN. Incompatible stacks, QA/sales/analysis titles,
     junior/lead levels, domain exclusions and candidate blockers are still
     rejected. A card matches by saved-search ID (`search_ids`, preferred) or
     by query text equal to a `queries` entry (case, whitespace and quote
     style ignored); a missing file disables the lane.
   - "Ведущий"/"Старший" are senior IC levels, not Tech Lead.
   - The saved-search query is context only, never a requirement.
   - A city is not a work-rights restriction, `hh.ru` is not a country, and
     remote status is never inferred.
   - Evaluations are POTENTIAL at most and carry no match percentage, gaps or
     requirements.
5. **Deliver.** CHECK_MANUALLY cards go to the general discovery chat (LinkedIn
   chat, falling back to the default chat), never Target Companies.
   - Each card shows the route label, salary, city, employer, direct link and
     the matched search, and states that description, remote status and
     eligibility are unconfirmed.
   - Actions: Applied, Skip, Get resume, Other profile. There is no Prepare
     button; HH is discovery-only, like Habr/Uzum.
   - The recommended resume assumes a Russian-language application.
6. **Limits.** HH uses the shared 20-item limit, the per-source minimum slot,
   backoff and retry. It is a source-level priority lane, like Habr. There is
   no HH daily quota, and the LinkedIn manual-review quota is never touched.

## Threshold isolation

The HH POTENTIAL delivery exception applies only to `hh-email` items routed by
`route_hh_vacancy`. Other sources keep the global `TELEGRAM__JOB_FEED__MIN_MATCH`
(STRONG): for example, a POTENTIAL NZ LinkedIn card stays `BELOW_MIN_MATCH`
(covered by a regression test).

## IMAP read-state fix (shared)

The client used to open the mailbox read-write and fetch `RFC822`, which marks
mail as read even with `LINKEDIN_EMAIL_MARK_AS_READ=false`.

- **Marking disabled:** the mailbox is now opened read-only (EXAMINE) and
  fetched with `BODY.PEEK[]`.
- **Marking explicitly enabled:** behaviour is unchanged (read-write, `RFC822`,
  `STORE \Seen`).
- **HH:** never marks, moves or deletes mail, whatever the setting says.

After installation, LinkedIn alert emails stay unread unless
`LINKEDIN_EMAIL_MARK_AS_READ=true`.

## HH mark-as-read (optional)

With `HH_EMAIL_MARK_AS_READ=true`, a regular `run` cycle marks HH saved-search
alerts as read. Collection itself stays read-only (EXAMINE + BODY.PEEK); marking
is a separate, explicit `UID STORE +FLAGS (\Seen)` step.

- **When it happens:** only after the cycle's vacancies are durably in the
  backlog and the HH checkpoint is saved. If parsing or the backlog write
  fails, nothing is marked.
- **Which messages:** only alerts whose every vacancy block parsed. That
  includes alerts whose vacancies were all already known. Confirmation codes,
  employer replies and other mail are never fetched as alerts, so they are
  never marked.
- **Safety:** the flag step re-checks UIDVALIDITY and refuses on a change. It
  ends with LOGOUT (no CLOSE, so nothing can be expunged) and never copies,
  moves or deletes mail.
- **Flag failures:** logged (`HH mark-as-read failed …`) and counted
  (`mark_read_failed` in the `HH email:` line). Vacancies stay queued and the
  checkpoint has already moved, so nothing is lost or re-delivered; the email
  simply stays unread.
- **Preview** never marks, whatever this setting says.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `HH_EMAIL_ENABLED` | `false` | Adds `hh-email` to `run` |
| `HH_EMAIL_FOLDER` | `HH Jobs` | Gmail label/folder (created by the user) |
| `HH_EMAIL_BOOTSTRAP_LOOKBACK_DAYS` | `2` (1–7) | First-run / new-UIDVALIDITY window |
| `HH_EMAIL_BOOTSTRAP_MESSAGE_LIMIT` | `50` (1–200) | Newest messages read in that window |
| `HH_EMAIL_BATCH_SIZE` | `100` (1–500) | Messages per cycle |
| `HH_EMAIL_MARK_AS_READ` | `false` | Mark fully processed saved-search alerts read (independent of `LINKEDIN_EMAIL_MARK_AS_READ`) |

IMAP host, account and timeouts are the existing `LINKEDIN_EMAIL_*` values. No
schema migration is needed: `pending_vacancies`, `imap_checkpoints`,
`seen_jobs` and delivery tables are reused.

## Checkpoint and bootstrap

- **Checkpoint key:** `(hh-email, account hash, folder)`. It is independent of
  LinkedIn and of every other folder, so the `INBOX` investigation values
  (UIDVALIDITY 1, UID ≈1546) are never applied to `HH Jobs`.
- **First run, or a UIDVALIDITY change:** a bounded bootstrap reads the newest
  ≤50 HH messages from the last 2 days. That covers today's alerts without
  scanning mailbox history. Deduplication against `seen_jobs` and the backlog
  prevents duplicates after a reset.
- **Later cycles:** incremental, by UID.

### Bootstrap procedure (user-run)

1. In Gmail, create the `HH Jobs` label and a filter for `from:(hh.ru OR hh.kz)`.
   Apply it to existing matching mail so today's alerts get the label.
2. Optionally keep "Skip the Inbox" off; collection never changes the mail.
3. Preview (read-only): `uv run python -m app hh-email-preview`. It shows the
   folder, mode (`bootstrap`), UIDVALIDITY and every routed vacancy.
4. Set `HH_EMAIL_ENABLED=true`, restart `run`, and check that the first cycle
   logs a line like the following, and that the expected cards arrive in the
   general chat:

   ```
   HH email: mode=bootstrap messages=… extracted=… duplicates=… new_pending=… check_manually=… backlog=…
   ```
5. To start over in a new folder, change `HH_EMAIL_FOLDER`. A new folder always
   bootstraps on its own.

## Preview and diagnostics

- `uv run python -m app hh-email-preview [--folder NAME]` reads the mailbox
  read-only. It does not write the checkpoint or backlog, does not mark seen,
  sends nothing to Telegram and makes no LLM call.
- `--eml FILE …` replays local files instead of reading the mailbox. For
  example:

  ```bash
  uv run python -m app hh-email-preview \
    --eml tests/fixtures/hh_email/hh_kz_java_kotlin.sanitized-eml …
  ```
- Each `run` cycle logs:
  - `HH email: …` with messages, rejections, parse errors, extracted,
    duplicates, new pending, prefiltered, CHECK_MANUALLY/RETAIN/SKIP, sent,
    errors, deferred (beyond the limit) and backlog;
  - per-item `DELIVERY hh-email:<id> decision=…` lines;
  - `Pending: source=hh-email …` while a backlog exists.

## Replay (sanitized fixtures of the five 2026-12-01 alerts)

30 entries, 29 unique (Экомобайл Senior Backend Developer Kotlin appeared in two
searches). Expected initial Telegram volume: **11 cards** (after the acceptance corrections).

| Decision | Vacancies |
|---|---|
| CHECK_MANUALLY: JVM backend (6) | Senior Backend Developer Kotlin (Экомобайл); Senior Java Developer (Научсофт); Middle Java Developer (MBANK); Java-разработчик (Volna.tech); Middle+/Senior Java developer (X5 Tech); Программист-разработчик Java Spring Boot (Mesh Group) |
| CHECK_MANUALLY: full-stack/architect (2) | Senior Full-stack Developer (Java / Kotlin + React) (DIS Group); System Architect (Java) (iFuture) |
| CHECK_MANUALLY: AI (3) | AI-инженер (NLP, поисковые системы) (Квазар); AI Developer / Разработчик ИИ-решений ×2, Moscow and Saint Petersburg (Бридж Групп) |
| RETAIN (2) | Backend Developer (gamedev) (MadOut Games): no JVM evidence in the title, the query is context only; Ведущий инженер-программист (Java desktop) (Пеленг): secondary direction, not listed in the domain policy |
| SKIP: domain (1) | Ведущий программист Senior Java Developer (Trading) (Уайт Бёрд / WHITEBIRD): `crypto_exchange` (exact employer aliases; no "Trading" keyword ban) |
| SKIP: QA (4) | Senior AQA Engineer (Java) (hh.kz); Тестировщик Fullstack Java; Старший инженер автоматизации тестирования (Java); QA Engineer Full Stack / Тестировщик (Java) |
| SKIP: non-engineering (4) | Product Owner / Product Manager (AI-агенты); Менеджер по продажам ×2; Middle+ Business/System Analyst (LLM) |
| SKIP: incompatible stack (6) | Python Backend / AI Engineer; Senior Data Scientist (LLM, TTS); Разработчик 1С; Вайбкодер (Битрикс24, 1С); Middle .Net Developer; PHP Backend Developer |
| SKIP: mobile (1) | Мобильный разработчик (Kotlin/Swift) |

In all, 16 are SKIP: 1 domain, 4 QA, 4 non-engineering, 6 incompatible stack and 1 mobile.

## Limitations and open questions

- **Title-only.** No description or experience is available, and closed
  vacancies are not detected. Every card is CHECK_MANUALLY and must be opened
  before applying.
- **hh.ru/hh.kz ID namespace is not verified.** Identities stay site-prefixed
  (`ru-…`, `kz-…`). A cross-site pair is merged only within one batch, when the
  ID, title and employer all match. The same vacancy alerted on both sites in
  different cycles can therefore produce two cards.
- **Saved-search metadata on later cycles.** A re-alert in a later cycle
  refreshes the snapshot with that email's searches only. Searches are merged
  within a cycle.
- **Saved-search filters are unknown.** The email does not show region or
  remote filters. A future, user-confirmed mapping from `vss` IDs to those
  filters could add context; no mapping is invented now.
- **Employer domain exclusions** match only listed employers
  (`config/discovery_policy.yaml`), as for LinkedIn cards.
- **Unknown template changes.** Blocks without an employer/location line are
  skipped and counted (`skipped_blocks`); unknown currency strings are kept
  without an ISO code.
