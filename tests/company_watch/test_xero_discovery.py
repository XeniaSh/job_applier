import httpx
import pytest
import respx

from app.company_watch.application_recommendation import recommend_application
from app.company_watch.candidate_constraints import CandidateConstraints
from app.company_watch.config_loader import DEFAULT_TARGET_COMPANIES_PATH, load_target_companies_config
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.watchers.ashby import AshbyTargetWatcher, ashby_jobs_endpoint
from app.models import Decision


def _xero():
    return next(c for c in load_target_companies_config(DEFAULT_TARGET_COMPANIES_PATH).companies
                if c.name == "Xero")


@respx.mock
def test_real_xero_config_collects_narrow_ai_roles_with_stable_identity():
    titles = [
        "Senior Full Stack Engineer - AI Harness",
        "Senior Engineer - Product & Tech: Operations",
        "Senior Engineer - Database",
        "Senior Full Stack Engineer - Web UI",
        "Staff Software Engineer",
        "Engineering Manager - AI Workflows",
    ]
    jobs = [
        {
            "id": str(i), "title": title,
            "location": "NZ: Wellington: Xero One (19-23 Taranaki St)",
            "descriptionPlain": "Backend APIs and AI workflows. Based in Wellington, New Zealand.",
            "employmentType": "FullTime",
            "jobUrl": f"https://jobs.ashbyhq.com/xero/{i}",
            "publishedAt": "2026-11-23T00:00:25.866+00:00",
        }
        for i, title in enumerate(titles)
    ]
    route = respx.get(ashby_jobs_endpoint("xero")).mock(
        return_value=httpx.Response(200, json={"jobs": jobs, "apiVersion": "1"})
    )
    result = AshbyTargetWatcher().watch(_xero())
    assert route.call_count == 1
    assert result.errors == []
    assert result.raw_fetched == len(jobs)
    assert [v.external_id for v in result.vacancies] == ["0", "1"]
    for vacancy in result.vacancies:
        assert vacancy.source == "target_company:ashby:xero"
        assert vacancy.company == "Xero"
        assert vacancy.location == jobs[0]["location"]
        assert vacancy.description == jobs[0]["descriptionPlain"]
        assert vacancy.url == f"https://jobs.ashbyhq.com/xero/{vacancy.external_id}"
        assert vacancy.published_at == jobs[0]["publishedAt"]


@pytest.mark.parametrize("decision", [Decision.POTENTIAL_MATCH, Decision.STRONG_MATCH])
def test_technically_suitable_xero_nz_role_with_unknown_sponsorship_stays_manual(decision):
    company = _xero()
    feasibility = assess_application_feasibility(
        vacancy_text=(
            "Senior backend engineering with typed languages and distributed APIs. "
            "This role is open to candidates based in Wellington, New Zealand. "
            "Employer accreditation alone provides no role-specific visa information."
        ),
        location="Wellington, New Zealand",
    )
    assert feasibility.visa_sponsorship == "unknown"
    assert feasibility.work_authorization_requirement == "unknown"
    result = recommend_application(
        decision=decision,
        feasibility=feasibility,
        constraints=CandidateConstraints(
            known_languages=["english"], requires_visa_sponsorship=True,
            open_to_relocation=True, open_to_remote_worldwide=True,
        ),
        company=company,
        location="Wellington, New Zealand",
    )
    assert result.label == "CHECK_MANUALLY"
