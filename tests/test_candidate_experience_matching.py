"""Verified experience levels in vacancy matching. Fictional candidate facts and synthetic vacancies only."""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.candidate_experience import (
    CandidateExperience,
    experience_from_facts,
    load_candidate_experience,
    required_years,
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
    ("hibernate", "5+ years with Hibernate.", "partial"),  # commercial use is not technology-specific years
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
    assert any(blocker.endswith("python experience; not verified at that level") for blocker in result.technical_blockers)
    assert not any(level in " ".join(result.technical_blockers) for level in ("personal", "academic", "familiar"))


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


@pytest.mark.parametrize("framework", ["django", "flask"])
def test_unverified_framework_in_an_ordinary_python_backend_role_stays_a_mismatch(experience, framework):
    result = compare(experience, f"Experience with Python and {framework}.", ["python", framework],
                     title="Python Developer", role="python backend developer", summary="Web services")
    assert result.decision == Decision.IGNORE


# --- applied AI roles: Python web frameworks are learnable gaps -------------------------------

AI_TEXT = ("AI Engineer: build LLM applications and agents. Уверенное владение Python и практический опыт "
           "backend-разработки. Опыт с FastAPI или сопоставимым Python-фреймворком.")


@pytest.mark.parametrize("framework", ["fastapi", "django", "flask"])
def test_unverified_framework_in_an_applied_ai_role_is_an_ordinary_gap(experience, framework):
    result = compare(experience, AI_TEXT.replace("FastAPI", framework), ["python", framework, "LLM APIs"],
                     title="AI Engineer (LLM / Agents)", role="ai engineer", summary="LLM agents and integrations")
    assert result.decision == Decision.POTENTIAL_MATCH and not result.technical_blockers
    assert framework in result.missing_mandatory and framework not in result.matched_mandatory  # never claimed
    assert "python" in result.matched_mandatory


@pytest.mark.parametrize("text", [
    "AI Engineer. От 3 лет коммерческого опыта разработки на Python. Опыт с FastAPI.",
    "AI Engineer. Commercial Python experience with FastAPI services.",
    "AI Engineer. At least three years of Python experience; FastAPI.",
])
def test_commercial_or_multi_year_python_still_blocks_applied_ai_roles(experience, text):
    result = compare(experience, text, ["python", "fastapi"], title="Senior AI Engineer (Python / LLM)",
                     role="ai engineer", summary="LLM agents")
    assert result.decision == Decision.IGNORE and result.technical_blockers


def test_general_commercial_engineering_years_do_not_block_an_applied_ai_role(experience):
    text = "Опыт коммерческой разработки от 3 лет. " + AI_TEXT
    assert requirement_strength("python", text) == "hands_on"  # the years sentence does not name Python
    result = compare(experience, text, ["python", "fastapi", "LLM APIs"], title="AI Engineer", role="ai engineer",
                     summary="LLM applications")
    assert result.decision == Decision.POTENTIAL_MATCH and not result.technical_blockers


def test_specialist_or_non_framework_conflicts_are_not_relaxed(experience):
    ml = compare(experience, "Machine Learning Engineer for LLM training. Experience with Python and FastAPI.",
                 ["python", "fastapi"], title="ML Engineer (LLM)", role="machine learning engineer",
                 summary="Model training")
    assert ml.decision == Decision.IGNORE
    go = compare(experience, "AI Engineer. Experience with Python, FastAPI and Go.", ["python", "fastapi", "go"],
                 title="AI Engineer", role="ai engineer", summary="LLM agents")
    assert go.decision == Decision.IGNORE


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


# --- total, domain and technology-specific duration ----------------------------

KOTLIN_PROFILE = CandidateSkillsProfile(strong_skills=["java", "spring boot"], practical_skills=["kotlin"],
                                        core_skills=["java", "spring boot"], experience_years=5,
                                        skill_weights={"java": 10, "kotlin": 5})


def _years(experience, text: str, mandatory: list[str]):
    extraction = VacancyExtraction(mandatory_skills=mandatory, role_type="backend engineer", short_summary="Backend")
    return compare_requirements(extraction, KOTLIN_PROFILE, vacancy_title="Backend Engineer", vacancy_text=text,
                                experience=experience)


def test_total_experience_never_proves_years_with_a_secondary_technology(experience):
    result = _years(experience, "Java services. 7+ years of Kotlin development.", ["java", "kotlin"])
    assert "kotlin" in result.partial_mandatory and "kotlin" not in result.matched_mandatory  # unverified, not claimed
    general = _years(experience, "Java services. Experience with Kotlin.", ["java", "kotlin"])
    assert "kotlin" in general.matched_mandatory  # plain experience is still matched


def test_core_skill_years_count_only_up_to_the_verified_total(experience):
    assert "java" in _years(experience, "5+ years of Java development.", ["java"]).matched_mandatory
    longer = _years(experience, "10+ years of Java development.", ["java"])
    assert "java" in longer.partial_mandatory  # beyond the verified total: unverified


def test_verified_commercial_technology_with_years_is_partial_not_satisfied(experience):
    result = _years(experience, "Java services. 5+ years with Hibernate.", ["java", "hibernate"])
    assert result.partial_mandatory == ["hibernate"]


# --- non-JVM stack terms: only genuine mandatory requirements -------------------

def _stack(experience, *, mandatory, optional=(), title="Backend Engineer", role="backend engineer",
           summary="Backend services", text="", alternatives=()):
    extraction = VacancyExtraction(mandatory_skills=list(mandatory), optional_skills=list(optional),
                                   mandatory_skill_alternatives=[list(a) for a in alternatives],
                                   role_type=role, short_summary=summary)
    return compare_requirements(extraction, PROFILE, vacancy_title=title, vacancy_text=text, experience=experience)


def test_missing_optional_framework_does_not_reject(experience):
    result = _stack(experience, mandatory=["java", "kafka"], optional=["django"], summary="Backend with Python and Django",
                    text="Java and Kafka services. Nice to have: Django.")
    assert result.decision != Decision.IGNORE


def test_framework_mentioned_only_as_an_example_does_not_reject(experience):
    result = _stack(experience, mandatory=["python", "llm integration", "django"], title="AI Integration Engineer",
                    role="ai integration engineer",
                    text="Experience with Python and LLM APIs, using frameworks like Django or similar.")
    assert result.decision == Decision.POTENTIAL_MATCH and "django" not in result.missing_mandatory


def test_one_missing_alternative_with_a_supported_one_does_not_reject(experience):
    result = _stack(experience, mandatory=["go", "python", "llm integration"], alternatives=[("go", "python")],
                    title="AI Backend Engineer", role="ai backend engineer",
                    text="Backend experience in Go or Python. Experience with LLM APIs.")
    assert result.decision == Decision.POTENTIAL_MATCH and not result.technical_blockers


def test_genuine_mandatory_framework_still_rejects(experience):
    result = _stack(experience, mandatory=["python", "django"], title="Python Developer", role="python developer",
                    text="Strong Django experience is required. Experience with Python.")
    assert result.decision == Decision.IGNORE and "django" in result.missing_mandatory


def test_academic_programming_is_not_specialist_domain_expertise(experience):
    ml = _stack(experience, mandatory=["python", "model training"], title="Machine Learning Engineer",
                role="machine learning engineer", text="Model training and evaluation. Experience with Python.")
    assert ml.decision == Decision.IGNORE and ml.technical_blockers
    from app.company_watch.domain_policy import excluded_domain_reason, load_domain_policy
    policy = load_domain_policy(Path("config/discovery_policy.yaml"))
    assert excluded_domain_reason(company="Binance", policy=policy)  # trading/crypto exclusion unchanged


# --- spelled-out year requirements (Python-based applied AI roles) ---------------------------

@pytest.mark.parametrize("text", [
    "Опыт разработки на Python не менее трёх лет.",
    "At least three years of Python experience.",
    "Python, промышленная разработка от трёх лет (FastAPI, asyncio).",
])
def test_spelled_out_or_industrial_python_years_stay_a_blocker(experience, text):
    result = compare(experience, text, ["python"], title="AI Engineer", role="ai engineer",
                     summary="Python LLM services")
    assert result.decision == Decision.IGNORE
    assert any(blocker.endswith("python experience; not verified at that level") for blocker in result.technical_blockers)


def test_general_engineering_years_are_not_a_python_years_requirement(experience):
    text = "Опыт коммерческой разработки от трёх лет. Знание Python и LLM API."
    assert requirement_strength("python", text) == "general"
    result = compare(experience, text, ["python", "LLM APIs"], title="AI Engineer", role="ai engineer",
                     summary="Python LLM workflow automation")
    assert result.technical_blockers == [] and result.decision == Decision.POTENTIAL_MATCH


def test_spelled_out_years_count_like_digits():
    assert required_years("java", "Опыт работы с Java не менее пяти лет.") == 5
    assert required_years("java", "Five years of Java.") == 5
    assert required_years("java", "С 2022 года работаем на Java.") is None


def test_flattened_bullet_list_keeps_a_years_python_requirement_mandatory(experience):
    # Habr detail text is one line: one item's open alternative ("или аналогичных платформ") must not
    # make the whole list, and the years-based Python requirement in it, optional.
    text = ("Навыки: Python, LLM, FastAPI. Что ожидаем: - От 3 лет коммерческого опыта разработки на Python. "
            "- Уверенное владение Python: асинхронный код, типизация. - Опыт работы с Docker и базовое понимание "
            "Kubernetes или аналогичных платформ. - Практический опыт разработки AI-агентов и LLM-based решений.")
    result = compare(experience, text, ["python", "fastapi", "LLM APIs"], title="Senior AI Engineer (Python / LLM)",
                     role="ai engineer", summary="LLM agents")
    assert result.decision == Decision.IGNORE
    assert any("several years of python" in b for b in result.technical_blockers)
