"""Fresh-first LinkedIn manual-review scheduling with a carry-over cap (synthetic, no network)."""
from __future__ import annotations

import json
import sqlite3
import pytest

from app.company_watch.manual_review import QUOTA_STATE_KEY, ManualReviewQuota, is_known_intermediary
from tests.test_linkedin_manual_review import DAY, SOURCE, _Env, _evaluation, _vacancy

MIDNIGHT = DAY + 10 * 3600  # 2026-12-01T11:00Z = 2026-12-02 00:00 Pacific/Auckland
CARRY_SEEN = "2026-12-01T05:00:00+00:00"  # 2026-12-01 18:00 NZ: previous local day
FRESH_SEEN = "2026-12-01T20:00:00+00:00"  # 2026-12-02 09:00 NZ: the new local day


class _Sched(_Env):
    def __init__(self, tmp_path, monkeypatch, *, limit=20, carryover=5):
        super().__init__(tmp_path, monkeypatch, limit=limit)
        self.carryover = carryover
        self.now = [MIDNIGHT + 300]

    def add(self, external_id, *, first_seen=CARRY_SEEN, company="Acme", title=None, location="Germany (Remote)"):
        vacancy = _vacancy(external_id, title or f"Java Developer {external_id}", location, company=company)
        self.seed(vacancy, _evaluation(), cached_at="2026-12-01T06:00:00+00:00")
        if first_seen is not None:
            self.storage.upsert_application_history(
                source=SOURCE, external_id=external_id, title=vacancy.title, company=company,
                location=vacancy.location, url=vacancy.url, decision="STRONG_MATCH", decision_reason="r",
                recommended_resume="java")
            with sqlite3.connect(self.db) as conn:
                conn.execute("update application_history set first_seen_at = ? where external_id = ?",
                             (first_seen, external_id))

    def quota(self):
        return ManualReviewQuota(self.storage, limit=self.limit, timezone_name="Pacific/Auckland",
                                 clock=lambda: self.now[0], carryover_limit=self.carryover)


def test_midnight_reset_with_large_backlog_sends_at_most_the_carryover_cap(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch)
    for i in range(12):
        env.add(f"old{i}")
    report = env.run()
    assert len(env.sent) == 5 and report.carryover_selected == env.sent and report.fresh_selected == []
    blocked = [o for o in report.outcomes if o.outcome == "QUOTA_EXHAUSTED"]
    assert len(blocked) == 7 and all("carry-over limit 5 reached" in o.reason for o in blocked)
    assert len(env.quota().used()) == 5 and env.quota().remaining() == 15  # 15 slots kept for fresh cards


def test_fresh_vacancies_after_midnight_and_during_the_day_use_the_remaining_quota(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch)
    for i in range(8):
        env.add(f"old{i}")
    env.run()  # 00:05: five carry-overs
    env.now[0] = MIDNIGHT + 9 * 3600  # 09:00 NZ
    for i in range(3):
        env.add(f"new{i}", first_seen=FRESH_SEEN)
    morning = env.run()
    assert sorted(morning.fresh_selected) == ["new0", "new1", "new2"] and morning.carryover_selected == []
    env.now[0] = MIDNIGHT + 15 * 3600  # 15:00 NZ: a large batch exhausts the daily quota
    for i in range(20):
        env.add(f"day{i:02d}", first_seen="2026-12-02T01:00:00+00:00")
    afternoon = env.run()
    assert len(afternoon.fresh_selected) == 12 and len(env.sent) == 20
    exhausted = [o for o in afternoon.outcomes if o.outcome == "QUOTA_EXHAUSTED"]
    assert {o.external_id for o in exhausted} >= {"old5", "old6", "old7"}
    assert any("daily manual-review quota 20 reached" in o.reason for o in exhausted)
    assert env.quota().remaining() == 0 and len(env.quota().used_carryover()) == 5


def test_fresh_cards_are_processed_before_carryovers_and_may_use_the_whole_quota(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, limit=4, carryover=5)
    env.now[0] = MIDNIGHT + 10 * 3600
    for i in range(10):
        env.add(f"old{i}")
    env.add("fresh1", first_seen=FRESH_SEEN)
    env.add("fresh2", first_seen=FRESH_SEEN)
    report = env.run()
    assert sorted(env.sent[:2]) == ["fresh1", "fresh2"]
    assert len(report.carryover_selected) == 2 and len(env.sent) == 4

    only_fresh = _Sched(tmp_path / "b", monkeypatch, limit=3, carryover=1)
    only_fresh.now[0] = MIDNIGHT + 10 * 3600
    for i in range(5):
        only_fresh.add(f"f{i}", first_seen=FRESH_SEEN)
    only_fresh.add("old")
    result = only_fresh.run()
    assert len(result.fresh_selected) == 3 and result.carryover_selected == []
    assert result.by_id()["old"].outcome == "QUOTA_EXHAUSTED"


