# Standalone cover letter generation (2026-12-02)

Every delivered vacancy card (LinkedIn, HH, Habr, Uzum, Target Companies) has a
`✉️ Cover letter` button next to `📎 Get resume` and `Other profile`.

It is independent of ATS Prepare and needs no adapter. It generates only on an
explicit user action: there are no LLM calls during discovery, and nothing is
submitted.

## Reused

- `generate_cover_letter_text`, `prompts/create_cover_letter.md` and the
  shared validator in `LLMClient.create_cover_letter`. The validator enforces:
  - around seven years of experience;
  - no invented skills or seniority claims;
  - at most four technologies;
  - word limits;
  - Russian gender forms;
  - neutral wording for PARTIAL/MINIMAL vacancies.
- Candidate profile (`load_candidate_profile_context`), the NZ relocation block
  and the resume registry.
- Profile tokens and the paging pattern from resume retrieval.
- Stored vacancy data only: prepare cache (title, employer, location,
  description, evaluation), delivery history, and the Target Company analysis
  cache. Vacancy pages are never fetched.
- Callback authorization (allowed chat and sender, delivered identity only) and
  the existing `telegram_state` key/value table. No new tables.

The only shared change is an optional `required_language` input. It is passed
to the prompt and used by the validator; Prepare does not set it and keeps its
behaviour.

## Interaction

1. **Complete description** (for example Habr/Uzum): the cover letter is
   generated immediately with the recommended profile.
