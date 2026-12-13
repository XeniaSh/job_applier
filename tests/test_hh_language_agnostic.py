"""Language-agnostic HH lane and language-agnostic full-description matching.

Synthetic vacancies and fictional candidate facts only. The MPL vacancy is a sanitized regression case: a generic
"Разработчик" title, commercial experience in any object-oriented language, the employer's own language MPL, and
C++ / distributed systems as preferred skills.
"""
from __future__ import annotations

import json

import pytest

import app.cli as cli
from app.candidate_experience import CandidateExperience, experience_from_facts
from app.candidate_facts import load_candidate_facts
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.domain_policy import DomainPolicy
from app.company_watch.hh_route import (
    HH_CHECK_MANUALLY,
    HH_LANGUAGE_AGNOSTIC_LABEL,
    HH_LANGUAGE_AGNOSTIC_QUOTA_KEY,
    HH_LANGUAGE_AGNOSTIC_ROUTE,
    HH_ROUTE,
    from_language_agnostic_search,
    load_language_agnostic_searches,
    normalize_search_query,
    route_hh_vacancy,
)
from app.company_watch.manual_review import QUOTA_STATE_KEY, ManualReviewQuota
from app.models import Decision, VacancyExtraction
from app.requirement_evidence import internal_only, language_agnostic_requirement, proprietary_languages
from app.requirement_matcher import compare_requirements
from app.skills_profile_loader import CandidateSkillsProfile
from tests.test_hh_email_discovery import CONSTRAINTS, SOURCE, _Env

AGNOSTIC_QUERY = 'NAME:(разработчик) AND DESCRIPTION:("любом объектно-ориентированном")'
ORDINARY_QUERY = "Java OR Kotlin"


def _vacancy(title, *, query=AGNOSTIC_QUERY, external_id="ru-1", company="Acme", search_id="900000010"):
    meta = {"kind": "hh_email", "salary": {"text": "512,000 – 768,000 ₽ per month"},
            "saved_searches": [{"id": search_id, "query": query}]}
    return NormalizedVacancy(source=SOURCE, external_id=external_id, title=title, company=company, location="Moscow",
                             employment=None, description="", url=f"https://hh.ru/vacancy/{external_id[3:]}",
                             published_at=None, snippet="", alert_query=query,
                             raw_text_preview=json.dumps(meta, ensure_ascii=False), content_completeness="MINIMAL")


QUERIES = frozenset({normalize_search_query(AGNOSTIC_QUERY)})


def _route(vacancy, **kwargs):
    return route_hh_vacancy(vacancy, constraints=CONSTRAINTS,
                            language_agnostic_search=from_language_agnostic_search(vacancy, QUERIES), **kwargs)


# --- saved-search configuration ---------------------------------------------------------------------------------

def test_repository_configuration_loads_the_russian_and_english_searches():
    queries = load_language_agnostic_searches()
    assert len(queries) == 2
    assert all(q == normalize_search_query(q) for q in queries)


