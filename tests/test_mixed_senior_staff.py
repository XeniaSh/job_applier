"""Explicitly approved alternative levels: manual stretch, never a tier rewrite."""
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.collectors.title_filter import evaluate_title, is_mixed_senior_staff
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.candidate_constraints import CandidateConstraints, CandidateConstraintsLoadError
from app.company_watch.seniority import classify_seniority
from app.models import VacancyEvaluation
from app.storage.seen_jobs import SeenJobsStorage
from app.storage.telegram_delivery import TelegramDeliveryStorage


@pytest.mark.parametrize("title", [
    "Senior/Staff Java Engineer (Uzum Market)", "Senior / Staff Kotlin Backend Engineer",
    "Staff/Senior Java Developer", "Senior or Staff Backend Engineer", "Staff or Senior Java Backend Engineer",
])
def test_explicit_alternatives_pass_title_gate_without_changing_original_level(title):
    assert is_mixed_senior_staff(title)
    assert evaluate_title(title).accepted
    assert classify_seniority(title).label == "STAFF_PLUS"


@pytest.mark.parametrize("title", [
    "Staff Java Engineer", "Principal Java Engineer", "Senior Staff Java Engineer",
    "Senior/Staff/Principal Java Engineer", "Senior/Staff Java Engineering Manager",
    "Senior/Staff Java TeamLead", "Senior/Staff Java Руководитель команды",
    "Junior/Senior/Staff Java Engineer", "Senior/Staff Java Research Scientist",
])
def test_pure_upper_tiers_extra_levels_management_and_unrelated_roles_stay_rejected(title):
    assert not is_mixed_senior_staff(title)
    assert not evaluate_title(title).accepted


@pytest.mark.parametrize("decision,description,excluded,expected,deliver", [
    ("STRONG_MATCH", "Java backend. Remote worldwide.", False, "CHECK_MANUALLY", True),
    ("STRONG_MATCH", "Java backend. Remote only from the US.", False, "CHECK_MANUALLY", False),
    ("IGNORE", "Java backend. Mandatory unsupported specialization.", False, "SKIP", False),
    ("STRONG_MATCH", "Java backend. Remote worldwide.", True, "SKIP", False),
])
def test_shared_runtime_keeps_manual_stretch_and_existing_technical_geo_and_candidate_vetoes(
    tmp_path, monkeypatch, decision, description, excluded, expected, deliver,
):
    constraints = CandidateConstraints(known_languages=["english", "russian"], requires_visa_sponsorship=True,
        open_to_relocation=True, open_to_remote_worldwide=True, target_seniority=["SENIOR", "MID"],
        stretch_seniority=[] if excluded else ["STAFF_PLUS"],
        excluded_seniority=["JUNIOR", "LEAD_MANAGER", *(["STAFF_PLUS"] if excluded else [])])
    monkeypatch.setattr(cli, "load_candidate_constraints", lambda: constraints)
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    seen = SeenJobsStorage(tmp_path / "jobs.db")
    monkeypatch.setattr(cli, "TelegramDeliveryStorage", lambda: storage)
    v = NormalizedVacancy("uzum", "1958", "Senior/Staff Java Engineer (Uzum Market)", "Uzum", "Ташкент",
        None, description, "https://people.uzum.com/career/ru/vacancies/1958", None, content_completeness="FULL")
    # Targeted reconsideration of a previously title-filtered identity, not a reset.
    seen.mark_seen(v.source, v.external_id)
    calls, cards = [], []
    class Analyzer:
        def analyze(self, *args, **kwargs):
            calls.append(True)
            return VacancyEvaluation(decision=decision, summary="Synthetic technical evidence", recommended_resume="java",
                recommended_cover_template="generic", requirement_logic_version=2)
    def process():
        pipeline = cli._collect_pipeline_items(collectors=[cli.RuntimeCollector("uzum", lambda: [v])],
            safe_error_formatter=lambda *a: "error")
        cli._analyze_pipeline_items(analyzer=Analyzer(), seen_jobs=seen, pipeline=pipeline, limit=1,
            skip_seen=True, mark_seen=True, analysis_lookup=storage.get_prepare_cache)
        return pipeline
    p = process()
    item = p.items[0]
    assert item.vacancy.title == v.title
    assert item.recommendation.label == expected
    assert item.telegram_eligible == deliver
    assert item.analysis_result.decision.value == decision  # technical result stays independent
    assert item.analysis_result.warning_signals[0]["code"] == "mixed_seniority"
    cli._deliver_pipeline_items(pipeline=p, deliveries=storage, chat_id="test",
        telegram_client=SimpleNamespace(send_vacancy_card=lambda card: cards.append(card) or SimpleNamespace(message_id=1)))
    assert len(cards) == int(deliver)
    if deliver:
        assert cards[0].employment_route == "Manual confirmation required"
    again = process()
    assert calls == [True]
    assert again.items[0].recommendation.label == expected


def test_missing_constraints_fails_closed_and_does_not_mark_seen(monkeypatch):
    def missing():
        raise CandidateConstraintsLoadError("synthetic unavailable constraints")
    monkeypatch.setattr(cli, "load_candidate_constraints", missing)
    v = NormalizedVacancy("uzum", "1958", "Senior/Staff Java Engineer", "Uzum", "Ташкент", None,
        "Java backend. Remote worldwide.", "https://people.uzum.com/career/ru/vacancies/1958", None)
    class Seen:
        def is_seen(self, *a):
            return False
        def mark_seen(self, *a):
            pytest.fail("Policy failure must remain retryable")
    p = cli._collect_pipeline_items(collectors=[cli.RuntimeCollector("uzum", lambda: [v])], safe_error_formatter=lambda *a: "error")
    evaluation = VacancyEvaluation(decision="STRONG_MATCH", summary="synthetic", recommended_resume="java",
        recommended_cover_template="generic", requirement_logic_version=2)
    cli._analyze_pipeline_items(analyzer=SimpleNamespace(analyze=lambda *a, **kw: evaluation), seen_jobs=Seen(),
        pipeline=p, limit=1, skip_seen=True, mark_seen=True)
    assert not p.items[0].telegram_eligible and p.items[0].analysis_result is None
    assert p.items[0].error == "Mixed-title candidate constraints unavailable"
