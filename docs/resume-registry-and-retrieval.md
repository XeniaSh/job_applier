# Resume registry and standalone retrieval

The existing IDs/directories are unchanged. `resume_profiles.yaml` is the public
example for the extended registry; it contains metadata and placeholder paths,
never actual resumes. No fixed profile count is used in retrieval, menus or
resolution. A new configured ID can use existing market/specialization/language
metadata without changing code. Multiple profiles for the same combination
require explicit manual choice rather than picking the first.

| Profile ID / directory under `resumes/` | Market | Specialization | Language |
| --- | --- | --- | --- |
| java_backend | international | java | en |
| java_backend_nz | nz | java | en |
| java_backend_ru | ru | java | ru |
| fintech_backend | international | fintech | en |
| fintech_backend_nz | nz | fintech | en |
| fintech_backend_ru | ru | fintech | ru |
| ai_backend | international | ai | en |
| ai_backend_nz | nz | ai | en |
| ai_backend_ru | ru | ai | ru |

Every example PDF path is `resumes/<profile_id>/FirstName_LastName_Resume.pdf`.
Use the same real employer-facing basename in every profile-specific directory.
The selected configured full path is structurally validated and uploaded;
basename equality never selects a file. No resume text is extracted, analyzed,
compared or rewritten. PDF structure validation remains required at actual use.

## Selection and compatibility

Market and specialization affect only resume selection, not technical scoring,
eligibility or delivery policy. NZ requires the vacancy's own structured NZ
location, with the existing ambiguity guards. Otherwise, explicit application
language wins; a substantially Russian-language posting provides a Russian hiring
language signal. A foreign/Russian/CIS employer, candidate citizenship, phone or
temporary location is never a language signal by itself. English-language CIS
vacancies default to international English profiles. NZ profiles are English.

Substantial hands-on AI/LLM duties choose AI first; AI coding assistants and
optional AI mentions do not. Material payment, banking, lending, ledger or
financial-infrastructure duties/mandatory domain knowledge choose fintech;
financial employer branding alone does not. Other backend roles choose Java.
This is a conservative textual rule, not a guarantee of employer language or
candidate experience; manual selection remains available.

Older four-profile configuration without metadata continues to load: metadata
defaults from its existing canonical IDs. Existing aliases (`java`, `java_ai`,
`java-backend`, `ai-adjacent-backend`) retain their exact original meaning. Stored
`resume_variant` decisions are honored, not silently upgraded to RU/fintech or
rewritten in history. Retrieval with only a legacy recommendation honors that
legacy mapping; missing evidence offers manual choice. Fresh analysis uses the
configured registry. No cache reset, migration, LLM reanalysis or history rewrite
is needed. Old cards may therefore legitimately retain an older recommended PDF.

`ai_backend_ru` is optional: omit its entry if not yet supplied. Missing selected
profiles are flagged for manual selection; absence does not stop discovery or
startup. Configured PDFs are validated only on retrieval/preparation. An absent
or invalid selected file fails closed, with no automatic alternative attachment.
Do not put a different profile's PDF under the recommended profile's path.

## Private configuration migration

1. Preserve `resume_profiles.local.yaml` and all existing PDFs. Do not replace
   the local file wholesale or rename its four existing IDs/directories.
2. Add the extra entries from the example with `market`, `specialization` and
   `language`. Existing entries can add the metadata explicitly or retain the
   backward-compatible defaults. Omit optional Russian AI if unavailable.
3. Supply user-maintained PDFs in the directory paths above, using the same
   basename across profiles. Paths are relative to the YAML directory, or can
   be explicit absolute paths. Never commit private YAML or PDFs.
4. Keep `RESUME_PROFILES_PATH=resume_profiles.local.yaml` and
   `AUTO_SUBMIT_ENABLED=false`. Use the normal restart procedure after review.
   No additional feature flag, database migration or source activation is needed.

## Telegram Get resume

New ordinary vacancy cards offer **Get resume** plus **Other profile**, including
Habr/Uzum and supported ATS sources. Prepare remains a separate capability;
SmartRecruiters Prepare remains default-off. Existing prepared LinkedIn cards
retain their older Resume PDF action and also get the standalone controls.
Previously sent cards are not automatically resent or edited by this change;
their controls update only through existing explicit UI reconciliation workflows.

The callback requires an authorized chat, an authorized sender ID and an existing
delivered identity in that chat. In group destinations, the sender must also be
one of the explicitly authorized private destination/user IDs; membership in a
group alone cannot disclose candidate files. Unknown callbacks/tokens fail closed.
Profile tokens reference configured entries only, never filesystem paths. Menus
paginate six profiles per page and do not persist a selection as a new vacancy
recommendation. Missing configuration errors do not disclose private paths.

Get resume reads the existing prepared choice or cached recommendation and
validates/sends the actual PDF with its configured basename. It does not call an
LLM, fetch a vacancy, open a browser, enter Prepare, change recommendation/history,
mark Prepared/Applied, write the resume upload cache, or submit anything. Each
explicit click sends a document; no speculative send retry is introduced.

Live Telegram acceptance and provision of actual PDFs remain manual/user tasks.
Development uses synthetic PDFs and temporary SQLite only, no production writes
or live Telegram sends.
