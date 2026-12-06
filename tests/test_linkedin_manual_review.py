"""Bounded CHECK_MANUALLY delivery of incomplete LinkedIn RETAIN cards."""
from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.analysis_cache import vacancy_description_hash
from app.company_watch.candidate_constraints import CandidateConstraints
from app.company_watch.feasibility import (
    assess_application_feasibility,
    is_advertised_remote_location,
    unverified_restriction_signals,
)
from app.company_watch.manual_review import (
    MANUAL_REVIEW_INFO,
    MANUAL_REVIEW_ROUTE,
    QUOTA_STATE_KEY,
    ManualReviewQuota,
    adjust_incomplete_evaluation,
    title_jvm_evidence,
)
from app.models import Decision, RecommendedCoverTemplate, RecommendedResume, VacancyEvaluation
from app.storage.telegram_delivery import TelegramDeliveryStorage

SOURCE = "linkedin-email"
CHAT = "chat-1"
DAY = 1796086800.0  # 2026-12-01T01:00Z = 2026-12-01 14:00 Pacific/Auckland


def _evaluation(decision=Decision.STRONG_MATCH, reason="Explicit Java/JVM signal in title; job description is unavailable.",
                **fields) -> VacancyEvaluation:
    return VacancyEvaluation(
        decision=decision, summary="s", matched_points=[], gaps=[], nuances=[], match_percentage=None,
        matched_score=0.0, total_possible_score=0.0, recommended_resume=RecommendedResume.JAVA,
        recommended_cover_template=RecommendedCoverTemplate.GENERIC, decision_reason=reason, **fields)


def _vacancy(external_id, title, location, *, snippet=None, company="Acme"):
    return NormalizedVacancy(source=SOURCE, external_id=external_id, title=title, company=company, location=location,
                             employment=None, description=" ".join((snippet or "").split()),
                             url=f"https://www.linkedin.com/jobs/view/{external_id}/", published_at="2026-11-30T20:00:00+00:00",
                             snippet=snippet, content_completeness="PARTIAL")


class _Env:
    def __init__(self, tmp_path, monkeypatch, *, limit=5):
        self.db = tmp_path / "jobs.db"
        self.now = [DAY]
        self.limit = limit
        self.carryover = None  # LINKEDIN_MANUAL_REVIEW_CARRYOVER_DAILY_LIMIT (unset: previous behaviour)
        self.nz_limit = 0  # LINKEDIN_NZ_REVIEW_DAILY_LIMIT (0: NZ lane disabled)
        self.sent: list[str] = []
        self.fail_sends = False
        monkeypatch.setattr(cli, "TelegramDeliveryStorage", lambda *a, **k: TelegramDeliveryStorage(db_path=self.db))
        monkeypatch.setattr(cli, "load_candidate_constraints", lambda *a, **k: CandidateConstraints(
            known_languages=["english", "russian"], requires_visa_sponsorship=True, open_to_relocation=True,
            open_to_remote_worldwide=True, target_seniority=["MID", "SENIOR"], stretch_seniority=["STAFF_PLUS"],
            excluded_seniority=["INTERN", "JUNIOR", "LEAD_MANAGER"]))
        monkeypatch.setattr(cli, "_priority_companies", lambda: {})
        self.logs: list[str] = []
        monkeypatch.setattr(cli, "_run_log", lambda message, component=None: self.logs.append(message))
        self.storage = TelegramDeliveryStorage(db_path=self.db)

    def seed(self, vacancy, evaluation, *, cached_at=None):
        payload = {"external_id": vacancy.external_id, "title": vacancy.title, "url": vacancy.url,
                   "received_at": vacancy.published_at, "content_completeness": vacancy.content_completeness,
                   "description_hash": vacancy_description_hash(vacancy)}
        self.storage.save_prepare_cache(
            source=SOURCE, external_id=vacancy.external_id, evaluation_json=evaluation.model_dump_json(),
            analysis_text=vacancy.to_analysis_text(), title=vacancy.title, company=vacancy.company,
            location=vacancy.location, url=vacancy.url, content_completeness="PARTIAL", snippet=vacancy.snippet,
            received_at=vacancy.published_at, vacancy_json=json.dumps(payload))
        with sqlite3.connect(self.db) as conn:
            conn.execute("update vacancy_prepare_cache set cached_at = ? where external_id = ?",
                         (cached_at or "2026-11-30T21:00:00+00:00", vacancy.external_id))

    def run(self, *, dry_run=False, lane="general"):
        env = self

        class Client:
            def send_vacancy_card(self, card):
                from app.telegram.client import TelegramRequestError
                if env.fail_sends:
                    raise TelegramRequestError("synthetic outage")
                env.sent.append(card.external_id)
                env.cards = getattr(env, "cards", []) + [card]
                return SimpleNamespace(message_id=len(env.sent))

        settings = SimpleNamespace(linkedin_manual_review_daily_limit=self.limit,
                                   linkedin_manual_review_timezone="Pacific/Auckland",
                                   linkedin_manual_review_lookback_days=7,
                                   linkedin_manual_review_carryover_daily_limit=self.carryover,
                                   linkedin_nz_review_daily_limit=self.nz_limit)
        # The lookback is computed from the injected clock against stored cached_at values.
        return cli._run_linkedin_manual_review(settings=settings, deliveries=TelegramDeliveryStorage(db_path=self.db),  # noqa: SLF001
                                               telegram_client=Client(), chat_id=CHAT, dry_run=dry_run,
                                               clock=lambda: self.now[0], lane=lane)