def test_missing_configuration_disables_and_invalid_configuration_is_rejected(tmp_path):
    assert load_language_agnostic_searches(tmp_path / "absent.yaml") == frozenset()
    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 2\nqueries: []\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_language_agnostic_searches(bad)
    bad.write_text("queries: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_language_agnostic_searches(bad)


def test_provenance_matches_only_a_configured_search_ignoring_case_spacing_and_quote_style():
    assert from_language_agnostic_search(_vacancy("Разработчик"), QUERIES)
    respaced = _vacancy("Разработчик", query='name:(РАЗРАБОТЧИК)  AND description:(«любом объектно-ориентированном»)')
    assert from_language_agnostic_search(respaced, QUERIES)
    assert not from_language_agnostic_search(_vacancy("Разработчик", query=ORDINARY_QUERY), QUERIES)
    assert not from_language_agnostic_search(_vacancy("Разработчик"), frozenset())


def test_a_configured_saved_search_id_matches_even_when_the_query_text_differs(tmp_path):
    config = tmp_path / "searches.yaml"
    config.write_text("schema_version: 1\nsearch_ids: [900000010]\nqueries: []\n", encoding="utf-8")
    ids = load_language_agnostic_searches(config)
    assert ids == frozenset({"id:900000010"})
    assert from_language_agnostic_search(_vacancy("Разработчик", query="some other text"), ids)
    assert not from_language_agnostic_search(_vacancy("Разработчик", query=ORDINARY_QUERY, search_id="900000004"), ids)


# --- title-only routing (MPL regression) ------------------------------------------------------------------------

def test_mpl_generic_title_from_a_language_agnostic_search_is_capped_check_manually():
    result = _route(_vacancy("Разработчик"))
    assert result.disposition == HH_CHECK_MANUALLY and result.lane == "language_agnostic"
    assert result.reason.startswith(HH_LANGUAGE_AGNOSTIC_LABEL)
    evaluation = result.evaluation
    assert evaluation.decision == Decision.POTENTIAL_MATCH and evaluation.match_percentage is None
    assert evaluation.gaps == [] and evaluation.matched_points == []  # provenance is not evidence
    assert any("not a stated requirement" in item for item in evaluation.info_items)


def test_the_same_generic_title_from_an_ordinary_search_stays_retained():
    result = _route(_vacancy("Разработчик", query=ORDINARY_QUERY))
    assert result.disposition == "RETAIN" and result.lane == "hh"


@pytest.mark.parametrize("title", [
    "Разработчик C++", "Python Developer", "Тестировщик", "QA Engineer", "Менеджер по продажам",
    "Младший разработчик", "Руководитель разработки", "Бизнес-аналитик",
])
def test_unrelated_or_excluded_titles_are_not_rescued_by_the_search(title):
    result = _route(_vacancy(title))
    assert result.disposition == "SKIP" and result.lane == "hh"


def test_domain_exclusion_still_applies_to_the_language_agnostic_search():
    assert _route(_vacancy("Разработчик"), domain_reason="gambling").disposition == "SKIP"


def test_jvm_titles_from_the_search_stay_in_the_ordinary_hh_lane():
    result = _route(_vacancy("Senior Java Developer"))
    assert result.disposition == HH_CHECK_MANUALLY and result.lane == "hh"


# --- pipeline: separate quota of two cards per day --------------------------------------------------------------

def _cycle(env, vacancies, lane):
    class NoLLM:
        def analyze(self, *_a, **_k):
            raise AssertionError("HH cards must not call the LLM analyzer")
    env.pending.enqueue_many(vacancies)
    pipeline = cli._collect_pipeline_items(  # noqa: SLF001
        collectors=[cli.RuntimeCollector(name=SOURCE, collect_fn=lambda: env.pending.due(SOURCE))],
        safe_error_formatter=lambda source, exc: type(exc).__name__)
    cli._analyze_pipeline_items(analyzer=NoLLM(), seen_jobs=env.seen, pipeline=pipeline, limit=20,  # noqa: SLF001
                                skip_seen=True, mark_seen=True, domain_policy=DomainPolicy(),
                                analysis_lookup=env.deliveries.get_prepare_cache, pending_store=env.pending,
                                hh_language_agnostic=lane)
    cli._deliver_pipeline_items(pipeline=pipeline, deliveries=env.deliveries, telegram_client=env,  # noqa: SLF001
                                chat_id="general-chat")
    cli._settle_pending_items(pipeline=pipeline, pending_store=env.pending)  # noqa: SLF001
    pipeline.validate_accounting()
    return pipeline


def _lane(env, clock=lambda: 1_800_000_000.0):
    quota = ManualReviewQuota(env.deliveries, limit=2, state_key=HH_LANGUAGE_AGNOSTIC_QUOTA_KEY,
                              timezone_name="Pacific/Auckland", clock=clock)
    return cli.HHLanguageAgnosticLane(QUERIES, quota)


def test_at_most_two_language_agnostic_cards_per_day_without_using_other_quotas(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    lane = _lane(env)
    pipeline = _cycle(env, [_vacancy("Разработчик", external_id="ru-1"),
                            _vacancy("Программист", external_id="ru-2"),
                            _vacancy("Software Developer", external_id="ru-3"),
                            _vacancy("Senior Java Developer", external_id="ru-4"),
                            _vacancy("Разработчик", query=ORDINARY_QUERY, external_id="ru-5")], lane)
    routes = {card.employment_route for card in env.sent}
    assert len(env.sent) == 3 and routes == {HH_LANGUAGE_AGNOSTIC_ROUTE, HH_ROUTE}
    assert sum(card.employment_route == HH_LANGUAGE_AGNOSTIC_ROUTE for card in env.sent) == 2
    assert len(lane.quota.used()) == 2 and "hh-email:ru-4" not in lane.quota.used()
    decisions = {i.vacancy.external_id: cli._final_delivery_decision(i, None)[0] for i in pipeline.items}  # noqa: SLF001
    assert decisions["ru-4"] == HH_CHECK_MANUALLY and decisions["ru-5"] == "RETAIN"
    assert list(decisions.values()).count("RETAIN") == 2  # the third generic card and the ordinary-search card
    assert env.deliveries.get_state(QUOTA_STATE_KEY) is None  # LinkedIn general quota untouched
    # The next cycle on the same day sends no further language-agnostic card.
    _cycle(env, [_vacancy("Developer", external_id="ru-6")], lane)
    assert len(env.sent) == 3


def test_failed_send_releases_the_slot_and_the_retry_is_delivered_once(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    lane = _lane(env)
    env.fail = True
    _cycle(env, [_vacancy("Разработчик")], lane)
    assert lane.quota.used() == [] and env.pending.counts(SOURCE).retrying == 1


def test_disabled_lane_keeps_generic_titles_retained(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    pipeline = _cycle(env, [_vacancy("Разработчик")], None)
    assert env.sent == []
    assert [cli._final_delivery_decision(i, None)[0] for i in pipeline.items] == ["RETAIN"]  # noqa: SLF001


# --- full-description matching (MPL regression) -----------------------------------------------------------------

FACTS = """\
schema_version: 1
employment:
  - {id: fictional-bank, domain: banking, start: "2017-01", end: "2024-12", title: Software Engineer, en: Backend, ru: Бэкенд}
technologies: [java, kotlin, spring boot, rest api, grpc, kafka, microservices, postgresql, docker, git]
facts:
  - id: fictional-science
    kind: academic
    tags: [science]
    technologies: [fortran, scientific computing, numerical modelling]
    en: Fictional numerical modelling during scientific studies.
    ru: Вымышленное численное моделирование.
"""
FACTS_WITHOUT_SCIENCE = FACTS.split("facts:\n  - id: fictional-science")[0]

PROFILE = CandidateSkillsProfile(strong_skills=["java", "spring boot", "kafka", "postgresql"],
                                 practical_skills=["docker", "git"], experience_years=7, core_skills=["java"],
                                 skill_weights={"java": 10, "spring boot": 9, "kafka": 7})

MPL_TEXT = """Title: Разработчик
Мы разрабатываем платформу на собственном языке программирования MPL. Опыт работы с MPL не требуется — научим.
Требования:
- Коммерческий опыт разработки на любом объектно-ориентированном языке программирования;
- Хорошая математическая подготовка;
- Опыт работы с базами данных;
- Docker;
- Понимание принципов работы компьютерных сетей;
- Системы контроля версий (Git).
Будет плюсом:
- Знание C++;
- Опыт проектирования распределённых систем.
"""
MPL_MANDATORY = ["commercial experience with an object-oriented programming language", "mathematics", "databases",
                 "docker", "computer networks", "git", "MPL"]


def _experience(tmp_path, facts=FACTS) -> CandidateExperience:
    path = tmp_path / "facts.yaml"
    path.write_text(facts, encoding="utf-8")
    return experience_from_facts(load_candidate_facts(path))


def _compare(tmp_path, text, mandatory, optional=(), *, facts=FACTS, title="Разработчик"):
    extraction = VacancyExtraction(mandatory_skills=list(mandatory), optional_skills=list(optional),
                                   role_type="software developer", short_summary="Platform development")
    return compare_requirements(extraction, PROFILE, vacancy_title=title, vacancy_text=text,
                                experience=_experience(tmp_path, facts))


def test_mpl_full_description_is_no_longer_ignored(tmp_path):
    result = _compare(tmp_path, MPL_TEXT, MPL_MANDATORY, ["c++", "distributed systems"])
    assert result.decision == Decision.POTENTIAL_MATCH  # networking is only partially evidenced
    assert {"object-oriented programming", "mathematics", "databases", "docker", "git"} <= set(result.matched_mandatory)
    assert result.partial_mandatory == ["networking"]
    assert result.missing_mandatory == []  # MPL is learned on the job, not a missing skill
    assert "c++" in result.optional_missing  # preferred, not mandatory
    assert result.technical_blockers == []


def test_the_extraction_losing_the_oop_requirement_does_not_lose_it(tmp_path):
    result = _compare(tmp_path, MPL_TEXT, ["databases", "docker", "git"])
    assert "object-oriented programming" in result.matched_mandatory


def test_language_agnostic_requirements_are_strong_eligible_without_java_in_the_vacancy(tmp_path):
    text = ("Требования: коммерческий опыт разработки на любом объектно-ориентированном языке; опыт работы с базами "
            "данных; Docker; Git.")
    result = _compare(tmp_path, text, ["object-oriented programming", "databases", "docker", "git"])
    assert result.decision == Decision.STRONG_MATCH


def test_without_an_explicit_language_agnostic_statement_the_jvm_cap_remains(tmp_path):
    text = "Требования: опыт работы с базами данных; Docker; Git."
    result = _compare(tmp_path, text, ["databases", "docker", "git"])
    assert result.decision != Decision.STRONG_MATCH


def test_named_alternative_languages_are_not_language_agnostic():
    assert language_agnostic_requirement("Experience with Java or Python.") is None
    assert language_agnostic_requirement("Опыт разработки на Go или Rust.") is None
    assert language_agnostic_requirement("Commercial experience in any object-oriented language.") == \
        "object-oriented programming"
    assert language_agnostic_requirement("Fluent English; customers may write in any language.") is None
    assert language_agnostic_requirement("Коммерческий опыт разработки на любом языке.") == \
        "general-purpose programming language"


@pytest.mark.parametrize("text, mandatory", [
    ("Коммерческий опыт разработки на любом объектно-ориентированном языке. Обязательно: 3+ года коммерческой "
     "разработки на C++.", ["object-oriented programming", "c++"]),
    ("Experience in any object-oriented language. Required: 5+ years of commercial Python development.",
     ["object-oriented programming", "python"]),
])
def test_genuinely_incompatible_mandatory_languages_still_block_strong(tmp_path, text, mandatory):
    result = _compare(tmp_path, text, mandatory)
    assert result.decision != Decision.STRONG_MATCH


def test_low_level_network_programming_stays_a_gap(tmp_path):
    text = "Коммерческий опыт на любом объектно-ориентированном языке. Сетевое программирование на сокетах, TCP/IP."
    result = _compare(tmp_path, text, ["object-oriented programming", "socket programming", "tcp ip"])
    assert "low-level network programming" in result.missing_mandatory
    assert "networking" not in result.partial_mandatory


def test_generic_networking_without_application_level_evidence_is_missing(tmp_path):
    facts = FACTS.replace("rest api, grpc, kafka, microservices, ", "")
    profile = PROFILE.model_copy(update={"strong_skills": ["java", "spring boot", "postgresql"],
                                         "skill_weights": {"java": 10, "spring boot": 9}})
    extraction = VacancyExtraction(mandatory_skills=MPL_MANDATORY, role_type="software developer",
                                   short_summary="Platform development")
    result = compare_requirements(extraction, profile, vacancy_title="Разработчик", vacancy_text=MPL_TEXT,
                                  experience=_experience(tmp_path, facts))
    assert "networking" in result.missing_mandatory


def test_mathematics_needs_the_scientific_numerical_evidence(tmp_path):
    result = _compare(tmp_path, MPL_TEXT, MPL_MANDATORY, facts=FACTS_WITHOUT_SCIENCE)
    assert "mathematics" in result.missing_mandatory


def test_a_proprietary_language_with_required_prior_experience_stays_a_requirement(tmp_path):
    text = ("Мы используем собственный язык программирования Zeta. Обязателен опыт разработки на Zeta от 2 лет. "
            "Коммерческий опыт на любом объектно-ориентированном языке.")
    assert proprietary_languages(text) == set()
    result = _compare(tmp_path, text, ["object-oriented programming", "zeta"])
    assert "zeta" in result.missing_mandatory


def test_proprietary_language_detection():
    assert proprietary_languages(MPL_TEXT) == {"mpl"}
    assert proprietary_languages("We build on our own programming language Quill; we will teach you.") == {"quill"}
    assert proprietary_languages("Experience with Java and Kotlin.") == set()


def test_internally_used_technologies_are_not_requirements_of_the_candidate():
    text = "Наш стек: C++, PostgreSQL. Требования: опыт с базами данных."
    assert internal_only("c++", text)
    assert not internal_only("c++", "Обязательно знание C++. Мы используем C++.")


def test_internal_stack_in_a_language_agnostic_vacancy_is_optional(tmp_path):
    text = ("Наш стек: C++, Rust. Требования: коммерческий опыт разработки на любом объектно-ориентированном языке; "
            "базы данных; Docker; Git.")
    result = _compare(tmp_path, text, ["c++", "rust", "databases", "docker", "git"])
    assert "c++" not in result.missing_mandatory and "rust" not in result.missing_mandatory
    assert result.decision == Decision.STRONG_MATCH


def test_ordinary_java_vacancy_behaviour_is_unchanged(tmp_path):
    text = "Требования: Java, Spring Boot, Kafka, PostgreSQL, Docker."
    result = _compare(tmp_path, text, ["java", "spring boot", "kafka", "postgresql", "docker"],
                      title="Senior Java Developer")
    assert result.decision == Decision.STRONG_MATCH
    assert "object-oriented programming" not in result.matched_mandatory  # nothing injected without the statement


def test_mpl_through_the_full_analyzer_is_a_potential_match_without_paid_calls(tmp_path, monkeypatch):
    from app.vacancy_analyzer import VacancyAnalyzer

    experience = _experience(tmp_path)
    monkeypatch.setattr("app.candidate_experience.load_candidate_experience", lambda *a, **k: experience)

    class Extraction:  # stands in for the LLM: no network, no paid call
        def extract_vacancy(self, prompt, vacancy):
            return VacancyExtraction(mandatory_skills=MPL_MANDATORY, optional_skills=["c++", "distributed systems"],
                                     role_type="software developer", short_summary="Platform on the MPL language")

    analyzer = VacancyAnalyzer(llm_client=Extraction(), skills_loader=lambda: PROFILE, prompt_loader=lambda: "")
    evaluation = analyzer.analyze(MPL_TEXT, content_completeness="FULL")
    assert evaluation.decision == Decision.POTENTIAL_MATCH
    assert evaluation.technical_blockers == [] and evaluation.technical_review_points == []
    assert not any("mpl" in gap.casefold() for gap in evaluation.gaps)
