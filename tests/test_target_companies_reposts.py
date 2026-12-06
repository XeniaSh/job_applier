"""High-confidence repost detection for Target Companies. Synthetic vacancies only."""
from __future__ import annotations

import sqlite3

import pytest

from app.company_watch.reposts import find_protected_original, key_for, repost_key
from app.company_watch.analysis_cache import vacancy_description_hash
from app.models import Decision
from tests.test_run_target_companies import _CountingAnalyzer, _evaluation, _run_cycle, _vacancy

DESCRIPTION = ("You will build and operate Java and Kotlin payment services on Kafka and PostgreSQL, own API design, "
               "work with product partners and improve reliability of our ledger platform for international customers.")


def vac(external_id, *, title="Senior Java Backend Engineer", description=DESCRIPTION):
    return _vacancy(external_id=external_id, title=title, description=description)


def first_delivery(monkeypatch, tmp_path):
    result, analyzer, telegram, deliveries = _run_cycle(monkeypatch, tmp_path, vacancies=[vac("100")],
                                                        analyzer=_CountingAnalyzer(_evaluation(Decision.STRONG_MATCH)))
    assert len(telegram.cards) == 1
    return deliveries


def second_run(monkeypatch, tmp_path, deliveries, vacancy):
    analyzer = _CountingAnalyzer(_evaluation(Decision.STRONG_MATCH))
    result, analyzer, telegram, _ = _run_cycle(monkeypatch, tmp_path, vacancies=[vacancy], analyzer=analyzer,
                                               deliveries=deliveries)
    return analyzer, telegram


def test_same_vacancy_with_a_new_posting_id_is_not_analysed_or_delivered(monkeypatch, tmp_path):
    deliveries = first_delivery(monkeypatch, tmp_path)
    analyzer, telegram = second_run(monkeypatch, tmp_path, deliveries, vac("200"))
    assert analyzer.calls == [] and telegram.cards == []  # no LLM request, no card


def test_materially_changed_description_is_kept(monkeypatch, tmp_path):
    deliveries = first_delivery(monkeypatch, tmp_path)
    changed = DESCRIPTION.replace("ledger platform", "card issuing platform and fraud tooling")
    analyzer, telegram = second_run(monkeypatch, tmp_path, deliveries, vac("200", description=changed))
    assert len(analyzer.calls) == 1 and len(telegram.cards) == 1


def test_same_title_and_location_for_another_team_is_kept(monkeypatch, tmp_path):
    deliveries = first_delivery(monkeypatch, tmp_path)
    other_team = DESCRIPTION.replace("payment services", "identity verification services")
    analyzer, telegram = second_run(monkeypatch, tmp_path, deliveries, vac("200", description=other_team))
    assert len(telegram.cards) == 1


def test_short_descriptions_are_never_deduplicated(monkeypatch, tmp_path):
    result, analyzer, telegram, deliveries = _run_cycle(
        monkeypatch, tmp_path, vacancies=[vac("100", description="Java backend services")],
        analyzer=_CountingAnalyzer(_evaluation(Decision.STRONG_MATCH)))
    analyzer, telegram = second_run(monkeypatch, tmp_path, deliveries, vac("200", description="Java backend services"))
    assert len(telegram.cards) == 1  # ambiguous: preserved


def test_different_title_with_shared_requisition_is_kept():
    """A shared requisition id (two team ads) never merges vacancies: titles/descriptions differ."""
    index = {key_for(vac("100", title="Engineer - Cash Management")): {"100"}}
    assert find_protected_original(vac("200", title="Engineer - Banks Platform"), index, lambda s, i: True) is None


def test_only_delivered_applied_or_skipped_originals_suppress():
    index = {key_for(vac("100")): {"100", "200"}}
    assert find_protected_original(vac("200"), index, lambda s, i: False) is None  # original never delivered
    assert find_protected_original(vac("200"), index, lambda s, i: i == "100") == (vac("100").source, "100")
    assert find_protected_original(vac("100"), {key_for(vac("100")): {"100"}}, lambda s, i: True) is None  # itself


def test_key_uses_board_employer_title_location_and_exact_description():
    original = vac("100")
    assert key_for(original) == repost_key(source=original.source, company=" AGODA ", title="senior java backend engineer!",
                                           location="remote", description_hash=vacancy_description_hash(original))


def test_repost_never_reaches_the_review_lane(monkeypatch, tmp_path):
    monkeypatch.setenv("TARGET_COMPANIES_REVIEW_DAILY_LIMIT", "5")
    deliveries = first_delivery(monkeypatch, tmp_path)
    analyzer, telegram = second_run(monkeypatch, tmp_path, deliveries, vac("200"))
    assert telegram.cards == [] and analyzer.calls == []


def test_history_reservations_and_quotas_are_untouched(monkeypatch, tmp_path):
    deliveries = first_delivery(monkeypatch, tmp_path)
    deliveries.set_state("linkedin_manual_review_quota", '{"day": "2026-12-07", "identities": ["a"]}')

    def snapshot():
        with sqlite3.connect(tmp_path / "jobs.db") as conn:
            return [conn.execute(f"select * from {t} order by 1").fetchall()
                    for t in ("telegram_deliveries", "application_history")]

    before = snapshot()
    second_run(monkeypatch, tmp_path, deliveries, vac("200"))
    assert snapshot() == before
    assert deliveries.get_state("linkedin_manual_review_quota") == '{"day": "2026-12-07", "identities": ["a"]}'
