"""Verified experience levels in vacancy matching. Fictional candidate facts and synthetic vacancies only."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.candidate_experience import (
    CandidateExperience,
    experience_from_facts,
    load_candidate_experience,
    requirement_strength,
)
from app.candidate_facts import load_candidate_facts
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.selection_policy import apply_cached_technical_evidence, select_delivery
from app.models import Decision, VacancyEvaluation, VacancyExtraction
from app.requirement_evidence import technical_scope
from app.requirement_matcher import compare_requirements
from app.skills_profile_loader import CandidateSkillsProfile

FACTS = """\
schema_version: 1
employment:
  - {id: fictional-bank, domain: banking, start: "2017-01", end: "2023-12", title: Software Engineer, en: Backend, ru: Бэкенд}
technologies: [java, spring boot, hibernate, rest api, kafka, postgresql]
personal_technologies: [python]
technology_experience:
  - {name: rabbitmq, level: limited, en: publishing to existing queues, ru: публикация}
  - {name: elasticsearch, level: limited, en: log search, ru: поиск по логам}
  - {name: redis, level: familiarity, en: purpose only, ru: назначение}
  - {name: fortran, level: academic, en: modelling, ru: моделирование}
  - {name: temporal, level: proof_of_concept, en: durable workflows, ru: оркестрация}
facts:
  - id: fictional-assistant
    kind: personal_project
    tags: [ai, automation]
    technologies: [python, llm integration, sqlite]
    en: A deployed fictional Python assistant with LLM integration, tests and Linux deployment.
    ru: Вымышленный ассистент на Python.