def test_unused_quota_is_preserved_when_no_eligible_cards_remain(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch)
    env.add("old0")
    env.add("cpp", title="C++ Developer")  # no Java evidence: never used to fill the quota
    report = env.run()
    assert env.sent == ["old0"] and report.by_id()["cpp"].outcome != "MANUAL_REVIEW"
    assert env.quota().remaining() == 19


def test_carryover_cap_and_quota_persist_across_restarts(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, carryover=2)
    for i in range(6):
        env.add(f"old{i}")
    env.run()
    restarted = env.run()  # new storage objects: ledger read back from telegram_state
    assert len(env.sent) == 2 and restarted.selected == []
    state = json.loads(env.storage.get_state(QUOTA_STATE_KEY))
    assert state["day"] == "2026-12-02" and len(state["carryover"]) == 2 == len(state["identities"])


def test_legacy_ledger_counts_every_identity_as_carryover(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, carryover=2)
    env.storage.set_state(QUOTA_STATE_KEY, json.dumps(
        {"day": "2026-12-02", "identities": ["linkedin-email:a", "linkedin-email:b"]}))
    env.add("old0")
    env.add("fresh", first_seen=FRESH_SEEN)
    report = env.run()
    assert env.sent == ["fresh"] and report.by_id()["old0"].outcome == "QUOTA_EXHAUSTED"


def test_failed_send_releases_the_carryover_slot(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, carryover=1)
    env.add("old0")
    env.fail_sends = True
    assert env.run().by_id()["old0"].outcome == "SEND_FAILED"
    assert env.quota().used() == [] and env.quota().used_carryover() == []
    env.fail_sends = False
    env.run()
    assert env.sent == ["old0"] and env.quota().used_carryover() == ["linkedin-email:old0"]


def test_no_duplicate_delivery_and_missing_first_discovery_is_a_carryover(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, carryover=1)
    env.add("unknown", first_seen=None)  # no history row: conservatively a carry-over
    env.add("fresh", first_seen=FRESH_SEEN)
    report = env.run()
    assert report.by_id()["unknown"].fresh is False and sorted(env.sent) == ["fresh", "unknown"]
    env.now[0] += 86400
    again = env.run()
    assert again.selected == [] and sorted(env.sent) == ["fresh", "unknown"]
    assert {o.outcome for o in again.outcomes} == {"ALREADY_DELIVERED"}


def test_default_configuration_keeps_previous_behaviour(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, limit=5, carryover=None)
    for i in range(7):
        env.add(f"old{i}")
    env.run()
    assert len(env.sent) == 5  # carry-overs may still use the whole (unchanged) limit at midnight


def test_direct_employers_rank_before_known_intermediaries(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, limit=20, carryover=1)
    env.add("agency", company="Jobgether", first_seen="2026-12-01T05:30:00+00:00")  # newer
    env.add("employer", company="Nordea", first_seen=CARRY_SEEN)
    env.run()
    assert env.sent == ["employer"]
    assert is_known_intermediary("Socialite Recruitment Ltd.") and is_known_intermediary("Free-Work UK")
    assert not is_known_intermediary("Nordea") and not is_known_intermediary(None)


def test_carryover_setting_is_optional_and_validated(monkeypatch):
    from pydantic import ValidationError
    from app.config import Settings

    for key, value in {"LLM_API_URL": "u", "LLM_API_KEY": "k", "LLM_MODEL": "m"}.items():
        monkeypatch.setenv(key, value)
    assert Settings(_env_file=None).linkedin_manual_review_carryover_daily_limit is None
    monkeypatch.setenv("LINKEDIN_MANUAL_REVIEW_DAILY_LIMIT", "20")
    monkeypatch.setenv("LINKEDIN_MANUAL_REVIEW_CARRYOVER_DAILY_LIMIT", "5")
    settings = Settings(_env_file=None)
    assert (settings.linkedin_manual_review_daily_limit, settings.linkedin_manual_review_carryover_daily_limit) == (20, 5)
    monkeypatch.setenv("LINKEDIN_MANUAL_REVIEW_CARRYOVER_DAILY_LIMIT", "-1")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_dry_run_preview_respects_the_carryover_cap_without_using_quota(tmp_path, monkeypatch):
    env = _Sched(tmp_path, monkeypatch, carryover=2)
    for i in range(4):
        env.add(f"old{i}")
    report = env.run(dry_run=True)
    assert len(report.carryover_selected) == 2 and env.sent == [] and env.quota().used() == []
