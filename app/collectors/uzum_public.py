"""Uzum's public rendered career pages only; never the disallowed /api/ path."""
from contextlib import nullcontext
from dataclasses import asdict
from html.parser import HTMLParser
import math
import re
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.collectors.title_filter import evaluate_title
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.domain_policy import excluded_domain_reason, load_domain_policy
from app.company_watch.seniority import classify_seniority
from app.title_rules import jvm_title_hits, normalize_title

ORIGIN = "https://people.uzum.com"
LISTING = ORIGIN + "/career/ru/vacancies"
AGENT = "JobApplierDiscovery/1.0"


class UzumPilotConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_interval_seconds: float = Field(default=1, ge=1, le=10, allow_inf_nan=False)
    request_timeout_seconds: float = Field(default=10, ge=1, le=20, allow_inf_nan=False)
    collection_timeout_seconds: float = Field(default=45, ge=10, le=120, allow_inf_nan=False)
    max_page: int = Field(default=5, ge=1, le=10)
    max_detail_requests: int = Field(default=5, ge=1, le=10)
    # Public UI search_query values. Empty means the bounded all-vacancies listing.
    search_queries: list[str] = Field(default_factory=lambda: [""], min_length=1, max_length=4)


def canonical_uzum_url(value: str) -> tuple[str, str] | None:
    url = urlsplit(urljoin(ORIGIN, value))
    if (url.scheme != "https" or url.netloc != "people.uzum.com" or url.query or url.fragment
            or not re.fullmatch(r"/career/ru/vacancies/[1-9][0-9]{0,17}", url.path)):
        return None
    return url.path.rsplit("/", 1)[-1], ORIGIN + url.path


