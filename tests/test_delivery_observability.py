"""Delivery observability: no-card emails, reconsidered counter, first seen_at, manual-review schedule line."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

import app.cli as cli
from app.collectors.email_imap_client import RawEmailMessage
from app.collectors.linkedin_models import ContentCompleteness, LinkedInEmailVacancy
from app.storage.seen_jobs import SeenJobsStorage
from tests.test_linkedin_imap_incremental import _collector, _FakeIMAP
from tests.test_linkedin_manual_review import _vacancy


def test_messages_without_job_cards_are_reported(tmp_path, monkeypatch: pytest.MonkeyPatch):
    def parser(raw_message: RawEmailMessage):
        if raw_message.uid in {"31", "33"}:  # e.g. "want to continue receiving job alerts?" or a network email
            return []
        return [LinkedInEmailVacancy(
            external_id=raw_message.uid, title="Java Developer", company="Acme", location="Remote",
            url=f"https://www.linkedin.com/jobs/view/{raw_message.uid}/", snippet=None,
            email_message_id=raw_message.message_id, received_at=datetime.now(timezone.utc),
            content_completeness=ContentCompleteness.MINIMAL)]

    monkeypatch.setattr("app.collectors.linkedin_email_collector.parse_linkedin_email", parser)
    collector = _collector(tmp_path, _FakeIMAP(uids=[30, 31, 32, 33]))
    collector._bootstrap_message_limit = 10  # noqa: SLF001 - fetch every synthetic message
    collector.collect_and_analyze(limit=20, dry_run=True)
    diagnostics = collector.last_sync_diagnostics()
    assert diagnostics.no_card_uids == ("31", "33")
    line = cli._email_message_summary("linkedin-email", diagnostics)  # noqa: SLF001
    assert "messages fetched=4 parsed=4 with_cards=2 no_cards=2 no_card_uids=31,33" in line
    assert line.endswith("checkpoint=0->33")


def test_cycle_without_new_messages_logs_no_message_summary(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from tests.test_linkedin_imap_incremental import _patch_parser

    _patch_parser(monkeypatch)
    _collector(tmp_path, _FakeIMAP(uids=[20])).collect_and_analyze(limit=20, dry_run=True)
    second = _collector(tmp_path, _FakeIMAP(uids=[20]))
    second.collect_and_analyze(limit=20, dry_run=True)
    assert cli._email_message_summary("linkedin-email", second.last_sync_diagnostics()) is None  # noqa: SLF001
    assert cli._email_message_summary("habr", None) is None  # noqa: SLF001


def test_mark_seen_keeps_the_first_seen_at(tmp_path):
    storage = SeenJobsStorage(db_path=tmp_path / "jobs.db")
    storage.mark_seen("linkedin-email", "1")
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        conn.execute("update seen_jobs set seen_at = '2026-12-01T00:00:00+00:00'")
    storage.mark_seen("linkedin-email", "1")
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        rows = conn.execute("select seen_at from seen_jobs").fetchall()
    assert rows == [("2026-12-01T00:00:00+00:00",)] and storage.is_seen("linkedin-email", "1")


def test_reconsidered_cards_are_not_counted_as_new():
    fresh = cli.PipelineItem(source="linkedin-email", vacancy=_vacancy("a", "Java Developer", "Remote"))
    fresh.preanalysis_outcome = "new"
    again = cli.PipelineItem(source="linkedin-email", vacancy=_vacancy("b", "Java Developer", "Remote"))
    again.preanalysis_outcome, again.already_seen = "new", True
    seen = cli.PipelineItem(source="linkedin-email", vacancy=_vacancy("c", "Java Developer", "Remote"))
    seen.preanalysis_outcome, seen.already_seen = "already_seen", True
    result = cli.PipelineResult(items=[fresh, again, seen])
    assert result.new("linkedin-email") == 2  # accounting identity unchanged
    assert result.reconsidered("linkedin-email") == 1 and result.already_seen("linkedin-email") == 1


def test_manual_review_schedule_line_reports_split_quota_blocks_and_backlog_age():
    outcome = cli._ManualReviewOutcome  # noqa: SLF001
    report = cli._ManualReviewReport(  # noqa: SLF001
        enabled=True, day="2026-12-04", limit=20, used_before=3, carryover_limit=5, carryover_used_before=2,
        outcomes=[outcome("f1", "t", "MANUAL_REVIEW", "sent", fresh=True),
                  outcome("c1", "t", "MANUAL_REVIEW", "sent", fresh=False),
                  outcome("c2", "t", "QUOTA_EXHAUSTED", "carry-over limit", fresh=False,
                          first_seen_at="2026-12-01T12:00:00+00:00"),
                  outcome("f2", "t", "QUOTA_EXHAUSTED", "daily", fresh=True,
                          first_seen_at="2026-12-03T12:00:00+00:00")],
        selected=["f1", "c1"], fresh_selected=["f1"], carryover_selected=["c1"])
    now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc).timestamp()
    line = cli._manual_review_schedule_line(report, now=now)  # noqa: SLF001
    assert line == ("Manual review schedule: fresh_sent=1 carryover_sent=1 carryover_used=3/5 blocked_fresh=1 "
                    "blocked_carryover=1 backlog=2 backlog_oldest_days=3.0")
