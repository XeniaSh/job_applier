from datetime import datetime, timedelta, timezone
import json

import pytest
from typer.testing import CliRunner

import app.cli as cli
from app.resume_policy import RESUME_VARIANT_IDS
from app.storage.application_reporting import ApplicationReportReader
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.application_outcomes import menu


@pytest.fixture
def storage(tmp_path):
    store = TelegramDeliveryStorage(tmp_path / "db")
    vacancy(store)
    return store


def vacancy(storage, identity="1", *, source="linkedin-email", company="Synthetic", location="Auckland, New Zealand"):
    storage.upsert_application_history(source=source, external_id=identity, title="Synthetic Java Backend",
        company=company, location=location, url="https://www.linkedin.com/jobs/view/1/", decision="STRONG_MATCH",
        decision_reason=None, recommended_resume="java_backend_nz")
    storage.save_sent(source=source, external_id=identity, chat_id="123", message_id=42)


def applied(storage, identity="1", *, action_id="a1"):
    storage.apply_terminal_action(source="linkedin-email", external_id=identity, chat_id="123",
        new_status="APPLIED", previous_status="SENT", action="applied", action_id=action_id)
    return storage.outcome_store().link("linkedin-email", identity)


def test_attempt_identity_is_stable_atomic_and_undo_preserves_events(storage):
    first = applied(storage)
    again = applied(storage)
    assert first["attempt_id"] == again["attempt_id"]
    assert [e["kind"] for e in again["events"]] == ["applied"]
    assert first["resume_profile"] is first["method"] is None
    storage.undo_terminal_action(source="linkedin-email", external_id="1", chat_id="123", expected_action_id="a1")
    old = storage.outcome_store().read(first["attempt_id"])
    assert old["voided_at"] and old["stage"] == "applied_undone"
    assert [e["kind"] for e in old["events"]] == ["applied", "applied_undone"]
    second = applied(storage, action_id="a2")
    assert second["attempt_id"] != first["attempt_id"]


def test_repeated_applied_callback_preserves_the_original_undo_token(storage):
    first = applied(storage)
    token = storage.apply_terminal_action(source="linkedin-email", external_id="1", chat_id="123",
        new_status="APPLIED", previous_status="SENT", action="applied", action_id="duplicate-race")
    assert token == "a1"
    assert storage.get_delivery("linkedin-email", "1").last_action_id == "a1"
    storage.undo_terminal_action(source="linkedin-email", external_id="1", chat_id="123", expected_action_id=token)
    attempt = storage.outcome_store().read(first["attempt_id"])
    assert [e["kind"] for e in attempt["events"]] == ["applied", "applied_undone"]
    assert attempt["voided_at"]


def test_repeated_records_and_stale_menus_do_not_duplicate_outcomes(storage):
    store = storage.outcome_store()
    attempt = applied(storage)
    first = store.record(attempt["attempt_id"], "human_response", request_key="tg:1", expected_revision=attempt["revision"])
    again = store.record(attempt["attempt_id"], "human_response", request_key="tg:1", expected_revision=attempt["revision"])
    assert len(first["events"]) == len(again["events"]) == 2
    with pytest.raises(ValueError, match="Menu changed"):
        store.record(attempt["attempt_id"], "positive_response", request_key="tg:2", expected_revision=attempt["revision"])
    with pytest.raises(ValueError, match="different update"):
        store.record(attempt["attempt_id"], "offer", request_key="tg:1")


def test_correction_preserves_original_and_optional_confirmations_can_be_cleared(storage):
    store = storage.outcome_store()
    attempt = applied(storage)
    offer = store.record(attempt["attempt_id"], "offer", details={"viable_offer": True,
        "resume_profile": "ai_backend_ru", "method": "manual", "note": "Synthetic offer"})
    original = offer["events"][-1]["event_id"]
    fixed = store.record(attempt["attempt_id"], "rejection", correct_event=original)
    assert [e["kind"] for e in fixed["events"]] == ["applied", "offer", "rejection"]
    assert fixed["stage"] == "rejection" and fixed["viable_offer"] is None
    assert fixed["resume_profile"] is fixed["method"] is None
    confirmed = store.record(attempt["attempt_id"], "details", details={"resume_profile": "java_backend_nz", "method": "prepare_assisted"})
    cleared = store.record(attempt["attempt_id"], "details", details={"resume_profile": None, "method": None})
    assert confirmed["method"] == "prepare_assisted" and cleared["method"] is None
    with pytest.raises(ValueError, match="stale"):
        store.record(attempt["attempt_id"], "correction", correct_event=original)


