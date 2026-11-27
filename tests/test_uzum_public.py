"""Sanitized public-page shapes; no live network, profiles, DB or Telegram."""
from html import escape

import httpx
import pytest
from pydantic import ValidationError

from app.collectors.uzum_public import (
    LISTING, ORIGIN, UzumPilotConfig, UzumPublicPilot, canonical_uzum_url,
    inspect_title, parse_detail, parse_listing, relevant_title,
)


def listing(ids=("1958",), *, total=None, title="Senior/Staff Java Engineer"):
    cards = "".join(f'<li id="vacancy-item-{n}"><div><a class="vacancy-card_link__synthetic" '
        f'href="/career/ru/vacancies/{job_id}"></a><h3>{escape(title)}</h3>'
        '<p class="vacancy-card_description__synthetic">Ташкент • Удалённая работа • От 6 лет</p></div></li>'
        for n, job_id in enumerate(ids))
    return f'<p class="search-list_totalCount__synthetic">{len(ids) if total is None else total} вакансий</p><ul>{cards}</ul>'


def detail(title="Senior/Staff Java Engineer"):
    return (f'<h2 class="vacancy-hero_title__synthetic">{escape(title)}</h2>'
        '<p class="vacancy-hero_description__synthetic">Ташкент • Удалённая работа • От 6 лет</p>'
        '<section><div class="parsed-text_htmlContainer__synthetic"><p>Продуктовый Java backend. '
        'Java, Kotlin, Spring Boot, Kafka, PostgreSQL. Удаленка из любой точки мира.</p>'
        '<ul><li>Проектирование микросервисов</li><li>Опыт Java от 6 лет</li></ul></div></section>'
        '<section id="respond"><h2>Откликнуться</h2><input name="email">FORM_ONLY_NOT_A_REQUIREMENT</section>'
        '<script>tracking and private application fields</script>')


def pilot(handler, **config):
    clock = [0.0]
    client = httpx.Client(transport=httpx.MockTransport(handler))
    runner = UzumPublicPilot(UzumPilotConfig(**config), client=client, monotonic=lambda: clock[0],
        sleep=lambda delay: clock.__setitem__(0, clock[0] + delay))
    try:
        return runner.run()
    finally:
        client.close()


def test_rendered_body_excludes_application_form_scripts_and_does_not_invent_metadata():
    cards, total = parse_listing(listing())
    assert total == 1 and len(cards) == 1
    v = parse_detail(detail(), cards[0])
    assert v.external_id == "1958" and v.url == LISTING + "/1958"
    assert v.company == "Uzum" and v.location == "Ташкент"
    assert "из любой точки мира" in v.description and "Spring Boot" in v.description
    assert "Откликнуться" not in v.description and "FORM_ONLY" not in v.description
    assert "private application" not in v.description
    assert v.published_at is None and v.employment is None and v.content_completeness == "FULL"


@pytest.mark.parametrize("url", [
    "https://evil.example/career/ru/vacancies/1958", "//evil.example/career/ru/vacancies/1958",
    "https://user@people.uzum.com/career/ru/vacancies/1958", "http://people.uzum.com/career/ru/vacancies/1958",
    ORIGIN + "/api/v1/vacancy/1958", LISTING + "/1958?secret=test", LISTING + "/1958#respond",
    ORIGIN + "/career/uz/vacancies/1957", LISTING + "/../1958",
])
def test_only_canonical_public_ru_details_are_fetchable(url):
    assert canonical_uzum_url(url) is None


def test_approved_mixed_seniority_handling_keeps_pure_staff_and_management_protected():
    title = "Senior/Staff Java Engineer (Uzum Market)"
    assert inspect_title(title)  # inspect full evidence, not permission to deliver
    assert relevant_title(title)
    assert not relevant_title("Staff Java Engineer")
    assert relevant_title("Senior Java Backend Engineer")
    assert not relevant_title("Java TeamLead/Engineering Manager")
    assert not relevant_title("Senior ML-инженер в CVM")
    assert inspect_title("Senior ML-инженер в CVM")
    assert not inspect_title("Java TeamLead/Engineering Manager")
    assert not relevant_title("Corporate Lawyer")


def test_supported_cumulative_pagination_and_cross_query_dedup_never_call_api():
    calls = []
    def handler(request):
        calls.append(request)
        assert request.method == "GET" and not request.url.path.startswith("/api/")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nDisallow: /api/")
        if request.url.path == "/career/ru/vacancies":
            if request.url.params.get("page") == "2":
                return httpx.Response(200, text=listing(("1958", "1959"), total=16))
            return httpx.Response(200, text=listing(total=16))
        return httpx.Response(200, text=detail())
    result = pilot(handler, search_queries=["", "Java"])
    assert result["error"] is None
    assert result["diagnostics"]["unique"] == 2
    assert result["diagnostics"]["raw"] == 6  # cumulative overlap, not six unique jobs
    assert len(result["details"]) == 2
    assert result["diagnostics"]["truncated"]  # explicit bounded sample of advertised 16
    assert len(calls) == 7  # robots + two listings/query + two unique details
    assert [row["id"] for row in result["listing"]] == ["1958", "1959"]
    assert all(row["strict_candidate"] and row["seniority"] == "STAFF_PLUS" for row in result["listing"])


def test_changed_pagination_shape_stops_instead_of_silently_omitting_middle_pages():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        ids = ("1959",) if request.url.params.get("page") else ("1958",)
        return httpx.Response(200, text=listing(ids, total=16))
    result = pilot(handler)
    assert result["error"] == "ValueError" and result["details"] == []
    assert result["diagnostics"]["requests"] == 3


def test_robots_restriction_stops_before_listing_or_details():
    def handler(request):
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, text="User-agent: *\nDisallow: /career/")
    result = pilot(handler)
    assert result["error"] == "ValueError" and result["diagnostics"]["requests"] == 1


def test_http_block_is_not_retried_or_exposed_in_diagnostics():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(403, text="SYNTHETIC_SENSITIVE_CONTENT captcha")
    result = pilot(handler)
    assert result["error"] == "HTTPStatusError"
    assert result["diagnostics"]["requests"] == 2
    assert "SYNTHETIC_SENSITIVE" not in str(result)


def test_collection_deadline_and_detail_budget_are_bounded():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if request.url.path == "/career/ru/vacancies":
            return httpx.Response(200, text=listing(("1958", "1959")))
        return httpx.Response(200, text=detail())
    limited = pilot(handler, max_detail_requests=1)
    assert limited["diagnostics"]["detail_requests"] == len(limited["details"]) == 1
    assert limited["diagnostics"]["candidates"] == 2
    expired = pilot(handler, request_interval_seconds=10, collection_timeout_seconds=10)
    assert expired["error"] == "TimeoutError" and expired["diagnostics"]["requests"] == 1


def test_layout_failures_and_unbounded_configuration_fail_closed():
    with pytest.raises(ValueError, match="unsupported Uzum listing"):
        parse_listing("<p>Access temporarily restricted</p>")
    with pytest.raises(ValueError, match="unsupported Uzum detail"):
        parse_detail("<p>captcha</p>", {"url": LISTING + "/1958"})
    with pytest.raises(ValidationError):
        UzumPilotConfig(max_detail_requests=10000)
    with pytest.raises(ValidationError):
        UzumPilotConfig(search_queries=[])