class _Page(HTMLParser):
    """Scope rendered cards/body; exclude scripts, menus and application forms."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.captures, self.cards = [], [], []
        self.card, self.card_depth = None, None
        self.detail = {}
        self.summary = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag not in self.VOID:
            self.stack.append(tag)
        depth = len(self.stack)
        classes = attrs.get("class") or ""
        if tag == "li" and re.fullmatch(r"vacancy-item-\d+", attrs.get("id") or ""):
            self.card, self.card_depth = {}, depth
        target, field = None, None
        if self.card is not None:
            if tag == "a" and "vacancy-card_link__" in classes:
                self.card["url"] = attrs.get("href") or ""
            if tag == "h3":
                target, field = self.card, "title"
            elif "vacancy-card_description__" in classes:
                target, field = self.card, "metadata"
        if "search-list_totalCount__" in classes:
            target, field = self.summary, "total"
        elif "vacancy-hero_title__" in classes:
            target, field = self.detail, "title"
        elif "vacancy-hero_description__" in classes:
            target, field = self.detail, "metadata"
        elif "parsed-text_htmlContainer__" in classes:
            target, field = self.detail, "description"
        if target is not None:
            self.captures.append((target, field, depth, []))
        if tag in {"br", "p", "li", "h4", "div"}:
            self.handle_data("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if "script" not in self.stack and "style" not in self.stack:
            for _, _, _, parts in self.captures:
                parts.append(data)

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        depth = len(self.stack) - self.stack[::-1].index(tag)
        remaining = []
        for target, field, capture_depth, parts in self.captures:
            if capture_depth >= depth:
                text = "".join(parts)
                target[field] = (re.sub(r"\n\s*\n+", "\n", text).strip() if field == "description"
                                 else " ".join(text.split()))
            else:
                parts.append("\n" if tag in {"p", "li", "h4", "div"} else "")
                remaining.append((target, field, capture_depth, parts))
        self.captures = remaining
        if self.card_depth is not None and self.card_depth >= depth:
            if self.card.get("title") and canonical_uzum_url(self.card.get("url", "")):
                self.cards.append(self.card)
            self.card, self.card_depth = None, None
        self.stack = self.stack[:depth - 1]


def parse_listing(html: str) -> tuple[list[dict], int]:
    page = _Page()
    page.feed(html)
    total = re.search(r"\d+", page.summary.get("total", ""))
    if total is None or (int(total.group()) and not page.cards):
        raise ValueError("unsupported Uzum listing")
    return page.cards, int(total.group())


def relevant_title(title: str) -> bool:
    normalized = normalize_title(title)
    return (bool(jvm_title_hits(normalized) or re.search(r"\bbackend\b|back-end|бэкенд|бекенд", normalized))
            and evaluate_title(title).accepted
            and classify_seniority(title).label not in {"INTERN", "JUNIOR", "LEAD_MANAGER"})


def inspect_title(title: str) -> bool:
    """Research selection only. This never overrides a runtime title rejection."""
    normalized = normalize_title(title)
    return (bool(jvm_title_hits(normalized) or re.search(r"\b(?:ml|llm|ai)\b", normalized))
            and classify_seniority(title).label not in {"INTERN", "JUNIOR", "LEAD_MANAGER"})


def parse_detail(html: str, card: dict) -> NormalizedVacancy:
    page = _Page()
    page.feed(html)
    identity = canonical_uzum_url(card["url"])
    title, body = page.detail.get("title"), page.detail.get("description", "")
    if not identity or not title or len(body) < 100:
        raise ValueError("unsupported Uzum detail")
    metadata = page.detail.get("metadata", card.get("metadata", ""))
    location = metadata.split("•", 1)[0].strip() or None
    return NormalizedVacancy(source="uzum", external_id=identity[0], title=title, company="Uzum",
        location=location, employment=None, description=f"Данные карточки: {metadata}\n\n{body}",
        url=identity[1], published_at=None, content_completeness="FULL")


class UzumPublicPilot:
    def __init__(self, config: UzumPilotConfig, *, client=None, log=lambda _: None,
                 monotonic=time.monotonic, sleep=time.sleep):
        self.config, self.client, self.log = config, client, log
        self.monotonic, self.sleep = monotonic, sleep

    def _inspect(self, card):
        return inspect_title(card["title"])

    def _detail(self, client, card):
        if self.diagnostics["detail_requests"] >= self.config.max_detail_requests:
            return None
        self.diagnostics["detail_requests"] += 1
        return parse_detail(self._get(client, canonical_uzum_url(card["url"])[1]), card)

    def _get(self, client, url):
        remaining = self.deadline - self.monotonic()
        if self.requests:
            delay = max(0, self.config.request_interval_seconds - (self.monotonic() - self.last_request))
            if delay >= remaining:
                raise TimeoutError("Uzum collection budget")
            self.sleep(delay)
        remaining = self.deadline - self.monotonic()
        if remaining <= 0:
            raise TimeoutError("Uzum collection budget")
        self.last_request = self.monotonic()
        self.requests += 1
        with client.stream("GET", url, timeout=min(remaining, self.config.request_timeout_seconds)) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("Uzum redirect/unsupported response")
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > 2_500_000 or self.monotonic() > self.deadline:
                    raise ValueError("Uzum response/collection budget")
            return body.decode("utf-8")

    def run(self):
        self.requests, self.last_request = 0, 0
        self.deadline = self.monotonic() + self.config.collection_timeout_seconds
        self.diagnostics = {"raw": 0, "unique": 0, "candidates": 0, "full": 0, "detail_errors": 0,
                            "detail_requests": 0, "detail_cache_hits": 0, "truncated": False}
        vacancies = []
        listing = []
        error = None
        try:
            context = nullcontext(self.client) if self.client is not None else httpx.Client(
                headers={"User-Agent": AGENT}, follow_redirects=False)
            with context as client:
                robots = RobotFileParser()
                robots.parse(self._get(client, ORIGIN + "/robots.txt").splitlines())
                cards = {}
                for query in self.config.search_queries:
                    url = LISTING + ("?" + str(httpx.QueryParams(search_query=query)) if query else "")
                    if not robots.can_fetch(AGENT, url):
                        raise ValueError("Uzum robots restriction")
                    first, total = parse_listing(self._get(client, url))
                    self.diagnostics["raw"] += len(first)
                    found = first
                    last_page = min(self.config.max_page, max(1, math.ceil(total / 15)))
                    if last_page > 1:
                        last_url = str(httpx.URL(url).copy_merge_params({"page": last_page}))
                        if not robots.can_fetch(AGENT, last_url):
                            raise ValueError("Uzum robots restriction")
                        found, _ = parse_listing(self._get(client, last_url))
                        if not {c["url"] for c in first}.issubset({c["url"] for c in found}):
                            raise ValueError("Uzum cumulative pagination changed")
                        self.diagnostics["raw"] += len(found)
                    self.diagnostics["truncated"] |= len(found) < total
                    for card in found:
                        cards[canonical_uzum_url(card["url"])[0]] = card
                self.diagnostics["unique"] = len(cards)
                policy = load_domain_policy()
                for job_id, card in cards.items():
                    listing.append({"id": job_id, "url": canonical_uzum_url(card["url"])[1],
                        "title": card["title"], "metadata": card.get("metadata"),
                        "seniority": classify_seniority(card["title"]).label,
                        "runtime_title_gate": asdict(evaluate_title(card["title"])),
                        "strict_candidate": relevant_title(card["title"])})
                    if not self._inspect(card):
                        continue
                    self.diagnostics["candidates"] += 1
                    try:
                        url = canonical_uzum_url(card["url"])[1]
                        if not robots.can_fetch(AGENT, url):
                            raise ValueError("Uzum robots restriction")
                        vacancy = self._detail(client, card)
                        if vacancy is None:
                            continue
                        vacancies.append({"vacancy": asdict(vacancy), "domain_exclusion": excluded_domain_reason(
                            company=vacancy.company, source=vacancy.source, text=vacancy.description, policy=policy)})
                    except (httpx.HTTPError, ValueError, TimeoutError, UnicodeError):
                        self.diagnostics["detail_errors"] += 1
                self.diagnostics["full"] = len(vacancies)
        except (httpx.HTTPError, ValueError, TimeoutError, UnicodeError) as exc:
            error = type(exc).__name__
            self.log(f"Uzum collection failed: type={type(exc).__name__}")
        finally:
            self.diagnostics["requests"] = self.requests
            self.log("Uzum public pages: " + " ".join(f"{k}={v}" for k, v in self.diagnostics.items()))
        return {"diagnostics": self.diagnostics, "listing": listing, "details": vacancies, "error": error}
