from types import SimpleNamespace

import pytest

import app.cli as cli
from app.application.autofill.models import AutofillFieldResult, AutofillStatus, FieldClassification, stage1_autofill_result
from app.application.prepare_application import PrepareApplicationService
from app.storage.application_outcomes import project_attempts
from app.storage.application_reporting import ApplicationReportReader
from app.storage.telegram_delivery import TelegramDeliveryStorage

SOURCE = "target_company:greenhouse:synthetic"


class Client:
    def send_text_message(self, *args, **kwargs):
        pass


@pytest.fixture
def storage(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.upsert_application_history(source=SOURCE, external_id="1", title="Java backend",
        company="Synthetic", location="New Zealand", url="https://example.test/1", decision="STRONG_MATCH",
        decision_reason=None, recommended_resume="java_backend_nz")
    storage.save_sent(source=SOURCE, external_id="1", chat_id="123", message_id=42)
    return storage


def attempts(storage):
    reader = ApplicationReportReader(storage._db_path)
    return project_attempts(reader.attempt_rows, reader.outcome_rows)


def dispatch(storage, runner, *, recommendation="APPLY_NOW", request="run1", service=None):
    cache = SimpleNamespace(get_by_identity=lambda *args: SimpleNamespace(recommendation=recommendation))
    cli._dispatch_target_company_application_prepare(source=SOURCE, external_id="1", storage=storage,
        client=Client(), chat_id="123", message_id=42, answer_once=lambda text: None,
        prepare_service=service or PrepareApplicationService(runner, storage), analysis_cache=cache,
        sync=True, tracking_request_id=request)


@pytest.mark.parametrize("status,filled,manual,expected", [
    (AutofillStatus.READY_FOR_REVIEW, True, True, "autofill_completed_manual"),
    (AutofillStatus.NEEDS_MANUAL_INTERVENTION, True, True, "autofill_completed_manual"),
    (AutofillStatus.READY_FOR_REVIEW, True, False, "autofill_completed_full"),
    (AutofillStatus.NEEDS_MANUAL_INTERVENTION, False, True, "preparation_manual_required"),
    (AutofillStatus.FAILED, False, False, "preparation_failed"),
    (AutofillStatus.FAILED, True, True, "preparation_failed"),
])
def test_prepare_evidence_partial_full_manual_only_failure_and_applied_identity(storage, status, filled, manual, expected):
    field = AutofillFieldResult(label="Synthetic", classification=FieldClassification.SUPPORTED_DETERMINISTIC)
    result = stage1_autofill_result(source=SOURCE, external_id="1", status=status,
        filled_fields=[field] if filled else [], unresolved_required_fields=[field] if manual else [])
    runner = SimpleNamespace(run=lambda *args, **kwargs: result)
    dispatch(storage, runner)
    before = attempts(storage)[0]
    assert [e["kind"] for e in before["events"]] == ["prepare_requested", "prepare_started", expected]
    assert before["date_basis"] == "not_applied" and before["applied_at"] is None
    assert before["resume_profile"] is before["method"] is None
    summary = ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]
    assert summary["all"]["attempts"] == 0
    assert summary["assistance_completed_runs_in_period"] == int(filled and status != AutofillStatus.FAILED)
    assert storage.get_history_status(SOURCE, "1") == "FOUND"  # Original fixture status is unchanged.
    storage.apply_terminal_action(source=SOURCE, external_id="1", chat_id="123", new_status="APPLIED",
        previous_status="SENT", action="applied", action_id="confirm")
    after = attempts(storage)[0]
    assert after["attempt_id"] == before["attempt_id"]
    assert after["events"][-1]["kind"] == "applied"
    assert after["resume_profile"] is after["method"] is None
    summary = ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]
    assert summary["all"]["recorded_prepare_assistance_attempts"] == int(filled)
    assert summary["all"]["user_confirmed_prepare_assisted"] == 0
    assert summary["all"]["no_outcome_recorded"] == 1  # Prepare is not an employer response.


def test_observation_precedes_review_wait_and_return_does_not_duplicate(monkeypatch, storage):
    result = stage1_autofill_result(source=SOURCE, external_id="1", status=AutofillStatus.READY_FOR_REVIEW,
                                   resume_uploaded=True)
    holder = {}

    def notify(**kwargs):
        assert attempts(storage)[0]["events"][-1]["kind"] == "autofill_completed_full"
        holder["notified"] = True

    monkeypatch.setattr(cli, "_notify_review_ready", notify)

    def build(lifecycle, *, on_ready, wait_for_review, **kwargs):
        def run(*args, **options):
            on_ready(result)
            assert holder["notified"]
            return result
        return PrepareApplicationService(SimpleNamespace(run=run), lifecycle)

    monkeypatch.setattr("app.application.explicit_prepare_runtime.build_prepare_application_service", build)
    # Enter the actual production builder branch; no browser is opened.
    cache = SimpleNamespace(get_by_identity=lambda *args: SimpleNamespace(recommendation="APPLY_NOW", evaluation=None))
    for _ in range(2):
        cli._dispatch_target_company_application_prepare(source=SOURCE, external_id="1", storage=storage,
            client=Client(), chat_id="123", message_id=42, answer_once=lambda text: None,
            prepare_service=None, analysis_cache=cache, sync=True, tracking_request_id="same-callback")
    assert [e["kind"] for e in attempts(storage)[0]["events"]] == [
        "prepare_requested", "prepare_started", "autofill_completed_full"]


def test_blocked_prepare_never_records_started_or_assistance(storage):
    def never(*args, **kwargs):
        raise AssertionError("Blocked preparation must not run")
    dispatch(storage, SimpleNamespace(run=never), recommendation="SKIP")
    assert [e["kind"] for e in attempts(storage)[0]["events"]] == ["prepare_requested", "preparation_failed"]


def test_tracking_failure_does_not_block_autofill(monkeypatch, storage):
    calls = []
    def fail():
        raise RuntimeError("Synthetic observation failure")
    monkeypatch.setattr(storage, "outcome_store", fail)
    result = stage1_autofill_result(source=SOURCE, external_id="1", status=AutofillStatus.READY_FOR_REVIEW)
    def run(*args, **kwargs):
        calls.append(args)
        return result
    dispatch(storage, SimpleNamespace(run=run))
    assert calls == [(SOURCE, "1")]
    assert attempts(storage) == []
