from __future__ import annotations

import httpx
import respx

from app.collectors.greenhouse_collector import greenhouse_jobs_endpoint
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.config_loader import (
    DEFAULT_TARGET_COMPANIES_PATH,
    load_target_companies_config,
)
from app.company_watch.models import TargetCompany
from app.company_watch.prefilter import passes_role_prefilter
from app.company_watch.watchers.greenhouse import (
    GreenhouseTargetWatcher,
    is_greenhouse_target,
    resolve_greenhouse_board_slug,
)


def _watcher(**overrides):
    return GreenhouseTargetWatcher(
        delay_between_companies_seconds=overrides.pop("delay_between_companies_seconds", 0.0),
        retry_backoff_seconds=overrides.pop("retry_backoff_seconds", 0.0),
        **overrides,
    )


def _company(**overrides: object) -> TargetCompany:
    payload: dict[str, object] = {
        "name": "Agoda",
        "priority": "A",
        "language": "english",
        "relocation_status": "confirmed_role_based",
        "watcher_type": "greenhouse",
        "ats": "greenhouse",
        "job_board_url": "https://job-boards.greenhouse.io/agoda",
        "role_keywords": ["java", "backend"],
    }
    payload.update(overrides)
    return TargetCompany.model_validate(payload)


def _job(
    *,
    job_id: int | None = 101,
    title: str = "Java Backend Engineer",
    url: str = "https://job-boards.greenhouse.io/agoda/jobs/101",
    location: str = "Bangkok",
    content: str = "<p>Java backend services and distributed systems.</p>",
) -> dict[str, object]:
    payload: dict[str, object] = {
        "title": title,
        "absolute_url": url,
        "location": {"name": location},
        "content": content,
        "updated_at": "2026-09-05T10:00:00Z",
    }
    if job_id is not None:
        payload["id"] = job_id
    return payload


@respx.mock
def test_skips_non_greenhouse_companies() -> None:
    company = _company(
        name="Qonto",
        watcher_type="lever",
        ats="lever",
        job_board_url="https://jobs.lever.co/qonto",
    )

    result = _watcher().watch(company)

    assert result.vacancies == []
    assert result.errors == []
    assert not respx.calls


@respx.mock
def test_fetches_and_maps_greenhouse_jobs() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(status_code=200, json={"jobs": [_job()]})
    )

    result = _watcher().watch(_company())

    assert len(result.vacancies) == 1
    vacancy = result.vacancies[0]
    assert vacancy.source == "target_company:greenhouse:agoda"
    assert vacancy.external_id == "101"
    assert vacancy.title == "Java Backend Engineer"
    assert vacancy.company == "Agoda"
    assert vacancy.location == "Bangkok"
    assert vacancy.url == "https://job-boards.greenhouse.io/agoda/jobs/101"
    assert "Java backend services" in vacancy.description
    assert result.errors == []


@respx.mock
def test_role_keywords_filter_irrelevant_jobs() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(
            status_code=200,
            json={
                "jobs": [
                    _job(job_id=101, title="Java Backend Engineer"),
                    _job(
                        job_id=202,
                        title="Frontend Designer",
                        url="https://job-boards.greenhouse.io/agoda/jobs/202",
                        content="<p>Figma and CSS.</p>",
                    ),
                ]
            },
        )
    )

    result = _watcher().watch(_company(role_keywords=["java", "backend"]))

    assert [item.external_id for item in result.vacancies] == ["101"]


@respx.mock
def test_empty_role_keywords_do_not_filter() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(
            status_code=200,
            json={
                "jobs": [
                    _job(job_id=101, title="Java Backend Engineer"),
                    _job(
                        job_id=202,
                        title="Warehouse Operator",
                        url="https://job-boards.greenhouse.io/agoda/jobs/202",
                        content="<p>Figma and CSS.</p>",
                    ),
                ]
            },
        )
    )

    result = _watcher().watch(_company(role_keywords=[]))

    assert [item.external_id for item in result.vacancies] == ["101", "202"]


