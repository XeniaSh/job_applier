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


def test_mandatory_phd_rejects_a_research_card_with_a_reason(facts_path):
    text = f"Title: Research Software Engineer\nDescription:\n{RESEARCH_TEXT} A completed PhD is required."
    result = analyze(text, ["python", "scientific computing", "numerical modelling", "git"])
    assert result.decision == Decision.IGNORE
    assert result.technical_blockers and "PhD" in result.technical_blockers[0] and "PhD" in result.decision_reason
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


# --- academic research false positives vs research software engineering (RMIT HERG / Bose regression) -------

HERG_TITLE = "Research Fellow (Level A) in HERG Ion Channel Simulations"
AGENTIC_TITLE = "Research Engineer — Agentic Audio ML Workflows"
# Synthetic paraphrase of an academic molecular-dynamics fellowship: mandatory PhD (or about to complete one),
# specialised biophysics simulation experience, research outputs, no software engineering duties.
HERG_TEXT = f"""Title: {HERG_TITLE}
Description:
The project describes inactivation and drug modulation mechanisms of a cardiac potassium channel with advanced
molecular dynamics methods on supercomputers, alongside structural and functional experiments.
The applicant must:
Hold (or be about to complete) a PhD in physics, physical chemistry or a closely related discipline
Have a research background in computation in biophysics or condensed matter physics
Have experience in atomistic simulations of membrane protein systems
Have experience in molecular dynamics simulations of biophysical problems using existing packages
Have strong skills in supercomputing on CPUs and GPUs and scripting in a Unix environment
Work with experimental collaborators towards high impact publications
Have experience in paper writing and conference presentation of research findings
"""
# Synthetic engineering-for-research role: builds automation, agentic tooling and infrastructure for an audio ML
# research team; Python, PyTorch and CUDA are required.
AGENTIC_TEXT = f"""Title: {AGENTIC_TITLE}
Description:
You will design and build agentic automation workflows and internal tools that help our audio research team run
experiments. You will develop and maintain data pipelines, services and APIs, deploy them on GPU infrastructure,
write automated tests and take part in code reviews.
Requirements:
Strong Python and experience with PyTorch.
Experience with CUDA and GPU clusters.
Experience building LLM agent frameworks and tool integrations.
"""
ENGINEERING_FELLOW_TEXT = """Title: Research Fellow
Description:
You will develop and maintain research software in Python for a hydrology group, review code in GitHub, write unit
tests and build data pipelines and APIs used by scientists. A degree in a quantitative field is required.
"""


def test_title_only_academic_fellowship_named_by_a_scientific_topic_is_not_research():
    role = classify_research_role(HERG_TITLE, "")
    assert role.kind is None and role.academic and "scientific topic" in role.reason
    assert classify_research_role("Research Assistant in Glacier Dynamics", "").academic
    assert classify_research_role("Research Fellow, Molecular Dynamics", "").academic


@pytest.mark.parametrize("title", ["Research Fellow", "Research Associate", "Research Engineer",
                                   "Research Fellow, Climate Data Infrastructure",
                                   "Research Associate - Scientific Computing"])
def test_research_fellow_and_associate_titles_are_not_blanket_excluded(title):
    role = classify_research_role(title, "")
    assert role.kind == "uncertain" and not role.academic


def test_title_only_academic_fellowship_is_rejected_by_the_analyzer(facts_path):
    result = analyze(f"Title: {HERG_TITLE}\nDescription:\n<not available in LinkedIn email>", [], "PARTIAL")
    assert result.decision == Decision.IGNORE
    assert "Research position rejected" in result.decision_reason and result.technical_blockers


def test_full_academic_fellowship_is_rejected_for_phd_and_specialised_experience(facts_path):
    assert classify_research_role(HERG_TITLE, HERG_TEXT).academic
    result = assess_qualifications(HERG_TEXT, degree_level="specialist_diploma", degree_fields=("geophysics",))
    assert result.hold_reason and "about to complete" in result.hold_reason
    assert {"molecular dynamics", "biophysics", "atomistic simulations"} <= set(result.domain_gaps)
    analysed = analyze(HERG_TEXT, ["molecular dynamics", "python"])
    assert analysed.decision == Decision.IGNORE and analysed.technical_blockers


@pytest.mark.parametrize("text", [
    "Requirements:\nPhD in computational physics\nExperience with Python",
    "Essential criteria:\nA doctoral degree in chemistry",
    "Applicants must hold a PhD in physics or be about to complete one.",
    "PhD awarded or near completion in a relevant discipline.",
    "Candidates who have submitted their PhD thesis are encouraged to apply; a PhD is essential.",
    "Python developer\nPhD required\nGit",
])
def test_mandatory_phd_including_near_completion_is_a_rejection(text):
    assert assess_qualifications(text).hold_reason is not None


def test_phd_students_as_users_are_not_a_degree_requirement():
    assert assess_qualifications("Requirements:\nExperience supporting PhD students with research code").hold_reason is None
    assert assess_qualifications("You will have experience supervising doctoral students.").hold_reason is None


