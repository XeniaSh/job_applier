"""Research software engineering direction: detection, matching, qualifications, lane and resume fallback.

Fictional candidate facts (a fictional geophysics background) and synthetic vacancies only; no LLM requests.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.candidate_experience import experience_from_facts
from app.candidate_facts import load_candidate_facts
from app.collectors.title_filter import evaluate_title
from app.company_watch.manual_review import (
    NZ_QUOTA_STATE_KEY,
    QUOTA_STATE_KEY,
    RESEARCH_QUOTA_STATE_KEY,
    RESEARCH_REVIEW,
    RESEARCH_REVIEW_ROUTE,
)
from app.models import Decision, VacancyExtraction
from app.requirement_matcher import compare_requirements
from app.research_roles import assess_qualifications, classify_research_role, research_seniority
from app.resume_policy import ResumePolicyInput, decide_resume_variant
from app.skills_profile_loader import CandidateSkillsProfile
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.vacancy_analyzer import RESEARCH_SPONSORSHIP_INFO, VacancyAnalyzer
from tests.test_linkedin_manual_review import CHAT, SOURCE, _Env, _evaluation, _vacancy

FACTS = """\
schema_version: 1
employment:
  - {id: fictional-insurer, domain: insurance, start: "2016-01", end: "2024-12", title: Software Engineer, en: Backend, ru: Бэкенд}
technologies: [java, spring boot, postgresql, rest api, git]
personal_technologies: [python]
technology_experience:
  - {name: python, level: academic, en: seismic modelling scripts, ru: моделирование}
education:
  - {en: Fictional Diploma in Geophysics, ru: Вымышленный диплом, keywords: [geophysics], level: specialist_diploma,
     fields: [geophysics]}
facts:
  - id: fictional-seismic-research
    kind: academic
    tags: [research]
    technologies: [python, scientific computing, numerical modelling, geophysics]
    en: Fictional seismic wave modelling at a fictional observatory.
    ru: Вымышленное моделирование.
