Sanitized HH saved-search notifications observed on 2026-12-01 (hh.kz + four hh.ru searches).

Removed before commit: recipient address and name, Message-ID, tracking pixels and images,
styles, and every personal token (`email_hash`, `hash`, `h`, `i`, `e` → `REDACTED`).
Saved-search IDs (`vss`) are replaced with synthetic `900000001`–`900000005`.
Vacancy IDs, titles, employers, cities and salaries are public posting data.
Files use `.sanitized-eml` so the repository-wide `*.eml` ignore rule stays in force for raw mail.
