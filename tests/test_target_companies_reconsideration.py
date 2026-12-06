"""Targeted reconsideration of stored Target Companies decisions. Synthetic vacancies only; no candidate data."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import app.cli as cli
import app.company_watch.selection_policy as selection_policy
import app.reconsider_target_companies as recon
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch import reconsideration as rc
from app.company_watch.analysis_cache import CachedTargetCompanyAnalysis
from app.company_watch.application_recommendation import ApplicationRecommendation
from app.company_watch.availability import AvailabilityStore
from app.company_watch.domain_policy import load_domain_policy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.reposts import key_for
from app.company_watch.review_lane import ACTIVATION_KEY, QUOTA_KEY, assess_review_lane
from app.company_watch.seniority import SeniorityClassification
from app.models import Decision, VacancyEvaluation
from app.storage.telegram_delivery import TelegramDeliveryStorage
from tests.test_run_target_companies import _constraints, _FakeTelegram

NOW = datetime(2026, 12, 7, 1, tzinfo=timezone.utc)
POLICY = load_domain_policy(Path("config/discovery_policy.yaml"))
SOURCE = "target_company:greenhouse:example"
OFFICE = ("You will build Java and Kotlin payment services on Kafka and PostgreSQL in our London office, own API design "
          "and improve reliability of the ledger platform for our international customers and partners. Python is a plus.")
REMOTE = ("Remote worldwide. You will build Java and Kotlin payment services on Kafka and PostgreSQL, own API design "
          "and improve reliability of the ledger platform for international customers. Python is a plus.")
PY_BLOCKER = "Mandatory implementation language is not evidenced: python"


def vacancy(external_id, *, title="Senior Java Engineer", location="London, United Kingdom", text=OFFICE):
    return NormalizedVacancy(source=SOURCE, external_id=str(external_id), title=title, description=text,
                             company="Example", location=location, employment="Full-time",
                             url=f"https://job-boards.greenhouse.io/example/jobs/{external_id}",
                             published_at="2026-12-05T00:00:00Z")


def evaluation(decision=Decision.STRONG_MATCH, *, blockers=(), score=92.0, matched=0.0, total=0.0, gaps=()):
    return VacancyEvaluation(decision=decision, summary="Java backend", decision_reason=(blockers or ["match"])[0],
                             matched_points=["java", "kafka"], gaps=list(gaps), nuances=[], match_percentage=score,
                             matched_score=matched, total_possible_score=total, recommended_resume="java",
                             recommended_cover_template="generic", resume_variant="java_backend",
                             technical_blockers=list(blockers), requirement_logic_version=2)


class Cache:
    def __init__(self):
        self.entries = {}

    def add(self, v, ev, disposition="RETAIN"):
        feasibility = assess_application_feasibility(vacancy_text=v.description, location=v.location)
        self.entries[(v.source, v.external_id)] = (v, CachedTargetCompanyAnalysis(
            evaluation=ev, feasibility=feasibility,
            recommendation=ApplicationRecommendation(label="CHECK_MANUALLY", reasons=["unclear"]),
            seniority=SeniorityClassification(label="SENIOR", reasons=[]),
            delivery_selection={"disposition": disposition, "reason": "stored"}))
        return v

    def get(self, v):
        entry = self.entries.get((v.source, str(v.external_id)))
        return entry[1] if entry else None

    def repost_index(self):
        index = {}
        for v, _ in self.entries.values():
            index.setdefault(key_for(v), set()).add(str(v.external_id))
        return index


@pytest.fixture
def world(tmp_path, monkeypatch):
    # Deterministic replay: the current description no longer yields any language blocker.
    monkeypatch.setattr(selection_policy, "apply_cached_technical_evidence",
                        lambda v, ev, **_: ev.model_copy(update={"technical_blockers": [], "technical_review_points": []}))
    monkeypatch.setattr(cli, "apply_cached_technical_evidence", lambda v, ev, **_: ev, raising=False)
    def resolver():
        def resolve(stored, replay, text):
            return {"python": ("yes", 3.0)} if stored.technical_blockers else {}
        resolve.covered = lambda gaps, text: [g for g in gaps if g == "llm integration"]
        return resolve

    monkeypatch.setattr(recon, "_language_resolver", resolver)
    monkeypatch.setattr(cli, "_resolved_resume_evaluation", lambda ev: ev)
    cli._TARGET_COMPANY_SENT_IN_PROCESS.clear()
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.set_state(ACTIVATION_KEY, "2026-12-07T00:00:00+00:00")
    cache, telegram, calls = Cache(), _FakeTelegram(), []

    class Analyzer:
        def __init__(self, result):
            self.result = result

        def analyze(self, text, content_completeness="FULL"):
            calls.append(text)
            return self.result

    def observe(ids, now=NOW):
        AvailabilityStore(storage).observe_board(SOURCE, frozenset(ids), set(ids), now=now)

    def assess(lane_limit=5, now=NOW):
        observed = [v for v, _ in cache.entries.values()]
        return recon.assess(listings=observed, cache=cache, deliveries=storage, chat_id="222", constraints=_constraints(),
                            companies_by_name={}, domain_policy=POLICY, lane_limit=lane_limit, now=now)

    def execute(selected, *, limit=5, lane_limit=5, allow_analysis=False, fresh=None, retry=False, now=NOW):
        settings = SimpleNamespace(target_companies_review_daily_limit=lane_limit,
                                   linkedin_manual_review_timezone="Pacific/Auckland")
        return recon.execute(selected, limit=limit, deliveries=storage, chat_id="222", telegram_client=telegram,
                             settings=settings, allow_analysis=allow_analysis,
                             analyzer_factory=lambda: Analyzer(fresh),
                             reassess=lambda c, f: recon.reassess_with(c, f, constraints=_constraints(),
                                                                       companies_by_name={}, lane_limit=lane_limit),
                             retry_interrupted=retry, now=now)

    return SimpleNamespace(storage=storage, cache=cache, telegram=telegram, calls=calls, observe=observe,
                           assess=assess, execute=execute, tmp_path=tmp_path)


def by_id(candidates, external_id):
    return next(c for c in candidates if c.vacancy.external_id == str(external_id))


def snapshot(path):
    with sqlite3.connect(path) as conn:
        return {t: conn.execute(f"select * from {t} order by 1").fetchall()
                for (t,) in conn.execute("select name from sqlite_master where type='table'")}


# --- classification -------------------------------------------------------------------------------------------

def test_language_blocker_is_corrected_deterministically_from_the_stored_score_components():
    stored = evaluation(Decision.IGNORE, blockers=[PY_BLOCKER], score=60.0, matched=9.0, total=15.0)
    assert rc.corrected_score(stored, {"python": ("yes", 3.0)}) == 80.0
    assert rc.corrected_score(stored, {"python": ("partial", 3.0)}) == 70.0
    assert rc.corrected_score(stored, {"python": ("optional", 3.0)}) == round(9 / (15 - 2.1) * 100, 1)
    assert rc.corrected_score(evaluation(score=50.0), {"python": ("yes", 3.0)}) is None  # legacy: no components


def test_deterministic_candidate_needs_no_llm_and_uses_the_review_lane(world):
    world.cache.add(vacancy(1), evaluation(Decision.IGNORE, blockers=[PY_BLOCKER], score=82.0, matched=12.3, total=15.0))
    world.observe({"1"})
    candidate = by_id(world.assess(), 1)
    assert candidate.assessment.group == rc.A and not candidate.assessment.needs_llm
    assert candidate.assessment.outcome == "REVIEW_LANE" and candidate.assessment.evaluation.decision == Decision.STRONG_MATCH


def test_rescored_below_threshold_is_a_mismatch(world):
    world.cache.add(vacancy(1), evaluation(Decision.IGNORE, blockers=[PY_BLOCKER], score=20.0, matched=2.0, total=15.0))
    world.observe({"1"})
    assert by_id(world.assess(), 1).assessment.group == rc.C


def test_stale_extraction_is_selected_for_fresh_analysis_only_when_promising(world):
    world.cache.add(vacancy(1), evaluation(Decision.IGNORE, score=40.0, gaps=["distributed systems"],
                                           blockers=["Required skills are missing"]))
    world.cache.add(vacancy(2, title="Senior Frontend Engineer"), evaluation(Decision.IGNORE, score=40.0, gaps=["react"]))
    world.observe({"1", "2"})
    import app.company_watch.reconsideration as module
    original = module.affected_rules
    world_rules = lambda **kw: ["skill-gap"]  # noqa: E731
    module.affected_rules = world_rules
    try:
        candidates = world.assess()
    finally:
        module.affected_rules = original
    assert by_id(candidates, 1).assessment.group == rc.B and by_id(candidates, 1).assessment.needs_llm
    assert by_id(candidates, 2).assessment.group == rc.C  # corrected gap is not overall suitability


@pytest.mark.parametrize("title", ["Senior ML Engineer", "Data Warehousing Engineer", "Trading Systems Engineer"])
def test_specialist_roles_are_excluded(world, title):
    world.cache.add(vacancy(1, title=title), evaluation(Decision.IGNORE, blockers=[PY_BLOCKER], matched=12.3, total=15.0))
    world.observe({"1"})
    assert by_id(world.assess(), 1).assessment.group == rc.C


def test_closed_and_stale_vacancies_are_unverifiable(world):
    world.cache.add(vacancy(1), evaluation())
    world.cache.add(vacancy(2), evaluation())
    world.observe({"1", "2"}, now=NOW - timedelta(hours=30))  # 2 is stale
    store = AvailabilityStore(world.storage)
    for hours in (2, 1):  # 1 is absent from two complete responses: CLOSED
        store.observe_board(SOURCE, frozenset({"2", "x"}), {"1", "2", "x"}, now=NOW - timedelta(hours=hours))
    world.storage.set_state(f"availability:{SOURCE}", world.storage.get_state(f"availability:{SOURCE}"))
    candidates = world.assess(now=NOW + timedelta(hours=30))
    assert {c.assessment.group for c in candidates} == {rc.D}


def test_delivered_skipped_applied_and_reposts_are_protected(world):
    for i in (1, 2, 3):
        world.cache.add(vacancy(i, text=OFFICE + f" Team {i}."), evaluation())
    world.cache.add(vacancy(4, text=OFFICE + " Team 1."), evaluation())  # same description as 1: repost
    world.observe({"1", "2", "3", "4"})
    world.storage.save_sent(source=SOURCE, external_id="1", chat_id="222", message_id=5)
    for i, status in (("2", "SKIPPED"), ("3", "APPLIED")):
        world.storage.upsert_application_history(source=SOURCE, external_id=i, title="t", company="c", location="l",
                                                 url="u", decision="STRONG_MATCH", decision_reason="r",
                                                 recommended_resume="java_backend")
        world.storage.mark_history_status(source=SOURCE, external_id=i, status=status,
                                          timestamp_field="skipped_at" if status == "SKIPPED" else "applied_at")
    before = snapshot(world.tmp_path / "jobs.db")["application_history"]
    candidates = world.assess()
    assert {c.vacancy.external_id: c.assessment.group for c in candidates} == {"1": "E", "2": "E", "3": "E", "4": "E"}
    assert "repost" in by_id(candidates, 4).assessment.reason
    assert world.execute([by_id(candidates, i) for i in (1, 2, 3, 4)])["sent"] == 0
    assert snapshot(world.tmp_path / "jobs.db")["application_history"] == before


# --- dry run and execution ------------------------------------------------------------------------------------

def test_dry_run_writes_nothing_and_calls_no_llm(world):
    world.cache.add(vacancy(1), evaluation(Decision.IGNORE, blockers=[PY_BLOCKER], matched=12.3, total=15.0))
    world.observe({"1"})
    before = snapshot(world.tmp_path / "jobs.db")
    candidates = world.assess()
    assert recon.select(candidates, ids=set(), rule="language-blocker")
    assert snapshot(world.tmp_path / "jobs.db") == before and world.telegram.cards == [] and world.calls == []


def test_execution_respects_the_batch_limit_and_routes(world):
    for i in (1, 2, 3):
        world.cache.add(vacancy(i, location="Remote", text=REMOTE + f" Team {i}."),
                        evaluation(Decision.IGNORE, blockers=[PY_BLOCKER], matched=12.3, total=15.0))
    world.observe({"1", "2", "3"})
    selected = recon.select(world.assess(), ids=set(), rule="language-blocker")
    assert {c.assessment.outcome for c in selected} == {"ROUTINE"}
    counts = world.execute(selected, limit=1)
    assert (counts["sent"], counts["deferred"]) == (1, 2) and len(world.telegram.cards) == 1


def test_review_lane_quota_is_shared_and_the_activation_boundary_is_kept(world):
    for i in (1, 2):
        world.cache.add(vacancy(i, text=OFFICE + f" Team {i}."), evaluation())  # historical strong RETAIN
    world.observe({"1", "2"})
    world.storage.set_state("linkedin_manual_review_quota", '{"day": "2026-12-07", "identities": ["a"]}')
    selected = recon.select(world.assess(), ids={f"{SOURCE}:1", "2"}, rule=None)
    assert [c.assessment.outcome for c in selected] == ["REVIEW_LANE", "REVIEW_LANE"]
    counts = world.execute(selected, lane_limit=1)
    assert (counts["sent"], counts["deferred"]) == (1, 1)
    assert world.storage.get_state(ACTIVATION_KEY) == "2026-12-07T00:00:00+00:00"  # never reset
    assert json.loads(world.storage.get_state(QUOTA_KEY))  # the lane's own ledger was used
    assert world.storage.get_state("linkedin_manual_review_quota") == '{"day": "2026-12-07", "identities": ["a"]}'
    item = selected[1].item  # the hourly lane still refuses historical entries without authorization
    lane = assess_review_lane(vacancy=item.vacancy, evaluation=item.evaluation, feasibility=item.feasibility,
                              selection=item.delivery_selection, recommendation=item.recommendation, domain_reason=None,
                              history_status=None, delivered=False, availability=(True, ""), analyzed_at=None,
                              activated_at="2026-12-07T00:00:00+00:00")
    assert not lane.eligible and "historical" in lane.reason


def test_failed_send_is_never_retried_without_confirmation_and_keeps_its_lane_slot(world):
    world.cache.add(vacancy(1), evaluation())
    world.cache.add(vacancy(2, text=OFFICE + " Team 2."), evaluation())
    world.observe({"1", "2"})
    world.telegram.fail = True
    assert world.execute(recon.select(world.assess(), ids={"1"}, rule=None), lane_limit=1)["send_errors"] == 1
    world.telegram.fail = False
    again = world.execute(recon.select(world.assess(), ids={"1"}, rule=None), lane_limit=1)
    assert again["sent"] == 0 and world.telegram.cards == []  # ambiguous: no automatic retry
    other = world.execute(recon.select(world.assess(), ids={"2"}, rule=None), lane_limit=1)
    assert other["sent"] == 0 and other["deferred"] == 1  # the ambiguous card still holds the slot
    confirmed = world.execute(recon.select(world.assess(), ids={"1"}, rule=None), lane_limit=1, retry=True)
    assert confirmed["sent"] == 1 and len(world.telegram.cards) == 1


def test_delivery_check_and_send_are_serialised_across_processes(world, monkeypatch):
    """The hourly cycle sending the same vacancy first (another process) blocks the reconsideration send."""
    import fcntl
    import app.cli as cli

    world.cache.add(vacancy(1), evaluation())
    world.observe({"1"})
    selected = recon.select(world.assess(), ids={"1"}, rule=None)
    lock_path = f"{world.storage._db_path}.target-delivery.lock"
    original = cli._deliver_target_company_item_locked

    def locked_send(*args, **kwargs):
        with open(lock_path, "a") as probe:  # held by the caller: a second process cannot acquire it
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raise AssertionError("delivery lock not held")
            except BlockingIOError:
                pass
        world.storage.save_sent(source=SOURCE, external_id="1", chat_id="222", message_id=7)  # the other process won
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_deliver_target_company_item_locked", locked_send)
    counts = world.execute(selected)
    assert counts["sent"] == 0 and world.telegram.cards == []  # re-checked under the lock


def test_repeated_and_interrupted_execution_is_idempotent(world):
    world.cache.add(vacancy(1), evaluation())
    world.cache.add(vacancy(2, text=OFFICE + " Team 2."), evaluation())
    world.observe({"1", "2"})
    assert world.execute(recon.select(world.assess(), ids={"1"}, rule=None))["sent"] == 1
    again = world.execute(recon.select(world.assess(), ids={"1"}, rule=None))
    assert again["sent"] == 0 and len(world.telegram.cards) == 1
    world.storage.set_state(recon.state_key(SOURCE, "2"), json.dumps({"status": "CLAIMED"}))  # interrupted
    selected = recon.select(world.assess(), ids={"2"}, rule=None)
    assert world.execute(selected)["sent"] == 0
    assert world.execute(selected, retry=True)["sent"] == 1
    assert json.loads(world.storage.get_state(recon.state_key(SOURCE, "2")))["status"] == "SENT"


def test_paid_analysis_only_when_allowed_and_never_twice(world):
    world.cache.add(vacancy(1, location="Remote", text=REMOTE),
                    evaluation(Decision.IGNORE, score=40.0, blockers=["Required skills are missing"]))
    world.observe({"1"})
    candidate = by_id(world.assess(), 1)
    candidate.assessment = rc.Assessment(rc.B, "stale", ["skill-gap"])
    fresh = evaluation(Decision.STRONG_MATCH)
    assert world.execute([candidate], fresh=fresh)["analyzed"] == 0 and world.calls == []
    world.telegram.fail = True
    assert world.execute([candidate], allow_analysis=True, fresh=fresh)["analyzed"] == 1
    candidate.assessment = rc.Assessment(rc.B, "stale", ["skill-gap"])
    world.telegram.fail = False
    counts = world.execute([candidate], allow_analysis=True, fresh=fresh, retry=True)  # confirmed not delivered
    assert counts["analyzed"] == 0 and counts["sent"] == 1 and len(world.calls) == 1  # stored analysis reused


def test_cli_requires_selection_for_execution_and_a_valid_rule():
    runner = CliRunner()
    assert runner.invoke(cli.app, ["reconsider-target-companies", "--limit", "2", "--execute"]).exit_code == 2
    assert runner.invoke(cli.app, ["reconsider-target-companies", "--limit", "2", "--rule", "x"]).exit_code == 2
    assert runner.invoke(cli.app, ["reconsider-target-companies", "--rule", "stack"]).exit_code == 2  # --limit required


def test_remaining_language_or_frontend_gaps_keep_a_mismatch():
    from app.requirement_evidence import language_hits

    stored = evaluation(Decision.IGNORE, score=40.0, blockers=["Required skills are missing"])
    for gaps, expected in ((["golang"], "language gap"), (["react"], "frontend"), (["distributed systems"], None)):
        replay = stored.model_copy(update={"technical_blockers": [], "gaps": gaps})
        verdict = rc.technical_verdict(stored=stored, replay=replay, rules=["skill-gap"], title="Senior Engineer",
                                       remaining_language_gaps=rc.remaining_language_gaps(stored, replay, language_hits, {}))
        assert (verdict.group == rc.C and expected in verdict.reason) if expected else verdict.group == rc.B


def test_gaps_covered_by_verified_experience_need_fresh_analysis_for_ai_roles(world):
    stored = evaluation(Decision.IGNORE, blockers=[PY_BLOCKER], score=0.0, matched=0.0, total=6.5,
                        gaps=["llm integration"]).model_copy(update={"matched_points": [], "summary": "AI automation"})
    world.cache.add(vacancy(1, title="Senior Engineer - AI Automation", location="Remote", text=REMOTE), stored)
    world.observe({"1"})
    candidate = by_id(world.assess(), 1)
    assert candidate.assessment.group == rc.B and "skill-gap" in candidate.assessment.rules


def test_unresolved_send_claim_blocks_reconsideration_until_the_operator_resolves_it(world):
    world.cache.add(vacancy(1), evaluation())
    world.observe({"1"})
    world.storage.claim_send(source=SOURCE, external_id="1", chat_id="222", status="TARGET_SEND_UNCERTAIN")
    selected = recon.select(world.assess(), ids={"1"}, rule=None)
    counts = world.execute(selected, retry=True)
    assert counts["sent"] == 0 and world.telegram.cards == [] and "resolve-target-delivery" in selected[0].result
    world.storage.resolve_target_send_claim(source=SOURCE, external_id="1", chat_id="222", delivered=False)
    assert world.execute(recon.select(world.assess(), ids={"1"}, rule=None))["sent"] == 1
