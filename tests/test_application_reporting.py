from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest
from typer.testing import CliRunner

import app.cli as cli
from app.resume_policy import RESUME_VARIANT_IDS
from app.storage.application_reporting import ApplicationReportReader
from app.storage.telegram_delivery import TelegramDeliveryStorage
from tests.test_standalone_resume_retrieval import invoke
from app.telegram.resume_retrieval import profile_token

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)


def seed(storage, identity, *, source="test", company="Employer", location="Auckland, New Zealand",
         recommended="java_backend_nz", status="FOUND", **times):
    storage.upsert_application_history(source=source, external_id=identity, title="Java Backend",
        company=company, location=location, url="https://example.test/job", decision="STRONG_MATCH",
        decision_reason="Synthetic", recommended_resume=recommended)
    values = {"first_seen_at": NOW - timedelta(days=60), "current_status": status, **times}
    with storage._connect() as conn:
        conn.execute("update application_history set " + ", ".join(f"{key}=?" for key in values) +
                     " where source=? and external_id=?",
                     [v.isoformat() if isinstance(v, datetime) else v for v in values.values()] + [source, identity])


def report(storage, **options):
    return ApplicationReportReader(storage._db_path).stats(now=NOW, **options)


def test_4100_percent_population_error_uses_same_identity_prepared_cohort(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    for i in range(41):
        seed(storage, str(i), status="APPLIED", sent_at=NOW - timedelta(days=2),
             applied_at=NOW - timedelta(hours=1),
             **({"prepared_at": NOW - timedelta(days=1)} if i == 0 else {}))
    stats = report(storage)
    assert stats["first_milestones_in_period"]["applied_mark"] == 41
    assert stats["first_milestones_in_period"]["history_recorded"] == 0
    assert stats["cohorts"]["prepared_applied"] == {"numerator": 1, "denominator": 1, "percent": 100.0}
    assert stats["applied_marks_without_prior_prepared_evidence"] == 40
    assert stats["prepared_before_first_applied_evidence"] == 1
    assert stats["manual_vs_prepare_assisted_submissions"] is None
    assert stats["confirmed_submissions"] is None
    assert stats["prepare_requested_events"] is None


def test_older_preparation_and_reverse_order_do_not_enter_wrong_cohort(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    seed(storage, "older-prep", prepared_at=NOW - timedelta(days=40), applied_at=NOW - timedelta(hours=1))
    seed(storage, "reverse-order", prepared_at=NOW - timedelta(days=1), applied_at=NOW - timedelta(days=2))
    seed(storage, "empty-followup", prepared_at=NOW - timedelta(days=1))
    stats = report(storage)
    assert stats["first_milestones_in_period"]["applied_mark"] == 2
    assert stats["cohorts"]["prepared_applied"] == {"numerator": 0, "denominator": 2, "percent": 0.0}
    assert stats["cohorts"]["sent_prepared"]["percent"] is None


@pytest.mark.parametrize("days,expected", [(1, 1), (7, 2), (30, 3), (None, 4)])
def test_periods_filter_each_first_milestone_not_first_seen(days, expected, tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    for i, age in enumerate([0.5, 3, 10, 40]):
        seed(storage, str(i), applied_at=NOW - timedelta(days=age))
    stats = report(storage, days=days)
    assert stats["first_milestones_in_period"]["applied_mark"] == expected
    assert stats["cumulative_first_milestones"]["applied_mark"] == 4
    assert stats["history_identities_current"] == 4


def test_inclusive_utc_boundaries_offsets_invalid_dates_and_future(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    for identity, value in {
        "lower": NOW - timedelta(days=1), "upper": NOW,
        "before": NOW - timedelta(days=1, microseconds=1),
        "future": NOW + timedelta(microseconds=1),
        "offset": "2026-11-29T01:00:00+13:00",  # same instant as lower UTC bound
        "invalid": "yesterday", "naive": "2026-11-29T11:00:00",
    }.items():
        seed(storage, identity, applied_at=value)
    stats = report(storage, days=1)
    assert stats["first_milestones_in_period"]["applied_mark"] == 3
    assert stats["timestamp_coverage"]["applied_at"]["invalid_or_no_timezone"] == 2
    assert stats["timestamp_coverage"]["applied_at"]["future"] == 1


def test_undo_changes_current_status_without_erasing_recorded_mark(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    storage.save_sent(source="test", external_id="1", chat_id="123", message_id=1)
    token = storage.apply_terminal_action(source="test", external_id="1", chat_id="123",
        new_status="APPLIED", previous_status="SENT", action="applied")
    assert storage.undo_terminal_action(source="test", external_id="1", chat_id="123", expected_action_id=token)[0] == "ok"
    stats = ApplicationReportReader(storage._db_path).stats(days=None)
    assert stats["current_statuses_all_time"] == {"SENT": 1}
    assert stats["cumulative_first_milestones"]["applied_mark"] == 1
    assert stats["first_applied_marks_still_currently_applied"] == 0
    assert stats["lifecycle_event_totals"] is None


def test_history_latest_milestone_is_max_not_coalesce_and_status_is_current(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    seed(storage, "a", applied_at=NOW - timedelta(days=10), skipped_at=NOW - timedelta(hours=1), status="SKIPPED")
    seed(storage, "b", sent_at=NOW - timedelta(hours=2), status="SENT")
    reader = ApplicationReportReader(storage._db_path)
    rows = reader.history(days=1, now=NOW)
    assert [r["external_id"] for r in rows] == ["a", "b"]
    assert rows[0]["display_date"] == (NOW - timedelta(hours=1)).isoformat()
    assert reader.history(days=1, date_field="applied_at", now=NOW) == []
    assert [r["external_id"] for r in reader.history(date_field="applied_at", now=NOW)] == ["a"]
    assert reader.history(status="APPLIED", now=NOW) == []
    assert storage.list_application_history()[0].external_id == "a"


def test_legacy_missing_columns_remain_unknown_and_reader_does_not_migrate(tmp_path):
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as conn:
        conn.execute("create table application_history(source text, external_id text, current_status text)")
        conn.execute("insert into application_history values('test','1','APPLIED')")
    before = db.read_bytes()
    reader = ApplicationReportReader(db)
    stats = reader.stats(now=NOW)
    assert stats["current_statuses_all_time"] == {"APPLIED": 1}
    assert stats["first_milestones_in_period"]["applied_mark"] is None
    assert stats["cohorts"]["prepared_applied"]["percent"] is None
    assert stats["latest_prepared_package_profiles_all_time"] is None
    assert reader.history(now=NOW)[0]["display_date"] == "unknown"
    with pytest.raises(ValueError, match="unavailable"):
        reader.history(date_field="applied_at", now=NOW)
    assert db.read_bytes() == before


def test_retain_and_skip_are_current_cache_snapshots_not_application_events(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    seed(storage, "history", company="Old employer", location=None)
    cache = tmp_path / "cache.json"
    entries = [dict(source="target_company:ashby:synthetic", external_id=str(i), company="Cached employer",
                    location="Wellington, New Zealand", application_recommendation=recommendation,
                    delivery_selection={"disposition": disposition}, policy_updated_at="2026-01-01T00:00:00Z",
                    evaluation={"resume_variant": "ai_backend_nz"})
               for i, (recommendation, disposition) in enumerate([("CHECK_MANUALLY", "RETAIN"), ("SKIP", "SKIP")])]
    cache.write_text(json.dumps({"entries": entries}))
    before = cache.read_bytes(), storage._db_path.read_bytes()
    stats = ApplicationReportReader(storage._db_path, analysis_cache_path=cache).stats(days=1, now=NOW)
    assert stats["history_identities_current"] == 1
    assert stats["first_milestones_in_period"]["history_recorded"] == 0
    assert stats["latest_policy_snapshot"]["delivery_dispositions"] == {"RETAIN": 1, "SKIP": 1}
    assert stats["breakdowns"]["employer"]["Cached employer"]["history_identities_current"] == 0
    assert stats["breakdowns"]["nz"]["NZ"]["latest_policy_snapshots"] == 2
    assert stats["breakdowns"]["nz"]["unknown/mixed"]["history_identities_current"] == 1
    assert before == (cache.read_bytes(), storage._db_path.read_bytes())


def test_nine_profiles_and_prepared_artifact_never_become_submitted_resume(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    for profile in RESUME_VARIANT_IDS:
        seed(storage, profile, recommended=profile)
    storage.save_preparation(source="test", external_id="java_backend", status="PREPARED",
        resume_name="fintech_backend_nz", language="en", error_message=None)
    # No registry/PDF loading: optional ai_backend_ru is reportable even with no PDF.
    stats = report(storage, days=None)
    assert set(stats["breakdowns"]["recommended_resume"]) == set(RESUME_VARIANT_IDS)
    assert all(g["history_identities_current"] == 1 for g in stats["breakdowns"]["recommended_resume"].values())
    assert stats["latest_prepared_package_profiles_all_time"] == {"fintech_backend_nz": 1}
    assert stats["actually_submitted_resumes"] is None


def test_resume_retrieval_and_manual_profile_choice_do_not_change_reports(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, variant="java_backend_nz")
    storage.upsert_application_history(source="habr", external_id="1", title="Synthetic", company="Synthetic",
        location="New Zealand", url=None, decision="STRONG_MATCH", decision_reason=None,
        recommended_resume="java_backend_nz")
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    before = ApplicationReportReader(tmp_path / "db.sqlite").stats(days=None, now=now)
    click()
    click("cvmenu")
    click("getcv", profile_token("ai_backend_nz"))
    after = ApplicationReportReader(tmp_path / "db.sqlite").stats(days=None, now=now)
    assert len(client.documents) == 2 and before == after
    assert after["first_milestones_in_period"]["prepared"] == 0
    assert after["first_milestones_in_period"]["applied_mark"] == 0


@pytest.mark.parametrize("command", ["application-stats", "application-history"])
@pytest.mark.parametrize("period", [["--days", "1"], ["--days", "7"], ["--days", "30"], ["--all-time"]])
def test_cli_periods_and_json_are_read_only(tmp_path, command, period, monkeypatch):
    monkeypatch.chdir(tmp_path)
    storage = TelegramDeliveryStorage(tmp_path / "db")
    seed(storage, "1", applied_at=NOW - timedelta(hours=1))
    before = storage._db_path.read_bytes()
    result = CliRunner().invoke(cli.app, [command, "--db-path", str(storage._db_path), "--json", *period])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)
    assert before == storage._db_path.read_bytes()


@pytest.mark.parametrize("command", ["application-stats", "application-history"])
def test_missing_database_is_unavailable_and_never_created(tmp_path, command):
    path = tmp_path / "absent" / "db"
    result = CliRunner().invoke(cli.app, [command, "--db-path", str(path)])
    assert result.exit_code == 2 and "unavailable" in result.output
    assert not path.parent.exists()


def test_source_employer_and_package_filters_use_the_same_identity_population(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    seed(storage, "a", source="one", company="Employer A", applied_at=NOW)
    seed(storage, "b", source="two", company="Employer B", applied_at=NOW)
    for source, identity, profile in [("one", "a", "java_backend"), ("two", "b", "ai_backend")]:
        storage.save_preparation(source=source, external_id=identity, status="PREPARED",
                                 resume_name=profile, language="en", error_message=None)
    stats = report(storage, source="one", company="employer a")
    assert stats["first_milestones_in_period"]["applied_mark"] == 1
    assert set(stats["breakdowns"]["source"]) == {"one"}
    assert stats["latest_prepared_package_profiles_all_time"] == {"java_backend": 1}


@pytest.mark.parametrize("payload", ["{broken", {"entries": [{}]}, {"entries": "invalid"}])
def test_unusable_policy_cache_is_explicitly_unknown_not_zero(tmp_path, payload):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    cache = tmp_path / "cache.json"
    cache.write_text(payload if isinstance(payload, str) else json.dumps(payload))
    stats = ApplicationReportReader(storage._db_path, analysis_cache_path=cache).stats(now=NOW)
    assert stats["latest_policy_snapshot"]["delivery_dispositions"] is None
    assert any("unavailable/invalid" in n for n in stats["notes"])


def test_legacy_cache_dictionary_entries_and_missing_metadata(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"entries": {"old-key": {
        "source": "one", "external_id": "1", "company": None,
        "delivery_selection": {"disposition": "RETAIN"}, "evaluation": None,
    }}}))
    stats = ApplicationReportReader(storage._db_path, analysis_cache_path=cache).stats(now=NOW)
    assert stats["latest_policy_snapshot"]["delivery_dispositions"] == {"RETAIN": 1}
    assert stats["breakdowns"]["recommended_resume"]["unknown"]["latest_policy_snapshots"] == 1


def test_compatibility_storage_stats_and_zero_denominator(tmp_path):
    storage = TelegramDeliveryStorage(tmp_path / "db")
    stats = storage.get_application_stats(days=None)
    assert stats["applied"] == 0 and stats["prepare_requested"] is None
    assert stats["cohorts"]["prepared_applied"]["percent"] is None
