"""Deterministic parser for HH (hh.ru / hh.kz) saved-search notification emails.

The observed template (2026-12-01) is HTML-only. Each vacancy block is a title
link to ``https://hh.<site>/vacancy/<id>?…`` followed by an optional salary
paragraph and one ``Employer, City[, м. Metro…]`` paragraph. The email has no
description, experience, remote status or publication date; those stay unknown.

Tracking parameters and personal tokens (``email_hash``, ``hash`` …) are never
kept: the vacancy URL is rebuilt from the site and numeric ID only.
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass, field
from datetime import datetime
from email.header import decode_header, make_header
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from app.collectors.email_imap_client import RawEmailMessage

HH_SITES = ("hh.ru", "hh.kz")
NOTIFICATION_KIND_AUTOSEARCH = "autosearch"

_VACANCY_HREF = re.compile(r"^https?://(?:www\.)?(hh\.ru|hh\.kz)/vacancy/(\d{4,12})(?:[/?#]|$)", re.IGNORECASE)
_QUERY_LINE = re.compile(r"^\s*Ваш запрос:\s*(.*?)\s*$")
_NUMBER = r"\d(?:[\d,. ]*\d)?"
_SALARY_LINE = re.compile(
    rf"^(?:(?:от|from)\s+(?P<lo>{_NUMBER})\s*)?(?:(?:до|to|up to)\s+(?P<hi>{_NUMBER})\s*)?"
    r"(?P<cur>[^\d\s]\S*)\s*(?P<period>.*)$",
    re.IGNORECASE,
)
_CURRENCY_CODES = {
    "₽": "RUB", "руб": "RUB", "руб.": "RUB", "rub": "RUB",
    "$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR",
    "₸": "KZT", "kzt": "KZT", "тенге": "KZT",
    "сум": "UZS", "uzs": "UZS", "br": "BYN", "byn": "BYN",
    # "som" is used for both the Kyrgyz som and the Uzbek so'm: kept raw, no code.
}
_METRO_PREFIX = re.compile(r"^\s*м\.\s*", re.IGNORECASE)


class HHEmailParseError(ValueError):
    """The message is not a parseable HH saved-search notification."""


@dataclass(frozen=True)
class HHSalary:
    text: str
    minimum: int | None
    maximum: int | None
    currency: str  # as printed: ₽, $, som …
    currency_code: str | None  # ISO code only when unambiguous
    period: str  # as printed, e.g. "per month"


@dataclass(frozen=True)
class HHEmailVacancy:
    site: str  # hh.ru or hh.kz
    vacancy_id: str
    title: str
    employer: str | None
    city: str | None
    metro: tuple[str, ...]
    salary: HHSalary | None
    url: str  # clean: https://<site>/vacancy/<id>, no tracking parameters
    saved_search_id: str | None
    saved_search_query: str | None
    notified_at: datetime | None  # email time: NOT the publication date
    position: int  # 1-based order inside the email


@dataclass
class HHEmailParseResult:
    site: str
    saved_search_id: str | None
    saved_search_query: str | None
    notified_at: datetime | None
    vacancies: list[HHEmailVacancy] = field(default_factory=list)
    skipped_blocks: int = 0


def clean_vacancy_url(site: str, vacancy_id: str) -> str:
    return f"https://{site.lower()}/vacancy/{vacancy_id}"


def sender_site(from_address: str) -> str | None:
    """hh.ru / hh.kz for an exact HH sender domain (or its subdomain), else None."""
    match = re.search(r"@([A-Za-z0-9.-]+)", from_address or "")
    if match is None:
        return None
    domain = match.group(1).lower().rstrip(".>")
    for site in HH_SITES:
        if domain == site or domain.endswith("." + site):
            return site
    return None


def is_autosearch_notification(list_unsubscribe: str | None) -> bool:
    """Saved-search alerts carry an autosearch unsubscribe link; codes and employer replies do not."""
    return "autosearch-unsubscribe" in (list_unsubscribe or "").lower()


def decode_header_text(value: object) -> str:
    if value is None:
        return ""
    try:
        return str(make_header(decode_header(str(value))))
    except (ValueError, LookupError):
        return str(value)


def saved_search_id_from_header(list_unsubscribe: str | None) -> str | None:
    match = re.search(r"[?&]vss=(\d+)", (list_unsubscribe or "").replace("&amp;", "&"))
    return match.group(1) if match else None


def parse_salary(text: str) -> HHSalary | None:
    cleaned = " ".join((text or "").replace(" ", " ").replace(" ", " ").split())
    if not cleaned or not re.search(r"\d", cleaned) or not re.match(r"^(?:от|до|from|to|up to)\b", cleaned, re.I):
        return None
    match = _SALARY_LINE.match(cleaned)
    if match is None or not (match.group("lo") or match.group("hi")):
        return None

    def amount(value: str | None) -> int | None:
        digits = re.sub(r"\D", "", value or "")
        return int(digits) if digits else None

    currency = match.group("cur")
    return HHSalary(
        text=cleaned,
        minimum=amount(match.group("lo")),
        maximum=amount(match.group("hi")),
        currency=currency,
        currency_code=_CURRENCY_CODES.get(currency.casefold()),
        period=match.group("period").strip(),
    )


def split_employer_location(text: str) -> tuple[str | None, str | None, tuple[str, ...]]:
    """'Employer, City, м. A, B' -> (Employer, City, (A, B)). Employer may contain commas."""
    parts = [p.strip() for p in (text or "").split(", ") if p.strip()]
    metro_start = next((i for i, part in enumerate(parts) if _METRO_PREFIX.match(part)), len(parts))
    metro = tuple(_METRO_PREFIX.sub("", p).strip() for p in parts[metro_start:] if _METRO_PREFIX.sub("", p).strip())
    head = parts[:metro_start]
    if not head:
        return None, None, metro
    if len(head) == 1:
        return head[0], None, metro
    return ", ".join(head[:-1]), head[-1], metro


class _Collector(HTMLParser):
    """Linear stream of ('link', site, id, utm_content, text, vss) and ('text', line) events."""

    _BLOCK = {"p", "td", "tr", "div", "br", "li", "table", "h1", "h2", "h3"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: list[tuple] = []
        self._link: list | None = None
        self._buffer: list[str] = []
        self._skip = 0

    def _flush(self) -> None:
        line = " ".join("".join(self._buffer).split())
        self._buffer = []
        if line:
            self.events.append(("text", line))

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script", "head"}:
            self._skip += 1
            return
        if tag == "a":
            self._flush()
            href = html_lib.unescape(dict(attrs).get("href") or "")
            match = _VACANCY_HREF.match(href)
            if match:
                params = parse_qs(urlsplit(href).query)
                self._link = [match.group(1).lower(), match.group(2), params.get("utm_content", [""])[0], [],
                              params.get("vss", [""])[0]]
            return
        if tag in self._BLOCK:
            self._flush()

    def handle_endtag(self, tag):
        if tag in {"style", "script", "head"}:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "a" and self._link is not None:
            site, vacancy_id, utm, text, vss = self._link
            self.events.append(("link", site, vacancy_id, utm, " ".join("".join(text).split()), vss))
            self._link = None
            return
        if tag in self._BLOCK:
            self._flush()

    def handle_data(self, data):
        if self._skip:
            return
        if self._link is not None:
            self._link[3].append(data)
        else:
            self._buffer.append(data)


def _html_part(message) -> str:
    for part in message.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    raise HHEmailParseError("HH notification has no HTML part")


def parse_hh_email(raw: RawEmailMessage) -> HHEmailParseResult:
    """Parse one HH saved-search notification. Refuses any other HH message type.

    Sender and notification type are validated from headers before the body is
    read, so confirmation codes and employer replies are never parsed.
    """
    site = sender_site(raw.from_address)
    if site is None:
        raise HHEmailParseError("sender is not hh.ru/hh.kz")
    list_unsubscribe = decode_header_text(raw.email_message.get("List-Unsubscribe"))
    if not is_autosearch_notification(list_unsubscribe):
        raise HHEmailParseError("not a saved-search notification")

    collector = _Collector()
    collector.feed(_html_part(raw.email_message))
    collector.close()
    events = collector.events

    texts = [event[1] for event in events if event[0] == "text"]
    query = None
    for position, line in enumerate(texts):
        match = _QUERY_LINE.match(line)
        if match:
            query = match.group(1) or (texts[position + 1] if position + 1 < len(texts) else None)
            break
    search_id = saved_search_id_from_header(list_unsubscribe) or next(
        (event[5] for event in events if event[0] == "link" and event[5]), None)
    result = HHEmailParseResult(site=site, saved_search_id=search_id, saved_search_query=query,
                                notified_at=raw.received_at)
    seen_ids: set[str] = set()
    index = 0
    while index < len(events):
        event = events[index]
        index += 1
        if event[0] != "link" or event[2] in seen_ids or not event[4] or event[3] == "butt":
            continue
        _, link_site, vacancy_id, _utm, title, _vss = event
        details: list[str] = []
        while index < len(events) and events[index][0] == "text":
            details.append(events[index][1])
            index += 1
        salary = None
        location_line = None
        for line in details:
            parsed_salary = parse_salary(line) if salary is None else None
            if parsed_salary is not None:
                salary = parsed_salary
            elif location_line is None:
                location_line = line
        if location_line is None:
            result.skipped_blocks += 1
            continue
        employer, city, metro = split_employer_location(location_line)
        seen_ids.add(vacancy_id)
        result.vacancies.append(HHEmailVacancy(
            site=link_site, vacancy_id=vacancy_id, title=title, employer=employer, city=city, metro=metro,
            salary=salary, url=clean_vacancy_url(link_site, vacancy_id), saved_search_id=result.saved_search_id,
            saved_search_query=query, notified_at=raw.received_at, position=len(result.vacancies) + 1,
        ))
    return result