def _production_cases():
    return [
        (_vacancy("exerizon", "AI Engineer (Java)", "Warsaw (Remote)", company="Exerizon"), _evaluation()),
        (_vacancy("deca", "Senior Backend Developer – Java / Kotlin", "Oslo (Remote)", company="Deca People AS"),
         _evaluation(reason="Explicit Java + backend signals in title; job description is unavailable.")),
        (_vacancy("findr", "Software Developer - Java, AI - Become a Software Architect - Remote Germany - €85,000",
                  "Germany (Remote)", company="Findr"), _evaluation()),
        (_vacancy("jobgether", "Head of Trading Desk Platform (C++)", "New Zealand (Remote)", company="Jobgether"),
         _evaluation(Decision.POTENTIAL_MATCH, "Backend signal is present, but the email card lacks enough explicit stack evidence.",
                     remote_type="country_limited", location_restrictions=["new zealand", "remote"])),
        (_vacancy("scalable", "Junior Kotlin / Java Software Engineer - Clearing & Settlement (m/f/x)", "Munich (Hybrid)",
                  company="Scalable Capital"), _evaluation()),
        (_vacancy("tenth", ".NET or Java | Full Stack", "Drammen (Hybrid)", company="Tenth Revolution Group"),
         _evaluation(Decision.IGNORE, "No Java/Kotlin/JVM requirement is explicitly present in the vacancy requirements.",
                     remote_type="hybrid", location_restrictions=["drammen", "hybrid"])),
    ]


def test_production_regression_cases(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch, limit=10)
    for vacancy, evaluation in _production_cases():
        env.seed(vacancy, evaluation)
    report = env.run(dry_run=True)
    outcome = report.by_id()
    assert {k for k, v in outcome.items() if v.outcome == "MANUAL_REVIEW"} == {"exerizon", "deca", "findr", "tenth"}
    assert outcome["jobgether"].outcome == "ROUTINE"  # NZ priority keeps the ordinary path, never this quota
    assert outcome["scalable"].outcome == "SKIP" and "JUNIOR" in outcome["scalable"].reason
    assert "permitted countries and worldwide remote eligibility are unconfirmed" in outcome["findr"].reason
    assert " only" not in outcome["findr"].reason
    # Explicit remote roles rank above the hybrid full-stack alternative.
    assert report.selected[-1] == "tenth"
    assert env.sent == [] and ManualReviewQuota(env.storage, limit=10, timezone_name="Pacific/Auckland",
                                                clock=lambda: DAY).used() == []  # dry run: no send, no quota


