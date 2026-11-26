"""Synthetic requirement evidence, never private candidate data or live calls."""
from dataclasses import replace
import pytest

from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.models import TargetCompany
from app.company_watch.selection_policy import apply_cached_technical_evidence, select_delivery
from app.models import Decision, VacancyEvaluation, VacancyExtraction
from app.requirement_matcher import compare_requirements
from app.skills_profile_loader import CandidateSkillsProfile
from app.vacancy_analyzer import VacancyAnalyzer


def profile():
    return CandidateSkillsProfile(strong_skills=["java", "spring boot", "kafka", "postgresql"],
        practical_skills=["kotlin", "docker", "kubernetes"], absent_skills=[], experience_years=7,
        core_skills=["java"], aliases={"golang": ["go"]},
        skill_weights={"java": 10, "kafka": 7, "spring boot": 9})


def vacancy(title="Senior Java Backend Engineer", text="Java backend services", location="Remote", source="target_company:greenhouse:sample"):
    return NormalizedVacancy(source=source, external_id="100", title=title, description=text,
        company="Sample", location=location, employment="Full-time", url="https://example.org/jobs/100", published_at=None)


def evaluation(**updates):
    return VacancyEvaluation(decision=Decision.STRONG_MATCH, summary="Backend", decision_reason="match",
        matched_points=["java"], gaps=[], nuances=[], match_percentage=86.4,
        recommended_resume="java", recommended_cover_template="generic").model_copy(update=updates)


def selection(v, e=None, company=None):
    e = e or evaluation()
    f = assess_application_feasibility(vacancy_text=v.description, location=v.location,
        remote_type=e.remote_type, visa_sponsorship=e.visa_sponsorship,
        relocation_support=e.relocation_support, location_restrictions=e.location_restrictions,
        work_authorization_requirement=e.work_authorization_requirement)
    return select_delivery(v, e, f, company=company)


@pytest.mark.parametrize("language", ["go", "golang", "c++", "python"])
def test_mandatory_implementation_language_cannot_be_compensated(language):
    extracted = VacancyExtraction(mandatory_skills=["java", "kafka", "spring boot", language],
        role_type="Backend Engineer", short_summary="Backend")
    result = compare_requirements(extracted, profile(), vacancy_title="Senior Java Backend Engineer")
    assert result.match_percentage > 85
    assert result.decision == Decision.IGNORE
    assert result.technical_blockers


@pytest.mark.parametrize("text", [
    "Experience in one or more general purpose programming languages: Golang, Python, C++, Java.",
    "Experience in one or more general purpose programming languages; Golang, Python, C++, Java.",
    "Experience with Java or Go.", "Опыт одного из языков: Java, Kotlin, Go.",
])
def test_java_satisfies_language_alternative_even_when_extractor_flattens(text):
    extracted = VacancyExtraction(mandatory_skills=["golang", "python", "c++", "java"],
        role_type="Backend Engineer", short_summary="Backend")
    # Exact Reddit alternative covers all four; smaller clauses must not erase
    # independently extracted skills not covered by that clause.
    if "one or more" not in text:
        extracted.mandatory_skills = ["java", "golang"]
    result = compare_requirements(extracted, profile(), vacancy_text=text)
    assert result.missing_mandatory == []
    assert result.match_percentage == 100
    assert result.decision != Decision.IGNORE


def test_structured_alternative_skills_count_once_and_preferred_is_optional():
    extracted = VacancyExtraction(mandatory_skills=["java", "go"],
        mandatory_skill_alternatives=[["java", "go"]], optional_skill_alternatives=[["kafka", "rabbitmq"]],
        role_type="Backend Engineer", short_summary="Backend")
    result = compare_requirements(extracted, profile())
    assert result.matched_mandatory == ["java"]
    assert result.matched_optional == ["kafka"]
    assert result.total_possible_score == 12.1
    assert result.match_percentage == 100
    result = compare_requirements(extracted.model_copy(update={"mandatory_skill_alternatives": []}), profile(),
        vacancy_text="Experience with Java; Go is a plus.")
    assert result.missing_mandatory == []
    assert result.optional_missing == ["golang"]
    assert result.decision != Decision.IGNORE


