"""Synthetic regression of the bounded BFT skill/presentation findings."""
import pytest

from app.models import VacancyExtraction, VacancyEvaluation
from app.requirement_matcher import compare_requirements
from app.skills_profile_loader import CandidateSkillsProfile
from app.company_watch.feasibility import assess_application_feasibility
from app.telegram.formatter import card_display_sections


def compare(present, required, absent=()):
    return compare_requirements(extraction=VacancyExtraction(role_type="Java Backend Engineer", short_summary="Synthetic",
        mandatory_skills=required), candidate_skills=CandidateSkillsProfile(strong_skills=["java", *present],
        absent_skills=list(absent)), vacancy_title="Java Developer")


@pytest.mark.parametrize("db", ["postgresql", "postgres", "oracle"])
def test_basic_sql_covered_by_known_relational_database_not_maven(db):
    result = compare([db], ["java", "SQL", "Maven"])
    assert "sql" in result.matched_mandatory
    assert "sql" not in result.missing_mandatory
    assert "maven" in result.missing_mandatory


def test_maven_matches_only_when_candidate_configuration_actually_supplies_it():
    assert "maven" in compare(["maven"], ["Maven"]).matched_mandatory


@pytest.mark.parametrize("present,required,absent", [
    (["sql"], ["oracle"], []),
    (["postgresql"], ["sql optimization"], []),
    (["postgresql"], ["nosql"], []),
    (["mongodb"], ["sql"], []),
    (["postgresql"], ["sql"], ["sql"]),
])
def test_no_reverse_dialect_advanced_or_explicit_absence_inference(present, required, absent):
    result = compare(present, required, absent)
    assert required[0] in result.missing_mandatory


def test_bft_contract_claim_is_manual_not_both_explicit_and_unverified():
    feasibility = assess_application_feasibility(vacancy_text="Java разработчик. Оформление по ТК РФ.",
        location="Москва", location_restrictions=["Россия"], remote_type="country_limited")
    evaluation = VacancyEvaluation(decision="STRONG_MATCH", summary="Synthetic", recommended_resume="java",
        recommended_cover_template="generic", warning_signals=[
            dict(code="location_constraint", evidence="Explicit geographical restrictions: Россия")])
    warnings, _ = card_display_sections(evaluation, feasibility=feasibility)
    assert feasibility.unverified_restriction_flags and not feasibility.geographic_restriction_verified
    assert not any("Explicit geographical restrictions" in warning for warning in warnings)
    assert any("need confirmation" in warning for warning in warnings)


def test_verified_geography_and_unverified_authorization_are_presented_separately():
    feasibility = assess_application_feasibility(vacancy_text="Remote only from the US.", location="United States",
        location_restrictions=["United States"], work_authorization_requirement="required")
    evaluation = VacancyEvaluation(decision="STRONG_MATCH", summary="Synthetic", recommended_resume="java",
        recommended_cover_template="generic", warning_signals=[
            dict(code="location_constraint", evidence="Remote only from the US."),
            dict(code="employment_condition", evidence="Must have the right to work in the US")])
    warnings, _ = card_display_sections(evaluation, feasibility=feasibility)
    assert feasibility.geographic_restriction_verified and not feasibility.work_authorization_verified
    assert "Remote only from the US." in warnings
    assert "Must have the right to work in the US" not in warnings
    assert any("work-authorization requirement is not verified" in warning for warning in warnings)
