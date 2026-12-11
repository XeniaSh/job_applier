from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit


@dataclass(frozen=True)
class NormalizedVacancy:
    source: str
    external_id: str
    title: str
    company: str | None
    location: str | None
    employment: str | None
    description: str
    url: str
    published_at: str | None
    snippet: str | None = None
    email_subject_context: str | None = None
    alert_query: str | None = None
    snippet_source: str | None = None
    raw_text_preview: str | None = None
    content_completeness: str | None = None
    # Non-canonical URL the vacancy was originally discovered at, kept for
    # traceability when `url` was rewritten to a deterministic canonical form
    # (e.g. Greenhouse custom-domain absolute_url -> job-boards.greenhouse.io).
    # Not used by to_analysis_text(), dedupe_key(), or vacancy_identity().
    original_url: str | None = None
    # Aggregator listings only: the application is made on the employer's own site (the listing is not
    # verified as the original posting), and the job posting's country names when the source states them.
    # Not part of the analysis text, dedupe key or identity.
    external_application: bool = False
    posting_country: str | None = None

    def to_analysis_text(self) -> str:
        lines = [f"Title: {self.title}"]
        if self.company:
            lines.append(f"Company: {self.company}")
        if self.location:
            lines.append(f"Location: {self.location}")
        if self.employment:
            lines.append(f"Employment: {self.employment}")
        if self.published_at:
            lines.append(f"Published at: {self.published_at}")
        lines.append("Description:")
        description = self.description.strip()
        lines.append(description if description else "<not available in LinkedIn email>")
        if self.alert_query:
            lines.append(f"Alert query: {self.alert_query}")
        lines.append(f"Source URL: {self.url}")
        if self.content_completeness:
            lines.append(f"Content completeness: {self.content_completeness}")
        return "\n".join(lines).strip()

    def dedupe_key(self) -> tuple[str, str, str] | str:
        canonical_url = canonicalize_url(self.url)
        if canonical_url:
            return canonical_url
        return (
            (self.company or "").strip().lower(),
            self.title.strip().lower(),
            (self.location or "").strip().lower(),
        )


@dataclass(frozen=True)
class CollectorResult:
    source: str
    vacancies: list[NormalizedVacancy]


class Collector(Protocol):
    name: str

    def collect(self) -> CollectorResult:
        ...


class VacancyCollector(Protocol):
    def collect(self) -> list[NormalizedVacancy]:
        ...


def canonicalize_url(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    normalized = parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        query="",
        fragment="",
    )
    rendered = urlunsplit(normalized).rstrip("/")
    return rendered or None


def vacancy_identity(vacancy: NormalizedVacancy) -> str | None:
    external_id = vacancy.external_id.strip()
    if external_id:
        return f"{vacancy.source}:{external_id}"
    canonical_url = canonicalize_url(vacancy.url)
    if canonical_url:
        return f"url:{canonical_url}"
    title = vacancy.title.strip().lower()
    company = (vacancy.company or "").strip().lower()
    location = (vacancy.location or "").strip().lower()
    if not any([title, company, location]):
        return None
    source = vacancy.source.strip().lower()
    fingerprint = hashlib.sha1("|".join([source, title, company, location]).encode("utf-8")).hexdigest()[:24]
    return f"fp:{fingerprint}"
