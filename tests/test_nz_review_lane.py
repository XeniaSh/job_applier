"""NZ priority CHECK_MANUALLY lane for incomplete NZ POTENTIAL LinkedIn cards (synthetic, no LLM)."""
from __future__ import annotations

import json

import pytest

import app.cli as cli
from app.company_watch.manual_review import (
    NZ_QUOTA_STATE_KEY,
    NZ_REVIEW,
    NZ_REVIEW_INFO,
    NZ_REVIEW_ROUTE,
    QUOTA_STATE_KEY,
    nz_title_evidence,
)
from app.models import Decision
from tests.test_linkedin_manual_review import SOURCE, _Env, _evaluation, _vacancy
from tests.test_manual_review_scheduling import CARRY_SEEN, FRESH_SEEN, MIDNIGHT

POTENTIAL = "Backend signal is present, but the email card lacks enough explicit stack evidence."

# The ten production examples accepted for the lane (titles, companies and locations as delivered by LinkedIn).
ACCEPTED = [
    ("westpac", "Senior Software Engineer", "Westpac New Zealand", "Auckland, New Zealand"),
    ("asb", "Senior Software Engineer", "ASB Bank", "Auckland"),
    ("comrad", "Intermediate Software Engineer", "Comrad Medical Systems", "Christchurch (On-site)"),
    ("orion", "Software Engineer", "Orion Health", "Auckland (Hybrid)"),
    ("workday", "Software Development Engineer, Payroll Development", "Workday", "Auckland (Hybrid)"),
    ("seequent", "Software Engineer", "Seequent", "Christchurch"),
    ("xe", "Full Stack Software Engineer", "Xe.com", "Christchurch (Hybrid)"),
    ("airnz", "Senior Software Engineer (Microservices)", "Air New Zealand", "Auckland (On-site)"),
    ("randstad", "Senior API Developer", "Randstad New Zealand", "Auckland"),
    ("halter", "Senior Software Engineer - Data Platforms", "Halter", "Auckland, New Zealand (On-site)"),
]
EXCLUDED = [
    ("datacom", "CONTRACT - Technical Lead - Java / Spring Boot | Auckland | 12 Months", "Datacom", "Auckland (Hybrid)"),
    ("takeoff", "Lead Software Engineer – Integrations & API Platform", "TakeoffQS", "Christchurch (On-site)"),
    ("jobgether", "Head of Trading Desk Platform (C++)", "Jobgether", "New Zealand (Remote)"),
    ("halterdata", "Senior Data Engineer", "Halter", "Auckland, New Zealand (On-site)"),
    ("frontend", "Senior Frontend Engineer", "Acme", "Wellington"),
    ("qa", "Senior QA Software Engineer", "Acme", "Auckland"),
    ("dotnet", "Senior .NET Software Developer", "Acme", "Auckland"),
    ("python", "Python Backend Engineer", "Acme", "Auckland"),
    ("mobile", "Mobile Software Engineer", "Acme", "Auckland"),
    ("devops", "Platform DevOps Engineer", "Acme", "Auckland"),
    ("mandarin", "Software Engineer - Mandarin Speaking", "Acme", "Auckland"),
    ("generic", "Developer", "NNIT", "Auckland"),
]


def _env(tmp_path, monkeypatch, *, nz_limit=20):
    env = _Env(tmp_path, monkeypatch)
    env.nz_limit = nz_limit
    return env


def _seed(env, external_id, title, company, location, *, decision=Decision.POTENTIAL_MATCH, first_seen=None):
    vacancy = _vacancy(external_id, title, location, company=company)
    env.seed(vacancy, _evaluation(decision, POTENTIAL))
    if first_seen:
        env.storage.upsert_application_history(source=SOURCE, external_id=external_id, title=title, company=company,
                                               location=location, url=vacancy.url, decision=decision.value,
                                               decision_reason="r", recommended_resume="java")
        import sqlite3
        with sqlite3.connect(env.db) as conn:
            conn.execute("update application_history set first_seen_at = ? where external_id = ?",
                         (first_seen, external_id))