2. **PARTIAL / title-only** (LinkedIn email, HH): the bot offers two choices.
   - `📝 Вставить описание`: a force-reply prompt. The user replies with the
     full vacancy text; the reply is linked to that vacancy through the prompt's
     message ID.
     - The bot confirms ("получено, N символов") and shows
       `✉️ Сгенерировать` / `✖️ Отмена`.
     - Telegram splits pastes over 4096 characters into several messages, and
       only the first is a reply. Follow-up plain messages from the same
       sender within 10 minutes are appended ("Добавлена часть k: всего N
       символов").
     - Input is capped at 20,000 characters, with a notice when truncated.
     - Nothing is generated until `✉️ Сгенерировать` is pressed.
       `✖️ Отмена` discards the unfinished input and keeps the previous
       description.
   - `✉️ Сгенерировать без описания`: the letter uses only the title, employer
     and location. The answer is marked with a notice that the description is
     missing. The letter itself stays neutral and invents no requirements.
3. **Result:** an HTML message whose letter sits in a `<pre>` block, so
   Telegram shows a copy button. Buttons under it:
   - `🔁 Ещё вариант` (regenerate);
   - `English` / `Русский` (switch language);
   - `Другой профиль` (choose another profile);
   - `📝 Вставить описание` while the description is missing, or
     `📝 Заменить описание` after one was pasted. A new paste replaces the old
     description only when `✉️ Сгенерировать` is pressed; cancelling keeps the
     old one.

**Language default:**
- the detected language of the description;
- Russian for HH title-only cards;
- otherwise the detected language of the title and employer.

An explicit language choice is remembered for that vacancy.

**Resume profile:**
- the profile from the vacancy's Prepare record if one exists, otherwise the
  evaluation's recommended variant, otherwise a manual choice;
- a profile that is not configured, or a recommendation that needs manual
  review, opens the profile menu instead of generating;
- a PDF is not required, because only the profile ID is used.

Generation runs on a background thread, one request per vacancy at a time, so
the Telegram poller is not blocked. Provider errors are never shown in
Telegram; the user gets a retry button instead.

## Limitations

- Cards sent before installation have no new button until they are re-rendered,
  for example by an Undo or status change.
- Target Company cards have no stored description, so they use the
  paste-or-title-only flow.
- A pasted description is kept in `telegram_state` for that vacancy and reused
  on regeneration. It is treated as untrusted data: the prompt forbids
  following instructions inside it, and the validator still blocks invented
  experience, titles and skills.
- While a description input is open, any plain text from the authorized sender
  within 10 minutes is appended. Press `✖️ Отмена` or `✉️ Сгенерировать`
  before typing anything else.
- One open description input per chat: starting a new one for another vacancy
  replaces the unfinished one.
- Repeated presses while a letter is being generated are ignored ("Письмо уже
  генерируется"). Regenerate after completion makes one new LLM call.
- Generated letters are not recorded in application history.
- Telegram groups with bot privacy mode on still deliver replies to the bot's
  own prompt. Paste requests are accepted only from senders in the allowed
  list, as with resume retrieval.

## Russian letters and grammatical gender

Russian first-person past tense is gendered, and the validator enforces
`CANDIDATE_GRAMMATICAL_GENDER` (or a `Grammatical gender:` field in the
candidate profile): `female` and `male` allow only the matching forms;
`neutral` (the default) allows no gendered past-tense verbs. The value is sent
to the model with the prompt rule and rule-specific retry guidance, so neutral
letters use present tense or nouns («У меня около семи лет опыта…»). The value
is never inferred from a name; set it explicitly to allow gendered phrasing.

Failures are logged by kind (`validation` with the failed rule, `parse`,
`provider`, `internal`; never the letter text). A validation failure after the
two model attempts tells the user why and that repeating with the same data is
unlikely to help; provider and format errors invite a retry.

## PDF and DOCX export (2026-12-04)

Every successfully generated letter is stored verbatim in the
`standalone_cover_letters` table of `jobs.db` (source, vacancy, title,
company, profile, language, text, time) and its message gets **📄 PDF** and
**📝 DOCX** buttons for that exact version (`f<id>`/`d<id>`). Pressing a button
under an older message exports that older letter, not a later regeneration, and
works after a restart. Documents are rendered on demand and never kept on disk;
no LLM call is made. The table is covered by the existing daily backup (the
whole database is copied).

Document content: candidate name (only if known), the letter date, a
"Вакансия:"/"Position:" line with title and company, the stored letter text
unchanged, and the name as signature. No contact details or other information
is added. The name comes from `CANDIDATE_NAME`, else `identity.first_name` /
`last_name` in the private `candidate_profile.local.yaml`; otherwise it is
omitted. Filenames are ASCII-safe, for example
`Firstname_Lastname_Company_Cover_Letter.pdf` (Cyrillic transliterated).

PDF uses fpdf2 and needs a Unicode TrueType font for Cyrillic:
`COVER_LETTER_PDF_FONT_PATH`, or an installed DejaVu/Liberation/Noto font
(`apt install fonts-dejavu-core` on the VPS). Without one, the PDF button
answers that PDF is unavailable and DOCX still works. DOCX is a minimal
standards-compliant document (no extra dependency) and needs no fonts.

## Tailored letters (2026-12-04)

Why letters were generic: the production candidate profile has skills,
preferences and rules but no career history or achievements, so the model had
nothing concrete to cite; in addition the shared Prepare prompt and validator
forced 3–5 sentence summaries (≤90 Russian / ≤80 English words, at most two
technologies, exact «около семи лет», no "six years", no lead wording), and
the profile's own style section asks for 50–90 words.

Standalone letters now use their own prompt
(`prompts/create_standalone_cover_letter.md`) and validator; ATS Prepare keeps
the original prompt and rules.

- **Verified career facts**: optional private `candidate_facts.local.yaml`
  (ignored; see the synthetic `candidate_facts.example.yaml`): employment
  periods (total experience is their union, so gaps and overlapping months
  count once) with verified titles, domain durations, acting Technical Lead
  responsibilities with a minimum duration, education, professional and
  personal-project technologies, and concrete facts in English and Russian
  marked professional, personal project or proof of concept. They are sent to the
  model as `career_facts`. Without the file, letters fall back to the profile
  and stay general.
- **Content**: with a full description the model picks two to four key
  requirements and matching verified facts, 120–200 words in short paragraphs
  with a short closing sentence; title-only vacancies get a conservative 60–110
  word letter without invented duties. Paragraphs are preserved.
- **Style (2026-12-04)**: no greetings or salutations in either language; the
  letter starts with relevant experience or a concrete fact; plain,
  straightforward sentences; in Russian no adverbial participles
  (деепричастия/деепричастные обороты such as «Имея…», «Обладая…»,
  «Работая…»); no bureaucratic phrases, compliments, enthusiasm or remarks
  about missing skills. The validator rejects greetings, common Russian
  participles (and generic "-вшись/-вши" forms) and such phrases, with a
  targeted rewrite hint; this applies to generation and Regenerate alike.
- **Validation**: technologies must be verified for the candidate (a vacancy
  mention is not enough); experience wording ("over seven years", «более 7
  лет», «около семи лет», domain years) must agree with the career start date
  and listed domain/employment/leadership durations (a project or role
  duration that names no verified scope must stay within the longest verified
  employment and is not read as total experience); a verified job title (for
  example Senior Java Developer) may be stated as a position held, never as an
  unverified or present self-title; acting Technical Lead wording only when
  verified; education only as verified (no other degrees such as a PhD); no high-load claims, generic filler,
  copied vacancy sentences (10-word overlap), Russian words in English letters; word limits 220/230 (full) and 120/130 (title-only);
  configured grammatical gender. One rewrite with a targeted hint on failure.

## Automatic generation after a pasted description (2026-12-04)

Flow: **Cover letter** → (no description available) a short prompt opens the
input at once → paste the description as one or several messages (a reply to
the prompt is not required) → the letter arrives automatically. The prompt
offers only **✉️ Сгенерировать без описания** and **✖️ Отмена**; it then
serves as the single status message. **📝 Заменить описание** under a letter
opens the same input (Cancel only). Older "Вставить описание" buttons still
work. A reply to another message (for example a card) is never taken as
description input. There is no Generate confirmation.

- Collection: the reply opens an input session bound to the chat, sender and
  vacancy; follow-up messages from the same sender are appended in order,
  including further replies to the same prompt (some Telegram clients send
  every part of a split paste as a reply). Each session has a unique token, so
  a debounce timer from an earlier session never finalizes a newer one.
  One compact status message shows progress and a Cancel button.
- Debounce: generation starts `DEBOUNCE_SECONDS` (4 s) after the last
  accepted fragment; each fragment restarts the timer, only the latest timer
  acts (sequence check under a lock), and the in-flight guard prevents a second
  request. Nothing is generated per fragment. Timers run on daemon threads and
  never block polling or discovery. The description size limit is unchanged.
- Persistence before deletion: the joined description is stored in the
  vacancy's `telegram_state` entry and read back; only then are exactly the
  accepted fragment messages deleted (`deleteMessage`, one attempt each,
  failures logged without content). If storing fails nothing is deleted.
  After the letter (or an error) the input prompt and status message are
  deleted. Cards, letters, documents and unrelated messages are never deleted;
  existing history is not cleaned up retroactively.
- Late fragments arriving within 120 s after generation started get a short
  notice (use **📝 Заменить описание**); they are not appended and never trigger
  another paid request.
- Failure: the saved description is kept; **🔁 Ещё вариант** retries without
  pasting again. Cancel before generation keeps the pasted messages.
- Older messages: a Generate button still finalizes an open collection
  immediately. If the service restarts during the 4-second wait, the stored
  collection is finalized by the next Cover letter press (or another pasted
  part); nothing was deleted before it is saved. If it stops after the
  description was saved, Cover letter or Regenerate uses the stored text.

### Experience levels, links and planned work (facts schema)

`technology_experience` marks technologies the candidate knows only at a
restricted level: `limited` (basic commercial usage, never described as
expertise, administration, configuration or design), `familiarity` (no
practical experience; only "familiar with"), `personal_project`, `academic`
and `proof_of_concept` (named only in that context). Only `technologies` and
`commercial` entries are unrestricted professional experience; with a facts
file, the profile text no longer whitelists technologies (it may list them
under "never claim"). Employment periods accept several verified `titles`
(official Russian and functional English). Fact kinds include `academic`.
`links` lists the only URLs a letter may contain; `english_level` is mentioned
only when relevant; `do_not_claim` statements (with rejection patterns) keep
planned or experimental work from being presented as implemented.

The tracked `candidate_profile.md` is not changed for the standalone style:
the standalone prompt's 120–200 / 60–110 word rules override its short-letter
preference, and ATS Prepare keeps the short summary.

## Model selection and request settings (2026-12-09)

Standalone letters can use their own model: `COVER_LETTER_LLM_MODEL` (for
example `anthropic/claude-sonnet-5.5`). Unset or empty, they use `LLM_MODEL`
as before. Vacancy analysis, resume selection, salary estimates and ATS Prepare
always use `LLM_MODEL`.

Request settings depend on the model (`standalone_letter_request_options`):

- `anthropic/*` through OpenRouter: `reasoning: {effort: "low"}` (reasoning is
  mandatory for these endpoints; `enabled: false` is rejected with HTTP 400),
  no `temperature` (not a supported parameter), `max_tokens` 2048, a strict
  JSON schema (`language`, `cover_letter`, `used_resume`) and
  `provider.require_parameters` so only providers that enforce the schema
  are used. No model fallback is requested.
- other models keep the previous settings (temperature 0.3, 1,100 tokens,
  `json_object`).

The retry bound is unchanged: at most one rewrite after a failed validation,
with the same model. The `END cover_letter` log line also records reasoning
tokens, the provider-reported cost and the finish reason when the provider
returns them.

The candidate profile's "Cover letter style" section (short Prepare letters,
greeting) is left out of the standalone request, so it no longer contradicts
the standalone prompt. The prompt was rewritten for natural writing: start
with concrete work, choose two or three facts that match the role (AI,
banking, research), keep one fact as one (no plural migrations), keep
technologies with the employer they are listed for, use "over N years" only
when strictly more than N, never attach total experience to a technology or
domain, no explanations of relevance after each fact, and no missing-skill
disclaimers.

Validator corrections (factual, not stylistic): a duration in the same clause
as one verified scope ("more than five years in insurance") is checked against
that scope only, not total experience; "more than N" requires strictly more
than N (acting leadership stays a verified minimum); calendar years such as
«2022 года» are not read as durations; the employer's name (for example
ClickHouse) is not a technology claim unless the sentence claims experience
with it; "how my experience fits…" is no longer a prompt leak in standalone
letters; a disclaimer that names an unverified technology is still rejected,
with a hint to delete the whole statement.
