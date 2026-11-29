import httpx
import pytest
import respx

import app.company_watch.watchers.datacom as datacom
from app.company_watch.config_loader import DEFAULT_TARGET_COMPANIES_PATH, load_target_companies_config
from app.telegram.client import build_action_buttons, parse_callback_data


def company():
    return next(c for c in load_target_companies_config(DEFAULT_TARGET_COMPANIES_PATH).companies
                if c.name == "Datacom")


def row(**overrides):
    return {"shortcode": "73C0CC240E", "title": "CONTRACT - Senior Developer - Application Integration",
            "employment_type": "Full-time", "country": "New Zealand", "city": "Auckland",
            "description": "<p>Java/Spring Boot integration APIs. Twelve-month contract.</p>",
            "published_on": "2026-11-25", **overrides}


def test_location_rows_collapse_to_stable_identity_and_preserve_contract_evidence():
    rows = [row(), row(city="Wellington"), row(city="Sydney", country="Australia")]
    jobs = datacom.datacom_jobs_to_normalized(rows, company())
    assert jobs == datacom.datacom_jobs_to_normalized(list(reversed(rows)), company())
    assert len(jobs) == 1
    job = jobs[0]
    assert job.source == datacom.DATACOM_SOURCE and job.external_id == "73C0CC240E"
    assert job.location == "Auckland, New Zealand; Sydney, Australia; Wellington, New Zealand"
    assert job.url == "https://apply.workable.com/datacom1/j/73C0CC240E/"
    assert job.content_completeness == "FULL" and "Java/Spring Boot" in job.description
    assert "employee vs independent contractor unconfirmed" in job.employment
    assert "advertised type: Full-time" in job.employment
    assert "Contract engagement" in job.to_analysis_text()


@pytest.mark.parametrize("title,text,expected", [
    ("Java Developer", "Permanent position with Java.", "Permanent employment stated"),
    ("Java Developer - fixed term", "Java APIs.", "Fixed-term"),
    ("Java Developer", "Independent contractor agreement.", "Independent contractor"),
    ("Contract Java Developer", "Competitive daily rate.", "daily-rate contractor signal"),
    ("Java Developer", "Java APIs.", "Permanent vs fixed-term employment not stated"),
    ("Java Developer", "This is not an independent contractor role.", "Permanent vs fixed-term employment not stated"),
    ("Java Developer", "This is not a permanent position.", "Permanent vs fixed-term employment not stated"),
])
def test_engagement_is_not_inferred_from_full_time_label(title, text, expected):
    jobs = datacom.datacom_jobs_to_normalized([row(title=title, description=text)], company())
    assert expected in jobs[0].employment


def test_foreign_missing_hidden_conflicting_and_excluded_roles_do_not_emit():
    for rows in [
        [row(country="Australia")], [row(shortcode="../../invalid")],
        [row(description="")], [row(locations=[{"country": "New Zealand", "hidden": True}])],
        [row(), row(description="Different body")],
        [row(), row(title=None)],
        [row(title="CONTRACT - Technical Lead - Java")], [row(title="Staff Backend Engineer")],
        [row(title="Senior Service Desk Analyst")],
    ]:
        assert datacom.datacom_jobs_to_normalized(rows, company()) == []


@respx.mock
def test_public_feed_redirect_and_full_description_normalization():
    initial = respx.get(datacom.DATACOM_FEED, params={"details": "true"}).mock(
        return_value=httpx.Response(302, headers={"Location": "https://apply.workable.com/api/v1/widget/accounts/datacom1?details=true"}))
    final = respx.get("https://apply.workable.com/api/v1/widget/accounts/datacom1", params={"details": "true"}).mock(
        return_value=httpx.Response(200, json={"name": "Datacom", "jobs": [row(), row(city="Wellington")]}))
    result = datacom.DatacomTargetWatcher().watch([company()])
    assert initial.call_count == final.call_count == 1
    assert "authorization" not in initial.calls.last.request.headers
    assert result.raw_fetched == 2 and len(result.vacancies) == 1 and result.errors == []


@pytest.mark.parametrize("status", [403, 429, 500])
@respx.mock
def test_access_and_service_errors_are_not_retried_or_leaked(status):
    route = respx.get(datacom.DATACOM_FEED).mock(return_value=httpx.Response(status, text="body must not leak"))
    result = datacom.DatacomTargetWatcher().watch([company()])
    assert route.call_count == 1 and result.vacancies == [] and len(result.errors) == 1
    assert "body must not leak" not in repr(result)


@respx.mock
def test_malformed_and_oversized_feeds_fail_closed(monkeypatch):
    route = respx.get(datacom.DATACOM_FEED).mock(return_value=httpx.Response(200, json={"jobs": {}}))
    assert datacom.DatacomTargetWatcher().watch([company()]).errors
    route.mock(return_value=httpx.Response(200, json={"jobs": [row()]}))
    monkeypatch.setattr(datacom, "_MAX_ROWS", 0)
    assert datacom.DatacomTargetWatcher().watch([company()]).errors
    monkeypatch.setattr(datacom, "_MAX_ROWS", 1_000)
    monkeypatch.setattr(datacom, "_MAX_BYTES", 10)
    assert datacom.DatacomTargetWatcher().watch([company()]).errors


@respx.mock
def test_unapproved_company_does_not_fetch():
    assert datacom.DatacomTargetWatcher().watch([company().model_copy(update={"name": "Other"})]).vacancies == []
    assert not respx.calls


def test_canonical_link_gate_and_discovery_only_buttons():
    url = "https://apply.workable.com/datacom1/j/73C0CC240E/"
    assert datacom.is_datacom_vacancy_url(url, "73C0CC240E")
    for wrong in [url + "?redirect=1", url.replace("datacom1", "other"),
                  url.replace("apply.workable.com", "apply.workable.com.evil.test"),
                  url.replace("73C0CC240E", "60D9E0EE22")]:
        assert not datacom.is_datacom_vacancy_url(wrong, "73C0CC240E")
    buttons = build_action_buttons(datacom.DATACOM_SOURCE, "73C0CC240E", url)
    labels = [b.text for r in buttons for b in r]
    assert "📎 Get resume" in labels and "Other profile" in labels
    assert not any("Prepare" in label for label in labels)
    for r in buttons:
        for b in r:
            if b.callback_data:
                assert len(b.callback_data.encode()) <= 64
                assert parse_callback_data(b.callback_data)[1:3] == (datacom.DATACOM_SOURCE, "73C0CC240E")