def test_or_does_not_erase_independent_mandatory_requirement_or_and():
    extracted = VacancyExtraction(mandatory_skills=["java", "golang"], role_type="Backend", short_summary="Backend")
    for text in ["Experience with Java and Go.", "Experience with Java or Go.\nGo experience is required."]:
        result = compare_requirements(extracted, profile(), vacancy_text=text)
        assert result.decision == Decision.IGNORE
        assert "golang" in result.missing_mandatory


def test_preferred_section_cannot_erase_later_minimum_requirement():
    extracted = VacancyExtraction(mandatory_skills=["java", "golang"], role_type="Backend", short_summary="Backend")
    result = compare_requirements(extracted, profile(), vacancy_text=
        "Preferred qualifications:\nGo is a plus.\nMinimum qualifications:\nGo experience is required.")
    assert result.decision == Decision.IGNORE
    assert "golang" in result.missing_mandatory


def test_pinterest_security_specialization_is_skip_even_with_backend_title_override():
    extracted = VacancyExtraction(mandatory_skills=["aws security architecture", "terraform", "cloud governance"],
        role_type="Security Software Engineer", short_summary="Security Operations")
    class Client:
        def extract_vacancy(self, **kwargs):
            return extracted
    analyzer = VacancyAnalyzer(Client(), profile, lambda: "synthetic")
    e = analyzer.analyze("Title: Senior Java Backend Security Software Engineer\nDescription:\n"
        "Security Operations. Design AWS security architecture with Terraform infrastructure-as-code.")
    assert e.decision == Decision.IGNORE
    assert e.technical_blockers
    assert selection(vacancy(), e).disposition == "SKIP"


def test_reddit_legacy_alternatives_score_is_withheld_without_fabricated_rescoring():
    v = vacancy(title="Senior Software Engineer - Messaging", text=
        "Experience in one or more general purpose programming languages; Golang, Python, C++, Java. "
        "Implement features and optimizations to distributed messaging systems.", location="Remote - United States")
    old = evaluation(gaps=["c++", "golang", "python"], nuances=["Full-time employment", "Healthcare benefits"])
    current = apply_cached_technical_evidence(v, old, profile=profile())
    assert current.gaps == [] and current.match_percentage is None
    assert current.nuances == []
    assert current.technical_review_points  # Kafka usage does not prove broker development
    assert current.decision == Decision.POTENTIAL_MATCH
    assert selection(v, current).disposition == "RETAIN"
    assert old.gaps == ["c++", "golang", "python"] and old.match_percentage == 86.4


@pytest.mark.parametrize("location,text,expected", [
    ("United States", "Remote. Must be based in the US. No relocation assistance.", "RETAIN"),
    ("Remote - United States", "Java backend remote services", "RETAIN"),
    ("Germany", "Java backend remote role; countries not specified", "RETAIN"),
    ("Remote", "Java backend. Remote worldwide.", "ROUTINE"),
    ("Auckland, New Zealand", "Java backend. Sponsorship not specified.", "ROUTINE"),
    ("London", "Java backend. We offer visa sponsorship.", "ROUTINE"),
    ("Tallinn", "Java backend. Relocation assistance available.", "ROUTINE"),
    ("US", "Must be based in the US. Relocation assistance. No visa sponsorship.", "RETAIN"),
    ("US", "Must be based in the US. We offer visa sponsorship.", "ROUTINE"),
])
def test_delivery_route_separate_from_personal_eligibility(location, text, expected):
    v = vacancy(location=location, text=text)
    result = selection(v)
    assert result.disposition == expected
    assert result.technical_fit == "MATCH"
    assert result.employment_evidence in {"SUPPORTED", "UNKNOWN", "RESTRICTED"}