@pytest.mark.parametrize("profile", RESUME_VARIANT_IDS)
def test_only_explicit_actual_profile_is_attributed_without_opening_pdfs(storage, profile):
    attempt = applied(storage)
    assert attempt["resume_profile"] is None
    result = storage.outcome_store().record(attempt["attempt_id"], "details", details={"resume_profile": profile})
    assert result["resume_profile"] == profile


def test_legacy_link_does_not_fabricate_historical_applied_or_outcome_events(storage):
    storage.mark_history_status(source="linkedin-email", external_id="1", status="APPLIED", timestamp_field="applied_at")
    before = ApplicationReportReader(storage._db_path).stats(days=None)
    assert before["attempt_outcomes"]["current_applied_history_without_tracked_attempt"] == 1
    linked = storage.outcome_store().link("linkedin-email", "1")
    assert linked["date_basis"] == "legacy_first_mark"
    assert [e["kind"] for e in linked["events"]] == ["linked"]
    assert linked["events"][0]["occurred_at"] is None
    assert linked["resume_profile"] is linked["method"] is None


def test_undated_legacy_application_has_unknown_outcomes_and_is_excluded_from_rates(storage):
    storage.mark_history_status(source="linkedin-email", external_id="1", status="APPLIED")
    attempt = storage.outcome_store().link("linkedin-email", "1")
    assert attempt["date_basis"] == "unknown" and attempt["applied_at"] is None
    summary = ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]
    assert summary["all"]["attempts"] == 0
    assert summary["all"]["metrics"]["human_response"]["percent"] is None
    assert summary["undated_attempts_excluded"] == 1


def test_additive_schema_does_not_backfill_or_change_existing_history(storage):
    storage.mark_history_status(source="linkedin-email", external_id="1", status="APPLIED")
    with storage._connect() as conn:
        conn.execute("drop table application_outcomes")
        conn.execute("drop table application_attempts")
        original = conn.execute("select * from application_history").fetchall()
    legacy = ApplicationReportReader(storage._db_path).stats(days=None)
    assert legacy["attempt_outcomes"]["available"] is False
    TelegramDeliveryStorage(storage._db_path)
    with storage._connect() as conn:
        assert conn.execute("select * from application_history").fetchall() == original
        assert conn.execute("select count(*) from application_attempts").fetchone()[0] == 0
        assert conn.execute("select count(*) from application_outcomes").fetchone()[0] == 0


def test_cohorts_maturity_acknowledgements_dates_and_actual_profiles(storage):
    now = datetime.now(timezone.utc)
    store = storage.outcome_store()
    attempts = []
    for identity, age in [("1", 20), ("2", 20), ("3", 1), ("4", 40)]:
        if identity != "1":
            vacancy(storage, identity)
        attempts.append(store.link("linkedin-email", identity, applied_at=(now - timedelta(days=age)).isoformat()))
    a, b, c, outside = attempts
    store.record(a["attempt_id"], "human_response", occurred_at=(now - timedelta(days=18)).isoformat(),
                 details={"resume_profile": "java_backend_nz", "method": "manual"})
    store.record(b["attempt_id"], "acknowledgement")
    store.record(c["attempt_id"], "technical_interview", phase="scheduled", scheduled_for=(now + timedelta(days=1)).isoformat())
    store.record(c["attempt_id"], "offer", details={"viable_offer": True})
    store.record(outside["attempt_id"], "offer")
    stats = ApplicationReportReader(storage._db_path).stats(days=30, now=now + timedelta(seconds=1))["attempt_outcomes"]
    assert stats["all"]["attempts"] == 3 and stats["mature"]["attempts"] == 2 and stats["recent"]["attempts"] == 1
    metrics = stats["all"]["metrics"]
    assert metrics["human_response"]["recorded_attempts"] == 2
    assert metrics["positive_response"]["recorded_attempts"] == 1
    assert metrics["technical_interview_scheduled"]["recorded_attempts"] == 1
    assert metrics["technical_interview_completed"]["recorded_attempts"] == 0
    assert metrics["offer"]["denominator"] == 3 and metrics["offer"]["recorded_attempts"] == 1
    assert stats["mature"]["automatic_acknowledgement_only"] == 1
    assert stats["mature"]["no_recorded_human_response"] == 1
    assert stats["all"]["time_to_first_response_days"]["median"] == pytest.approx(2)
    assert stats["breakdowns"]["actual_resume"]["unknown"]["attempts"] == 2
    assert stats["breakdowns"]["actual_resume"]["java_backend_nz"]["attempts"] == 1
    assert stats["breakdowns"]["market"]["NZ"]["attempts"] == 3


