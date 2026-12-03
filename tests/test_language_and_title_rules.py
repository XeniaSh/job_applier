"""Mandatory spoken-language guard, HH title false negatives and mixed Java/DevOps titles (synthetic)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.company_watch.analysis_cache import vacancy_description_hash
from app.company_watch.domain_policy import DomainPolicy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.hh_route import HH_CHECK_MANUALLY, hh_title_decision, route_hh_vacancy
from app.company_watch.language_requirements import mandatory_language_requirement
from app.company_watch.manual_review import title_jvm_evidence
from app.company_watch.selection_policy import select_delivery
from app.models import Decision
from tests.test_hh_email_discovery import CONSTRAINTS, _hh_vacancy
from tests.test_linkedin_manual_review import SOURCE, _Env, _evaluation, _vacancy


@pytest.mark.parametrize("title,description,language", [
    ("Java Backend Engineer - Mandarin Speaking", "", "mandarin"),
    ("German-speaking Java Developer", "", "german"),
    ("Java Developer - Japanese Bilingual", "", "japanese"),
    ("Java Developer", "Fluent Japanese required.", "japanese"),
    ("Java Developer", "Native Korean speaker required.", "korean"),
    ("Java Developer", "German C1 mandatory.", "german"),
    ("Java Developer", "Business-level Mandarin required.", "mandarin"),
    ("Java Developer", "Fluent English and Mandarin required.", "mandarin"),
    ("Java-разработчик", "Требования: свободный немецкий язык.", "german"),
    ("Java Developer", "We are looking for a German-speaking engineer.", "german"),
    ("Java Entwickler (m/w/d)", "Fließend Deutsch und gute Englischkenntnisse.", "german"),
])
def test_mandatory_unsupported_language_is_detected(title, description, language):
    found = mandatory_language_requirement(title, description)
    assert found is not None and found.language == language
    assert found.reason.startswith(f"mandatory unsupported spoken language: {language.capitalize()}")


@pytest.mark.parametrize("title,description", [
    ("Java Developer", "Mandarin is a plus."),
    ("Java Developer", "German preferred."),
    ("Java Developer", "Optional Japanese."),
    ("Java Developer", "Knowledge of German is an advantage."),
    ("Java Developer", "Fluent English or Mandarin required."),  # English satisfies the alternative
    ("Java Developer", "Excellent English is required; German would be a plus."),
    ("Java Developer", "Свободный английский обязателен, немецкий будет плюсом."),
    ("Java Developer at Deutsche Bank", "Tokyo office, Japan. Chinese market experience required."),  # company/location
    ("Senior Java Developer", "Java, Python, Go and Kotlin. Fluent English required."),  # programming languages
    ("Java Developer", "Polish your skills; you must polish the code."),
    ("Java Developer", "Fluent Russian required."),  # supported language
    ("Java Developer", "You will build services for our German-speaking customers."),  # not a candidate requirement
])
def test_optional_alternative_and_non_language_mentions_are_not_requirements(title, description):
    assert mandatory_language_requirement(title, description) is None


def test_priority_market_route_cannot_bypass_the_language_guard():
    evaluation = _evaluation(reason="Explicit Java + backend signals in title; job description is unavailable.")
    mandarin = _vacancy("4490089024", "Java Backend Engineer - Mandarin Speaking", "Auckland, New Zealand (On-site)",
                        company="Global Wave Group")
    feasibility = assess_application_feasibility(location=mandarin.location)
    selection = select_delivery(mandarin, evaluation, feasibility)
    assert selection.disposition == "SKIP" and "Mandarin" in selection.reason
    plain = _vacancy("nz", "Java Software Developer", "Wellington, New Zealand (Hybrid)")
    assert select_delivery(plain, evaluation, assess_application_feasibility(location=plain.location)).disposition \
        == "ROUTINE"  # NZ priority route unchanged without a language requirement


def test_mandarin_false_positive_is_not_delivered_through_the_pipeline(monkeypatch):
    vacancy = _vacancy("4490089024", "Java Backend Engineer - Mandarin Speaking", "Auckland, New Zealand (On-site)",
                       company="Global Wave Group")
    evaluation = _evaluation(reason="Explicit Java + backend signals in title; job description is unavailable.")
    pipeline = cli._collect_pipeline_items(  # noqa: SLF001
        collectors=[cli.RuntimeCollector(name=SOURCE, collect_fn=lambda: [vacancy])],
        safe_error_formatter=lambda source, exc: "error")
    seen = SimpleNamespace(is_seen=lambda source, external_id: True, mark_seen=lambda source, external_id: None)
    lookup = lambda source, external_id: {  # noqa: E731
        "evaluation_json": evaluation.model_dump_json(),
        "vacancy_json": json.dumps({"description_hash": vacancy_description_hash(vacancy)})}

    class NoLLM:
        def analyze(self, *args, **kwargs):
            raise AssertionError("no LLM call expected")

    monkeypatch.setattr(cli, "_priority_companies", lambda: {})
    cli._analyze_pipeline_items(analyzer=NoLLM(), seen_jobs=seen, pipeline=pipeline, limit=20,  # noqa: SLF001
                                skip_seen=True, mark_seen=False, telegram_min_match="STRONG",
                                domain_policy=DomainPolicy(), analysis_lookup=lookup)
    item = next(i for i in pipeline.items if i.vacancy)
    assert item.analysis_result.decision == Decision.STRONG_MATCH and item.telegram_eligible is False
    decision, reason = cli._final_delivery_decision(item, None)  # noqa: SLF001
    assert decision == "SKIP" and "mandatory unsupported spoken language: Mandarin" in reason


def test_manual_review_route_cannot_bypass_the_language_guard(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("de", "Java Developer (German speaking)", "Germany (Remote)"), _evaluation())
    env.seed(_vacancy("ok", "Java Developer", "Germany (Remote)"), _evaluation())
    outcome = env.run().by_id()
    assert outcome["de"].outcome == "SKIP" and "language exclusion" in outcome["de"].reason
    assert env.sent == ["ok"]


def test_hh_route_applies_the_language_guard():
    result = route_hh_vacancy(_hh_vacancy("Java-разработчик (Japanese speaking)"), constraints=CONSTRAINTS)
    assert result.disposition == "SKIP" and "Japanese" in result.reason


@pytest.mark.parametrize("title,category", [
    ("Java Spring (Финтех)", "jvm_stack_title"),  # ru-140014326
    ("AI - разработчик", "ai_engineering"),  # ru-139263957
    ("AI – разработчик", "ai_engineering"),
    ("AI-разработчик", "ai_engineering"),
    ("Kotlin / Spring Boot", "jvm_stack_title"),
])
def test_confirmed_hh_title_false_negatives_become_candidates(title, category):
    decision = hh_title_decision(title)
    assert decision.outcome == "CANDIDATE" and decision.category == category
    assert route_hh_vacancy(_hh_vacancy(title), constraints=CONSTRAINTS).disposition == HH_CHECK_MANUALLY


@pytest.mark.parametrize("title,outcome", [
    ("Java", "RETAIN"),  # a single stack word is not enough role evidence
    ("Преподаватель Java Spring", "RETAIN"),
    ("Java Spring Teacher", "RETAIN"),
    ("Аналитик Java Spring", "REJECT"),
    ("Auto QA-инженер (Java)", "REJECT"),
    ("Менеджер по продажам AI - решений", "REJECT"),
    ("Python - разработчик", "REJECT"),
    ("Junior Java Spring", "REJECT"),
])
def test_hh_exclusions_are_preserved(title, outcome):
    assert hh_title_decision(title).outcome == outcome


@pytest.mark.parametrize("title,tier", [
    ("Software Engineer Java & DevOps (m/w/d)", 1),
    ("Java Developer / DevOps Engineer", 1),
    ("Java Developer (DevOps, Kubernetes)", 1),
    ("Java Backend Developer", 0),
])
def test_mixed_java_software_and_devops_titles_keep_java_evidence(title, tier):
    evidence = title_jvm_evidence(title)
    assert evidence is not None and evidence.tier == tier


@pytest.mark.parametrize("title", ["DevOps Engineer (Java)", "Java DevOps", "SRE Java", "QA Engineer Java",
                                   "Java Developer Android", "Java Data Engineer / DevOps"])
def test_devops_only_and_other_non_backend_titles_stay_excluded(title):
    assert title_jvm_evidence(title) is None


def test_mixed_java_devops_card_reaches_manual_review(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("rocken", "Software Engineer Java & DevOps (m/w/d)", "Bern", company="Rocken"), _evaluation())
    outcome = env.run().by_id()["rocken"]
    assert outcome.outcome == "MANUAL_REVIEW" and "additional DevOps responsibilities" in outcome.reason


@pytest.mark.parametrize("description,language", [
    ("Fluent German required, French a plus.", "german"),
    ("Fluent German required, but French is a plus.", "german"),
    ("Fluent German required, English or French a plus.", "german"),
    ("Свободный немецкий обязателен, французский будет плюсом.", "german"),
])
def test_optional_language_does_not_cancel_a_mandatory_one(description, language):
    found = mandatory_language_requirement("Java Developer", description)
    assert found is not None and found.language == language


@pytest.mark.parametrize("title,description", [
    ("Java Developer", "English or German required."),
    ("Java Developer", "Fluent English or German required, French a plus."),
    ("Java Developer", "Fluent Mandarin, Cantonese or English."),  # list of alternatives incl. English
    ("Java Developer", "Mandarin is a plus, English required."),
    ("Java Developer (Japanese)", ""),  # ambiguous parenthetical: never excluded on its own
    ("Java Developer – Japanese Market", ""),
])
def test_alternatives_and_ambiguous_title_mentions_stay_deliverable(title, description):
    assert mandatory_language_requirement(title, description) is None


def test_explicit_parenthetical_requirement_in_title_is_still_excluded():
    found = mandatory_language_requirement("Java Developer (Japanese speaking)", "")
    assert found is not None and found.language == "japanese" and found.source == "title"
