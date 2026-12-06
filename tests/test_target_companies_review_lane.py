"""Target Companies unknown-sponsorship manual-review lane. Synthetic vacancies; no candidate data."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.application_recommendation import ApplicationRecommendation
from app.company_watch.availability import AvailabilityStore
from app.company_watch.domain_policy import load_domain_policy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.review_lane import ACTIVATION_KEY, QUOTA_KEY, REVIEW_NOTE, employment_countries
from app.company_watch.selection_policy import select_delivery
from app.models import Decision, VacancyEvaluation
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import build_action_buttons
from tests.test_run_target_companies import _FakeTelegram

NOW = datetime(2026, 12, 7, 1, tzinfo=timezone.utc)  # 14:00 in Pacific/Auckland
POLICY = load_domain_policy(Path("config/discovery_policy.yaml"))


class Cache:
    def __init__(self, analyzed_at: str | None):
        self.value = analyzed_at

    def analyzed_at(self, vacancy):
        return self.value


def item(external_id="1", *, text="Java backend services in our office.", location="London, United Kingdom",
         decision=Decision.STRONG_MATCH, company="Example", blockers=(), published="2026-12-06T00:00:00Z"):
    vacancy = NormalizedVacancy(source="target_company:greenhouse:example", external_id=external_id,
                                title="Senior Java Engineer", description=text, company=company, location=location,
                                employment="Full-time", url=f"https://job-boards.greenhouse.io/example/jobs/{external_id}",
                                published_at=published)
    evaluation = VacancyEvaluation(decision=decision, summary="Backend", decision_reason="match", matched_points=["java"],
                                   gaps=[], nuances=[], match_percentage=92.0, recommended_resume="java",
                                   recommended_cover_template="generic", resume_variant="java_backend",
                                   technical_blockers=list(blockers))
    feasibility = assess_application_feasibility(vacancy_text=text, location=location)
    recommendation = ApplicationRecommendation(label="CHECK_MANUALLY", reasons=["sponsorship/relocation/location is unclear"])
    selection = select_delivery(vacancy, evaluation, feasibility, recommendation=recommendation)
    return cli._TargetCompanyAnalysisItem(vacancy=vacancy, evaluation=evaluation, feasibility=feasibility,  # noqa: SLF001
                                         recommendation=recommendation, delivery_selection=selection)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_resolved_resume_evaluation", lambda evaluation: evaluation)
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    telegram = _FakeTelegram()
    cli._TARGET_COMPANY_SENT_IN_PROCESS.clear()

    def run(items, *, limit=5, analyzed_at="2026-12-07T00:30:00+00:00", now=NOW, open_ids=None, seen_at=None):
        availability = AvailabilityStore(storage)
        ids = {i.vacancy.external_id for i in items} if open_ids is None else open_ids
        if ids:
            availability.observe_board("target_company:greenhouse:example", frozenset(ids), set(ids), now=seen_at or now)
        settings = SimpleNamespace(target_companies_review_daily_limit=limit,
                                   linkedin_manual_review_timezone="Pacific/Auckland")
        return cli._deliver_target_company_review_lane(  # noqa: SLF001
            settings=settings, items=items, deliveries=storage, analysis_cache=Cache(analyzed_at),
            telegram_client=telegram, chat_id="222", domain_policy=POLICY, now=now)

    storage.set_state(ACTIVATION_KEY, "2026-12-07T00:00:00+00:00")
    return SimpleNamespace(storage=storage, telegram=telegram, run=run)


def test_strong_match_with_unstated_sponsorship_is_delivered_as_review(world):
    counts = world.run([item()])
    assert counts["sent"] == 1
    (card,) = world.telegram.cards
    assert card.warnings[0] == REVIEW_NOTE and "unconfirmed" in card.employment_route
    assert "sponsorship is available" not in " ".join(card.warnings + card.info_items).lower()


def test_existing_card_actions_are_unchanged():
    texts = [b.text for row in build_action_buttons("target_company:greenhouse:example", "1",
                                                     "https://job-boards.greenhouse.io/example/jobs/1",
                                                     allow_prepare=False) for b in row]
    for label in ("Applied", "Skip", "Get resume", "Other profile", "Cover letter", "Salary"):
        assert any(label in t for t in texts), label


@pytest.mark.parametrize("text, eligible", [
    ("Java backend. Visa sponsorship may be available.", True),  # conditional: still uncertain
    ("Java backend. Must be based in London.", True),  # office presence, sponsorship unstated
    ("Java backend. We are unable to offer visa sponsorship.", False),
    ("Java backend. You must have the right to work in the UK.", False),
])
def test_sponsorship_and_work_rights_statements(world, text, eligible):
    assert (world.run([item(text=text)])["sent"] == 1) is eligible


@pytest.mark.parametrize("location, eligible", [
    ("Tallinn, Estonia", True), ("Zurich, Switzerland", True), ("Singapore", True), ("Toronto, ON, Canada", True),
    ("Sydney, Australia", True), ("Menlo Park, CA", True), ("Oslo, Norway", True), ("Bengaluru, India", False),
    ("Tel Aviv, IL", False), ("Remote", False),
])
def test_approved_and_other_countries(location, eligible):
    codes = employment_countries(location)
    from app.company_watch.review_lane import APPROVED_COUNTRIES
    assert (bool(codes) and codes <= APPROVED_COUNTRIES) is eligible


def test_ordinary_routes_never_use_the_lane(world):
    worldwide = item(text="Java backend. Remote worldwide.", location="Remote")
    nz = item(external_id="2", location="Auckland, New Zealand")
    assert worldwide.delivery_selection.disposition == "ROUTINE" and nz.delivery_selection.disposition == "ROUTINE"
    assert world.run([worldwide, nz])["eligible"] == 0


@pytest.mark.parametrize("kwargs", [
    {"decision": Decision.POTENTIAL_MATCH},
    {"blockers": ("Mandatory implementation language is not evidenced: golang",)},
    {"company": "Binance"},
])
def test_weak_matches_blockers_and_prohibited_domains_are_excluded(world, kwargs):
    assert world.run([item(**kwargs)])["sent"] == 0


def test_daily_quota_defers_and_resumes_the_next_day_and_survives_restart(world):
    items = [item(str(i), published=f"2026-12-0{i}T00:00:00Z") for i in (1, 2, 3)]
    first = world.run(items, limit=2)
    assert (first["sent"], first["deferred"]) == (2, 1)
    assert [c.external_id for c in world.telegram.cards] == ["3", "2"]  # most recently published first
    again = world.run(items, limit=2)  # same day, new run (restart): quota is persisted
    assert again["sent"] == 0
    next_day = world.run(items, limit=2, now=NOW + timedelta(days=1))
    assert next_day["sent"] == 1 and world.telegram.cards[-1].external_id == "1"


def test_failed_send_does_not_consume_the_quota(world):
    world.telegram.fail = True
    assert world.run([item()], limit=1)["send_errors"] == 1
    world.telegram.fail = False
    assert world.run([item()], limit=1)["sent"] == 1


def test_historical_entries_never_use_the_lane(world):
    assert world.run([item()], analyzed_at=None)["sent"] == 0  # cached before analyzed_at existed
    assert world.run([item()], analyzed_at="2026-12-06T23:00:00+00:00")["sent"] == 0  # before activation


def test_activation_boundary_is_persisted_once(tmp_path, monkeypatch, world):
    world.storage.set_state(ACTIVATION_KEY, "")
    world.run([], limit=5)
    first = world.storage.get_state(ACTIVATION_KEY)
    world.run([], limit=5, now=NOW + timedelta(hours=3))
    assert first == NOW.isoformat(timespec="seconds") and world.storage.get_state(ACTIVATION_KEY) == first


def test_disabled_lane_does_nothing(world):
    world.storage.set_state(ACTIVATION_KEY, "")
    assert world.run([item()], limit=0) == {"eligible": 0, "sent": 0, "deferred": 0, "send_errors": 0}
    assert not world.storage.get_state(ACTIVATION_KEY)


@pytest.mark.parametrize("case", ["no_evidence", "stale", "closed"])
def test_availability_is_required(world, case):
    if case == "no_evidence":
        counts = world.run([item()], open_ids=set())
    elif case == "stale":
        counts = world.run([item()], seen_at=NOW - timedelta(hours=30))
    else:
        store = AvailabilityStore(world.storage)
        store.observe_board("target_company:greenhouse:example", frozenset({"1"}), {"1"}, now=NOW - timedelta(hours=3))
        for hour in (2, 1):
            store.observe_board("target_company:greenhouse:example", frozenset({"x"}), {"1"}, now=NOW - timedelta(hours=hour))
        counts = world.run([item()], open_ids=set())
    assert counts["sent"] == 0


@pytest.mark.parametrize("status", ["delivered", "APPLIED", "SKIPPED"])
def test_delivered_applied_or_skipped_vacancies_are_excluded(world, status):
    candidate = item()
    if status == "delivered":
        world.storage.save_sent(source=candidate.vacancy.source, external_id="1", chat_id="222", message_id=4)
    else:
        world.storage.upsert_application_history(source=candidate.vacancy.source, external_id="1", title="t",
                                                 company="c", location="l", url="u", decision="STRONG_MATCH",
                                                 decision_reason="r", recommended_resume="java_backend")
        world.storage.mark_history_status(source=candidate.vacancy.source, external_id="1", status=status,
                                          timestamp_field="applied_at" if status == "APPLIED" else "skipped_at")
    assert world.run([candidate])["sent"] == 0


def test_linkedin_quotas_and_llm_are_untouched(world, monkeypatch):
    import app.llm_client as llm

    monkeypatch.setattr(llm.LLMClient, "_request_content", lambda *a, **k: pytest.fail("no LLM request"))
    world.storage.set_state("linkedin_manual_review_quota", '{"day": "2026-12-07", "identities": ["a"]}')
    world.run([item()])
    assert world.storage.get_state("linkedin_manual_review_quota") == '{"day": "2026-12-07", "identities": ["a"]}'
    assert world.storage.get_state(QUOTA_KEY)  # its own ledger


def test_full_cycle_with_the_lane_enabled_keeps_ordinary_delivery(monkeypatch, tmp_path):
    from tests.test_run_target_companies import _CountingAnalyzer, _run_cycle, _vacancy

    monkeypatch.setenv("TARGET_COMPANIES_REVIEW_DAILY_LIMIT", "5")
    result, analyzer, telegram, deliveries = _run_cycle(monkeypatch, tmp_path, vacancies=[_vacancy(external_id="9")],
                                                        analyzer=_CountingAnalyzer())
    assert len(telegram.cards) == 1 and len(analyzer.calls) == 1  # the ordinary route still delivers
    assert deliveries.get_state(ACTIVATION_KEY)  # activation recorded on the first enabled run