def test_priority_unknown_route_preserved_but_not_explicit_restriction():
    company = TargetCompany(name="Sample", priority="A", language="russian", cis_employer=True,
        relocation_status="unknown", watcher_type="greenhouse", ats="greenhouse",
        job_board_url="https://job-boards.greenhouse.io/sample", role_keywords=["java"])
    v = vacancy(text="Java backend; remote work", location="Kazakhstan")
    assert selection(v, company=company).disposition == "ROUTINE"
    assert selection(vacancy(text=v.description, location=v.location, source="habr")).disposition == "ROUTINE"
    v = replace(v, description="Java backend. Remote only from Kazakhstan.")
    assert selection(v, evaluation(remote_type="country_limited"), company=company).disposition == "RETAIN"


def test_java_ai_backend_is_preserved_but_python_ml_specialization_is_not():
    for title, skills, expected in [
        ("Senior Java Backend Engineer - AI integration", ["java", "spring boot", "kafka"], Decision.STRONG_MATCH),
        ("Python Machine Learning Engineer", ["python", "kafka", "kubernetes"], Decision.IGNORE),
    ]:
        extracted = VacancyExtraction(mandatory_skills=skills, role_type=title, short_summary="Build services",
            responsibilities=["Backend integration with LLM APIs"])
        result = compare_requirements(extracted, profile(), vacancy_title=title)
        assert result.decision == expected


def test_go_english_verb_and_backend_language_examples_do_not_invent_must_haves():
    v = vacancy(text="Hands-on coding experience and operational excellence go hand-in-hand.\n"
        "Experience with a modern backend language such as Go, Kotlin, Java, or similar, "
        "and/or modern frontend technologies such as TypeScript and React.")
    current = apply_cached_technical_evidence(v, evaluation(), profile=profile())
    assert current.technical_blockers == []
    assert current.decision == Decision.STRONG_MATCH


def test_habr_explicit_cft_core_is_not_compensated_by_java_overlap():
    v = vacancy(title="Java разработчик со знанием платформы ЦФТ", source="habr", text=
        "Обязательные требования: знание платформы ЦФТ. Java, Spring, PostgreSQL. Можно удаленно.")
    e = apply_cached_technical_evidence(v, evaluation(), profile=profile())
    assert e.decision == Decision.IGNORE
    assert e.technical_blockers == ["Mandatory CFT banking-platform specialization is not evidenced"]
    assert selection(v, e).disposition == "SKIP"
    # Ordinary banking and mention of a client's platform do not establish this must-have.
    generic = vacancy(source="habr", text="Java backend payments. Клиенты используют ЦФТ.")
    assert apply_cached_technical_evidence(generic, evaluation(), profile=profile()).decision == Decision.STRONG_MATCH


def test_unavailable_skills_profile_does_not_invent_specialist_capability_or_absence(monkeypatch):
    import app.company_watch.selection_policy as policy
    from app.skills_profile_loader import SkillsProfileLoadError
    def unavailable():
        raise SkillsProfileLoadError("synthetic unavailable profile")
    monkeypatch.setattr(policy, "load_candidate_skills", unavailable)
    v = vacancy(title="Java разработчик со знанием платформы ЦФТ", source="habr")
    e = policy.apply_cached_technical_evidence(v, evaluation())
    assert e.decision == Decision.POTENTIAL_MATCH
    assert e.technical_blockers == []
    assert e.technical_review_points == ["Technical profile unavailable for core-requirement verification"]
    assert selection(v, e).disposition == "RETAIN"


def test_final_delivery_record_respects_existing_skip_without_falsifying_technical_fit():
    from app.company_watch.application_recommendation import ApplicationRecommendation
    v = vacancy(text="Java backend. Remote worldwide.")
    f = assess_application_feasibility(vacancy_text=v.description, location=v.location)
    result = select_delivery(v, evaluation(), f,
        recommendation=ApplicationRecommendation("SKIP", ["excluded seniority: LEAD_MANAGER"]))
    assert result.disposition == "SKIP"
    assert result.technical_fit == "MATCH" and result.employment_evidence == "SUPPORTED"
    assert result.reason == "excluded seniority: LEAD_MANAGER"