"""
PROFILE = CandidateSkillsProfile(strong_skills=["java", "spring boot", "postgresql"], practical_skills=["git", "testing"],
                                 experience_years=8, core_skills=["java"],
                                 skill_weights={"java": 10, "spring boot": 9, "python": 8})


@pytest.fixture
def facts_path(tmp_path, monkeypatch):
    path = tmp_path / "facts.yaml"
    path.write_text(FACTS, encoding="utf-8")
    monkeypatch.setenv("CANDIDATE_FACTS_PATH", str(path))
    return path


@pytest.fixture
def experience(facts_path):
    return experience_from_facts(load_candidate_facts(facts_path))


# --- title gate --------------------------------------------------------------------------------

@pytest.mark.parametrize("title", ["Scientific Python Developer", "Research Computing Support Engineer",
                                   "Research Software Engineering Fellow", "Research Associate",
                                   "Staff Research Software Engineer", "Scientific Programmer",
                                   "Software Engineer, Scientific Computing", "Computational Scientist",
                                   "Research Data Engineer", "Senior Research Software Engineer (Grade 8)"])
def test_research_titles_pass_the_linkedin_title_gate(title):
    decision = evaluate_title(title)
    assert decision.accepted and "research_software_title" in decision.positive_rules


@pytest.mark.parametrize("title", ["Principal Research Software Engineer", "Head of Research Software Engineering",
                                   "Research Software Engineering Intern", "Junior Research Software Engineer"])
def test_research_titles_keep_level_and_management_exclusions(title):
    assert not evaluate_title(title).accepted


@pytest.mark.parametrize("title, accepted", [("Python Developer", False), ("Data Scientist", False),
                                             ("Senior Java Developer", True), ("Staff Software Engineer", False),
                                             ("Technical Support Engineer", False)])
def test_non_research_titles_are_unchanged(title, accepted):
    assert evaluate_title(title).accepted is accepted and "research_software_title" not in evaluate_title(title).positive_rules


# --- detection --------------------------------------------------------------------------------

SOFTWARE_DUTIES = ("You will develop and maintain research software in Python, write unit tests, review code in "
                   "GitHub and build data pipelines and APIs for scientists.")
ACADEMIC_DUTIES = "You will conduct fieldwork, analyse samples and publish papers on glacier dynamics."


def test_research_associate_with_software_responsibilities_is_research():
    assert classify_research_role("Research Associate", SOFTWARE_DUTIES).kind == "description"
    assert classify_research_role("Research Associate", ACADEMIC_DUTIES).kind is None  # purely academic


def test_title_only_ambiguous_research_role_keeps_uncertainty():
    role = classify_research_role("Research Engineer", "")
    assert role.kind == "uncertain" and "unconfirmed" in role.reason


@pytest.mark.parametrize("title", ["Postdoctoral Research Fellow in Hydrology", "PhD Studentship in Climate Modelling",
                                   "Research Scientist, Machine Learning", "Research Engineer, Machine Learning",
                                   "Lecturer in Computational Physics"])
def test_academic_and_ml_research_roles_are_outside_the_direction(title):
    assert not classify_research_role(title, SOFTWARE_DUTIES).is_research


def test_research_software_title_with_ml_team_stays_research():
    assert classify_research_role("Research Software Engineer (Machine Learning)", "").kind == "title"


def test_academic_grades_are_not_commercial_seniority():
    assert research_seniority("Research Associate").label not in {"JUNIOR", "INTERN"}
    assert research_seniority("Staff Research Software Engineer").label != "STAFF_PLUS"
    assert research_seniority("Research Software Engineering Fellow").label != "STAFF_PLUS"
    assert research_seniority("Junior Research Software Engineer").label == "JUNIOR"
    assert research_seniority("Principal Research Software Engineer").label == "STAFF_PLUS"


# --- matching ----------------------------------------------------------------------------------

def compare(experience, mandatory, text, *, research, title="Research Software Engineer"):
    extraction = VacancyExtraction(mandatory_skills=mandatory, role_type="research software engineer",
                                   short_summary="Scientific software")
    return compare_requirements(extraction, PROFILE, vacancy_title=title, vacancy_text=text, experience=experience,
                                research=research)


RESEARCH_TEXT = ("Experience with Python. Experience in scientific computing and numerical modelling. "
                 "Version control with Git.")


def test_research_role_without_java_can_be_strong(experience):
    mandatory = ["python", "scientific computing", "numerical modelling", "git"]
    research = compare(experience, mandatory, RESEARCH_TEXT, research=True)
    assert research.decision == Decision.STRONG_MATCH
    ordinary = compare(experience, mandatory, RESEARCH_TEXT, research=False)
    assert ordinary.decision != Decision.STRONG_MATCH  # unchanged non-research behaviour (JVM evidence required)


def test_research_scoring_is_not_forced_to_potential(experience):
    mandatory = ["python", "scientific computing", "numerical modelling", "git", "mpi", "cuda"]
    result = compare(experience, mandatory, RESEARCH_TEXT + " MPI and CUDA.", research=True)
    assert result.decision != Decision.STRONG_MATCH and "mpi" in result.missing_mandatory  # unverified gaps stay


def test_academic_python_never_counts_as_commercial_python_years(experience):
    text = "At least 5 years of commercial Python development is required."
    result = compare(experience, ["python"], text, research=True)
    assert result.decision == Decision.IGNORE
    assert any("python" in b.lower() for b in result.technical_blockers)


def test_unverified_specialist_languages_stay_gaps(experience):
    result = compare(experience, ["c++", "python"], "Strong C++ required. Experience with Python.", research=True)
    assert result.decision == Decision.IGNORE


def test_java_matching_is_unchanged_by_the_research_flag_default(experience):
    text = "Java and Spring Boot backend services with PostgreSQL."
    extraction = VacancyExtraction(mandatory_skills=["java", "spring boot", "postgresql"], role_type="backend engineer",
                                   short_summary="Backend")
    default = compare_requirements(extraction, PROFILE, vacancy_title="Java Developer", vacancy_text=text,
                                   experience=experience)
    assert default.decision == Decision.STRONG_MATCH


# --- academic qualifications -----------------------------------------------------------------------

@pytest.mark.parametrize("text, hold, note", [
    ("A completed PhD in seismology is required.", True, None),
    ("You will hold a PhD in a physical science.", True, None),
    ("A PhD in a relevant field is desirable.", False, "PhD preferred, not required"),
    ("PhD or equivalent professional experience in research software.", False, "PhD or equivalent experience accepted"),
    ("A Master's degree in physics is required.", False, "Master's degree required; formal equivalence"),
    ("A Master's degree or equivalent is required.", False, "Master's degree or equivalent accepted"),
    ("A degree in geophysics or mathematics is essential.", False, "Required degree field matches the verified degree"),
])
def test_qualification_requirements(text, hold, note):
    result = assess_qualifications(text, degree_level="specialist_diploma", degree_fields=("geophysics",))
    assert (result.hold_reason is not None) is hold
    if note:
        assert any(n.startswith(note) for n in result.notes)


class _Client:
    def __init__(self, mandatory):
        self.mandatory = mandatory

    def extract_vacancy(self, prompt, vacancy):
        return VacancyExtraction(mandatory_skills=self.mandatory, role_type="research software engineer",
                                 short_summary="Scientific software")


def analyze(text, mandatory, completeness="FULL"):
    return VacancyAnalyzer(llm_client=_Client(mandatory), skills_loader=lambda: PROFILE,
                           prompt_loader=lambda: "P").analyze(text, content_completeness=completeness)


def test_mandatory_phd_holds_a_research_card_with_a_reason(facts_path):
    text = f"Title: Research Software Engineer\nDescription:\n{RESEARCH_TEXT} A completed PhD is required."
    result = analyze(text, ["python", "scientific computing", "numerical modelling", "git"])
    assert result.technical_review_points and "PhD" in result.technical_review_points[0]
    assert RESEARCH_SPONSORSHIP_INFO in result.info_items


def test_preferred_phd_does_not_hold_and_research_is_shown(facts_path):
    text = f"Title: Research Software Engineer\nDescription:\n{RESEARCH_TEXT} A PhD is desirable."
    result = analyze(text, ["python", "scientific computing", "numerical modelling", "git"])
    assert result.decision == Decision.STRONG_MATCH and not result.technical_review_points
    assert "Research software direction" in result.info_items and "PhD preferred, not required" in result.info_items


def test_title_only_research_card_stays_potential_with_uncertainty(facts_path):
    result = analyze("Title: Research Engineer\nDescription:\n<not available in LinkedIn email>", [], "PARTIAL")
    assert result.decision == Decision.POTENTIAL_MATCH
    assert any("relevance unconfirmed" in item for item in result.info_items)


def test_scientific_python_title_is_not_a_hard_negative_on_email_cards(facts_path):
    result = analyze("Title: Scientific Python Developer\nDescription:\n<not available in LinkedIn email>", [], "PARTIAL")
    assert result.decision != Decision.IGNORE


# --- resume fallback --------------------------------------------------------------------------------

def test_resume_fallback_without_research_profiles():
    uk = decide_resume_variant(ResumePolicyInput(title="Research Software Engineer", location="London, UK"))
    nz = decide_resume_variant(ResumePolicyInput(title="Scientific Programmer", location="Auckland, New Zealand"))
    ai = decide_resume_variant(ResumePolicyInput(title="Research Software Engineer", location="London, UK",
                                                 description="Build LLM agents and AI automation for scientists."))
    assert (uk.variant.value, uk.specialization) == ("java_backend", "research") and "research fallback" in uk.profile_note
    assert nz.variant.value == "java_backend_nz" and "research_software_nz" in nz.profile_note
    assert ai.variant.value == "ai_backend"


def test_registered_research_profile_is_used():
    profiles = [SimpleNamespace(id="java_backend", market="international", specialization="java", language="en"),
                SimpleNamespace(id="research_software", market="international", specialization="research", language="en")]
    decision = decide_resume_variant(ResumePolicyInput(title="Research Software Engineer", location="London, UK"),
                                     profiles=profiles)
    assert decision.variant.value == "research_software" and decision.profile_note is None


@pytest.mark.parametrize("title, variant", [("Senior Java Developer", "java_backend"),
                                            ("Backend Engineer, Payments", "fintech_backend"),
                                            ("AI Engineer", "ai_backend")])
def test_java_fintech_and_ai_resume_selection_is_unchanged(title, variant):
    description = {"Backend Engineer, Payments": "Payments and card transactions platform.",
                   "AI Engineer": "Build LLM-powered agents and AI automation in Java."}.get(title, "")
    assert decide_resume_variant(ResumePolicyInput(title=title, location="London, UK",
                                                   description=description)).variant.value == variant


# --- research lane -----------------------------------------------------------------------------------

def run(env, lane, *, research_limit=3, general=5, nz=5):
    class Client:
        def send_vacancy_card(self, card):
            env.sent.append(card.external_id)
            env.cards = getattr(env, "cards", []) + [card]
            return SimpleNamespace(message_id=len(env.sent))

    settings = SimpleNamespace(linkedin_manual_review_daily_limit=general, linkedin_manual_review_timezone="Pacific/Auckland",
                               linkedin_manual_review_lookback_days=7, linkedin_manual_review_carryover_daily_limit=None,
                               linkedin_nz_review_daily_limit=nz, linkedin_research_review_daily_limit=research_limit)
    return cli._run_linkedin_manual_review(settings=settings, deliveries=TelegramDeliveryStorage(db_path=env.db),  # noqa: SLF001
                                           telegram_client=Client(), chat_id=CHAT, clock=lambda: env.now[0], lane=lane)


def seed(env, external_id, title, location, decision=Decision.POTENTIAL_MATCH):
    env.seed(_vacancy(external_id, title, location), _evaluation(decision, "Research card; description unavailable."))


def test_research_lane_has_its_own_quota_and_puts_nz_first(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    for i, location in enumerate(["London, UK", "Berlin, Germany", "Amsterdam", "Sydney, Australia"]):
        seed(env, f"r{i}", "Research Software Engineer", location)
    seed(env, "nz", "Scientific Programmer", "Wellington, New Zealand")  # not NZ-lane software title evidence
    report = run(env, "research", research_limit=3)
    assert report.selected[0] == "nz" and len(report.selected) == 3
    assert report.counts()["QUOTA_EXHAUSTED"] == 2  # deferred, kept for later; never silently discarded
    assert len(json.loads(env.storage.get_state(RESEARCH_QUOTA_STATE_KEY))["identities"]) == 3
    assert env.storage.get_state(QUOTA_STATE_KEY) is None  # the Java manual-review quota is untouched
    card = env.cards[0]
    assert card.employment_route == RESEARCH_REVIEW_ROUTE and "does not establish visa sponsorship" in card.info_items[0]


def test_precedence_and_cross_lane_deduplication(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    seed(env, "nzrse", "Research Software Engineer", "Auckland, New Zealand")  # NZ lane evidence: software engineer
    seed(env, "java", "Java Research Software Engineer", "Berlin (Remote)", Decision.STRONG_MATCH)  # general lane
    general, nz = run(env, "general"), run(env, "nz")
    research = run(env, "research")
    assert general.selected == ["java"] and nz.selected == ["nzrse"]
    assert research.selected == []  # both already delivered by an earlier lane: no second card, no second quota
    assert env.sent.count("nzrse") == 1 and env.sent.count("java") == 1
    assert json.loads(env.storage.get_state(NZ_QUOTA_STATE_KEY))["identities"] == [f"{SOURCE}:nzrse"]
    assert env.storage.get_state(RESEARCH_QUOTA_STATE_KEY) is None


def test_research_lane_skips_non_research_and_held_cards(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    seed(env, "java", "Senior Java Developer", "London, UK")
    env.seed(_vacancy("phd", "Research Software Engineer", "London, UK"),
             _evaluation(Decision.POTENTIAL_MATCH, "r", technical_review_points=["Mandatory completed PhD required"]))
    seed(env, "ml", "Research Scientist, Machine Learning", "London, UK")
    outcomes = run(env, "research").by_id()
    assert outcomes["java"].outcome == "NOT_APPLICABLE" and outcomes["ml"].outcome == "NOT_APPLICABLE"
    assert outcomes["phd"].outcome == "RETAIN" and "PhD" in outcomes["phd"].reason
    assert env.sent == []


def test_research_lane_disabled_at_zero(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    seed(env, "r", "Research Software Engineer", "London, UK")
    assert run(env, "research", research_limit=0).enabled is False and env.sent == []
    assert RESEARCH_REVIEW == "RESEARCH_REVIEW"