def test_incomplete_card_ignore_from_missing_description_is_not_java_absence():
    tenth = _evaluation(Decision.IGNORE, "No Java/Kotlin/JVM requirement is explicitly present in the vacancy requirements.")
    adjusted = adjust_incomplete_evaluation(tenth, title=".NET or Java | Full Stack", content_completeness="PARTIAL")
    assert adjusted.decision == Decision.POTENTIAL_MATCH
    assert adjust_incomplete_evaluation(tenth, title=".NET or Java | Full Stack", content_completeness="FULL").decision \
        == Decision.IGNORE  # a complete description keeps its verdict
    blocked = tenth.model_copy(update={"technical_blockers": ["Mandatory implementation language is not evidenced: c#"]})
    assert adjust_incomplete_evaluation(blocked, title=".NET or Java | Full Stack",
                                        content_completeness="PARTIAL").decision == Decision.IGNORE
    stack = _evaluation(Decision.IGNORE, 'Primary stack in the vacancy points to ".net", not the target Java backend stack.')
    assert adjust_incomplete_evaluation(stack, title=".NET or Java | Full Stack",
                                        content_completeness="PARTIAL").decision == Decision.IGNORE
    assert title_jvm_evidence("Head of Trading Desk Platform (C++)") is None
    assert title_jvm_evidence("Android Developer (Kotlin)") is None
    assert title_jvm_evidence("QA Engineer Java") is None
    assert title_jvm_evidence("Senior Software Engineer") is None


def test_quota_is_persistent_deduplicated_and_resets_by_local_day(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch, limit=2)
    for i in range(3):
        env.seed(_vacancy(f"j{i}", f"Java Developer {i}", "Germany (Remote)"), _evaluation())
    first = env.run()
    assert len(env.sent) == 2 and first.counts()["QUOTA_EXHAUSTED"] == 1

    restarted = env.run()  # new storage objects, same day: ledger persisted in telegram_state
    assert len(env.sent) == 2 and restarted.counts().get("MANUAL_REVIEW", 0) == 0
    assert restarted.counts()["ALREADY_DELIVERED"] == 2

    env.now[0] += 86400  # next local day
    env.run()
    assert sorted(env.sent) == ["j0", "j1", "j2"]  # each identity once, never re-sent
    state = json.loads(env.storage.get_state(QUOTA_STATE_KEY))
    assert state["identities"] == ["linkedin-email:j2"]


def test_quota_day_uses_configured_timezone():
    store = {}
    state = SimpleNamespace(get_state=store.get, set_state=store.__setitem__)
    late_utc = 1796079600.0  # 2026-11-30T23:00Z = 2026-12-01 12:00 NZDT
    assert ManualReviewQuota(state, limit=5, timezone_name="Pacific/Auckland", clock=lambda: late_utc).day() == "2026-12-01"
    assert ManualReviewQuota(state, limit=5, timezone_name="UTC", clock=lambda: late_utc).day() == "2026-11-30"


def test_send_failure_releases_slot_and_retries_later(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch, limit=1)
    env.seed(_vacancy("j1", "Java Developer", "Germany (Remote)"), _evaluation())
    env.fail_sends = True
    failed = env.run()
    assert failed.by_id()["j1"].outcome == "SEND_FAILED"
    assert ManualReviewQuota(env.storage, limit=1, timezone_name="Pacific/Auckland", clock=lambda: DAY).used() == []
    env.fail_sends = False
    env.run()
    assert env.sent == ["j1"]