@respx.mock
def test_one_company_error_does_not_stop_other_companies() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(status_code=500)
    )
    respx.get(greenhouse_jobs_endpoint("adyen")).mock(
        return_value=httpx.Response(status_code=200, json={"jobs": [_job(title="Java Backend Engineer")]})
    )
    companies = [
        _company(name="Agoda", job_board_url="https://job-boards.greenhouse.io/agoda"),
        _company(
            name="Adyen",
            job_board_url="https://job-boards.greenhouse.io/adyen",
            role_keywords=["java"],
        ),
    ]

    result = _watcher().watch(companies)

    assert [item.company for item in result.vacancies] == ["Adyen"]
    assert len(result.errors) == 1
    assert result.errors[0].company_name == "Agoda"
    assert "agoda" in result.errors[0].message.lower()
    assert result.errors[0].status_code == 500
    assert result.errors[0].endpoint == greenhouse_jobs_endpoint("agoda")
    assert result.errors[0].slug == "agoda"
    assert result.errors[0].error_type == "HTTPStatusError"


@respx.mock
def test_source_and_external_id_are_stable() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(
            status_code=200,
            json={
                "jobs": [
                    _job(job_id=101),
                    _job(
                        job_id=None,
                        title="Platform Engineer",
                        url="https://job-boards.greenhouse.io/agoda/jobs/404",
                        content="<p>Backend platform and java services.</p>",
                    ),
                ]
            },
        )
    )

    first = _watcher().watch(_company(role_keywords=[], role_title_keywords=[]))
    second = _watcher().watch(_company(role_keywords=[], role_title_keywords=[]))

    assert [item.source for item in first.vacancies] == [
        "target_company:greenhouse:agoda",
        "target_company:greenhouse:agoda",
    ]
    assert [item.external_id for item in first.vacancies] == ["101", "404"]
    assert [item.external_id for item in first.vacancies] == [item.external_id for item in second.vacancies]
    assert [item.source for item in first.vacancies] == [item.source for item in second.vacancies]


@respx.mock
def test_ats_greenhouse_is_watched_even_if_watcher_type_differs() -> None:
    respx.get(greenhouse_jobs_endpoint("elastic")).mock(
        return_value=httpx.Response(status_code=200, json={"jobs": [_job()]})
    )
    company = _company(
        name="Elastic",
        watcher_type="custom",
        ats="greenhouse",
        job_board_url="https://job-boards.greenhouse.io/elastic",
        role_keywords=[],
    )

    result = _watcher().watch(company)

    assert len(result.vacancies) == 1
    assert result.vacancies[0].source == "target_company:greenhouse:elastic"


def test_watch_accepts_a_single_company_without_treating_model_as_sequence() -> None:
    company = _company(watcher_type="lever", ats="lever")
    result = _watcher().watch(company)
    assert result.vacancies == []
    assert result.errors == []


@respx.mock
def test_description_only_keyword_is_ignored() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(
            status_code=200,
            json={
                "jobs": [
                    _job(
                        job_id=303,
                        title="Warehouse Operator",
                        url="https://job-boards.greenhouse.io/agoda/jobs/303",
                        content="<p>Java backend services and kotlin.</p>",
                    )
                ]
            },
        )
    )

    result = _watcher().watch(_company(role_keywords=["java", "backend"]))

    assert result.raw_fetched == 1
    assert result.vacancies == []


@respx.mock
def test_exclude_title_keywords_drop_matching_jobs() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(
            status_code=200,
            json={
                "jobs": [
                    _job(job_id=101, title="Java Backend Engineer"),
                    _job(
                        job_id=404,
                        title="Staff Java Backend Engineer",
                        url="https://job-boards.greenhouse.io/agoda/jobs/404",
                    ),
                ]
            },
        )
    )

    result = _watcher().watch(
        _company(
            role_title_keywords=["java", "backend"],
            exclude_title_keywords=["staff"],
        )
    )

    assert result.raw_fetched == 2
    assert [item.external_id for item in result.vacancies] == ["101"]


@respx.mock
def test_http_error_includes_status_endpoint_and_snippet() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(status_code=429, text="rate limited please retry")
    )

    result = _watcher().watch(_company())

    assert result.vacancies == []
    assert len(result.errors) == 1
    error = result.errors[0]
    assert error.company_name == "Agoda"
    assert error.slug == "agoda"
    assert error.endpoint == greenhouse_jobs_endpoint("agoda")
    assert error.status_code == 429
    assert error.error_type == "HTTPStatusError"
    assert "429" in error.message
    assert error.response_snippet == "rate limited please retry"
    assert error.attempts == 3


