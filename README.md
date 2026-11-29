# Job Applier

Job Applier is a local automation service with two parallel discovery paths — LinkedIn Job Alert emails read via IMAP ("current discovery") and a configured list of Target Companies' Greenhouse boards — both evaluated with LLM extraction plus deterministic Python matching and delivered to Telegram. For LinkedIn vacancies it helps prepare an application package (cover letter + selected resume) that you submit yourself. For Target Company Greenhouse vacancies it can additionally open a real headed browser, fill known application fields and upload your resume (Stage 1 autofill), and then wait for you to review and submit manually — the app never clicks Submit itself. It tracks lifecycle state (SENT / PREPARED / APPLIED / SKIPPED / …) in SQLite; final submission on LinkedIn or any external ATS always remains a manual, human action.

## Main Features

- Continuous background mode via `uv run python -m app run`.
- LinkedIn Job Alert ingestion from mailbox labels/folders through IMAP ("current discovery").
- Structured vacancy parsing from email HTML with safe fallbacks.
- Optional generic Greenhouse collector (`collect-greenhouse`, `GREENHOUSE_BOARDS`) delivered through the same LinkedIn/current-discovery Telegram destination.
- Optional [Uzum public-page discovery](docs/uzum-discovery.md), default off (`UZUM_DISCOVERY_ENABLED=false`), using shared analysis/delivery and manual applications only.
- Target Companies discovery from `config/target_companies.yaml`: a dedicated Greenhouse watcher, plus standalone Lever/Ashby/SmartRecruiters watchers that exist but are **not yet wired into `run` or Telegram**. Workday is not implemented.
- Hybrid evaluation for every source: LLM extracts structured facts; a deterministic matcher makes the final `STRONG_MATCH` / `POTENTIAL_MATCH` / `IGNORE` decision. Target Companies additionally get a deterministic seniority/feasibility pass and an `APPLY_NOW` / `CHECK_MANUALLY` / `SKIP` application recommendation.
- Two separate Telegram destinations: LinkedIn/current-discovery chat and a dedicated Target Companies chat (`TELEGRAM__TARGET_COMPANIES_CHAT_ID`) with no silent fallback between them.
- LinkedIn cards: `Skip` / `Prepare` (cover letter + resume package, delivered back to Telegram) / `Applied` / `Open LinkedIn`.
- Target Company Greenhouse cards: `Prepare application`, which runs Stage 1 Greenhouse autofill in a real headed Chromium browser — deterministic identity/eligibility/professional fields plus resume upload and, when possible, a generated cover letter — then leaves the browser open for you to review and submit yourself.
- A diagnostic-only CLI, `autofill SOURCE EXTERNAL_ID`, runs the same Stage 1 autofill directly, bypassing recommendation/lifecycle gating.
- Telegram resume caching by reusable `file_id` (first upload, then reuse).
- SQLite state tracking for deliveries, application lifecycle, and operational offsets.
- Debug commands for visibility and safe local state correction.

## Architecture

```mermaid
flowchart LR
    subgraph LinkedIn current discovery
        A[LinkedIn Job Alerts] --> B[Gmail Label / IMAP Mailbox]
        B --> C[IMAP Collector]
        C --> D[Email Parser]
        D --> E[Title Filter]
    end
    subgraph Target Companies discovery
        TC[config/target_companies.yaml] --> TW[Greenhouse Watcher]
    end
    E --> F[LLM Extraction]
    TW --> F
    F --> G[Deterministic Matcher]
    G --> RC[Seniority / Feasibility / Recommendation]
    G --> H[SQLite State]
    G --> I1[Telegram: LinkedIn chat]
    RC --> I2[Telegram: Target Companies chat]
    I1 --> J[Prepare Action]
    J --> K[Cover Letter + Resume Package]
    K --> I1
    K --> H
    I2 --> P[Prepare application Action]
    P --> PA[PrepareApplicationService]
    PA --> AF[AutofillService: headed Chromium, Greenhouse]
    AF --> I2
```

The LLM is used to extract structured vacancy information and to write cover letters on both paths (LinkedIn `PreparationService`, and Target Company Greenhouse autofill via `AutofillCoverLetterProvider`); it may also draft optional answers for unknown Greenhouse custom questions, always flagged for review. Final scoring, matching, recommendation, and known-field mapping/classification are made by deterministic Python logic — the known-field mapper is deterministic, but not every value an autofill run places into the form is, since cover letters and generated custom-question answers come from the LLM. The LLM never decides whether or what to submit, and nothing in either path clicks Submit.

