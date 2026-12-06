"""Geography, relocation and sponsorship routing. Synthetic vacancies only; no candidate data."""
from __future__ import annotations

import pytest

from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.selection_policy import select_delivery
from app.models import Decision, VacancyEvaluation


def feasibility(text: str, location: str = "Auckland, New Zealand"):
    return assess_application_feasibility(vacancy_text=text, location=location)


def route(text: str, location: str = "Auckland, New Zealand", decision=Decision.STRONG_MATCH, source="target_company:ashby:x"):
    vacancy = NormalizedVacancy(source=source, external_id="1", title="Senior Java Developer", description=text,
                                company="Example", location=location, employment="Full-time",
                                url="https://example.org/1", published_at=None)
    evaluation = VacancyEvaluation(decision=decision, summary="Backend", decision_reason="match", matched_points=["java"],
                                   gaps=[], nuances=[], match_percentage=90.0, recommended_resume="java",
                                   recommended_cover_template="generic")
    return select_delivery(vacancy, evaluation, feasibility(text, location))


# --- sponsorship and relocation statements ------------------------------------

@pytest.mark.parametrize("text, visa", [
    ("Visa sponsorship available.", "yes"),
    ("We can sponsor work visas for this role.", "yes"),
    ("Visa sponsorship may be available for the right candidate.", "unknown"),  # conditional: not an offer
    ("Java backend services.", "unknown"),  # not mentioned is not a refusal
    ("Sponsorship not specified.", "unknown"),
    ("No sponsorship available.", "no"),
    ("We are unable to offer visa sponsorship.", "no"),
    ("Applicants requiring sponsorship will not be considered.", "no"),
    ("Will you now or in the future require visa sponsorship?", "unknown"),  # an application question
    ("We are an equal opportunity employer with offices in 20 countries.", "unknown"),
    ("Employer accreditation alone provides no role-specific visa information.", "unknown"),
    ("Визовая поддержка не предоставляется.", "no"),
    ("Помогаем с визой и релокацией.", "yes"),
    ("Candidates must be eligible under U.S. export laws without sponsorship for an export license.", "unknown"),
])
def test_sponsorship_statements(text, visa):
    assert feasibility(text).visa_sponsorship == visa


@pytest.mark.parametrize("text, relocation", [
    ("Relocation assistance offered.", "yes"),
    ("No relocation assistance.", "no"),
    ("Relocation may be available.", "unknown"),
    ("We provide relocation support but cannot sponsor visas.", "yes"),  # negation belongs to the other clause
    ("Без релокации.", "no"),
])
def test_relocation_statements(text, relocation):
    assert feasibility(text).relocation_support == relocation


def test_sponsorship_evidence_is_kept():
    result = feasibility("Great team. We are unable to offer visa sponsorship for this role.")
    assert result.sponsorship_evidence == "We are unable to offer visa sponsorship for this role."


# --- local presence versus work rights and restricted scope -------------------

def test_office_presence_is_not_a_work_rights_restriction():
    result = feasibility("Hybrid role. Must be based in Auckland.")
    assert result.local_presence_required and not result.geographic_restriction_verified
    assert not result.work_authorization_verified


@pytest.mark.parametrize("text", [
    "You must have existing working rights in New Zealand.",
    "Unrestricted NZ working rights are required.",
    "You must be eligible to work in New Zealand.",
])
def test_existing_work_rights_requirements_are_verified(text):
    assert feasibility(text).work_authorization_verified


@pytest.mark.parametrize("text, location", [
    ("You must already be based in Auckland.", "Auckland, New Zealand"),
    ("Remote within Europe.", "Remote"),
    ("Remote role. You must be based in the US.", "United States"),
    ("UK residents only.", "London"),
])
def test_restricted_employment_scope(text, location):
    assert feasibility(text, location).geographic_restriction_verified


def test_remote_worldwide_is_distinct_from_restricted_remote():
    assert feasibility("Remote worldwide.", "Remote").remote_type == "worldwide"
    assert feasibility("Remote within Europe.", "Remote").remote_type == "country_limited"
    assert feasibility("Remote.", "Germany (Remote)").remote_type != "worldwide"  # remote is not worldwide


# --- NZ priority routing ---------------------------------------------------------

@pytest.mark.parametrize("text, disposition, reason", [
    ("Java backend. Hybrid in Auckland.", "ROUTINE", "Priority/unspecified route"),
    ("Java backend. Must be based in Auckland.", "ROUTINE", "Priority market; local presence required (relocation)"),
    ("Java backend. Willing to relocate to Auckland.", "ROUTINE", "Priority/unspecified route"),
    ("Java backend. You must have existing working rights in New Zealand.", "RETAIN",
     "Verified work-authorization requirement"),
    ("Java backend. No visa sponsorship available.", "RETAIN", "Explicit sponsorship refusal"),
    ("Java backend. You must already be based in Auckland.", "RETAIN", "Country-restricted employment"),
    ("Java backend. Must be based in Auckland. No relocation assistance.", "RETAIN",
     "Local presence required and relocation explicitly not offered"),
])
def test_nz_statements_produce_distinct_decisions(text, disposition, reason):
    result = route(text)
    assert result.disposition == disposition and result.reason.startswith(reason)


def test_nz_technical_mismatch_stays_rejected():
    result = route("Java backend. Hybrid in Auckland.", decision=Decision.IGNORE)
    assert result.disposition == "SKIP" and result.reason == "Technical/core-role mismatch"


# --- other markets ------------------------------------------------------------------

def test_strong_match_in_a_non_priority_location_is_held_with_an_explicit_reason():
    result = route("Java backend services in our London office.", "London, United Kingdom")
    assert result.disposition == "RETAIN"
    assert result.reason == ("Non-priority location; sponsorship not stated (unknown, not refused); "
                             "strong technical match: manual-review candidate")


def test_presence_requirement_in_a_non_priority_location_names_it():
    result = route("Java backend. Must be based in London.", "London, United Kingdom", decision=Decision.POTENTIAL_MATCH)
    assert result.disposition == "RETAIN" and result.reason == "Non-priority location; local presence required, sponsorship not stated"


def test_explicit_routes_still_deliver():
    assert route("Java backend. We can sponsor work visas.", "London, United Kingdom").disposition == "ROUTINE"
    assert route("Java backend. Remote worldwide.", "Remote").disposition == "ROUTINE"


def test_unknown_location_keeps_the_existing_route():
    assert route("Java backend services.", "Remote").disposition == "ROUTINE"


# --- unchanged elsewhere ------------------------------------------------------------

def test_domain_exclusions_are_unchanged():
    from pathlib import Path

    from app.company_watch.domain_policy import excluded_domain_reason, load_domain_policy
    policy = load_domain_policy(Path("config/discovery_policy.yaml"))
    assert excluded_domain_reason(company="Binance", policy=policy)


def test_routing_is_pure_no_llm(monkeypatch):
    import app.llm_client as llm

    monkeypatch.setattr(llm.LLMClient, "_request_content", lambda *a, **k: pytest.fail("no LLM request"))
    route("Java backend. Must be based in Auckland.")