"""


@pytest.fixture
def experience(tmp_path) -> CandidateExperience:
    path = tmp_path / "facts.yaml"
    path.write_text(FACTS, encoding="utf-8")
    return experience_from_facts(load_candidate_facts(path))


PROFILE = CandidateSkillsProfile(strong_skills=["java", "spring boot", "kafka"], practical_skills=["docker"],
                                 absent_skills=["redis"], experience_years=5, core_skills=["java"],
                                 skill_weights={"java": 10, "spring boot": 9, "kafka": 7})


def compare(experience, text: str, mandatory: list[str], *, title: str = "Software Engineer", role: str = "backend engineer",
            summary: str = "Backend services"):
    extraction = VacancyExtraction(mandatory_skills=mandatory, role_type=role, short_summary=summary)
    return compare_requirements(extraction, PROFILE, vacancy_title=title, vacancy_text=text, experience=experience)


# --- requirement strength ----------------------------------------------------

@pytest.mark.parametrize("text, strength", [
    ("Experience with Python.", "general"),
    ("Practical Python development experience.", "hands_on"),
    ("Commercial Python experience.", "commercial"),
    ("Three years of commercial Python development; 3+ years with Python.", "years"),
    ("Strong production ownership of Python services.", "advanced"),
    ("Familiarity with Python.", "awareness"),
])
def test_requirement_strength_distinguishes_the_five_phrasings(text, strength):
    assert requirement_strength("python", text) == strength


# --- every experience level ---------------------------------------------------

@pytest.mark.parametrize("skill, text, outcome", [
    ("kafka", "Advanced Kafka internals and cluster tuning.", "partial"),  # commercial: no inferred expertise
    ("hibernate", "5+ years with Hibernate.", "yes"),
    ("python", "Experience with Python.", "yes"),  # personal project
    ("python", "Practical Python development experience.", "yes"),
    ("python", "Commercial Python experience.", "no"),
    ("python", "Three years of commercial Python development.", "no"),
    ("python", "Strong production ownership of Python services.", "no"),
    ("rabbitmq", "Experience with RabbitMQ.", "yes"),  # limited: general usage
    ("rabbitmq", "RabbitMQ administration and cluster design.", "no"),
    ("elasticsearch", "Elasticsearch index design for our search platform.", "no"),
    ("redis", "Hands-on Redis experience.", "no"),  # familiarity
    ("redis", "Familiarity with Redis.", "yes"),
    ("fortran", "Experience with Fortran.", "yes"),  # academic within scope
    ("fortran", "Commercial Fortran experience.", "no"),
    ("temporal", "Experience with Temporal.", "partial"),  # proof of concept
    ("go", "Experience with Go.", None),  # nothing verified: a genuine gap
])
def test_each_level_against_each_requirement_strength(experience, skill, text, outcome):
    assert experience.assess(skill, text)[0] == outcome


# --- deterministic matching ----------------------------------------------------

def test_practical_python_is_not_zero_python_for_an_ai_automation_role(experience):
    text = ("AI Automation Engineer. Experience with Python and LLM APIs. Build workflow automation with external "
            "APIs and persistence.")
    result = compare(experience, text, ["python", "LLM APIs"], title="AI Automation Engineer",
                     role="ai automation engineer", summary="Python LLM workflow automation")
    assert result.technical_blockers == [] and {"python", "llm integration"} <= set(result.matched_mandatory)
    assert result.decision == Decision.POTENTIAL_MATCH  # capped: never a strong JVM match


def test_without_facts_the_same_role_keeps_the_previous_rejection(experience):
    text = "AI Automation Engineer. Experience with Python and LLM APIs."
    result = compare(None, text, ["python", "LLM APIs"], title="AI Automation Engineer",
                     role="ai automation engineer", summary="Python LLM workflow automation")
    assert result.decision == Decision.IGNORE and "python" in result.missing_mandatory


@pytest.mark.parametrize("text", [
    "5+ years of commercial Python development.",
    "Commercial Python experience building production services.",
    "Strong production ownership of Python services.",
])
def test_explicit_commercial_or_years_python_stays_a_blocker(experience, text):
    result = compare(experience, text, ["python"], title="Python Engineer", role="python backend engineer",
                     summary="Python services")
    assert result.decision == Decision.IGNORE
    assert any("personal project" in blocker for blocker in result.technical_blockers)


def test_specialist_ml_and_data_roles_stay_rejected(experience):
    ml = compare(experience, "Machine Learning Engineer: model training with PyTorch. Experience with Python.",
                 ["python", "pytorch", "model training"], title="Machine Learning Engineer",
                 role="machine learning engineer", summary="Model training")
    assert ml.decision == Decision.IGNORE and ml.technical_blockers
    data = compare(experience, "Data engineer. Experience with Python, Spark, Airflow and dbt.",
                   ["python", "spark", "airflow", "dbt"], title="Data Engineer", role="data engineer",
                   summary="Data pipelines")
    assert data.decision == Decision.IGNORE and {"spark", "airflow", "dbt"} <= set(data.missing_mandatory)


def test_unverified_framework_in_a_python_role_is_still_a_mismatch(experience):
    result = compare(experience, "Experience with Python and FastAPI.", ["python", "fastapi"],
                     title="Backend Engineer", role="python backend engineer", summary="FastAPI services")
    assert result.decision == Decision.IGNORE and "fastapi" in result.missing_mandatory


def test_go_only_role_stays_rejected(experience):
    result = compare(experience, "You must have 5+ years of production experience with Go.", ["go"],
                     title="Backend Engineer (Go)", role="go backend engineer", summary="Go services")
    assert result.decision == Decision.IGNORE and result.technical_blockers


def test_limited_and_familiarity_levels_in_scores(experience):
    general = compare(experience, "Java services. Experience with RabbitMQ.", ["java", "rabbitmq"])
    assert "rabbitmq" in general.matched_mandatory
    admin = compare(experience, "Java services. RabbitMQ administration and cluster design.", ["java", "rabbitmq"])
    assert "rabbitmq" in admin.missing_mandatory
    redis = compare(experience, "Java services. Hands-on Redis experience.", ["java", "redis"])
    assert "redis" in redis.missing_mandatory
    poc = compare(experience, "Java services. Experience with Temporal.", ["java", "temporal"])
    assert poc.partial_mandatory == ["temporal"] and "temporal" not in poc.missing_mandatory


def test_commercial_technologies_and_one_way_implications(experience):
    result = compare(experience, "Java, Spring Boot and JPA with RESTful APIs.", ["java", "JPA", "RESTful APIs"])
    assert {"jpa", "rest api"} <= set(result.matched_mandatory) and result.missing_mandatory == []


def test_alternative_languages_are_still_satisfied(experience):
    result = compare(experience, "Experience with one of Go, Rust or Java.", ["java"])
    assert result.technical_blockers == []


def test_verified_total_experience_is_used_for_minimum_years(experience):
    extraction = VacancyExtraction(mandatory_skills=["java"], role_type="backend engineer", short_summary="Java",
                                   minimum_experience_years=6)
    result = compare_requirements(extraction, PROFILE, vacancy_title="Java Engineer", vacancy_text="6+ years Java",
                                  experience=experience)
    assert result.candidate_experience_years == int(experience.total_years) and not result.experience_gap_capped


# --- fresh analysis and cached replay agree ------------------------------------

def _vacancy(text: str, location: str = "Auckland, New Zealand") -> NormalizedVacancy:
    return NormalizedVacancy(source="target_company:ashby:sample", external_id="1", title="AI Integration Engineer",
                             description=text, company="Sample", location=location, employment="Full-time",
                             url="https://example.org/jobs/1", published_at=None)


def _legacy(**updates) -> VacancyEvaluation:
    return VacancyEvaluation(decision=Decision.POTENTIAL_MATCH, summary="AI", decision_reason="partial",
                             matched_points=[], gaps=[], nuances=[], match_percentage=60.0, recommended_resume="java",
                             recommended_cover_template="generic", requirement_logic_version=0).model_copy(update=updates)


@pytest.mark.parametrize("text, blocked", [
    ("Requirements: experience with Python and LLM APIs.", False),
    ("Requirements: 5+ years of commercial Python development.", True),
])
def test_cached_replay_uses_the_same_verified_experience(experience, text, blocked):
    replay = apply_cached_technical_evidence(_vacancy(text), _legacy(), profile=PROFILE, experience=experience)
    fresh = technical_scope(title="AI Integration Engineer", text=text, mandatory=["python"],
                            present={"java", "spring boot", "kafka", "docker"}, experience=experience)[0]
    assert bool(replay.technical_blockers) is blocked and bool(fresh) is blocked


# --- missing or invalid facts ---------------------------------------------------

def test_missing_facts_file_keeps_previous_behaviour(tmp_path):
    assert load_candidate_experience(tmp_path / "absent.yaml") is None


def test_invalid_facts_file_is_reported_once_without_contents(tmp_path, caplog):
    path = tmp_path / "facts.yaml"
    path.write_text("schema_version: 1\ntechnology_experience:\n  - {name: secretdb, level: wizard}\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert load_candidate_experience(path) is None
        assert load_candidate_experience(path) is None
    messages = [r.getMessage() for r in caplog.records if "Candidate facts" in r.getMessage()]
    assert len(messages) == 1 and "secretdb" not in messages[0] and "wizard" not in messages[0]


# --- routing, delivery and caches untouched -------------------------------------

def test_geography_policy_is_unchanged():
    e = VacancyEvaluation(decision=Decision.POTENTIAL_MATCH, summary="AI", decision_reason="m", matched_points=[],
                          gaps=[], nuances=[], match_percentage=70.0, recommended_resume="java",
                          recommended_cover_template="generic")

    def route(location):
        f = assess_application_feasibility(vacancy_text="AI integration", location=location, remote_type="unknown",
                                           visa_sponsorship="unknown", relocation_support="unknown",
                                           location_restrictions=[], work_authorization_requirement="unknown")
        return select_delivery(_vacancy("AI integration", location), e, f).disposition

    assert route("Auckland, New Zealand") == "ROUTINE" and route("London, United Kingdom") == "RETAIN"


def test_matching_is_pure_no_llm_or_storage(experience, monkeypatch):
    import app.llm_client as llm

    monkeypatch.setattr(llm.LLMClient, "_request_content", lambda *a, **k: pytest.fail("no LLM request"))
    compare(experience, "Experience with Python.", ["python"])
    apply_cached_technical_evidence(_vacancy("Experience with Python."), _legacy(), profile=PROFILE, experience=experience)


def test_delivered_vacancy_is_never_redelivered(tmp_path):
    import app.cli as cli
    from app.storage.telegram_delivery import TelegramDeliveryStorage

    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.save_sent(source="target_company:ashby:sample", external_id="1", chat_id="c", message_id=5)
    assert cli._target_company_already_delivered(  # noqa: SLF001
        storage, source="target_company:ashby:sample", external_id="1", chat_id="c")