def test_accepted_production_examples_are_selected_and_exclusions_hold(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    for case in ACCEPTED + EXCLUDED:
        _seed(env, *case)
    outcome = env.run(dry_run=True, lane="nz").by_id()
    assert {k for k, v in outcome.items() if v.outcome == NZ_REVIEW} == {case[0] for case in ACCEPTED}
    assert outcome["datacom"].outcome == "SKIP" and "LEAD_MANAGER" in outcome["datacom"].reason
    assert outcome["mandarin"].outcome == "SKIP" and "Mandarin" in outcome["mandarin"].reason
    for key in ("frontend", "qa", "dotnet", "python", "mobile", "devops", "halterdata", "generic"):
        assert outcome[key].outcome in {"RETAIN", "SKIP"}, key
    assert all("stack unknown" in outcome[case[0]].reason for case in ACCEPTED)
    assert env.sent == []  # dry run


def test_card_says_stack_unknown_and_claims_no_eligibility(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _seed(env, "airnz", "Senior Software Engineer (Microservices)", "Air New Zealand", "Auckland (On-site)")
    report = env.run(lane="nz")
    card = env.cards[0]
    assert env.sent == ["airnz"] and report.selected == ["airnz"]
    assert card.employment_route == NZ_REVIEW_ROUTE == "CHECK_MANUALLY — NZ priority; stack unknown."
    assert card.info_items[0] == NZ_REVIEW_INFO and "sponsorship and work rights are unconfirmed" in card.info_items[1]
    assert card.decision == "POTENTIAL_MATCH" and card.match_percentage is None
    saved = json.loads(env.storage.get_prepare_cache(SOURCE, "airnz")["vacancy_json"])
    assert saved["delivery_selection"]["disposition"] == NZ_REVIEW


def test_lane_is_disabled_by_default(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch, nz_limit=0)
    _seed(env, "orion", "Software Engineer", "Orion Health", "Auckland (Hybrid)")
    assert env.run(lane="nz").enabled is False and env.sent == []

    from app.config import Settings
    for key, value in {"LLM_API_URL": "u", "LLM_API_KEY": "k", "LLM_MODEL": "m"}.items():
        monkeypatch.setenv(key, value)
    assert Settings(_env_file=None).linkedin_nz_review_daily_limit == 0


def test_separate_quota_independent_of_the_general_lane(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch, nz_limit=2)
    env.limit = 1
    _seed(env, "de1", "Java Developer", "Acme", "Germany (Remote)", decision=Decision.STRONG_MATCH)
    _seed(env, "de2", "Java Developer", "Acme", "Austria (Remote)", decision=Decision.STRONG_MATCH)
    for case in ACCEPTED[:3]:
        _seed(env, *case)
    general = env.run()
    assert len(general.selected) == 1 and all(c[0] not in general.selected for c in ACCEPTED)  # NZ never here
    nz = env.run(lane="nz")
    assert len(nz.selected) == 2 and nz.counts()["QUOTA_EXHAUSTED"] == 1
    assert len(json.loads(env.storage.get_state(QUOTA_STATE_KEY))["identities"]) == 1
    assert len(json.loads(env.storage.get_state(NZ_QUOTA_STATE_KEY))["identities"]) == 2
    assert env.run(lane="nz").selected == []  # persisted: no re-send, quota used


def test_fresh_nz_cards_go_first(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch, nz_limit=1)
    env.now[0] = MIDNIGHT + 9 * 3600
    _seed(env, "old", "Software Engineer", "Seequent", "Christchurch", first_seen=CARRY_SEEN)
    _seed(env, "new", "Software Engineer", "Orion Health", "Auckland (Hybrid)", first_seen=FRESH_SEEN)
    report = env.run(lane="nz")
    assert env.sent == ["new"] and report.fresh_selected == ["new"]


def test_strong_nz_cards_keep_the_ordinary_route(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    _seed(env, "strong", "Java Software Developer", "Socialite Recruitment Ltd.", "Wellington, New Zealand (Hybrid)",
          decision=Decision.STRONG_MATCH)
    _seed(env, "sydney", "Software Engineer", "Acme", "Sydney, NSW")
    outcome = env.run(lane="nz").by_id()
    assert outcome["strong"].outcome == "NOT_APPLICABLE" and outcome["sydney"].outcome == "NOT_APPLICABLE"
    assert env.sent == []


def test_final_delivery_decision_explains_nz_lane_sends():
    nz_outcome = cli._ManualReviewOutcome("x", "Software Engineer", NZ_REVIEW, "sent: NZ software engineering title")
    item = cli.PipelineItem(source=SOURCE, vacancy=_vacancy("x", "Software Engineer", "Auckland"))
    item.analysis_result = _evaluation(Decision.POTENTIAL_MATCH, POTENTIAL)
    item.delivery_selection = cli.DeliverySelection("ROUTINE", "MATCH", "UNKNOWN", "Priority route")
    assert cli._final_delivery_decision(item, nz_outcome)[0] == NZ_REVIEW  # noqa: SLF001


@pytest.mark.parametrize("title,tier,stack", [
    ("Senior Software Engineer (Microservices)", 0, "stack unknown"),
    ("Senior API Developer", 0, "stack unknown"),
    ("Software Engineer", 1, "stack unknown"),
    ("Full Stack Software Engineer", 1, "stack unknown"),
    ("Backend Engineer (Java)", 0, "Java named in the title, compatibility unconfirmed"),
])
def test_nz_title_evidence_distinguishes_unknown_stack_from_named_java(title, tier, stack):
    evidence = nz_title_evidence(title)
    assert evidence is not None and evidence.tier == tier and evidence.reason.endswith(stack)


@pytest.mark.parametrize("title", ["Senior Frontend Engineer", "React Developer", "Data Engineer", "Engineer",
                                   "Network Engineer", "Software Engineer in Test", "Node.js Backend Developer"])
def test_nz_title_evidence_rejects_unrelated_roles(title):
    assert nz_title_evidence(title) is None