class Client:
    def __init__(self):
        self.answers, self.messages, self.edits = [], [], []
    def answer_callback_query(self, callback_id, text=None):
        self.answers.append(text)
    def send_text_message(self, text, **kwargs):
        self.messages.append((text, kwargs))
    def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)


def callback(storage, client, data, *, sender="123", chat="123", key="callback"):
    cli._process_callback_update(update={"callback_query": {"id": key, "data": data, "from": {"id": sender},
        "message": {"message_id": 42, "chat": {"id": chat}}}}, client=client, storage=storage, configured_chat_id="123")


def test_telegram_menu_update_correction_and_optional_confirmation(storage):
    client = Client()
    attempt = applied(storage)
    callback(storage, client, "outcome:li:1")
    assert len(client.messages) == 1 and "unknown" in client.messages[0][0]
    _, rows = menu(attempt)
    offer = next(b.callback_data for r in rows for b in r if b.text == "Offer")
    callback(storage, client, offer, key="offer")
    callback(storage, client, offer, key="offer")
    current = storage.outcome_store().read(attempt["attempt_id"])
    assert len(current["events"]) == 2 and current["stage"] == "offer"
    _, rows = menu(current)
    undo = next(b.callback_data for r in rows for b in r if b.text.startswith("Undo last"))
    callback(storage, client, undo, key="undo-offer")
    assert storage.outcome_store().read(attempt["attempt_id"])["stage"] == "applied"
    assert len(client.messages) == 1  # No vacancy card or automatic resend.
    assert all(len(b.callback_data.encode()) <= 64 for r in rows for b in r)


@pytest.mark.parametrize("sender,chat", [("999", "123"), ("123", "999")])
def test_outcome_callbacks_require_authorized_sender_and_chat(storage, sender, chat):
    client = Client()
    attempt = applied(storage)
    data = f"ao:{attempt['attempt_id']}:{attempt['revision']}:human"
    callback(storage, client, data, sender=sender, chat=chat)
    assert len(storage.outcome_store().read(attempt["attempt_id"])["events"]) == 1
    assert client.messages == client.edits == []