@respx.mock
def test_retries_429_then_succeeds_on_second_attempt() -> None:
    route = respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        side_effect=[
            httpx.Response(status_code=429, text="rate limited"),
            httpx.Response(status_code=200, json={"jobs": [_job()]}),
        ]
    )
    sleeps: list[float] = []

    result = _watcher(sleep=sleeps.append, retry_backoff_seconds=1.0).watch(_company())

    assert route.call_count == 2
    assert sleeps == [1.0]
    assert result.errors == []
    assert len(result.vacancies) == 1


@respx.mock
def test_retries_500_then_succeeds() -> None:
    route = respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        side_effect=[
            httpx.Response(status_code=500, text="upstream error"),
            httpx.Response(status_code=200, json={"jobs": [_job()]}),
        ]
    )
    sleeps: list[float] = []

    result = _watcher(sleep=sleeps.append, retry_backoff_seconds=1.0).watch(_company())

    assert route.call_count == 2
    assert sleeps == [1.0]
    assert result.errors == []
    assert len(result.vacancies) == 1


@respx.mock
def test_does_not_retry_404() -> None:
    route = respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(status_code=404, text="not found")
    )
    sleeps: list[float] = []

    result = _watcher(sleep=sleeps.append, retry_backoff_seconds=1.0).watch(_company())

    assert route.call_count == 1
    assert sleeps == []
    assert len(result.errors) == 1
    assert result.errors[0].status_code == 404
    assert result.errors[0].attempts == 1


@respx.mock
def test_retries_timeout_then_succeeds() -> None:
    route = respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        side_effect=[
            httpx.ConnectTimeout("Connection timed out"),
            httpx.Response(status_code=200, json={"jobs": [_job()]}),
        ]
    )
    sleeps: list[float] = []

    result = _watcher(sleep=sleeps.append, retry_backoff_seconds=1.0).watch(_company())

    assert route.call_count == 2
    assert sleeps == [1.0]
    assert result.errors == []
    assert len(result.vacancies) == 1


@respx.mock
def test_final_transient_error_includes_attempts_count() -> None:
    route = respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(status_code=429, text="rate limited")
    )
    sleeps: list[float] = []

    result = _watcher(
        sleep=sleeps.append,
        retry_backoff_seconds=1.0,
        max_attempts=3,
    ).watch(_company())

    assert route.call_count == 3
    assert sleeps == [1.0, 2.0]
    assert len(result.errors) == 1
    assert result.errors[0].attempts == 3
    assert result.errors[0].status_code == 429


@respx.mock
def test_delay_between_companies_is_called_without_real_sleep() -> None:
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(
        return_value=httpx.Response(status_code=200, json={"jobs": [_job()]})
    )
    respx.get(greenhouse_jobs_endpoint("adyen")).mock(
        return_value=httpx.Response(status_code=200, json={"jobs": [_job()]})
    )
    sleeps: list[float] = []
    companies = [
        _company(name="Agoda", job_board_url="https://job-boards.greenhouse.io/agoda"),
        _company(
            name="Qonto",
            watcher_type="lever",
            ats="lever",
            job_board_url="https://jobs.lever.co/qonto",
        ),
        _company(name="Adyen", job_board_url="https://job-boards.greenhouse.io/adyen"),
    ]

    result = _watcher(
        delay_between_companies_seconds=1.5,
        sleep=sleeps.append,
    ).watch(companies)

    assert sleeps == [1.5]
    assert {item.company for item in result.vacancies} == {"Agoda", "Adyen"}
    assert result.errors == []


def _wolt_company_from_real_config() -> TargetCompany:
    config = load_target_companies_config(DEFAULT_TARGET_COMPANIES_PATH)
    return next(company for company in config.companies if company.name == "Wolt")


