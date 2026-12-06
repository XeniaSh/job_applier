from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import logging
from urllib.parse import urlparse, urlsplit

import httpx

from app.collectors.greenhouse_collector import clean_html_to_text
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.models import TargetCompany
from app.company_watch.prefilter import passes_role_prefilter

logger = logging.getLogger(__name__)

_SOURCE_PREFIX = "target_company:ashby"
_RESPONSE_SNIPPET_LIMIT = 400


@dataclass(frozen=True)
class AshbyCompanyError:
    company_name: str
    message: str
    slug: str | None = None
    endpoint: str | None = None
    status_code: int | None = None
    response_snippet: str | None = None
    error_type: str | None = None


@dataclass(frozen=True)
class AshbyWatchResult:
    vacancies: list[NormalizedVacancy]
    errors: list[AshbyCompanyError]
    raw_fetched: int = 0
    # source -> every job id of a complete, successful board response (before the title filter);
    # failed or partial boards are absent, so availability is never inferred from them.
    seen_ids: dict[str, frozenset[str]] = field(default_factory=dict)


class AshbyCollectionError(Exception):
    def __init__(
        self,
        message: str,
        *,
        slug: str | None = None,
        endpoint: str | None = None,
        status_code: int | None = None,
        response_snippet: str | None = None,
        error_type: str | None = None,
    ) -> None:
        super().__init__(message)
        self.slug = slug
        self.endpoint = endpoint
        self.status_code = status_code
        self.response_snippet = response_snippet
        self.error_type = error_type


