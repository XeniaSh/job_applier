"""Durable Target Companies send claims: no duplicate card after a crash or an ambiguous send. Synthetic data."""
from __future__ import annotations

import pytest
from typer.testing import CliRunner

import app.cli as cli
from app.models import Decision
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import TelegramRequestError
from tests.test_run_target_companies import _CountingAnalyzer, _evaluation, _run_cycle, _vacancy
from tests.test_target_companies_review_lane import item, world  # noqa: F401  (fixture)

SOURCE = "target_company:greenhouse:agoda"


def cycle(monkeypatch, tmp_path, *, telegram=None, deliveries=None, restart=True):
    """One hourly cycle; ``restart`` clears the in-process memory (a new service process)."""
    return _run_cycle(monkeypatch, tmp_path, vacancies=[_vacancy(external_id="1")], telegram=telegram,
                      deliveries=deliveries, analyzer=_CountingAnalyzer(_evaluation(Decision.STRONG_MATCH)),
                      reset_sent_memory=restart)


class _DiesAfterTelegramAccepts(TelegramDeliveryStorage):
    """The process is killed after Telegram accepted the card, before the delivery record is written."""

    def save_sent(self, **kwargs):
        raise KeyboardInterrupt("killed")


def test_interruption_after_telegram_acceptance_never_resends_after_restart(monkeypatch, tmp_path):
    dying = _DiesAfterTelegramAccepts(tmp_path / "jobs.db")
    with pytest.raises(KeyboardInterrupt):
        cycle(monkeypatch, tmp_path, deliveries=dying)
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    assert storage.get_send_claim(source=SOURCE, external_id="1", chat_id="222") == "TARGET_SEND_PENDING"
    result, _, telegram, _ = cycle(monkeypatch, tmp_path, deliveries=storage)  # restarted service
    assert telegram.cards == [] and result.sent == 0
    assert storage.list_target_send_claims()[0][:4] == (SOURCE, "1", "222", "TARGET_SEND_PENDING")


def test_ambiguous_send_is_kept_uncertain_and_never_retried_automatically(monkeypatch, tmp_path):
    _, _, telegram, storage = cycle(monkeypatch, tmp_path, telegram=None)
    storage.delete_delivery(SOURCE, "1")  # start again from an undelivered vacancy
    telegram.fail, telegram.error = True, TelegramRequestError("read timeout")  # Telegram may have accepted it
    telegram.cards.clear()
    first, *_ = cycle(monkeypatch, tmp_path, telegram=telegram, deliveries=storage)
    assert first.send_errors == 1
    assert storage.get_send_claim(source=SOURCE, external_id="1", chat_id="222") == "TARGET_SEND_UNCERTAIN"
    telegram.fail = False
    again, *_ = cycle(monkeypatch, tmp_path, telegram=telegram, deliveries=storage)
    assert again.sent == 0 and telegram.cards == []


def test_definite_refusal_releases_the_claim_and_a_later_cycle_delivers(monkeypatch, tmp_path):
    _, _, telegram, storage = cycle(monkeypatch, tmp_path)
    storage.delete_delivery(SOURCE, "1")
    telegram.cards.clear()
    telegram.fail = True  # default: explicit Telegram 400, nothing was sent
    cycle(monkeypatch, tmp_path, telegram=telegram, deliveries=storage)
    assert storage.get_send_claim(source=SOURCE, external_id="1", chat_id="222") is None
    telegram.fail = False
    again, *_ = cycle(monkeypatch, tmp_path, telegram=telegram, deliveries=storage)
    assert again.sent == 1 and len(telegram.cards) == 1
    assert storage.get_message_ref(source=SOURCE, external_id="1", chat_id="222") == ("222", 1)


def test_operator_resolution(monkeypatch, tmp_path):
    _, _, telegram, storage = cycle(monkeypatch, tmp_path)
    storage.delete_delivery(SOURCE, "1")
    telegram.cards.clear()
    telegram.fail, telegram.error = True, TelegramRequestError("read timeout")
    cycle(monkeypatch, tmp_path, telegram=telegram, deliveries=storage)
    runner = CliRunner()
    db = ["--db-path", str(tmp_path / "jobs.db")]
    listing = runner.invoke(cli.app, ["resolve-target-delivery", *db])
    assert "TARGET_SEND_UNCERTAIN" in listing.output and "claims: 1" in listing.output
    assert runner.invoke(cli.app, ["resolve-target-delivery", f"{SOURCE}:1", *db]).exit_code == 2  # a finding is required
    assert runner.invoke(cli.app, ["resolve-target-delivery", f"{SOURCE}:9", "--not-delivered", *db]).exit_code == 1
    # Not delivered: the claim is removed and the next ordinary cycle delivers it once.
    assert runner.invoke(cli.app, ["resolve-target-delivery", f"{SOURCE}:1", "--not-delivered", *db]).exit_code == 0
    telegram.fail = False
    again, *_ = cycle(monkeypatch, tmp_path, telegram=telegram, deliveries=storage)
    assert again.sent == 1 and len(telegram.cards) == 1