def _vacancy_with_title(title: str) -> NormalizedVacancy:
    return NormalizedVacancy(
        source="target_company:greenhouse:wolt",
        external_id="1",
        title=title,
        company="Wolt",
        location="Helsinki",
        employment=None,
        description="",
        url="https://job-boards.greenhouse.io/wolt/jobs/1",
        published_at=None,
    )


def test_wolt_routes_to_greenhouse_watcher_from_real_config() -> None:
    wolt = _wolt_company_from_real_config()

    assert is_greenhouse_target(wolt) is True
    assert resolve_greenhouse_board_slug(wolt) == "wolt"


@respx.mock
def test_custom_domain_absolute_url_is_rewritten_to_canonical_job_boards_url() -> None:
    cases = [
        ("stripe", 555001, "https://stripe.com/jobs/listing/staff-backend-engineer/555001"),
        ("databricks", 555002, "https://www.databricks.com/company/careers/open-positions?gh_jid=555002"),
        ("roblox", 555003, "https://careers.roblox.com/jobs/555003-senior-software-engineer"),
    ]
    for board, job_id, custom_url in cases:
        respx.get(greenhouse_jobs_endpoint(board)).mock(
            return_value=httpx.Response(
                status_code=200,
                json={
                    "jobs": [
                        _job(job_id=job_id, title="Senior Backend Engineer", url=custom_url)
                    ]
                },
            )
        )
        company = _company(
            name=board.title(),
            job_board_url=f"https://boards.greenhouse.io/{board}",
            role_keywords=[],
        )

        result = _watcher().watch(company)

        assert len(result.vacancies) == 1
        vacancy = result.vacancies[0]
        assert vacancy.source == f"target_company:greenhouse:{board}"
        assert vacancy.external_id == str(job_id)
        assert vacancy.url == f"https://job-boards.greenhouse.io/{board}/jobs/{job_id}"
        assert vacancy.original_url == custom_url


def test_wolt_title_prefilter_from_real_config_accepts_backend_kotlin_rejects_unrelated_and_keywordless_go_title() -> None:
    wolt = _wolt_company_from_real_config()

    assert passes_role_prefilter(_vacancy_with_title("Senior Backend Engineer, Kotlin"), wolt) is True
    # Unrelated role: excluded by the generic non-IC title exclude list, not by stack.
    assert passes_role_prefilter(_vacancy_with_title("Senior Product Marketing Manager"), wolt) is False
    # Go-only title with no backend/software-engineer keyword: excluded here by the
    # generic title prefilter alone, before any stack check runs. This does not cover
    # Go roles titled e.g. "Backend Engineer, Go" - those pass title filtering and are
    # expected to be rejected downstream by the generic backend-stack mismatch filter,
    # not by this prefilter.
    assert passes_role_prefilter(_vacancy_with_title("Senior Golang Engineer"), wolt) is False


@respx.mock
def test_html_is_converted_only_for_jobs_passing_the_title_prefilter(monkeypatch) -> None:
    import app.collectors.greenhouse_collector as collector

    converted: list[str] = []
    real_clean = collector.clean_html_to_text

    def counting_clean(value):
        if value:
            converted.append(value)
        return real_clean(value)

    monkeypatch.setattr(collector, "clean_html_to_text", counting_clean)
    jobs = [_job(job_id=101, title="Java Backend Engineer", content="<p>Kafka &amp; Spring</p>")]
    jobs += [_job(job_id=200 + i, title=f"Product Designer {i}", url=f"https://job-boards.greenhouse.io/agoda/jobs/{200 + i}",
                  content=f"<p>Figma {i}</p>") for i in range(20)]
    jobs.append({"title": "Java Developer", "content": "<p>no id or url</p>"})  # invalid: not counted
    respx.get(greenhouse_jobs_endpoint("agoda")).mock(return_value=httpx.Response(200, json={"jobs": jobs}))

    result = _watcher().watch(_company(role_keywords=["java", "backend"]))

    assert [v.external_id for v in result.vacancies] == ["101"]
    assert result.vacancies[0].description == "Kafka & Spring"  # full description for the kept job
    assert result.raw_fetched == 21  # same validity count as before: 1 kept + 20 filtered, invalid excluded
    assert converted == ["<p>Kafka &amp; Spring</p>"]  # filtered jobs never reach the HTML conversion
