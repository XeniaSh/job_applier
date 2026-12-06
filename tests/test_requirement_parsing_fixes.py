"""Optional markers, alternatives, illustrative lists, skill normalization and explanations.

Synthetic candidate and vacancy data only.
"""
from __future__ import annotations

import pytest

from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.selection_policy import apply_cached_technical_evidence, select_delivery
from app.models import Decision, VacancyEvaluation, VacancyExtraction
from app.requirement_evidence import language_clauses, only_illustrative, resolve_requirement_logic, technical_scope
from app.requirement_matcher import candidate_present_skills, compare_requirements
from app.skills_profile_loader import CandidateSkillsProfile
from app.vacancy_analyzer import _conflicting_stack_reason


def profile(**updates) -> CandidateSkillsProfile:
    data = dict(strong_skills=["java", "spring boot", "rest api", "kafka", "postgresql"],
                practical_skills=["kotlin", "docker", "kubernetes"], absent_skills=["redis"], experience_years=7,
                core_skills=["java"], aliases={}, skill_weights={"java": 10, "spring boot": 9, "rest api": 6})
    data.update(updates)
    return CandidateSkillsProfile(**data)


PRESENT = {"java", "kotlin", "spring boot", "rest api", "kafka", "postgresql", "docker", "kubernetes"}


def blockers(text: str, mandatory: list[str] | None = None) -> list[str]:
    extraction = VacancyExtraction(mandatory_skills=mandatory or [], role_type="backend", short_summary="Backend services")
    resolved = resolve_requirement_logic(extraction, PRESENT, text)
    return technical_scope(title="Software Engineer", text=text, mandatory=resolved.mandatory_skills, present=PRESENT)[0]


def summary(text: str) -> list[tuple[tuple[str, ...], bool, bool]]:
    return [(tuple(h), p, a) for _, h, p, a, _ in language_clauses(text)]


# --- optional markers -------------------------------------------------------

@pytest.mark.parametrize("text", [
    "- (Bonus) Experience with Rust",
    "Bonus: experience with Rust",
    "You bring backend experience with typed languages, ideally with exposure to C# and .NET.",
    "Experience with Rust is a plus.",
    "Experience with Rust would be advantageous.",
    "Rust experience is desirable.",
    "Rust experience would be highly regarded.",
    "Optional: Rust.",
    "Nice to have: Rust",
    "Rust preferred.",
    "Preferably some Rust experience.",
    "Будет плюсом опыт с Rust",
    "Желательно знание Rust",
    "Опыт с Rust приветствуется",
])
def test_optional_markers_never_create_a_language_blocker(text):
    assert blockers(text) == []
    assert all(preferred for _, preferred, _ in summary(text))


def test_optional_heading_covers_following_lines_until_a_requirements_heading():
    text = "Nice to have:\nExperience with Scala\nRequirements:\nExperience with Ruby"
    assert summary(text) == [(("scala",), True, False), (("ruby",), False, False)]
    assert blockers(text) == ["Mandatory implementation language is not evidenced: ruby"]


@pytest.mark.parametrize("text, required", [
    ("Strong Ruby experience required, Rust is a plus.", "ruby"),
    ("Strong Ruby experience, ideally Rust.", "ruby"),
    ("You must have production Ruby experience. Rust would be a bonus.", "ruby"),
    ("Обязательно: опыт с Ruby.\nБудет плюсом знание Rust.", "ruby"),
])
def test_optional_marker_scope_does_not_soften_a_nearby_mandatory_requirement(text, required):
    assert blockers(text) == [f"Mandatory implementation language is not evidenced: {required}"]


def test_trailing_marker_after_a_plain_list_covers_the_whole_list():
    assert summary("Experience with Python, Go, or Rust is a plus.")[0][1] is True
    assert blockers("Experience with Python, Go, or Rust is a plus.") == []


# --- alternatives and illustrative lists -----------------------------------

@pytest.mark.parametrize("text", [
    "Proficiency in at least one programming language such as Python, Java, Go, C++, or C#.",
    "Experience with backend systems at scale using technologies like Python, Kotlin, AWS, MySQL, and Kubernetes.",
    "Experience with languages like Python or Kotlin.",
    "Experience with one of Java, Go or Rust.",
])
def test_alternative_languages_are_satisfied_by_a_supported_alternative(text):
    assert blockers(text) == []


def test_open_language_list_is_not_a_must_have():
    text = "Comfort with Python, TypeScript or similar languages."
    assert summary(text) == [(("python", "typescript"), True, True)]
    assert blockers(text) == []


def test_single_language_example_is_not_a_must_have():
    assert blockers("Experience with technologies like Python, AWS and MySQL.") == []