def test_applied_and_skipped_decisions_are_preserved(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    for external_id, status in (("applied", "APPLIED"), ("skipped", "SKIPPED")):
        vacancy = _vacancy(external_id, "Java Developer", "Germany (Remote)")
        env.seed(vacancy, _evaluation())
        env.storage.upsert_application_history(source=SOURCE, external_id=external_id, title=vacancy.title,
                                               company="Acme", location=vacancy.location, url=vacancy.url,
                                               decision="STRONG_MATCH", decision_reason="r", recommended_resume="java")
        env.storage.mark_history_status(source=SOURCE, external_id=external_id, status=status,
                                        timestamp_field="applied_at" if status == "APPLIED" else "skipped_at")
    report = env.run()
    assert env.sent == [] and {o.outcome for o in report.outcomes} == {"USER_DECISION"}


def test_genuine_restrictions_and_domain_exclusions_are_not_bypassed(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("novisa", "Java Developer", "Berlin", snippet="Great team. We do not sponsor visas."),
             _evaluation(visa_sponsorship="no"))
    env.seed(_vacancy("based", "Java Developer", "Berlin", snippet="Candidates must currently live in Germany."),
             _evaluation())
    env.seed(_vacancy("gambling", "Java Developer", "Malta (Remote)", company="BetCorp"), _evaluation())
    env.seed(_vacancy("blocked", "Java Developer", "Germany (Remote)"),
             _evaluation(technical_blockers=["Mandatory implementation language is not evidenced: golang"]))
    monkeypatch.setattr(cli, "excluded_domain_reason",
                        lambda company, **kwargs: "excluded domain: gambling" if company == "BetCorp" else None)
    outcome = env.run().by_id()
    assert outcome["novisa"].outcome == "SKIP" and "employment incompatibility" in outcome["novisa"].reason
    assert outcome["based"].outcome == "RETAIN" and "employment incompatibility" in outcome["based"].reason
    assert outcome["gambling"].outcome == "SKIP" and "domain exclusion" in outcome["gambling"].reason
    assert outcome["blocked"].outcome == "SKIP" and "golang" in outcome["blocked"].reason
    assert env.sent == []


def test_lookback_and_insufficient_stored_data(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("old", "Java Developer", "Germany (Remote)"), _evaluation(), cached_at="2026-11-20T00:00:00+00:00")
    env.seed(_vacancy("nohash", "Java Developer", "Germany (Remote)"), _evaluation())
    with sqlite3.connect(env.db) as conn:
        conn.execute("update vacancy_prepare_cache set vacancy_json = '{}' where external_id = 'nohash'")
    report = env.run()
    assert "old" not in report.by_id()  # outside the 7-day lookback
    assert report.by_id()["nohash"].outcome == "INSUFFICIENT_DATA" and env.sent == []


def test_card_is_labelled_check_manually_and_selection_is_recorded(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("findr", "Software Developer - Java, AI", "Germany (Remote)"), _evaluation())
    env.run()
    card = env.cards[0]
    assert card.employment_route == MANUAL_REVIEW_ROUTE
    assert card.info_items[0] == MANUAL_REVIEW_INFO
    assert ("Advertised as remote (Germany (Remote)); permitted countries and worldwide remote eligibility "
            "are unconfirmed.") in card.info_items
    saved = json.loads(env.storage.get_prepare_cache(SOURCE, "findr")["vacancy_json"])
    assert saved["delivery_selection"]["disposition"] == "MANUAL_REVIEW"
    assert saved["description_hash"] == vacancy_description_hash(_vacancy("findr", "Software Developer - Java, AI",
                                                                          "Germany (Remote)"))
    assert env.storage.get_history_status(SOURCE, "findr") == "SENT"


def test_disabled_when_limit_is_zero(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch, limit=0)
    env.seed(_vacancy("j1", "Java Developer", "Germany (Remote)"), _evaluation())
    assert env.run().enabled is False and env.sent == []


def test_timezone_setting_is_validated(monkeypatch):
    from pydantic import ValidationError
    from app.config import Settings

    for key, value in {"LLM_API_URL": "u", "LLM_API_KEY": "k", "LLM_MODEL": "m"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("LINKEDIN_MANUAL_REVIEW_TIMEZONE", "Mars/Olympus")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    monkeypatch.setenv("LINKEDIN_MANUAL_REVIEW_TIMEZONE", "Europe/Berlin")
    settings = Settings(_env_file=None)
    assert settings.linkedin_manual_review_daily_limit == 5 and settings.linkedin_manual_review_lookback_days == 7


def test_office_city_is_advertised_location_not_unverified_restriction():
    london = assess_application_feasibility(location="London", location_restrictions=["london"])
    assert london.unverified_restriction_flags is False
    sydney = assess_application_feasibility(location="Sydney, NSW (On-site)", location_restrictions=["сидней", "он-сайт"])
    assert sydney.unverified_restriction_flags is False
    country_remote = assess_application_feasibility(location="Ireland (Remote)", remote_type="country_limited",
                                                    location_restrictions=["ireland", "remote"])
    assert country_remote.unverified_restriction_flags is False
    assert country_remote.remote_type != "worldwide"  # country-specific remote is never worldwide
    assert is_advertised_remote_location("Germany (Remote)") and not is_advertised_remote_location("Remote")


def test_genuine_restrictions_are_kept():
    extracted = assess_application_feasibility(location="London", location_restrictions=["UK residents only"])
    assert extracted.unverified_restriction_flags is True
    timezone_limit = assess_application_feasibility(location="Berlin", location_restrictions=["EU timezone overlap"])
    assert timezone_limit.unverified_restriction_flags is True
    verified = assess_application_feasibility(vacancy_text="Candidates must currently live in the US.", location="Austin")
    assert verified.geographic_restriction_verified is True
    presence = assess_application_feasibility(vacancy_text="Candidates must be based in the US.", location="Austin")
    assert presence.local_presence_required is True and presence.geographic_restriction_verified is False
    remote = assess_application_feasibility(vacancy_text="Remote role. Candidates must be based in the US.", location="US")
    assert remote.geographic_restriction_verified is True  # for a remote role it limits where the job may be done
    authorization = assess_application_feasibility(vacancy_text="Work authorization required.",
                                                   work_authorization_requirement="required")
    assert authorization.work_authorization_verified is True and authorization.work_authorization_requirement == "required"
    unverified_auth = assess_application_feasibility(work_authorization_requirement="required")
    assert unverified_auth.unverified_restriction_flags is True  # extraction-only claim stays flagged
    assert unverified_restriction_signals(["work from anywhere except US"]) == ["work from anywhere except US"]


def test_uzum_1958_explicit_worldwide_remote_control():
    text = ("Данные карточки: Ташкент • Удалённая работа • От 6 лет\n"
            "Что мы предлагаем\nУдаленка из любой точки мира или уютный офис в Ташкенте")
    assessment = assess_application_feasibility(
        vacancy_text=text, location="Ташкент", remote_type="worldwide",
        location_restrictions=["удалённая работа из любой точки мира", "офис в ташкенте"])
    assert assessment.unverified_restriction_flags is False
    assert assessment.remote_type == "worldwide" and assessment.geographic_restriction_verified is False


def test_final_delivery_decisions_are_explained():
    from app.company_watch.selection_policy import DeliverySelection

    vacancy = _vacancy("x", "Java Developer", "London")

    def item(**fields):
        fields.setdefault("analysis_result", _evaluation())
        return cli.PipelineItem(source=SOURCE, vacancy=vacancy, preanalysis_outcome="new", **fields)

    routine = DeliverySelection("ROUTINE", "MATCH", "SUPPORTED", "Explicit worldwide route")
    retain = DeliverySelection("RETAIN", "MATCH", "UNKNOWN", "Non-priority location")
    skip = DeliverySelection("SKIP", "MISMATCH", "UNKNOWN", "Technical/core-role mismatch")
    manual = cli._ManualReviewOutcome("x", "Java Developer", "MANUAL_REVIEW", "sent: explicit Java")  # noqa: SLF001
    quota = cli._ManualReviewOutcome("x", "Java Developer", "QUOTA_EXHAUSTED", "daily quota reached")  # noqa: SLF001
    final = cli._final_delivery_decision  # noqa: SLF001
    assert final(item(delivery_selection=routine, telegram_delivered=True), None)[0] == "ROUTINE"
    assert final(item(delivery_selection=retain), manual) == ("MANUAL_REVIEW", "sent: explicit Java")
    assert final(item(delivery_selection=retain), quota)[0] == "QUOTA_EXHAUSTED"
    assert final(item(delivery_selection=retain), None) == ("RETAIN", "Non-priority location")
    assert final(item(delivery_selection=skip), None) == ("SKIP", "Technical/core-role mismatch")
    below = item(delivery_selection=routine, analysis_result=_evaluation(Decision.POTENTIAL_MATCH))
    assert final(below, None)[0] == "BELOW_MIN_MATCH"
    prefiltered = cli.PipelineItem(source=SOURCE, vacancy=vacancy, preanalysis_outcome="prefiltered",
                                   prefilter_reason="excluded domain: gambling")
    assert final(prefiltered, None) == ("SKIP", "prefilter/domain exclusion: excluded domain: gambling")


def test_patrianna_is_excluded_by_the_existing_domain_policy(tmp_path, monkeypatch):
    """Real config/discovery_policy.yaml: exact employer identity, no description needed."""
    from app.company_watch.domain_policy import excluded_domain_reason, load_domain_policy

    assert excluded_domain_reason(company="Patrianna", source=SOURCE, text="", policy=load_domain_policy()) \
        == "excluded employer/project domain: gambling"
    assert excluded_domain_reason(company="RubyPlay", source=SOURCE, text="", policy=load_domain_policy()) \
        == "excluded employer/project domain: gambling"
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("patrianna", "Senior Java Engineer", "Poland (Remote)", company="Patrianna"), _evaluation())
    env.seed(_vacancy("deca", "Senior Backend Developer – Java / Kotlin", "Oslo (Remote)", company="Deca People AS"),
             _evaluation())
    outcome = env.run().by_id()
    assert outcome["patrianna"].outcome == "SKIP" and "gambling" in outcome["patrianna"].reason
    assert env.sent == ["deca"]


def test_remote_label_states_no_country_or_worldwide_conclusion(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("de", "Java Developer", "Germany (Remote)"), _evaluation())
    env.seed(_vacancy("berlin", "Java Developer", "Berlin (Hybrid)"), _evaluation())
    outcome = env.run(dry_run=True).by_id()
    assert "Advertised as remote (Germany (Remote)); permitted countries and worldwide remote eligibility are " \
           "unconfirmed." in outcome["de"].reason
    assert "only" not in outcome["de"].reason and "worldwide remote." not in outcome["de"].reason
    assert "relocation support is unknown" in outcome["berlin"].reason


def test_jobgether_cpp_head_role_is_undeliverable_on_the_ordinary_nz_route(monkeypatch):
    """Stored production evaluation replayed through the regular pipeline (no LLM)."""
    from app.company_watch.domain_policy import DomainPolicy

    vacancy, evaluation = next(case for case in _production_cases() if case[0].external_id == "jobgether")
    pipeline = cli._collect_pipeline_items(  # noqa: SLF001
        collectors=[cli.RuntimeCollector(name=SOURCE, collect_fn=lambda: [vacancy])],
        safe_error_formatter=lambda source, exc: "error")
    seen = SimpleNamespace(is_seen=lambda source, external_id: True, mark_seen=lambda source, external_id: None)
    lookup = lambda source, external_id: {  # noqa: E731
        "evaluation_json": evaluation.model_dump_json(),
        "vacancy_json": json.dumps({"description_hash": vacancy_description_hash(vacancy)})}

    class NoLLM:
        def analyze(self, *args, **kwargs):
            raise AssertionError("no LLM call expected")

    monkeypatch.setattr(cli, "_priority_companies", lambda: {})
    cli._analyze_pipeline_items(analyzer=NoLLM(), seen_jobs=seen, pipeline=pipeline, limit=20,  # noqa: SLF001
                                skip_seen=True, mark_seen=False, telegram_min_match="STRONG",
                                domain_policy=DomainPolicy(), analysis_lookup=lookup)
    item = next(i for i in pipeline.items if i.vacancy)
    assert item.delivery_selection.disposition == "ROUTINE"  # NZ priority route
    assert item.telegram_eligible is False  # POTENTIAL is below the STRONG delivery threshold
    assert cli._final_delivery_decision(item, None)[0] == "BELOW_MIN_MATCH"  # noqa: SLF001
    assert title_jvm_evidence(vacancy.title) is None  # and never a manual-review candidate


def test_office_presence_requirement_uses_the_bounded_manual_review_lane(tmp_path, monkeypatch):
    """"Must be based in Germany" for an office role asks for presence (relocation), not existing work rights."""
    env = _Env(tmp_path, monkeypatch)
    env.seed(_vacancy("presence", "Java Developer", "Berlin", snippet="Candidates must be based in Germany."),
             _evaluation())
    outcome = env.run().by_id()
    assert outcome["presence"].outcome == "MANUAL_REVIEW"