def test_cli_updates_existing_application_and_read_only_history_exposes_outcome(storage):
    applied(storage)
    args = ["application-outcome", "linkedin-email", "1", "positive_response", "--db-path", str(storage._db_path),
            "--resume", "fintech_backend_nz", "--method", "manual", "--request-id", "repeat", "--json"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    first = json.loads(result.output)["attempts"][0]
    assert first["resume_profile"] == "fintech_backend_nz"
    repeated = CliRunner().invoke(cli.app, args)
    assert len(json.loads(repeated.output)["attempts"][0]["events"]) == len(first["events"])
    before = storage._db_path.read_bytes()
    history = CliRunner().invoke(cli.app, ["application-history", "--db-path", str(storage._db_path), "--json"])
    assert history.exit_code == 0 and json.loads(history.output)["rows"][0]["outcome"] == "positive_response"
    assert storage._db_path.read_bytes() == before


def test_cli_new_application_confirmation_is_idempotent_and_promotes_preparation_identity(storage):
    store = storage.outcome_store()
    store.preparation("linkedin-email", "1", "prepare_requested", run_id="synthetic")
    draft = ApplicationReportReader(storage._db_path).attempt_rows[0]
    with pytest.raises(ValueError, match="Confirm Applied"):
        store.record(draft["attempt_id"], "human_response")
    args = ["application-outcome", "linkedin-email", "1", "applied", "--attempt", draft["attempt_id"],
            "--db-path", str(storage._db_path), "--json"]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["attempts"][0]["date_basis"] == "confirmation_time"
    args = ["application-outcome", "linkedin-email", "1", "applied", "--new-attempt", "--request-id", "another",
            "--db-path", str(storage._db_path), "--json"]
    first = CliRunner().invoke(cli.app, args)
    repeated = CliRunner().invoke(cli.app, args)
    assert first.exit_code == repeated.exit_code == 0
    assert json.loads(first.output)["attempts"][0]["attempt_id"] == json.loads(repeated.output)["attempts"][0]["attempt_id"]
    assert len(ApplicationReportReader(storage._db_path).attempt_rows) == 2


def test_outcome_dates_correction_targets_and_viable_offers_require_evidence(storage):
    store = storage.outcome_store()
    attempt = applied(storage)
    with pytest.raises(ValueError, match="precede"):
        store.record(attempt["attempt_id"], "human_response", occurred_at="2020-01-01T00:00:00+00:00")
    with pytest.raises(ValueError, match="Record an offer"):
        store.record(attempt["attempt_id"], "details", details={"viable_offer": True})
    with pytest.raises(ValueError, match="another attempt"):
        store.record(attempt["attempt_id"], "correction", correct_event=9999)
    with pytest.raises(ValueError, match="ISO timestamp"):
        store.record(attempt["attempt_id"], "human_response", occurred_at="2020-01-01")


def test_attempt_period_boundaries_and_corrections_as_of_report_time(storage):
    now = datetime.now(timezone.utc)
    store = storage.outcome_store()
    for identity, stamp in [("1", now - timedelta(days=1)), ("2", now - timedelta(days=1, microseconds=1)), ("3", now)]:
        if identity != "1":
            vacancy(storage, identity)
        store.link("linkedin-email", identity, applied_at=stamp.isoformat())
    # Synthetic recording times let the report exercise its exact boundaries.
    attempt = store.link("linkedin-email", "1")
    offer = store.record(attempt["attempt_id"], "offer")
    store.record(attempt["attempt_id"], "correction", correct_event=offer["events"][-1]["event_id"])
    with storage._connect() as conn:
        conn.execute("update application_outcomes set recorded_at=? where kind!='correction'", (now.isoformat(),))
        conn.execute("update application_outcomes set recorded_at=? where kind='correction'", ((now + timedelta(seconds=1)).isoformat(),))
    report = ApplicationReportReader(storage._db_path)
    before = report.stats(days=1, now=now)["attempt_outcomes"]["all"]
    assert before["attempts"] == 2 and before["metrics"]["offer"]["recorded_attempts"] == 1
    after = report.stats(days=None, now=now + timedelta(seconds=1))["attempt_outcomes"]["all"]
    assert after["attempts"] == 3 and after["metrics"]["offer"]["recorded_attempts"] == 0


def test_market_uses_recorded_location_without_resume_inference():
    from app.storage.outcome_reporting import market
    assert market(None) == "unknown"
    assert market("New Zealand; Australia") == "AU/NZ"
    assert market("Remote") == "unknown/other recorded location"


def legacy_mark(storage):
    """Synthetic pre-upgrade mark: delivery Undo metadata, no attempt events."""
    stamp = datetime.now(timezone.utc).isoformat()
    with storage._connect() as conn:
        conn.execute("update application_history set current_status='APPLIED',applied_at=?", (stamp,))
        conn.execute("""update telegram_deliveries set status='APPLIED',previous_status='SENT',
            last_action='APPLIED',last_action_id='legacy-token',last_action_at=?""", (stamp,))
    return stamp


def original_unbound_link(storage, monkeypatch, *, new=False):
    # Simulate the original commit's link before the association hook existed.
    with monkeypatch.context() as original:
        original.setattr("app.storage.application_outcomes.link_legacy_applied_mark", lambda *args, **kwargs: None)
        return storage.outcome_store().link("linkedin-email", "1", new=new)


@pytest.mark.parametrize("already_linked", [False, True])
def test_legacy_outcome_link_and_undo_preserve_events_and_exclude_attempt(storage, monkeypatch, already_linked):
    stamp = legacy_mark(storage)
    with storage._connect() as conn:
        schema = conn.execute("select name,sql from sqlite_master order by name").fetchall()
    store = storage.outcome_store()
    attempt = original_unbound_link(storage, monkeypatch) if already_linked else store.link("linkedin-email", "1")
    assert attempt["applied_action_id"] == (None if already_linked else "legacy-token")
    reply = store.record(attempt["attempt_id"], "human_response")
    corrected = store.record(attempt["attempt_id"], "correction", correct_event=reply["events"][-1]["event_id"])
    original_events = corrected["events"]
    # Restart is additive/idempotent and leaves an original unbound link untouched.
    storage = TelegramDeliveryStorage(storage._db_path)
    assert store.read(attempt["attempt_id"])["events"] == original_events
    with storage._connect() as conn:
        assert conn.execute("select name,sql from sqlite_master order by name").fetchall() == schema
    result = storage.undo_terminal_action(source="linkedin-email", external_id="1", chat_id="123", expected_action_id="legacy-token")
    assert result == ("ok", "SENT") and storage.get_history_status("linkedin-email", "1") == "SENT"
    after = store.read(attempt["attempt_id"])
    assert after["applied_action_id"] == "legacy-token" and after["voided_at"]
    assert after["events"][:len(original_events)] == original_events
    assert after["events"][-1]["kind"] == "applied_undone"
    evidence = [e for e in after["events"] if "legacy_applied_mark" in json.loads(e["details_json"])]
    assert len(evidence) == 1 and evidence[0]["kind"] == "linked" and evidence[0]["occurred_at"] is None
    assert json.loads(evidence[0]["details_json"])["legacy_applied_mark"] == {
        "chat_id": "123", "action_id": "legacy-token", "marked_at": stamp}
    assert not any(e["kind"] == "applied" for e in after["events"])  # No fabricated historical Applied.
    summary = ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]
    assert summary["all"]["attempts"] == 0 and summary["voided_attempts_excluded"] == 1
    assert ApplicationReportReader(storage._db_path).history()[0]["applied_at"] == stamp
    assert storage.undo_terminal_action(source="linkedin-email", external_id="1", chat_id="123",
        expected_action_id="legacy-token") == ("already_undone", None)
    assert store.read(attempt["attempt_id"]) == after


