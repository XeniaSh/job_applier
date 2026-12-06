"""Target Companies title-filter recall (title census 2026-12-07). Synthetic data; public-style job titles."""
from __future__ import annotations

import httpx
import pytest
import respx

import app.cli as cli
from app.collectors.greenhouse_collector import greenhouse_jobs_endpoint
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.models import TargetCompany
from app.company_watch.prefilter import passes_role_prefilter
from app.company_watch.seniority import classify_seniority

STANDARD = ["backend", "back-end", "java", "jvm", "kotlin", "server", "platform engineer", "software engineer"]


def company(keywords=STANDARD, *, excludes=()):
    return TargetCompany.model_validate({
        "name": "Example", "priority": "A", "language": "english", "relocation_status": "confirmed_role_based",
        "watcher_type": "greenhouse", "ats": "greenhouse", "job_board_url": "https://job-boards.greenhouse.io/example",
        "role_title_keywords": list(keywords), "exclude_title_keywords": list(excludes)})


def passes(title, *, description="", employer=None):
    vacancy = NormalizedVacancy(source="target_company:greenhouse:example", external_id="1", title=title,
                                company="Example", location="Remote", employment="", description=description,
                                url="https://job-boards.greenhouse.io/example/jobs/1", published_at=None)
    return passes_role_prefilter(vacancy, employer or company())


# Confirmed missed vacancies from the census (titles as published).
CONFIRMED_MISSED = [
    "Senior Software Developer - Fraud Risk", "Senior Software Developer - Wise Platform",
    "Software Development Engineer 3", "Senior Engineer - Accounting Core", "Senior Engineer - Payments Platform",
    "Engineer", "Engineer II - Payments", "Product Engineer, NZ, Workshop", "Member of Technical Staff",
    "Finance Systems Software Engineer - AI", "Software Engineer - People Ecosystem",
    "Senior Software Engineer, Marketing Technology", "Applied AI Engineer", "Senior Applied AI Engineer, Enterprise AI",
    "AI Engineer, Workbench", "Senior AI Engineer (Risk & Payments)", "AI Automation Engineer",
    "Enterprise Application AI Engineer", "Senior AI Application Engineer, Creator Tools",
    "Frontier Agents Engineer (Applied AI)", "Senior AI Product Engineer - ClickStack",
]
NEW_FAMILIES = ["Software Developer", "Senior Software Developer", "Application Developer", "Application Engineer",
                "Senior Engineer", "Senior Engineer, Payments", "LLM Engineer", "Generative AI Engineer",
                "GenAI Engineer", "AI Agent Engineer", "AI Agents Engineer", "Agentic AI Engineer",
                "AI Integration Engineer", "Member of the Technical Staff, Financial Data"]
CONTEXT_ACCEPTED = ["Software Engineer, Finance Platform", "Backend Engineer, Customer Support Platform",
                    "Software Engineer, People Systems", "Senior Software Engineer — Support Tooling",
                    "Java Developer, HR Systems", "Software Engineer, Legal Technology"]
UNRELATED = [
    "Technical Support Engineer", "Customer Support Engineer", "Sales Engineer", "Finance Analyst",
    "Senior People Business Partner, Engineering", "Talent Acquisition Partner", "Marketing Manager",
    "Account Executive", "Solutions Engineer", "Forward Deployed Engineer", "Implementation Engineer",
    "Mechanical Engineer", "Hardware Engineer", "Network Engineer", "Security Engineer", "iOS Engineer",
    "Data Engineer", "Machine Learning Engineer", "Research Engineer, Agents", "AI Research Scientist",
    "Software Development Engineer in Test", "Engineering Manager, Payments", "Director of Engineering",
    "Junior Software Developer", "Software Engineer Intern", "Staff Software Engineer", "Principal Engineer",
    "Staff Member of Technical Staff", "Lead Engineer - Payments Platform", "Lead AI Engineer",
    "Senior Engineer - FDE AI", "Process Engineer", "Field Engineer", "Engineering Recruiter",
]


@pytest.mark.parametrize("title", CONFIRMED_MISSED + NEW_FAMILIES + CONTEXT_ACCEPTED)
def test_relevant_engineering_titles_are_admitted(title):
    assert passes(title)


@pytest.mark.parametrize("title", UNRELATED)
def test_unrelated_occupations_and_restricted_seniority_stay_rejected(title):
    assert not passes(title)


@pytest.mark.parametrize("title", ["Senior Java Engineer", "Backend/API Engineer, Radar", "Platform Engineer",
                                   "Lead Software Engineer, Payments", "Senior Software Engineer, Integrations"])
def test_previously_accepted_titles_are_unchanged(title):
    assert passes(title)


def test_employer_specific_keywords_and_excludes_are_preserved():
    wise_like = company(["java", "kotlin", "backend", "back-end", "software engineer", "platform engineer"],
                        excludes=["fraud"])
    assert passes("Senior Software Developer - Wise Platform", employer=wise_like)  # new family adds recall
    assert not passes("Senior Software Developer - Fraud Risk", employer=wise_like)  # employer exclude still wins
    assert passes("Anything at all", employer=company([]))  # no include keywords: unchanged (accept all)


BACKEND_INTEGRATION = ("Design and build REST APIs and event-driven microservices on Kafka; integrate backend "
                       "services with partner systems using Java and Spring.")
CUSTOMER_FACING = ("Own customer-facing escalations, troubleshoot merchants' integration issues, support go-live "
                   "for new customers and work with account managers on professional services projects. REST APIs.")


@pytest.mark.parametrize("title", ["Integration Engineer", "API Engineer", "Senior Integrations Developer"])
def test_integration_titles_need_backend_evidence_and_no_customer_facing_evidence(title):
    assert passes(title, description=BACKEND_INTEGRATION)
    assert not passes(title, description=CUSTOMER_FACING)
    assert not passes(title, description="We are a great company.")  # no evidence
    assert passes(title)  # title-only probe: provisional, decided again on the full vacancy


@pytest.mark.parametrize("title", ["Integration Engineer, Professional Services", "Solutions Integration Engineer",
                                   "Integration Engineer (Client-Facing)", "Workday Integration Developer"])
def test_customer_facing_integration_titles_are_rejected_without_a_description(title):
    assert not passes(title)


@respx.mock
def test_greenhouse_decides_integration_titles_on_the_converted_description():
    def job(job_id, title, content):
        return {"id": job_id, "title": title, "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{job_id}",
                "location": {"name": "Remote"}, "content": f"<p>{content}</p>", "updated_at": "2026-12-01T00:00:00Z"}

    respx.get(greenhouse_jobs_endpoint("example")).mock(return_value=httpx.Response(200, json={"jobs": [
        job(1, "Integration Engineer", BACKEND_INTEGRATION), job(2, "Integration Engineer", CUSTOMER_FACING),
        job(3, "Senior Java Engineer", "Java"), job(4, "Account Executive", "Sales")]}))
    result = cli.GreenhouseTargetWatcher(delay_between_companies_seconds=0, retry_backoff_seconds=0).watch(company())
    assert sorted(v.external_id for v in result.vacancies) == ["1", "3"]
    assert result.raw_fetched == 4


def test_member_of_technical_staff_is_not_the_staff_level():
    assert classify_seniority("Member of Technical Staff").label == "UNKNOWN"
    assert classify_seniority("Senior Member of Technical Staff").label == "SENIOR"
    assert classify_seniority("Staff Software Engineer").label == "STAFF_PLUS"
    assert classify_seniority("Member of Technical Staff, Staff Engineer").label == "STAFF_PLUS"
