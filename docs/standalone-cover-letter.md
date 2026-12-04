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