## End-to-End Workflow

### LinkedIn / current discovery

1. LinkedIn sends job alert emails.
2. Job Applier reads the configured IMAP folder/label.
3. Vacancy cards are parsed and normalized.
4. The evaluator computes `STRONG_MATCH`, `POTENTIAL_MATCH`, or `IGNORE`.
5. Relevant cards are sent to the LinkedIn Telegram chat.
6. You can mark cards as `Skip`, `Prepare`, or later `Applied`.
7. On `Prepare`, Job Applier generates the cover letter, picks a resume, sends the package to Telegram, and updates status to `PREPARED`.
8. Final application submission remains manual. `Applied` is a button you press yourself after you submit — the app does not detect or verify a real LinkedIn/ATS submission.

### Target Companies (Greenhouse)

1. The Greenhouse watcher fetches vacancies for each Greenhouse company listed in `config/target_companies.yaml`.
2. The same LLM extraction + deterministic matcher runs, plus a seniority/feasibility pass, producing `APPLY_NOW`, `CHECK_MANUALLY`, or `SKIP`.
3. Eligible cards are sent to the separate Target Companies Telegram chat.
4. Tapping **Prepare application** calls `PrepareApplicationService` (blocks vacancies already `APPLIED`; blocks `SKIP`; requires an explicit tap for `CHECK_MANUALLY`), which calls `AutofillService`.
5. `AutofillService` opens the Greenhouse application URL in a real headed Chromium window, fills the fields it can answer deterministically from your structured Candidate Profile, uploads your resume, and — when an LLM client is configured — fills a generated cover letter and, for eligible unknown professional questions, a short generated answer (always marked `generated` and flagged for manual review, never auto-submittable). Sensitive/demographic fields (gender, ethnicity, disability, veteran status, etc.) are left unfilled by default; a required Gender question specifically always gets a non-disclosure option and never reads `sensitive.gender`, even with no explicit configuration, while an optional Gender question is always left untouched. Required questions that remain unresolved (no deterministic fact, not LLM-eligible, or generation failed) are reported for manual completion, not guessed.
6. A completion message with a **Done reviewing** button is sent to Telegram once filling finishes; the browser stays open until you tap it (or the process shuts down). Tapping it only closes that specific browser session — it never submits the form and never changes application status.
7. You review the filled form yourself and click Submit in the browser if you want to apply. Job Applier does not verify with the ATS that a submission actually went through.
8. There is no automatic `Applied` for this path yet; tap the Telegram card's `✅ Applied` action once you have actually submitted — it updates both the canonical `application_history` lifecycle and the Telegram delivery status. `telegram-reset` is a debug tool that only rewrites `telegram_deliveries` (Telegram card UI status); it does not touch `application_history`, so it is not equivalent to tapping `✅ Applied`.

## Requirements

