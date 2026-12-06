"""Vacancy availability from job-board evidence. Synthetic boards and vacancies only."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import respx

import app.cli as cli
from app.collectors.greenhouse_collector import greenhouse_jobs_endpoint
from app.company_watch.availability import (
    CLOSED,
    EXPIRED,
    OPEN,
    TEMPORARILY_UNAVAILABLE,
    UNKNOWN,
    AvailabilityStore,
    explicit_state,
)
from app.storage.telegram_delivery import TelegramDeliveryStorage

SRC = "target_company:greenhouse:example"
T0 = datetime(2026, 12, 6, 10, tzinfo=timezone.utc)


@pytest.fixture
def storage(tmp_path):
    return TelegramDeliveryStorage(tmp_path / "jobs.db")


def test_presence_in_a_complete_board_is_open(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1", "2"}), {"1"}, now=T0)
    current = store.get(SRC, "1")
    assert current.state == OPEN and current.last_seen == T0.isoformat(timespec="seconds")
    assert store.get(SRC, "2").state == UNKNOWN  # untracked board jobs are not stored


def test_one_absence_is_a_candidate_and_repeated_absence_closes(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0)
    store.observe_board(SRC, frozenset({"9"}), {"1"}, now=T0 + timedelta(hours=1))
    first = store.get(SRC, "1")
    assert first.state == UNKNOWN and "removal candidate" in first.reason
    store.observe_board(SRC, frozenset({"9"}), {"1"}, now=T0 + timedelta(hours=2))
    assert store.get(SRC, "1").state == CLOSED


def test_failed_board_changes_no_vacancy_state(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0)
    store.board_failed(SRC, now=T0 + timedelta(hours=1))
    current = store.get(SRC, "1")
    assert current.state == TEMPORARILY_UNAVAILABLE and current.last_seen == T0.isoformat(timespec="seconds")
    store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0 + timedelta(hours=2))
    assert store.get(SRC, "1").state == OPEN  # recovers on the next complete response


def test_reopened_identity_is_open_again(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0)
    for hour in (1, 2):
        store.observe_board(SRC, frozenset({"other"}), {"1"}, now=T0 + timedelta(hours=hour))
    assert store.get(SRC, "1").state == CLOSED
    counts = store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0 + timedelta(hours=3))
    assert counts["reopened"] == 1 and store.get(SRC, "1").state == OPEN
    assert store.get(SRC, "2").state == UNKNOWN  # a different identity is a different vacancy


@pytest.mark.parametrize("text, state", [
    ("We are no longer accepting applications for this role.", CLOSED),
    ("This position has been filled.", CLOSED),
    ("Вакансия закрыта.", CLOSED),
    ("Applications close on 1 December 2026.", EXPIRED),
    ("Closing date: 2026-11-30.", EXPIRED),
    ("Applications close on 20 December 2026.", None),  # future deadline
    ("Posted 3 months ago. Java backend.", None),  # age alone is not expiry
])
def test_explicit_closure_and_deadlines(text, state):
    assert explicit_state(text, date(2026, 12, 6))[0] == state


def test_reconsideration_requires_recent_positive_evidence(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1"}), {"1", "2"}, now=T0)
    assert store.reconsideration_status(SRC, "1", now=T0 + timedelta(hours=2))[0] is True
    old, reason = store.reconsideration_status(SRC, "1", now=T0 + timedelta(days=3))
    assert old is False and "unverifiable" in reason
    assert store.reconsideration_status(SRC, "2", now=T0)[0] is False  # removal candidate
    assert store.reconsideration_status(SRC, "never-seen", now=T0)[1].startswith("unverifiable")


def test_availability_never_touches_history_or_deliveries(storage, tmp_path):
    storage.save_sent(source=SRC, external_id="1", chat_id="c", message_id=5)

    def snapshot():
        with sqlite3.connect(tmp_path / "jobs.db") as conn:
            return [conn.execute(f"select * from {t} order by 1").fetchall()
                    for t in ("telegram_deliveries", "application_history")]

    before = snapshot()
    store = AvailabilityStore(storage)
    for hour in range(3):
        store.observe_board(SRC, frozenset({"other"}), {"1"}, now=T0 + timedelta(hours=hour))
    assert store.get(SRC, "1").state == CLOSED and snapshot() == before


# --- watcher evidence: only complete, successful responses count ---------------

def _greenhouse_company():
    from app.company_watch.models import TargetCompany
    return TargetCompany.model_validate({
        "name": "Example", "priority": "A", "language": "english", "relocation_status": "confirmed_role_based",
        "watcher_type": "greenhouse", "ats": "greenhouse", "job_board_url": "https://job-boards.greenhouse.io/example",
        "role_keywords": ["java"]})


def _job(job_id: int, title: str) -> dict:
    return {"id": job_id, "title": title, "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{job_id}",
            "location": {"name": "Remote"}, "content": "<p>Backend</p>", "updated_at": "2026-12-01T00:00:00Z"}


@respx.mock
def test_complete_board_reports_every_job_id_before_the_title_filter():
    respx.get(greenhouse_jobs_endpoint("example")).mock(return_value=httpx.Response(
        200, json={"jobs": [_job(1, "Java Engineer"), _job(2, "Designer")]}))
    result = cli.GreenhouseTargetWatcher(delay_between_companies_seconds=0, retry_backoff_seconds=0).watch(
        _greenhouse_company())
    assert [v.external_id for v in result.vacancies] == ["1"]
    assert result.seen_ids == {SRC: frozenset({"1", "2"})}


@pytest.mark.parametrize("status", [403, 404, 429, 500, 503])
@respx.mock
def test_http_errors_give_no_presence_evidence(status):
    respx.get(greenhouse_jobs_endpoint("example")).mock(return_value=httpx.Response(status))
    result = cli.GreenhouseTargetWatcher(delay_between_companies_seconds=0, retry_backoff_seconds=0,
                                         max_attempts=1).watch(_greenhouse_company())
    assert result.seen_ids == {} and result.errors


@respx.mock
def test_timeout_gives_no_presence_evidence():
    respx.get(greenhouse_jobs_endpoint("example")).mock(side_effect=httpx.ConnectTimeout("timeout"))
    result = cli.GreenhouseTargetWatcher(delay_between_companies_seconds=0, retry_backoff_seconds=0,
                                         max_attempts=1).watch(_greenhouse_company())
    assert result.seen_ids == {} and result.errors


def test_failed_or_partial_results_never_close_vacancies(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0)
    cache = SimpleNamespace(identities_by_source=lambda: {SRC: {"1"}})
    failed = SimpleNamespace(seen_ids={}, errors=[SimpleNamespace(slug="example")])
    for _ in range(3):
        cli._update_target_company_availability(storage, cache, [], (("greenhouse", failed),),  # noqa: SLF001
                                                now=T0 + timedelta(hours=1))
    assert store.get(SRC, "1").state == TEMPORARILY_UNAVAILABLE  # never CLOSED from failures


# --- discovery cycle: closed vacancies are neither analysed nor delivered ----------

def test_explicitly_closed_listing_is_not_analysed_or_delivered(monkeypatch, tmp_path):
    from tests.test_run_target_companies import _CountingAnalyzer, _run_cycle, _vacancy

    closed = _vacancy(external_id="1", title="Java Backend Engineer",
                      description="Java backend services. We are no longer accepting applications.")
    open_one = _vacancy(external_id="2", title="Senior Java Backend Engineer", description="Java backend services")
    result, analyzer, telegram, deliveries = _run_cycle(monkeypatch, tmp_path, vacancies=[closed, open_one],
                                                        analyzer=_CountingAnalyzer())
    assert len(analyzer.calls) == 1 and "Senior Java Backend Engineer" in analyzer.calls[0]  # no LLM for the closed one
    assert [getattr(c, "external_id") for c in telegram.cards] == ["2"]
    assert AvailabilityStore(deliveries).get(closed.source, "1").state == CLOSED


def test_cycle_without_board_evidence_keeps_discovery_unchanged(monkeypatch, tmp_path):
    from tests.test_run_target_companies import _CountingAnalyzer, _run_cycle, _vacancy

    result, analyzer, telegram, deliveries = _run_cycle(monkeypatch, tmp_path, vacancies=[_vacancy(external_id="7")],
                                                        analyzer=_CountingAnalyzer())
    assert len(telegram.cards) == 1 and len(analyzer.calls) == 1  # fake watchers report no board ids: nothing closed


# --- deployment safety checks ----------------------------------------------------

def test_empty_board_response_never_counts_as_absence(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1", "2"}), {"1", "2"}, now=T0)
    for hour in (1, 2, 3):
        counts = store.observe_board(SRC, frozenset(), {"1", "2"}, now=T0 + timedelta(hours=hour))
        assert counts["suspicious"] == 1
    assert store.get(SRC, "1").state == OPEN  # an empty/malformed board closes nothing


def test_mass_disappearance_is_suspicious_but_ordinary_turnover_counts(storage):
    store = AvailabilityStore(storage)
    ids = {str(i) for i in range(10)}
    store.observe_board(SRC, frozenset(ids), ids, now=T0)
    store.observe_board(SRC, frozenset({"0", "x"}), ids, now=T0 + timedelta(hours=1))  # 9 of 10 vanished
    assert store.get(SRC, "5").state == OPEN
    store.observe_board(SRC, frozenset(ids - {"5"}), ids, now=T0 + timedelta(hours=2))  # one role removed
    assert store.get(SRC, "5").state == UNKNOWN


@respx.mock
def test_malformed_board_payload_gives_no_absence(storage):
    respx.get(greenhouse_jobs_endpoint("example")).mock(return_value=httpx.Response(200, json={"jobs": "oops"}))
    result = cli.GreenhouseTargetWatcher(delay_between_companies_seconds=0, retry_backoff_seconds=0).watch(
        _greenhouse_company())
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0)
    for hour in (1, 2):
        cli._update_target_company_availability(  # noqa: SLF001
            storage, SimpleNamespace(identities_by_source=lambda: {SRC: {"1"}}), [], (("greenhouse", result),),
            now=T0 + timedelta(hours=hour))
    assert store.get(SRC, "1").state != CLOSED


def test_changed_board_slug_never_closes_the_old_board(storage):
    store = AvailabilityStore(storage)
    store.observe_board(SRC, frozenset({"1"}), {"1"}, now=T0)
    for hour in (1, 2):  # the company now resolves to another slug: a different source key
        store.observe_board("target_company:greenhouse:example-new", frozenset({"7"}), {"7"},
                            now=T0 + timedelta(hours=hour))
    assert store.get(SRC, "1").state == OPEN


@pytest.mark.parametrize("text", [
    "Founded on 1 March 2010. Our benefits renew on 1 January 2026.",
    "Our seed round closed in 2021. The team role is to own payments.",
    "We closed a funding round. Positions in other teams have been filled.",
])
def test_unrelated_dates_and_statements_are_not_closure(text):
    assert explicit_state(text, date(2026, 12, 6))[0] is None


def test_reopened_vacancy_is_still_deduplicated_against_delivery(monkeypatch, tmp_path):
    from tests.test_run_target_companies import _CountingAnalyzer, _run_cycle, _vacancy

    vacancy = _vacancy(external_id="5")
    deliveries = TelegramDeliveryStorage(tmp_path / "jobs.db")
    deliveries.save_sent(source=vacancy.source, external_id="5", chat_id="222", message_id=3)
    store = AvailabilityStore(deliveries)
    store.observe_board(vacancy.source, frozenset({"5"}), {"5"}, now=T0)
    for hour in (1, 2):
        store.observe_board(vacancy.source, frozenset({"z"}), {"5"}, now=T0 + timedelta(hours=hour))
    assert store.get(vacancy.source, "5").state == CLOSED
    store.observe_board(vacancy.source, frozenset({"5"}), {"5"}, now=T0 + timedelta(hours=3))  # reopened
    result, analyzer, telegram, _ = _run_cycle(monkeypatch, tmp_path, vacancies=[vacancy], deliveries=deliveries,
                                               analyzer=_CountingAnalyzer())
    assert result.dropped_delivered == 1 and telegram.cards == [] and analyzer.calls == []