@pytest.mark.parametrize("already_linked", [False, True])
def test_legacy_undo_reverses_its_original_attempt_after_a_separate_confirmation(storage, monkeypatch, already_linked):
    legacy_mark(storage)
    store = storage.outcome_store()
    original = original_unbound_link(storage, monkeypatch) if already_linked else store.link("linkedin-email", "1")
    independent = store.link("linkedin-email", "1", new=True, confirmed=True)
    assert independent["applied_action_id"] != "legacy-token"
    assert store.read(original["attempt_id"])["is_current"] == 0
    storage.undo_terminal_action(source="linkedin-email", external_id="1", chat_id="123", expected_action_id="legacy-token")
    assert store.read(original["attempt_id"])["voided_at"]
    assert store.read(independent["attempt_id"]) == independent
    assert ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]["all"]["attempts"] == 1


def test_legacy_telegram_outcome_then_undo_reverses_the_linked_attempt(storage):
    legacy_mark(storage)
    client = Client()
    callback(storage, client, "outcome:li:1", key="legacy-menu")
    assert len(client.messages) == 1
    identity = ApplicationReportReader(storage._db_path).attempt_rows[0]["attempt_id"]
    callback(storage, client, "undo:li:1:legacy-token", key="legacy-undo")
    after = storage.outcome_store().read(identity)
    assert after["voided_at"] and storage.get_history_status("linkedin-email", "1") == "SENT"
    callback(storage, client, "undo:li:1:legacy-token", key="repeated-undo")
    assert storage.outcome_store().read(identity) == after


@pytest.mark.parametrize("confirmation", ["applied", "date", "date_on_link"])
def test_legacy_undo_never_borrows_an_independent_confirmation(storage, monkeypatch, confirmation):
    stamp = legacy_mark(storage)
    store = storage.outcome_store()
    if confirmation == "date_on_link":
        original = original_unbound_link(storage, monkeypatch)
        independent = store.record(original["attempt_id"], "details", details={"application_date": stamp})
    else:
        independent = store.link("linkedin-email", "1", confirmed=confirmation == "applied",
                                 applied_at=stamp if confirmation == "date" else None)
    store.link("linkedin-email", "1")
    storage.undo_terminal_action(source="linkedin-email", external_id="1", chat_id="123", expected_action_id="legacy-token")
    assert store.read(independent["attempt_id"]) == independent
    assert ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]["all"]["attempts"] == 1