@pytest.mark.parametrize("text, blocker", [
    ("Deep SQL proficiency and strong skills in Python or Scala for data pipelines.", "python"),
    ("You must have 5+ years of production experience with Go.", "golang"),
    ("Strong Ruby on Rails experience is required.", "ruby"),
    ("Experience with C++ and Rust in low-latency systems.", "c++"),
])
def test_genuine_mandatory_incompatible_languages_still_block(text, blocker):
    assert f"Mandatory implementation language is not evidenced: {blocker}" in blockers(text)


def test_illustrative_extracted_skills_become_optional_but_real_requirements_stay():
    text = ("You have a track record of building distributed systems using technologies like AWS, MySQL and "
            "Kubernetes. Strong Kafka experience is required. Strong AWS skills are required for the second team.")
    assert only_illustrative("mysql", text) and only_illustrative("kubernetes", text)
    assert not only_illustrative("kafka", text) and not only_illustrative("aws", text)  # AWS also stated as required
    extraction = VacancyExtraction(mandatory_skills=["mysql", "kafka", "aws"], role_type="backend", short_summary="Backend services")
    resolved = resolve_requirement_logic(extraction, PRESENT, text)
    assert resolved.mandatory_skills == ["kafka", "aws"] and "mysql" in resolved.optional_skills


def test_illustrative_list_does_not_turn_missing_examples_into_gaps():
    text = "Experience developing backend services using technologies like AWS, MySQL and Kubernetes."
    extraction = VacancyExtraction(mandatory_skills=["java", "aws", "mysql"], role_type="backend engineer",
                                   short_summary="Java backend services")
    result = compare_requirements(extraction, profile(), vacancy_title="Backend Engineer",
                                  vacancy_text="Java backend services. " + text)
    assert result.missing_mandatory == [] and "java" in result.matched_mandatory


# --- skill normalization ---------------------------------------------------

@pytest.mark.parametrize("variant", ["REST", "REST API", "REST APIs", "RESTful API", "RESTful APIs", "RESTful services"])
def test_rest_variants_match_verified_rest_api_experience(variant):
    extraction = VacancyExtraction(mandatory_skills=["java", variant], role_type="backend", short_summary="Java backend")
    result = compare_requirements(extraction, profile(), vacancy_title="Java Developer", vacancy_text="Java backend")
    assert "rest api" in result.matched_mandatory and result.missing_mandatory == []


def test_generic_api_mentions_are_not_rest_evidence():
    extraction = VacancyExtraction(mandatory_skills=["java", "APIs", "GraphQL APIs"], role_type="backend",
                                   short_summary="Java backend")
    result = compare_requirements(extraction, profile(), vacancy_title="Java Developer", vacancy_text="Java backend")
    assert "rest api" not in result.matched_mandatory and result.missing_mandatory


@pytest.mark.parametrize("variant, canonical", [
    ("Postgres", "postgresql"), ("K8s", "kubernetes"), ("Apache Kafka", "kafka"), ("Spring Framework", "spring"),
    ("Spring", "spring"), ("SQL", "sql"), ("relational databases", "relational databases"), ("RDBMS", "relational databases"),
])
def test_technology_variants_and_one_way_implications(variant, canonical):
    extraction = VacancyExtraction(mandatory_skills=["java", variant], role_type="backend", short_summary="Java backend")
    result = compare_requirements(extraction, profile(), vacancy_title="Java Developer", vacancy_text="Java backend")
    assert canonical in result.matched_mandatory


def test_general_experience_never_implies_a_specific_technology():
    present = candidate_present_skills(profile())
    assert {"spring", "sql", "relational databases"} <= present  # implied by Spring Boot / PostgreSQL
    assert not {"mysql", "hibernate", "jpa", "spring boot"} & candidate_present_skills(
        profile(strong_skills=["java", "spring", "sql"], practical_skills=[]))
    assert "redis" not in present
    assert "sql" not in candidate_present_skills(profile(absent_skills=["sql"]))  # explicit absence wins


# --- explanations ----------------------------------------------------------

def test_conflicting_stack_reason_names_technologies_not_the_job_title():
    extraction = VacancyExtraction(mandatory_skills=["python", "scala", "spark"], role_type="senior software engineer",
                                   short_summary="Data infrastructure")
    reason = _conflicting_stack_reason(extraction, "senior software engineer python scala")
    assert reason == "Required stack: Python; no Java/JVM requirement was identified."
    assert "senior software engineer" not in reason.lower()
    go = VacancyExtraction(mandatory_skills=["golang", "grpc"], role_type="backend", short_summary="Backend services")
    assert _conflicting_stack_reason(go, "golang").startswith("Required stack: Go")


