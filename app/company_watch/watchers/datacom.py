"""Datacom NZ discovery through Workable's documented public job widget."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import json
import re
from urllib.parse import urlsplit

import httpx

from app.collectors.greenhouse_collector import clean_html_to_text
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.models import TargetCompany
from app.company_watch.prefilter import passes_role_prefilter

DATACOM_SOURCE = "target_company:workable:datacom1"
DATACOM_FEED = "https://www.workable.com/api/accounts/datacom1"
DATACOM_BOARD = "https://apply.workable.com/datacom1/"
_MAX_BYTES = 5_000_000
_MAX_ROWS = 1_000


@dataclass(frozen=True)
class DatacomCompanyError:
    company_name: str
    message: str


@dataclass(frozen=True)
class DatacomWatchResult:
    vacancies: list[NormalizedVacancy]
    errors: list[DatacomCompanyError]
    raw_fetched: int = 0
    # source -> every job id of a complete, successful board response (before the title filter);
    # failed or partial boards are absent, so availability is never inferred from them.
    seen_ids: dict[str, frozenset[str]] = field(default_factory=dict)


def is_datacom_target(company: TargetCompany) -> bool:
    return (company.name == "Datacom" and company.watcher_type == "workable"
            and company.job_board_url == DATACOM_BOARD)


def is_datacom_vacancy_url(url: str, external_id: str) -> bool:
    if not re.fullmatch(r"[A-Z0-9]{10}", external_id):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return (parsed.scheme == "https" and parsed.netloc == "apply.workable.com"
            and parsed.path == f"/datacom1/j/{external_id}/"
            and not parsed.query and not parsed.fragment)


def _employment(row: dict, text: str) -> str:
    label = str(row.get("employment_type") or "unknown")
    title = row["title"]
    evidence = re.sub(r"\bnot (?:an? )?independent contractor\b|\bnot (?:a )?permanent (?:role|position)\b",
                      "", text, flags=re.I)
    if re.search(r"\bindependent contractor\b|\bcontract for services\b", evidence, re.I):
        kind = "Independent contractor"
    elif re.search(r"\bfixed[- ]term\b", title + " " + evidence, re.I):
        kind = "Fixed-term; confirm employee agreement"
    elif re.search(r"\bcontract\b|\bcontractor\b", title, re.I):
        kind = "Contract engagement; employee vs independent contractor unconfirmed"
        if re.search(r"\bdaily rate\b", text, re.I):
            kind += "; daily-rate contractor signal"
    elif re.search(r"\bpermanent (?:employment|position|role)\b", evidence, re.I):
        kind = "Permanent employment stated"
    else:
        kind = "Permanent vs fixed-term employment not stated"
    return f"{kind} (advertised type: {label})"


def datacom_jobs_to_normalized(jobs: list, company: TargetCompany) -> list[NormalizedVacancy]:
    grouped = defaultdict(list)
    for row in jobs:
        if isinstance(row, dict) and isinstance(row.get("shortcode"), str):
            if re.fullmatch(r"[A-Z0-9]{10}", row["shortcode"]):
                grouped[row["shortcode"]].append(row)
    vacancies = []
    for shortcode, rows in sorted(grouped.items()):
        # A postcode/city variant is not another vacancy. Conflicting content
        # under one ID is not safe to combine silently.
        if any(not isinstance(row.get("title"), str) or not isinstance(row.get("description"), str)
               for row in rows):
            continue
        titles = {row["title"] for row in rows}
        bodies = {clean_html_to_text(row["description"]) for row in rows}
        if len(titles) != 1 or len(bodies) != 1:
            continue
        title, description = next(iter(titles)).strip(), next(iter(bodies)).strip()
        if not title or not description:
            continue
        locations = set()
        has_nz = False
        for row in rows:
            row_locations = row.get("locations")
            if not isinstance(row_locations, list) or not row_locations:
                row_locations = [row]
            for location in row_locations:
                if not isinstance(location, dict) or location.get("hidden"):
                    continue
                country = location.get("country") or location.get("countryCode")
                if not isinstance(country, str):
                    continue
                if country in {"New Zealand", "NZ"}:
                    has_nz = True
                parts = [location.get("city"), country]
                value = ", ".join(p for p in parts if isinstance(p, str) and p.strip())
                if value:
                    locations.add(value)
        if not has_nz:
            continue
        vacancy = NormalizedVacancy(
            source=DATACOM_SOURCE, external_id=shortcode, title=title, company="Datacom",
            location="; ".join(sorted(locations)), employment=_employment(rows[0], description),
            description=description, url=f"{DATACOM_BOARD}j/{shortcode}/",
            published_at=str(rows[0].get("published_on") or "") or None,
            content_completeness="FULL",
        )
        if passes_role_prefilter(vacancy, company):
            vacancies.append(vacancy)
    return vacancies


class DatacomTargetWatcher:
    def watch(self, companies: list[TargetCompany]) -> DatacomWatchResult:
        company = next((c for c in companies if is_datacom_target(c)), None)
        if company is None:
            return DatacomWatchResult([], [])
        try:
            # One public full-feed request, bounded redirects, bytes and rows;
            # no private SPI API, credentials, detail fetches or retries.
            with httpx.Client(timeout=httpx.Timeout(20, connect=5), follow_redirects=True,
                              max_redirects=3, headers={"User-Agent": "job-vacancy-analyzer/0.1"}) as client:
                with client.stream("GET", DATACOM_FEED, params={"details": "true"}) as response:
                    response.raise_for_status()
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > _MAX_BYTES:
                            raise ValueError("Datacom feed exceeds byte limit")
                    payload = json.loads(body)
            if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                raise ValueError("Invalid Datacom feed structure")
            jobs = payload["jobs"]
            if len(jobs) > _MAX_ROWS:
                raise ValueError("Datacom feed exceeds row limit")
            ids = frozenset(row["shortcode"] for row in jobs if isinstance(row, dict) and isinstance(row.get("shortcode"), str))
            return DatacomWatchResult(datacom_jobs_to_normalized(jobs, company), [], len(jobs),
                                      seen_ids={DATACOM_SOURCE: ids})
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            # Do not put public response bodies or exception values in logs.
            return DatacomWatchResult([], [DatacomCompanyError("Datacom", f"Public feed failed: {type(exc).__name__}")])