@pytest.mark.parametrize("ambiguity", ["different_time", "missing_time", "missing_token", "other_chat", "multiple_links", "already_applied"])
def test_ambiguous_legacy_marks_do_not_guess_an_attempt_association(storage, monkeypatch, ambiguity):
    legacy_mark(storage)
    original = original_unbound_link(storage, monkeypatch)
    if ambiguity == "other_chat":
        storage.save_sent(source="linkedin-email", external_id="1", chat_id="456", message_id=43)
        storage.update_status(source="linkedin-email", external_id="1", chat_id="456", status="APPLIED")
    elif ambiguity == "multiple_links":
        original_unbound_link(storage, monkeypatch, new=True)
    else:
        column, value = {"different_time": ("last_action_at", "2020-01-01T00:00:00+00:00"),
                         "missing_time": ("last_action_at", None), "missing_token": ("last_action_id", None),
                         "already_applied": ("previous_status", "APPLIED")}[ambiguity]
        with storage._connect() as conn:
            conn.execute(f"update telegram_deliveries set {column}=?", (value,))
    linked = storage.outcome_store().link("linkedin-email", "1")
    assert linked["applied_action_id"] is None
    storage.undo_terminal_action(source="linkedin-email", external_id="1", chat_id="123", expected_action_id="legacy-token")
    assert storage.outcome_store().read(original["attempt_id"])["voided_at"] is None
    assert storage.outcome_store().read(original["attempt_id"])["events"] == original["events"]


def test_draft_application_date_projects_consistent_fallback_and_preserves_recorded_outcomes(storage):
    store = storage.outcome_store()
    store.preparation("linkedin-email", "1", "prepare_requested", run_id="draft-date")
    draft = ApplicationReportReader(storage._db_path).attempt_rows[0]
    with pytest.raises(ValueError, match="Confirm Applied"):
        store.record(draft["attempt_id"], "details", details={"method": "manual"})
    assert store.read(draft["attempt_id"])["stage"] == "not_applied"
    assert ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]["all"]["attempts"] == 0
    stamp = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    result = CliRunner().invoke(cli.app, ["application-outcome", "linkedin-email", "1", "details", "--attempt", draft["attempt_id"],
        "--applied-at", stamp, "--db-path", str(storage._db_path), "--json"])
    assert result.exit_code == 0, result.output
    dated = json.loads(result.output)["attempts"][0]
    assert dated["date_basis"] == "user_supplied" and dated["stage"] == "applied"
    assert ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]["all"]["attempts"] == 1
    offered = store.record(draft["attempt_id"], "offer")
    cleared = store.record(draft["attempt_id"], "details", details={"application_date": None})
    assert cleared["stage"] == offered["stage"] == "offer" and cleared["date_basis"] == "unknown"
    assert ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]["all"]["attempts"] == 0
    restored = store.record(draft["attempt_id"], "correction", correct_event=cleared["events"][-1]["event_id"])
    assert restored["stage"] == "offer" and restored["date_basis"] == "user_supplied"
    assert ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]["all"]["attempts"] == 1
    latest = store.record(draft["attempt_id"], "acknowledgement")
    assert latest["stage"] == "acknowledgement"  # Latest-recorded display semantics stay intact.
    assert ApplicationReportReader(storage._db_path).stats(days=None)["attempt_outcomes"]["all"]["metrics"]["offer"]["recorded_attempts"] == 1


@pytest.mark.parametrize("filters,expected", [({"source": "linkedin-email"}, 2), ({"company": "synthetic"}, 1),
    ({"source": "linkedin-email", "company": "synthetic"}, 1), ({"source": "other", "company": "synthetic"}, 0)])
def test_voided_attempt_diagnostic_respects_source_and_employer_filters(storage, filters, expected):
    vacancy(storage, "2", company="Second")
    vacancy(storage, "3", source="other", company="Third")
    for source, identity in [("linkedin-email", "1"), ("linkedin-email", "2"), ("other", "3")]:
        token = storage.apply_terminal_action(source=source, external_id=identity, chat_id="123", new_status="APPLIED",
            previous_status="SENT", action="APPLIED")
        storage.undo_terminal_action(source=source, external_id=identity, chat_id="123", expected_action_id=token)
    assert ApplicationReportReader(storage._db_path).stats(days=None, **filters)["attempt_outcomes"]["voided_attempts_excluded"] == expected