def test_conflicting_stack_reason_falls_back_to_signals_or_unknown():
    empty = VacancyExtraction(mandatory_skills=[], role_type="senior software engineer", short_summary="Backend services")
    assert _conflicting_stack_reason(empty, "senior software engineer typescript react").startswith(
        "Vacancy stack signals: TypeScript, React")
    assert _conflicting_stack_reason(empty, "senior software engineer") == \
        "Primary stack is unknown; no Java/JVM requirement was identified."


# --- cached replay, routing and delivery -----------------------------------

def _vacancy(text: str, location: str = "Auckland, New Zealand") -> NormalizedVacancy:
    return NormalizedVacancy(source="target_company:ashby:sample", external_id="1", title="Senior Software Engineer",
                             description=text, company="Sample", location=location, employment="Full-time",
                             url="https://example.org/jobs/1", published_at=None)


def _legacy(**updates) -> VacancyEvaluation:
    return VacancyEvaluation(decision=Decision.POTENTIAL_MATCH, summary="Backend", decision_reason="partial",
                             matched_points=["java"], gaps=["rest apis", "distributed systems"], nuances=[],
                             match_percentage=60.0, recommended_resume="java", recommended_cover_template="generic",
                             requirement_logic_version=0).model_copy(update=updates)


def test_cached_legacy_replay_drops_optional_blocker_and_variant_gap():
    text = "Requirements:\n- Java and Spring Boot services\n- (Bonus) Experience with Rust"
    current = apply_cached_technical_evidence(_vacancy(text), _legacy(), profile=profile())
    assert current.decision == Decision.POTENTIAL_MATCH and current.technical_blockers == []
    assert current.gaps == ["distributed systems"]  # "rest apis" is the verified REST API skill


def test_cached_legacy_replay_keeps_genuine_mandatory_blocker():
    text = "Requirements:\n- You must have 5+ years of production experience with Go."
    current = apply_cached_technical_evidence(_vacancy(text), _legacy(), profile=profile())
    assert current.decision == Decision.IGNORE
    assert current.technical_blockers == ["Mandatory implementation language is not evidenced: golang"]


def test_logic_v2_cached_blockers_are_not_rewritten_without_fresh_analysis():
    stored = _legacy(requirement_logic_version=2, decision=Decision.IGNORE,
                     technical_blockers=["Mandatory implementation language is not evidenced: rust"])
    current = apply_cached_technical_evidence(_vacancy("- (Bonus) Experience with Rust"), stored, profile=profile())
    assert current.decision == Decision.IGNORE and current.technical_blockers == stored.technical_blockers


def _selection(text: str, location: str):
    e = VacancyEvaluation(decision=Decision.STRONG_MATCH, summary="Backend", decision_reason="match",
                          matched_points=["java"], gaps=[], nuances=[], match_percentage=90.0,
                          recommended_resume="java", recommended_cover_template="generic")
    f = assess_application_feasibility(vacancy_text=text, location=location, remote_type="unknown",
                                       visa_sponsorship="unknown", relocation_support="unknown",
                                       location_restrictions=[], work_authorization_requirement="unknown")
    return select_delivery(_vacancy(text, location), e, f)


def test_geography_and_routing_policy_is_unchanged():
    text = "Java backend services. (Bonus) Experience with Rust."
    assert _selection(text, "Auckland, New Zealand").disposition == "ROUTINE"  # NZ priority market
    held = _selection(text, "London, United Kingdom")
    assert held.disposition == "RETAIN" and held.reason.startswith("Non-priority location")


def test_delivered_vacancy_is_never_redelivered_after_a_changed_decision(tmp_path):
    import app.cli as cli
    from app.storage.telegram_delivery import TelegramDeliveryStorage

    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.save_sent(source="target_company:ashby:sample", external_id="1", chat_id="c", message_id=5)
    assert cli._target_company_already_delivered(  # noqa: SLF001
        storage, source="target_company:ashby:sample", external_id="1", chat_id="c")


def test_example_abbreviation_does_not_split_the_clause_or_create_blockers():
    text = ("We're looking for strong software engineers with significant production backend experience "
            "(e.g. Java, Python), ideally combined with a strong platform or infrastructure background. "
            "Strong engineering background in mainstream languages like Java or Python (preferably Python).")
    assert blockers(text) == []
    clauses = [(tuple(h), p, a) for _, h, p, a, _ in language_clauses(text)]
    assert (("java", "python"), False, True) in clauses  # "(e.g. Java, Python)" is an example list
    # "i.e." restates, it does not give examples: both languages stay required.
    assert set(blockers("Production backend experience (i.e. Go, Rust), required for the storage team.")) == {
        "Mandatory implementation language is not evidenced: golang",
        "Mandatory implementation language is not evidenced: rust"}