@pytest.mark.parametrize("text, note", [
    ("A PhD is optional; strong engineering experience matters more.", "PhD preferred, not required"),
    ("PhD or equivalent professional experience in research software.", "PhD or equivalent experience accepted"),
    ("Requirements:\nPhD or equivalent industry experience\nPython", "PhD or equivalent experience accepted"),
    ("Desirable:\nA PhD in a physical science", None),
])
def test_optional_or_equivalent_phd_is_allowed(text, note):
    result = assess_qualifications(text)
    assert result.hold_reason is None
    if note:
        assert note in result.notes


def test_research_fellow_with_software_engineering_duties_stays_research(facts_path):
    assert classify_research_role("Research Fellow", ENGINEERING_FELLOW_TEXT).kind == "description"
    result = analyze(ENGINEERING_FELLOW_TEXT, ["python", "git"])
    assert result.decision != Decision.IGNORE and "Research software direction" in result.info_items


def test_numerical_modelling_background_is_not_evidence_of_unrelated_scientific_or_gpu_experience(experience):
    mandatory = ["python", "molecular dynamics", "biophysics", "hpc", "gpu computing", "cuda"]
    text = "Python. Molecular dynamics. Biophysics. HPC. GPU computing. CUDA."
    result = compare(experience, mandatory, text, research=True)
    for skill in ("molecular dynamics", "biophysics", "hpc", "gpu computing", "cuda"):
        assert skill not in result.matched_mandatory
    assert result.decision != Decision.STRONG_MATCH
    gaps = assess_qualifications("Requirements:\nExperience in molecular dynamics and biophysics",
                                 degree_fields=("geophysics",)).domain_gaps
    assert gaps == ("molecular dynamics", "biophysics")


def test_own_degree_field_and_software_for_a_domain_are_not_domain_gaps():
    assert assess_qualifications("Requirements:\nExperience in geophysics",
                                 degree_fields=("geophysics",)).domain_gaps == ()
    assert assess_qualifications("Requirements:\nExperience building software for bioinformatics teams").domain_gaps == ()
    assert assess_qualifications("Experience with scientific data in any domain, such as genomics, is required.",
                                 ).domain_gaps == ()


def test_domain_requirement_on_an_explicit_rse_title_is_held_not_rejected(facts_path):
    text = (f"Title: Research Software Engineer\nDescription:\n{RESEARCH_TEXT}\nRequirements:\n"
            "Experience in computational chemistry")
    result = analyze(text, ["python", "scientific computing", "numerical modelling", "git"])
    assert result.decision != Decision.IGNORE
    assert any("computational chemistry" in point for point in result.technical_review_points)


def test_engineering_for_research_role_is_not_rejected_for_ml_or_research_terminology(experience, facts_path):
    role = classify_research_role(AGENTIC_TITLE, AGENTIC_TEXT)
    assert role.kind == "description" and not role.academic
    assert assess_qualifications(AGENTIC_TEXT).hold_reason is None
    # Python, PyTorch, CUDA and GPU requirements are evaluated one by one; backend/LLM experience covers none.
    result = compare(experience, ["python", "pytorch", "cuda", "gpu", "llm"], AGENTIC_TEXT, research=True,
                     title=AGENTIC_TITLE)
    for skill in ("pytorch", "cuda", "gpu"):
        assert skill not in result.matched_mandatory
    assert result.decision != Decision.STRONG_MATCH


def test_title_only_engineering_for_research_card_is_kept_with_unverified_ml_requirements(facts_path):
    result = analyze(f"Title: {AGENTIC_TITLE}\nDescription:\n<not available in LinkedIn email>", [], "PARTIAL")
    assert result.decision == Decision.POTENTIAL_MATCH and not result.technical_blockers
    assert any("PyTorch, CUDA/GPU" in item and "LLM experience does not satisfy" in item for item in result.info_items)


@pytest.mark.parametrize("title", ["Research Software Engineer", "Scientific Software Engineer", "Scientific Programmer",
                                   "Software Engineer, Scientific Computing", "Computational Research Engineer"])
def test_research_software_titles_are_preserved(title, facts_path):
    assert classify_research_role(title, "").kind == "title"
    result = analyze(f"Title: {title}\nDescription:\n<not available in LinkedIn email>", [], "PARTIAL")
    assert result.decision != Decision.IGNORE


def test_research_lane_drops_the_academic_fellowship_and_keeps_engineering_cards(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    seed(env, "herg", HERG_TITLE, "Melbourne, VIC")  # an evaluation stored before this fix
    seed(env, "agentic", AGENTIC_TITLE, "Japan")
    seed(env, "rse", "Scientific Software Engineer", "London, UK")
    outcomes = run(env, "research", research_limit=3).by_id()
    assert outcomes["herg"].outcome == "NOT_APPLICABLE" and "scientific topic" in outcomes["herg"].reason
    assert outcomes["agentic"].outcome == RESEARCH_REVIEW and outcomes["rse"].outcome == RESEARCH_REVIEW
    assert "herg" not in env.sent