- Windows, macOS, or Linux.
- Python 3.13+.
- [uv](https://docs.astral.sh/uv/) for dependency and command execution.
- IMAP mailbox access for LinkedIn alerts (Gmail supported).
- OpenAI-compatible LLM endpoint.
- Telegram bot and private chat.
- Playwright Chromium (`uv run playwright install chromium`), only needed for Greenhouse Stage 1 autofill (`autofill` command / Target Companies "Prepare application").

## Quick Start

1. Clone repository.
2. Create environment file:

```powershell
copy .env.example .env
```

3. Install dependencies:

```powershell
& "C:\Users\<USER>\.local\bin\uv.exe" sync
```

or if `uv` is in `PATH`:

```powershell
uv sync
```

4. Run tests:

```powershell
& "C:\Users\<USER>\.local\bin\uv.exe" run pytest
```

or:

```powershell
uv run pytest
```

5. Start background service:

```powershell
& "C:\Users\<USER>\.local\bin\uv.exe" run python -m app run
```

or:

```powershell
uv run python -m app run
```

Never commit real secrets in `.env`.

## Configuration Reference

| Variable | Required For | Example | Description | Secret |
|---|---|---|---|---|
| `LLM_API_URL` | All LLM-based analysis | `https://api.openai.com/v1` | Base URL for OpenAI-compatible API | No |
| `LLM_API_KEY` | All LLM-based analysis | `sk-***` | API key for LLM provider | Yes |
| `LLM_MODEL` | All LLM-based analysis | `gpt-4o-mini` | Model identifier for extraction and cover letter generation | No |
| `HH_USER_AGENT` | `collect-hh` | `job-applier/0.1 contact@example.com` | User-Agent for HH API requests | No |
| `LINKEDIN_EMAIL_IMAP_HOST` | LinkedIn email collection | `imap.gmail.com` | IMAP host | No |
| `LINKEDIN_EMAIL_IMAP_PORT` | LinkedIn email collection | `993` | IMAP port | No |
| `LINKEDIN_EMAIL_USERNAME` | LinkedIn email collection | `you@example.com` | IMAP login username/email | Potentially |
| `LINKEDIN_EMAIL_PASSWORD` | LinkedIn email collection | `xxxx xxxx xxxx xxxx` | IMAP password (for Gmail use app password, not account password) | Yes |
| `LINKEDIN_EMAIL_FOLDER` | LinkedIn email collection | `LinkedIn Jobs` | IMAP mailbox/label name | No |
| `LINKEDIN_EMAIL_SEARCH_DAYS` | LinkedIn email collection | `7` | Lookback window in days | No |
| `LINKEDIN_EMAIL_MARK_AS_READ` | LinkedIn email collection | `false` | Mark processed emails as read | No |
| `TELEGRAM_BOT_TOKEN` | Telegram integration | `123456:ABC...` | Shared Bot API token from BotFather | Yes |
| `TELEGRAM__CHAT_ID` | Telegram integration | `123456789` | Legacy LinkedIn/discovery chat ID; fallback for `TELEGRAM__LINKEDIN_CHAT_ID` (the flat form `TELEGRAM_CHAT_ID`, without the nested-settings `__` delimiter, is not a `Settings` key) | Potentially |
| `TELEGRAM__LINKEDIN_CHAT_ID` | Telegram LinkedIn flow | `123456789` | Chat ID for LinkedIn/current discovery messages | Potentially |
| `TELEGRAM__TARGET_COMPANIES_CHAT_ID` | Telegram Target Companies flow | `987654321` | Chat ID for Target Companies messages; no silent fallback to LinkedIn | Potentially |
| `RESUMES_DIR` | Preparation pipeline | `resumes` | Directory with local resume PDFs | No |
| `RESUME_PROFILES_PATH` | Resume variant selection | `resume_profiles.yaml` | Path to the four-variant resume config, shared by LinkedIn preparation, Target Company ATS autofill, and the diagnostic `autofill` CLI | No |
| `CANDIDATE_PREFERRED_LANGUAGE` | Cover letter generation | `en` | Preferred language when vacancy language is ambiguous | No |
| `CANDIDATE_GRAMMATICAL_GENDER` | RU cover letter grammar | `neutral` | Gender setting used for language checks | No |
| `PIPELINE_INTERVAL_SECONDS` | `run` service | `300` | Main collection/send cycle interval | No |
| `TELEGRAM_POLL_INTERVAL_SECONDS` | `run` service | `2` | Callback polling interval | No |
| `LINKEDIN_EMAIL_IMAP_USERNAME` | Documentation compatibility | `you@example.com` | Legacy name used in old notes; actual variable is `LINKEDIN_EMAIL_USERNAME` | Potentially |
| `LINKEDIN_EMAIL_IMAP_PASSWORD` | Documentation compatibility | `xxxx xxxx xxxx xxxx` | Legacy name used in old notes; actual variable is `LINKEDIN_EMAIL_PASSWORD` | Yes |

## Gmail and LinkedIn Job Alerts Setup

### Gmail (IMAP + label routing)

1. Enable Google 2-Step Verification.
2. Create a Google App Password.
3. In Gmail, create a filter for LinkedIn Job Alert emails.
4. Apply label `LinkedIn Jobs`.
5. Set in `.env`: `LINKEDIN_EMAIL_FOLDER=LinkedIn Jobs`
6. Verify mailbox names:

```bash
uv run python -m app list-imap-folders
```

7. Preview parsed vacancies:

```bash
uv run python -m app preview-linkedin-email
```

Gmail labels are exposed as IMAP mailboxes.

### LinkedIn Job Alerts

1. Confirm the desired notification email in LinkedIn settings.
2. Create several Job Alerts (daily frequency recommended).
3. Configure relevant regions and remote filters.
4. Wait for first alert emails to arrive in Gmail label/folder.

Suggested alert queries:

- Java Backend
- Java Spring Boot
- Kotlin Backend
- JVM Backend
- Java Kafka

This project reads LinkedIn alert emails only; it does not scrape LinkedIn pages and does not log into LinkedIn.

## Telegram Bot Setup

1. Open [@BotFather](https://t.me/BotFather).
2. Run `/newbot` and create bot.
3. Put token into `TELEGRAM__BOT_TOKEN`.
4. Send at least one message to your bot from your private account.
5. Resolve chat ID:

```bash
uv run python -m app telegram-chat-id
```

6. Put the LinkedIn/discovery chat ID into `TELEGRAM__LINKEDIN_CHAT_ID` (or keep using legacy `TELEGRAM__CHAT_ID`).
7. For Target Companies messages, put a chat ID into `TELEGRAM__TARGET_COMPANIES_CHAT_ID`. Do not omit it and expect LinkedIn channel fallback — the code raises a config error instead. It does not require this chat id to differ from the LinkedIn one, but using the same chat mixes both card types together.
8. Dry run card generation:

```bash
uv run python -m app send-linkedin-telegram --dry-run --limit 3
```

9. Real send:

```bash
uv run python -m app send-linkedin-telegram --limit 3
```

Buttons and statuses:

- `❌ Skip` -> `SKIPPED`
- `Подготовить отклик` / prepare action -> `PREPARE_REQUESTED`
- prepared package sent -> `PREPARED`
- `✅ Applied` -> `APPLIED`
- `🔗 Open LinkedIn` opens job page, does not change status

## Resume Setup

The registry now supports Java, fintech and AI profiles for international, NZ
and Russian-language applications. See [current configuration, nine-profile
example and standalone Telegram Get resume](docs/resume-registry-and-retrieval.md)
for migration and selection rules; Russian AI is optional. The compatibility
details below describe the original four profiles, whose IDs and directories
remain unchanged:

| Key | Expected file | Resume title |
| --- | --- | --- |
| `java_backend` | `resumes/java_backend/FirstName_LastName_Resume.pdf` | Java Backend Engineer |
| `ai_backend` | `resumes/ai_backend/FirstName_LastName_Resume.pdf` | Software Engineer \| AI Automation & LLM Integration |
| `java_backend_nz` | `resumes/java_backend_nz/FirstName_LastName_Resume.pdf` | Java Backend Engineer (New Zealand) |
| `ai_backend_nz` | `resumes/ai_backend_nz/FirstName_LastName_Resume.pdf` | Software Engineer \| Backend & AI Integration (New Zealand) |

`FirstName_LastName_Resume.pdf` is a placeholder; the committed config never
contains a real name. The basename of the `pdf` path is the exact filename
employers see on upload, so all four profiles use the **same** basename in
**separate** directories. There is no separate upload-filename setting.
Relative `pdf` paths resolve against the config file's location.

**Private migration (manual, nothing is moved by the code):**

1. Create the four profile directories if needed. Copy (never move) each original PDF into its profile
   directory under the actual-name basename; do not overwrite existing files.
   Run `shasum -a 256` on every SOURCE original and its DESTINATION copy and
   confirm each pair matches (byte-for-byte); originals stay untouched.
2. Keep the originals until you have verified the copies.
3. Copy `resume_profiles.yaml` to the git-ignored `resume_profiles.local.yaml`,
   set each `pdf` to the same actual-name basename, and point
   `RESUME_PROFILES_PATH` at that file, e.g.
   `RESUME_PROFILES_PATH=resume_profiles.local.yaml AUTO_SUBMIT_ENABLED=false uv run python -m app run`.
   If the local config already exists, preserve it and update only its four
   `pdf` paths instead of overwriting the file.

`resumes/**/*.pdf` and `resume_profiles.local.yaml` are git-ignored. If an
upload write fails, the autofill does not trust a same-named file already
shown on the page; it reports the resume as unconfirmed for manual handling.

Each profile entry has an `id`, a short `description`, and a relative `pdf`
path. The four keys above are relied on by code (`app.resume_policy`); do not
rename or remove one without updating the policy's canonical variant ids.

The variant is chosen deterministically by `app.resume_policy.decide_resume_variant`
from two independent dimensions — never by a second LLM call:

- **AI dimension** — `ai_backend*` is selected only when the role involves
  *substantial, hands-on* AI/LLM integration or automation work. Matching is
  whole-token (e.g. `llm` never matches inside an unrelated word like
  "fulfillment") and sentence-scoped: a marker from the reliable extracted
  role type/responsibilities/mandatory skills is sufficient on its own, but a
  marker found only in raw title/description text (ATS autofill, which never
  runs LLM extraction) additionally requires a hands-on engineering verb
  (build/develop/implement/integrate/...) in that same sentence — so "We are
  an LLM-powered company. You will maintain Java APIs." never qualifies. Any
  marker is also discarded when its sentence contains a nice-to-have/optional
  qualifier, an AI coding-assistant mention (Copilot etc.), or a negation. A
  casual employer AI mention, an optional/nice-to-have AI skill, or a broad
  model-training/ML/data-science keyword alone never forces the AI variant on
  its own.
- **New Zealand dimension** — `*_nz` is selected only when the vacancy's own
  structured location positively and unambiguously names New Zealand (by
  country label `New Zealand`/`NZ` or a city such as
  Auckland/Wellington/Christchurch/Dunedin/Queenstown/Tauranga). An
  employer-office mention or "worldwide remote" marketing elsewhere in the
  vacancy text is never used — only the structured location. **If the
  structured location is missing or empty, the general (non-NZ) variant is
  always used, with the existing uncertainty warning — even if the
  vacancy's description or extracted `location_restrictions` text mentions
  New Zealand explicitly** (e.g. "must reside in New Zealand"), **or mentions
  it alongside another country** (e.g. "must reside in Australia and
  employer has offices in New Zealand", "must reside in New Zealand or
  Australia"). That free-form text is never parsed for this decision: fuzzy
  inference over extracted/free-form restriction text cannot safely affirm
  the position's actual country. **Conservative fallback (non-NZ + an
  explicit warning, never a guess) applies to:** a missing or unparsable
  location; a bare "Remote" with no geography at all; a
  conflicting/multiple-country location (e.g. "New Zealand or Australia",
  "NZ - Australia"); New Zealand named alongside a broader
  remote/worldwide scope with no explicit "only" restriction (e.g. "Remote
  Worldwide (New Zealand)", "New Zealand or Remote Worldwide" — contrast
  with "Remote (New Zealand only)", which *does* qualify); and a city name
  that is not unique to New Zealand on its own, with no confirming country
  (e.g. "Hamilton" alone — "Hamilton, New Zealand" still confirms). An
  explicitly negated mention ("Not New Zealand") or a location that plainly
  names a different country with no New Zealand mention at all resolves to
  the non-NZ variant too, but **without** a warning — the signal is
  unambiguous, so there is nothing to ask a human to verify.

**Persistence:** the LinkedIn path persists its chosen variant the same way
it always persisted `recommended_resume` — in the existing prepare-cache
row's serialized evaluation (`VacancyEvaluation.resume_variant`), so a cached
vacancy's package consistently reuses the same decision. The ATS (Target
Company) autofill path does not write the chosen variant into
`application_history` or any other table; it is deterministically
*recomputed* on every Prepare run from the vacancy's own title/location/
description (see `AutofillResult.resume_variant`/`resume_file` for what was
actually used on that run, visible in logs, the CLI summary, and the
Telegram Prepare result). The one limitation this implies: if
`resume_profiles.yaml` changes between two Prepare runs for the same
vacancy, a later run can select a different file for the same variant id.
This was judged acceptable rather than adding a new persistence subsystem,
since the existing `AutofillResult` fields already make the actual per-run
choice visible for review before Submit.

This same policy and the same `resume_profiles.yaml` (via
`Settings.resume_profiles_path`, which also sets `RESUME_PROFILES_PATH`) feed
both the LinkedIn preparation path and the ATS (Target Company) autofill
path, plus the diagnostic `autofill` CLI — there is one shared decision, not
duplicated per path.

**Migration from the old two-profile config:** the previous `java`/`java_ai`
profile ids and `resumes/java-backend.pdf` / `resumes/java-backend-ai.pdf`
filenames are still accepted as legacy aliases wherever a profile id is
looked up, bidirectionally — looking up the old id (`java`, `java_ai`)
resolves to the new canonical profile (`java_backend`, `ai_backend`) if one
is configured, and looking up the new canonical id also finds a
still-legacy-labeled profile if that's what `resume_profiles.yaml` still
has — so an old persisted `recommended_resume` value, and a cached
evaluation with no `resume_variant` at all (pre-migration shape), both keep
resolving to the same role rather than silently defaulting to
`java_backend`. `resume_profiles.yaml` itself should still be migrated to the
four new keys/filenames above when convenient; the loader does not
synthesize the two newer `*_nz` entries for you.

**Overriding the autofill variant:** the diagnostic ATS command supports
`--resume-variant`, which bypasses the policy and forces one of the four ids:

```bash
uv run python -m app autofill target_company:greenhouse:agoda 12345 --resume-variant ai_backend_nz
```

The override is validated against the same four ids and goes through the
same strict PDF validation below; an unknown value is rejected before a
browser opens.

**Strict PDF validation, never a silent substitution:** every configured
profile PDF is parsed with `pypdf` (`app.pdf_validation`, no
`Path.is_file()`/extension check and no substring-only header/marker scan) —
rejecting a missing file, an empty/truncated/unparsable file, an
encrypted/password-protected PDF, a zero-page PDF, and plain text merely
named `.pdf`. If the variant selected for a vacancy has no configured
profile, or its PDF fails this check, Stage 1 autofill fails that Prepare
run visibly (`RESUME_RESOLUTION_FAILED`, before any browser opens, with the
selected variant and filename still reported) and the LinkedIn preparation
itself stops with an actionable error — neither path ever reports a
PREPARED/READY_FOR_REVIEW result with no resume attached, or substitutes the
default profile, another variant, or the legacy Candidate Profile
`default_resume`.

Notes:

- Resume files stay local.
- PDFs may include personal data and should be ignored by git.
- Keep optional placeholder file: `resumes/.gitkeep`.
- Telegram upload caching:
  - the PDF path comes from the same configured `resume_profiles.yaml` mapping used everywhere else above — never a guessed `resumes_dir/<variant>.pdf` filename, and never the legacy Candidate Profile `default_resume`; a variant with no configured path fails closed with no cached or uploaded file sent;
  - the same strict PDF validation described above runs before any cached `file_id` is used — an invalid/missing PDF fails closed instead of silently reusing a stale cache entry;
  - first send uploads local PDF and stores Telegram `file_id`;
  - next sends reuse `file_id` without uploading bytes;
  - if local PDF changes (mtime/size), cache is invalidated and file uploads again.
- This resume cache is about Telegram delivery from `resume_profiles.yaml` (LinkedIn package flow / `send-linkedin-telegram`); it does not touch any ATS. Final submission on LinkedIn or an external ATS always stays manual — Greenhouse/Lever/Ashby Stage 1 autofill now also resolves and uploads one of the four `resume_profiles.yaml` variants (via the same policy above) directly into the application form; only the final Submit click remains manual there.

### Short supervised verification plan

A minimal manual check after changing `resume_profiles.yaml` or the policy:

1. A Java/Kotlin/Spring vacancy with no AI evidence and a non-NZ location ->
   expect `java_backend` selected end to end (LinkedIn package and/or ATS
   autofill), with the correct PDF attached/uploaded.
2. A vacancy with substantial, hands-on AI/LLM responsibilities -> expect
   `ai_backend` (or `ai_backend_nz` if also located in New Zealand).
3. A New Zealand-located vacancy (e.g. Auckland/Wellington) on each of the
   three supported ATS (Greenhouse, Lever, Ashby) -> expect the `*_nz`
   variant uploaded and confirmed attached at the end of Prepare; a
   deliberately broken/missing PDF for that variant must fail visibly
   before the browser opens, never fall back silently.

## Target Companies (Greenhouse) Setup

1. List companies to watch in `config/target_companies.yaml` (Greenhouse-backed entries are watched today; `lever` / `ashby` / `smartrecruiters` / `custom` / `manual` entries are recognized by the config loader but have no watcher wired into `run` yet, except standalone Lever/Ashby/SmartRecruiters watcher modules that are not called from `run` or Telegram).
2. Set `TELEGRAM__TARGET_COMPANIES_CHAT_ID`; there is no fallback to the LinkedIn chat if it is unset. The code does not require this chat id to differ from the LinkedIn one, but using the same chat mixes both card types together.
3. Inspect discovery/analysis offline before enabling delivery:

```bash
uv run python -m app collect-target-companies-greenhouse --show-vacancies --limit 5
uv run python -m app analyze-target-companies-greenhouse --company Agoda
```

4. `run` delivers Target Companies cards automatically once `TELEGRAM__TARGET_COMPANIES_CHAT_ID` is set.

## Candidate Profile for Autofill

Greenhouse Stage 1's known-field mapper reads a separate, structured YAML profile, not `candidate_profile.md`, `profiles/`, `resume_profiles.yaml`, or `config/candidate_constraints.yaml` (those remain inputs to LLM matching and resume selection). The one exception is cover-letter generation: `AutofillCoverLetterProvider` reuses the shared LLM cover-letter generator and, when present, also loads `candidate_profile.md` as extra generation context alongside the structured YAML profile.

- `candidate_profile.example.yaml` — tracked in Git, synthetic/fake values, defines the schema. At runtime, only its non-factual `application_files` technical defaults (legacy `default_resume` / `cover_letter_strategy`, kept for schema compatibility) may be used. Its candidate facts are never inherited.
- `candidate_profile.local.yaml` — gitignored, the sole source of structured candidate facts. Required: missing/disabled local configuration or missing mandatory identity fails safely before browser startup. Missing optional facts stay unknown/manual. Never read or committed by coding agents.

An existing partial local profile may now leave additional questions manual.
Add only verified facts locally; do not copy synthetic identity or eligibility
values merely to resolve a missing field. Explicit local values remain
authoritative, including `false`, zero, empty lists and nullable `null`.
Established model-level application policy defaults remain unchanged. Actual
resume selection still uses the separate four variants in `resume_profiles.yaml`.

Sensitive/demographic fields (gender, ethnicity, disability, veteran status, etc.) are left unfilled by default. Gender specifically is never filled from `sensitive.gender`: a required Gender question always gets a non-disclosure option, and an optional Gender question is always left untouched, regardless of what the profile contains. Work authorization is per-country and explicit; a location alone never implies authorization or citizenship.

## Running the Background Service

Start:

```bash
uv run python -m app run
```

The service:

- runs collection + analysis on `PIPELINE_INTERVAL_SECONDS`;
- polls Telegram callbacks on `TELEGRAM_POLL_INTERVAL_SECONDS`;
- processes `PREPARE_REQUESTED` items automatically;
- exits cleanly on `Ctrl+C`;
- prevents duplicate instances with `data/job_applier.lock`.

Example logs:

- `[09:10] LinkedIn: 3 new vacancies`
- `[09:10] Telegram: 2 cards sent`
- `[09:11] Prepare request received`
- `[09:11] Application generated`
- `[09:11] Resume sent`

## Manual Commands

See detailed table in [`docs/COMMANDS.md`](docs/COMMANDS.md).

Primary commands:

- `review`
- `collect-hh` (HH collection stays CLI-only; not part of `run`)
- `collect-linkedin-email`
- `collect-greenhouse` (generic Greenhouse collector, separate from Target Companies)
- `collect-target-companies-greenhouse`
- `analyze-target-companies-greenhouse`
- `preview-linkedin-email`
- `list-imap-folders`
- `send-linkedin-telegram`
- `telegram-chat-id`
- `poll-telegram-actions`
- `prepare-telegram-applications`
- `autofill SOURCE EXTERNAL_ID` (diagnostic-only Stage 1 Greenhouse autofill; ungated, headed Chromium, terminal Enter/Ctrl+C to close)
- `telegram-cache-resumes`
- `telegram-resume-cache`
- `telegram-clear-resume-cache`
- `telegram-debug`
- `telegram-reset`
- `telegram-delete-delivery`
- `application-history`
- `application-stats`
- `application-outcome SOURCE ID` (read timeline; explicit updates record outcomes)
- `run`

## Quick Command Reference

For daily practical usage, see [`docs/CHEATSHEET.md`](docs/CHEATSHEET.md).

Use [`docs/COMMANDS.md`](docs/COMMANDS.md) as the complete technical reference.

## Status Lifecycle

`application_history` is the single canonical lifecycle table, keyed by `(source, external_id)`, shared by both LinkedIn and Target Companies vacancies.

Primary LinkedIn path:

`SENT` -> `PREPARE_REQUESTED` -> `PREPARED` -> `APPLIED`

Alternative states:

- `SKIPPED`
- `FAILED`
- `PREPARATION_FAILED`

For Target Company Greenhouse vacancies, `PREPARE_REQUESTED`/`PREPARED` in this table refer to the LinkedIn-style package flow and are not produced by the Greenhouse "Prepare application" autofill path — running Stage 1 autofill and completing the browser review does not by itself write any lifecycle row. `APPLIED` is always a manual user action, normally the Telegram `✅ Applied` button (`app.cli`'s callback handler writes both `application_history` and `telegram_deliveries` together), never inferred from a successful autofill/read-back or from clicking Submit in the browser; the app never queries the ATS to confirm a submission actually happened. The `telegram-reset` CLI command only calls `TelegramDeliveryStorage.set_status`, which updates `telegram_deliveries` alone — it does not write `application_history` and so does not achieve the same lifecycle effect as the `✅ Applied` button. `PrepareApplicationService` reads `APPLIED` back as a hard gate: once a `(source, external_id)` is `APPLIED`, Prepare/autofill for it is blocked for every recommendation and intent (the diagnostic CLI `autofill` command is the only ungated path).

See transition details in [`docs/COMMANDS.md`](docs/COMMANDS.md).

Resume cache commands:

```bash
uv run python -m app telegram-cache-resumes
uv run python -m app telegram-resume-cache
uv run python -m app telegram-clear-resume-cache java_backend
```

Application history commands:

```bash
uv run python -m app application-history
uv run python -m app application-history --status APPLIED
uv run python -m app application-stats --days 30
uv run python -m app application-stats --all-time --group-by employer
uv run python -m app application-history --days 7 --date-field applied_at
```

Both reports support 1/7/30-day and all-time periods, source/employer filters,
`--db-path` and `--json`, without creating or migrating a database. Applied marks
are not verified submissions; recommended/prepared resumes are not proof of the
submitted file. See [definitions, cohorts and data limits](docs/application-reporting.md).

Applied cards now offer Outcome → response/interview/offer updates, with optional
submitted-resume and method confirmation. Partial autofill followed by manual
completion is Prepare-assisted; method remains unknown until confirmed. See
[workflow, cohort rates, Prepare coverage and rollback](docs/application-outcomes.md).

## Troubleshooting

Common operational issues and fixes are in [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).

## Security and Privacy

Security and privacy practices are documented in [`docs/SECURITY.md`](docs/SECURITY.md).

## Known Limitations

- LinkedIn alert emails may include incomplete vacancy descriptions.
- Location eligibility often requires manual verification.
- Final application submission is always manual; the app never clicks Submit and never verifies a submission against the ATS.
- Greenhouse Stage 1 autofill fills fields it can answer deterministically from the structured Candidate Profile, plus resume upload and, when an LLM client is configured, a generated cover letter and short generated answers for eligible unknown professional questions (always marked `generated` and flagged for manual review, never auto-submittable); required questions that remain unresolved (no deterministic fact, not LLM-eligible, or generation failed) are reported for manual completion, not guessed.
- Only Greenhouse has an autofill adapter. Lever/Ashby/SmartRecruiters/Workday/custom/manual Target Companies are discovered or configured at most; there is no autofill for them.
- Lever/Ashby/SmartRecruiters standalone watcher modules exist but are not wired into `run` or Telegram.
- If the Telegram "ready" notification for a Target Company autofill run fails to send (for example a transient network error), the headed browser stays open and the review session stays registered, but the "Done reviewing" button/message never reaches you and there is no automatic retry. Closing that browser window yourself does not release the session — nothing calls `registry.mark_done` for it — so the worker stays blocked until you restart the process (its best-effort shutdown cleanup releases any still-open sessions).
- External ATS forms and flows vary by company.
- LLM extraction can vary slightly across similar inputs.
- HH job-seeker API access was discontinued December 15, 2025, per the candidate's current registration-form evidence. HH is outside `run`; old registration plans are superseded. See [current access status](docs/hh-access-status.md).
- Auto-submit is not implemented anywhere in the app.
- Service targets a single configured private Telegram chat per destination (LinkedIn and Target Companies).

## Development and Tests

- Run tests: `uv run pytest`
- Format: `uv run ruff format .`
- Lint: `uv run ruff check .`

Coverage focuses on behavior-level scenarios: parser robustness, deterministic matching, Telegram actions, preparation workflow, scheduler/loop behavior, and failure recovery.

## Project Structure

```text
app/
  collectors/          # LinkedIn email, generic Greenhouse
  company_watch/        # Target Companies config, watchers, prefilter, feasibility, recommendation
  application/
    autofill/            # Stage 1 Greenhouse autofill: browser, adapter, classifier, service, CLI
    prepare_application.py
  storage/
  telegram/
  cli.py
docs/
  ARCHITECTURE.md
  COMMANDS.md
  TROUBLESHOOTING.md
  SECURITY.md
  autofill_smoke.md    # manual live-smoke runbook for Greenhouse autofill
profiles/
prompts/
tests/
data/
candidate_profile.example.yaml   # autofill profile schema (fake data, tracked)
candidate_profile.local.yaml     # autofill profile real overlay (gitignored, not read by agents)
```

## Roadmap

- Wire Lever/Ashby/SmartRecruiters watchers into `run`/Telegram; add Workday if requested.
- Additional ATS autofill adapters beyond Greenhouse.
- Safe auto-submit policy computation for fully-resolved forms (not implemented yet); actually submitting on that policy is a separate, further step gated behind an explicit opt-in.
- Improved location/work-authorization reasoning.
- More customizable ranking and notification policies.
- Better multi-chat Telegram support and role-based controls.
- Optional web UI for operational visibility.

See `PLAN.md` for the detailed, task-level work queue.