class AshbyTargetWatcher:
    def __init__(
        self,
        *,
        timeout_seconds: float = 20.0,
        user_agent: str = "job-vacancy-analyzer/0.1",
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._user_agent = user_agent

    def watch(self, companies: TargetCompany | Sequence[TargetCompany]) -> AshbyWatchResult:
        vacancies: list[NormalizedVacancy] = []
        errors: list[AshbyCompanyError] = []
        raw_fetched = 0
        self._seen_ids: dict[str, frozenset[str]] = {}
        with build_ashby_http_client(
            timeout_seconds=self._timeout_seconds,
            user_agent=self._user_agent,
        ) as client:
            for company in _as_company_list(companies):
                if not is_ashby_target(company):
                    continue
                try:
                    collected, fetched = self._watch_company(company, client=client)
                    vacancies.extend(collected)
                    raw_fetched += fetched
                except AshbyCollectionError as exc:
                    message = str(exc).strip() or f"Ashby watch failed for '{company.name}'."
                    logger.warning("Ashby watch failed for '%s': %s", company.name, message)
                    errors.append(
                        AshbyCompanyError(
                            company_name=company.name,
                            message=message,
                            slug=exc.slug,
                            endpoint=exc.endpoint,
                            status_code=exc.status_code,
                            response_snippet=exc.response_snippet,
                            error_type=exc.error_type,
                        )
                    )
                except ValueError as exc:
                    message = str(exc).strip() or f"Ashby watch failed for '{company.name}'."
                    logger.warning("Ashby watch failed for '%s': %s", company.name, message)
                    errors.append(
                        AshbyCompanyError(
                            company_name=company.name,
                            message=message,
                            error_type=type(exc).__name__,
                        )
                    )
        return AshbyWatchResult(vacancies=vacancies, errors=errors, raw_fetched=raw_fetched,
                                seen_ids=dict(self._seen_ids))

    def _watch_company(
        self,
        company: TargetCompany,
        *,
        client: httpx.Client,
    ) -> tuple[list[NormalizedVacancy], int]:
        slug = resolve_ashby_slug(company)
        source = f"{_SOURCE_PREFIX}:{slug.lower()}"
        jobs = fetch_ashby_jobs(slug, client=client)
        collected: list[NormalizedVacancy] = []
        raw_fetched = 0
        seen: set[str] = set()
        for item in jobs:
            vacancy = ashby_job_to_normalized(item, source=source, company=company.name)
            if vacancy is None:
                continue
            raw_fetched += 1
            seen.add(str(vacancy.external_id))
            if not passes_role_prefilter(vacancy, company):
                continue
            collected.append(vacancy)
        if hasattr(self, "_seen_ids"):
            self._seen_ids[source] = frozenset(seen)  # reached only after a successful board response
        return collected, raw_fetched


def is_ashby_target(company: TargetCompany) -> bool:
    watcher_type = company.watcher_type.strip().lower()
    ats = (company.ats or "").strip().lower()
    return watcher_type == "ashby" or ats == "ashby"


def ashby_jobs_endpoint(slug: str) -> str:
    return f"https://api.ashbyhq.com/posting-api/job-board/{slug}"


def resolve_ashby_slug(company: TargetCompany) -> str:
    for raw in (company.job_board_url, company.career_url):
        if not raw:
            continue
        parsed = urlparse(raw.strip())
        host = parsed.netloc.lower()
        if "ashbyhq.com" in host:
            parts = [part for part in parsed.path.split("/") if part]
            if parts:
                return parts[0]
        if "://" not in raw.strip():
            return raw.strip().strip("/")
    raise ValueError(f"Cannot resolve Ashby board slug for company: {company.name}")


def fetch_ashby_jobs(slug: str, *, client: httpx.Client) -> list[object]:
    endpoint = ashby_jobs_endpoint(slug)
    response: httpx.Response | None = None
    try:
        response = client.get(endpoint)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        raise _request_error(slug, endpoint, exc, response=exc.response) from exc
    except httpx.HTTPError as exc:
        raise _request_error(slug, endpoint, exc, response=response) from exc
    except ValueError as exc:
        raise _request_error(slug, endpoint, exc, response=response) from exc

    jobs = payload.get("jobs") if isinstance(payload, dict) else payload
    if not isinstance(jobs, list):
        logger.warning("Unexpected Ashby payload for board '%s'", slug)
        return []
    return jobs


def ashby_job_to_normalized(
    item: object,
    *,
    source: str,
    company: str | None = None,
) -> NormalizedVacancy | None:
    if not isinstance(item, dict):
        return None
    title = str(item.get("title") or "").strip()
    url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
    external_id = str(item.get("id") or "").strip()
    if not external_id and url:
        path = urlsplit(url).path.rstrip("/")
        external_id = path.rsplit("/", 1)[-1].strip() if path else ""
    if not title or not url or not external_id:
        return None
    location = str(item.get("locationName") or item.get("location") or "").strip() or None
    employment = str(item.get("employmentType") or "").strip() or None
    description = str(item.get("descriptionPlain") or "").strip()
    if not description:
        description = clean_html_to_text(str(item.get("descriptionHtml") or item.get("description") or ""))
    if not description:
        description = title
    published = str(item.get("publishedAt") or item.get("publishedDate") or "") or None
    return NormalizedVacancy(
        source=source,
        external_id=external_id,
        title=title,
        company=company.strip() if isinstance(company, str) and company.strip() else None,
        location=location,
        employment=employment,
        description=description,
        url=url,
        published_at=published,
    )


def build_ashby_http_client(*, timeout_seconds: float, user_agent: str) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(connect=5.0, read=timeout_seconds, write=10.0, pool=5.0),
        headers={"User-Agent": user_agent},
    )


def _request_error(
    slug: str,
    endpoint: str,
    exc: Exception,
    *,
    response: httpx.Response | None,
) -> AshbyCollectionError:
    status_code = getattr(response, "status_code", None)
    error_type = type(exc).__name__
    if isinstance(status_code, int):
        message = f"Ashby board '{slug}' request failed ({status_code})."
    else:
        message = f"Ashby board '{slug}' request failed ({error_type})."
    snippet = None
    if response is not None:
        raw_text = getattr(response, "text", "") or ""
        snippet = " ".join(raw_text.split())
        if snippet and len(snippet) > _RESPONSE_SNIPPET_LIMIT:
            snippet = snippet[:_RESPONSE_SNIPPET_LIMIT] + "..."
        if not snippet:
            snippet = None
    return AshbyCollectionError(
        message,
        slug=slug,
        endpoint=endpoint,
        status_code=status_code if isinstance(status_code, int) else None,
        response_snippet=snippet,
        error_type=error_type,
    )


def _as_company_list(companies: TargetCompany | Sequence[TargetCompany]) -> list[TargetCompany]:
    if isinstance(companies, TargetCompany):
        return [companies]
    return list(companies)