def test_operator_confirms_delivery(monkeypatch, tmp_path):
    with pytest.raises(KeyboardInterrupt):
        cycle(monkeypatch, tmp_path, deliveries=_DiesAfterTelegramAccepts(tmp_path / "jobs.db"))
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    result = CliRunner().invoke(cli.app, ["resolve-target-delivery", f"{SOURCE}:1", "--delivered", "--message-id", "77",
                                          "--db-path", str(tmp_path / "jobs.db")])
    assert result.exit_code == 0, result.output
    assert storage.get_message_ref(source=SOURCE, external_id="1", chat_id="222") == ("222", 77)
    assert storage.get_history_status(SOURCE, "1") == "SENT" and storage.list_target_send_claims() == []


def test_ambiguous_review_lane_send_keeps_its_quota_slot(world):  # noqa: F811
    world.telegram.fail, world.telegram.error = True, TelegramRequestError("read timeout")
    assert world.run([item("1")], limit=1)["send_errors"] == 1
    world.telegram.fail = False
    other = world.run([item("2")], limit=1)
    assert other["sent"] == 0 and other["deferred"] == 1  # the uncertain card still holds the only slot


def test_definite_review_lane_failure_releases_its_slot(world):  # noqa: F811
    world.telegram.fail = True
    assert world.run([item("1")], limit=1)["send_errors"] == 1
    world.telegram.fail = False
    assert world.run([item("2")], limit=1)["sent"] == 1


def _uncertain_claim(monkeypatch, tmp_path):
    from tests.test_run_target_companies import _FakeTelegram

    telegram = _FakeTelegram(fail=True)
    telegram.error = TelegramRequestError("read timeout")
    _, _, telegram, storage = cycle(monkeypatch, tmp_path, telegram=telegram)
    assert storage.get_send_claim(source=SOURCE, external_id="1", chat_id="222") == "TARGET_SEND_UNCERTAIN"
    telegram.fail = False
    return telegram, storage


def _quota(storage, *, clock=None):
    import time

    from app.company_watch.manual_review import ManualReviewQuota
    from app.company_watch.review_lane import QUOTA_KEY

    return ManualReviewQuota(storage, limit=5, state_key=QUOTA_KEY, timezone_name="Pacific/Auckland",
                             clock=clock or time.time)


def _resolve(tmp_path, *args):
    return CliRunner().invoke(cli.app, ["resolve-target-delivery", f"{SOURCE}:1", *args,
                                        "--db-path", str(tmp_path / "jobs.db")])


def test_unresolved_claims_never_count_as_sent_or_in_funnel_statistics(monkeypatch, tmp_path):
    from app.storage.application_reporting import ApplicationReportReader

    _, storage = _uncertain_claim(monkeypatch, tmp_path)
    assert not storage.was_sent(SOURCE, "1", "222")
    stats = ApplicationReportReader(tmp_path / "jobs.db").stats(days=None)
    assert stats["first_milestones_in_period"]["sent"] == 0  # history sent_at is set only on a recorded delivery
    assert storage.get_history_status(SOURCE, "1") != "SENT"


def test_not_delivered_releases_only_todays_lane_slot(monkeypatch, tmp_path):
    monkeypatch.setenv("TARGET_COMPANIES_REVIEW_DAILY_LIMIT", "5")
    _, storage = _uncertain_claim(monkeypatch, tmp_path)
    today = _quota(storage)
    today.reserve(f"{SOURCE}:1")
    today.reserve("other:2")
    assert _resolve(tmp_path, "--not-delivered").exit_code == 0
    assert _quota(storage).used() == ["other:2"]  # released, the other reservation untouched


def test_resolution_on_a_later_day_never_touches_todays_quota(monkeypatch, tmp_path):
    import json
    import time

    monkeypatch.setenv("TARGET_COMPANIES_REVIEW_DAILY_LIMIT", "5")
    _, storage = _uncertain_claim(monkeypatch, tmp_path)
    _quota(storage, clock=lambda: time.time() - 3 * 86400).reserve(f"{SOURCE}:1")  # slot taken three days ago
    before = storage.get_state("tc_review_quota")
    assert _resolve(tmp_path, "--not-delivered").exit_code == 0
    assert storage.get_state("tc_review_quota") == before  # the old ledger is history; nothing released or consumed
    assert json.loads(before)["identities"] == [f"{SOURCE}:1"] and _quota(storage).used() == []
    assert _resolve(tmp_path, "--delivered").exit_code == 1  # already resolved: no second change


def test_delivered_resolution_keeps_the_slot(monkeypatch, tmp_path):
    monkeypatch.setenv("TARGET_COMPANIES_REVIEW_DAILY_LIMIT", "5")
    _, storage = _uncertain_claim(monkeypatch, tmp_path)
    _quota(storage).reserve(f"{SOURCE}:1")
    assert _resolve(tmp_path, "--delivered").exit_code == 0
    assert _quota(storage).used() == [f"{SOURCE}:1"]


def test_resolution_runs_under_the_delivery_lock(monkeypatch, tmp_path):
    from contextlib import contextmanager

    _, storage = _uncertain_claim(monkeypatch, tmp_path)
    held = []
    original = TelegramDeliveryStorage.resolve_target_send_claim

    @contextmanager
    def lock(deliveries):
        held.append(True)
        try:
            yield
        finally:
            held.pop()

    def resolve(self, **kwargs):
        assert held, "resolved outside the delivery lock"
        return original(self, **kwargs)

    monkeypatch.setattr(cli, "_target_company_delivery_lock", lock)
    monkeypatch.setattr(TelegramDeliveryStorage, "resolve_target_send_claim", resolve)
    assert _resolve(tmp_path, "--not-delivered").exit_code == 0
