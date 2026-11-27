"""Offline acceptance regressions: synthetic evidence and isolated SQLite only."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.collectors.habr_discovery import HabrDiscovery, HabrDiscoveryConfig, habr_policy
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.analysis_cache import TargetCompanyAnalysisCache, vacancy_description_hash
from app.company_watch.application_recommendation import recommend_application
from app.company_watch.candidate_constraints import CandidateConstraints
from app.company_watch.domain_policy import DomainPolicy
from app.company_watch.feasibility import assess_application_feasibility
from app.company_watch.models import TargetCompany
from app.company_watch.selection_policy import select_delivery
from app.company_watch.seniority import classify_seniority
from app.models import VacancyEvaluation
from app.storage.seen_jobs import SeenJobsStorage
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import TelegramRequestError


def constraints():
    return CandidateConstraints(known_languages=["english", "russian"], requires_visa_sponsorship=True,
        open_to_relocation=True, open_to_remote_worldwide=True, target_seniority=["MID", "SENIOR"],
        excluded_seniority=["INTERN", "JUNIOR", "LEAD_MANAGER"])


def vacancy(**updates):
    return replace(NormalizedVacancy(source="linkedin-email", external_id="synthetic-retain",
        company="Synthetic", title="Senior Java Backend Engineer", location="London",
        description="Java backend services. Hybrid role in London.", employment="Full-time",
        url="https://example.org/jobs/synthetic-retain", published_at=None), **updates)


def evaluation(**updates):
    return VacancyEvaluation(decision="STRONG_MATCH", summary="Synthetic Java backend match",
        recommended_resume="java", recommended_cover_template="generic", match_percentage=95,
        requirement_logic_version=2, **updates)


class Analyzer:
    def __init__(self, *, fail=False):
        self.calls, self.fail = 0, fail

    def analyze(self, *args, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("synthetic analysis failure")
        return evaluation()


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    seen = SeenJobsStorage(tmp_path / "jobs.db")
    monkeypatch.setattr(cli, "TelegramDeliveryStorage", lambda: storage)
    monkeypatch.setattr(cli, "_priority_companies", lambda: {})
    cards = []
    def analyze(v, analyzer):
        pipeline = cli._collect_pipeline_items(
            collectors=[cli.RuntimeCollector("linkedin-email", lambda: [v])], safe_error_formatter=lambda *a: "error")
        cli._analyze_pipeline_items(analyzer=analyzer, seen_jobs=seen, pipeline=pipeline,
            limit=1, skip_seen=True, mark_seen=True, domain_policy=DomainPolicy(),
            analysis_lookup=storage.get_prepare_cache)
        return pipeline
    def deliver(pipeline, *, fail=False):
        def send(card):
            if fail:
                raise TelegramRequestError("synthetic send failure")
            cards.append(card)
            return SimpleNamespace(message_id=len(cards))
        cli._deliver_pipeline_items(pipeline=pipeline, deliveries=storage,
            telegram_client=SimpleNamespace(send_vacancy_card=send), chat_id="synthetic")
    return SimpleNamespace(storage=storage, seen=seen, cards=cards, analyze=analyze, deliver=deliver)


def retain(runtime):
    v, analyzer = vacancy(), Analyzer()
    pipeline = runtime.analyze(v, analyzer)
    assert pipeline.items[0].delivery_selection.disposition == "RETAIN"
    runtime.deliver(pipeline)  # Persist analysis, not a delivery.
    assert runtime.cards == [] and analyzer.calls == 1
    return v


def test_unchanged_retained_description_reuses_snapshot_without_llm(runtime):
    v = retain(runtime)
    analyzer = Analyzer(fail=True)
    pipeline = runtime.analyze(v, analyzer)
    runtime.deliver(pipeline)
    assert analyzer.calls == 0 and runtime.cards == []
    assert pipeline.items[0].delivery_selection.disposition == "RETAIN"


def test_changed_retained_description_can_be_delivered_once_with_new_sponsorship(runtime):
    v = retain(runtime)
    new = replace(v, description="Java backend. We provide visa sponsorship. Relocation assistance available.")
    analyzer = Analyzer()
    pipeline = runtime.analyze(new, analyzer)
    assert analyzer.calls == 1 and pipeline.items[0].telegram_eligible
    runtime.deliver(pipeline)
    assert len(runtime.cards) == 1
    snapshot = runtime.storage.get_prepare_cache(v.source, v.external_id)
    assert json.loads(snapshot["vacancy_json"])["description_hash"] == vacancy_description_hash(new)
    cached = runtime.analyze(new, Analyzer(fail=True))
    runtime.deliver(cached)
    assert len(runtime.cards) == 1 and cached.items[0].telegram_already_delivered


def test_changed_description_analysis_failure_preserves_old_hash_and_retries(runtime):
    v = retain(runtime)
    before = runtime.storage.get_prepare_cache(v.source, v.external_id)
    new = replace(v, description="Java backend. We provide visa sponsorship.")
    failing = Analyzer(fail=True)
    failed = runtime.analyze(new, failing)
    runtime.deliver(failed)
    assert failed.items[0].error_stage == "analyze" and failing.calls == 1
    assert runtime.storage.get_prepare_cache(v.source, v.external_id) == before
    retry = Analyzer()
    retried = runtime.analyze(new, retry)
    runtime.deliver(retried)
    assert retry.calls == 1 and len(runtime.cards) == 1


@pytest.mark.parametrize("status,has_delivery", [
    ("SENT", True), ("PREPARED", True), ("APPLIED", True), ("SKIPPED", True),
    ("APPLIED", False), ("SKIPPED", False),
])
def test_new_evidence_preserves_previous_delivery_identity_and_user_lifecycle(runtime, status, has_delivery):
    v = retain(runtime)
    if has_delivery:
        runtime.storage.save_sent(source=v.source, external_id=v.external_id, chat_id="synthetic", message_id=91)
        runtime.storage.update_status(source=v.source, external_id=v.external_id, chat_id="synthetic", status=status)
    runtime.storage.mark_history_status(source=v.source, external_id=v.external_id, status=status)
    old_delivery = runtime.storage.get_delivery(v.source, v.external_id)
    new = replace(v, description="Java backend. We provide visa sponsorship.")
    pipeline = runtime.analyze(new, Analyzer())
    assert pipeline.items[0].telegram_eligible
    runtime.deliver(pipeline)
    assert runtime.cards == []
    assert runtime.storage.get_history_status(v.source, v.external_id) == status
    assert runtime.storage.get_delivery(v.source, v.external_id) == old_delivery


def test_failed_send_retries_cached_changed_description_without_another_llm_call(runtime):
    v = retain(runtime)
    new = replace(v, description="Java backend. We provide visa sponsorship.")
    first = runtime.analyze(new, Analyzer())
    runtime.deliver(first, fail=True)
    assert first.items[0].error_stage == "telegram"
    analyzer = Analyzer(fail=True)
    second = runtime.analyze(new, analyzer)
    runtime.deliver(second)
    assert analyzer.calls == 0 and len(runtime.cards) == 1


def test_habr_runtime_excludes_previous_skipped_cards_and_explicit_applied_history(tmp_path, monkeypatch):
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.save_sent(source="habr", external_id="skipped", chat_id="synthetic", message_id=90)
    storage.update_status(source="habr", external_id="skipped", chat_id="synthetic", status="SKIPPED")
    storage.mark_history_status(source="habr", external_id="applied", status="APPLIED")
    captured = {}
    def factory(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(collect=lambda: [])
    monkeypatch.setattr(cli, "HabrDiscovery", factory)
    monkeypatch.setattr(cli, "load_habr_config", lambda _: HabrDiscoveryConfig(state_dir=tmp_path / "habr"))
    monkeypatch.setattr(cli, "_telegram_destination_chat_id", lambda _: "synthetic")
    settings = SimpleNamespace(linkedin_email_enabled=False, greenhouse_boards=[], habr_discovery_enabled=True,
        habr_discovery_config_path=tmp_path / "unused.yaml")
    collectors = cli._build_runtime_collectors(settings=settings, analyzer=Analyzer(), seen_jobs=None,
        email_client=None, deliveries=storage)
    assert [c.name for c in collectors] == ["habr"]
    assert captured["was_sent"](vacancy(source="habr", external_id="skipped"))
    assert captured["was_sent"](vacancy(source="habr", external_id="applied"))
    assert not captured["was_sent"](vacancy(source="habr", external_id="unsent-retain"))


@pytest.mark.parametrize("entrypoint", ["analyze", "resolved"])
@pytest.mark.parametrize("explicit", [False, True])
def test_habr_cached_selection_refresh_is_persisted_without_llm_and_noop_is_readonly(tmp_path, entrypoint, explicit):
    adapter = HabrDiscovery(HabrDiscoveryConfig(state_dir=tmp_path), was_sent=lambda _: False, constraints=constraints())
    v = vacancy(source="habr", external_id="1000000001", location="Казахстан",
        description="Java backend. Можно удалённо." + (" Только из Казахстана." if explicit else ""))
    original = evaluation(remote_type="country_limited", work_authorization_requirement="required",
        location_restrictions=["Казахстан"])
    policy = habr_policy(v, original, constraints())
    desired = "RETAIN" if explicit else "ROUTINE"
    adapter.analysis_cache.put(adapter._key(v), evaluation=original, feasibility=policy.feasibility,
        recommendation=policy.recommendation, seniority=policy.seniority,
        delivery_selection={"disposition": "ROUTINE" if explicit else "RETAIN"})
    adapter.analysis_cache.save()
    analyzer = Analyzer(fail=True)
    def refresh():
        if entrypoint == "analyze":
            adapter.analyze(v, analyzer)
        else:
            assert adapter._resolved(v) == explicit
    refresh()
    loaded = TargetCompanyAnalysisCache(adapter.analysis_cache.path)
    loaded.load()
    record = loaded.get(adapter._key(v))
    assert record.delivery_selection["disposition"] == desired
    assert record.recommendation.label == "CHECK_MANUALLY"
    assert record.evaluation == original and analyzer.calls == 0
    assert record.feasibility.geographic_restriction_verified == explicit
    assert not record.feasibility.work_authorization_verified
    before = adapter.analysis_cache.path.read_bytes()
    refresh()
    assert adapter.analysis_cache.path.read_bytes() == before


@pytest.mark.parametrize("location,cis,explicit,expected", [
    ("Auckland, New Zealand", False, "", "ROUTINE"),
    ("Казахстан", True, "", "ROUTINE"),
    ("Spain", False, "", "RETAIN"),
    ("Auckland, New Zealand", False, "Applicants must already be eligible to work in New Zealand.", "RETAIN"),
    ("Auckland, New Zealand", False, "Remote only from New Zealand.", "RETAIN"),
    ("Казахстан", True, "Удалённая работа только из Казахстана.", "RETAIN"),
    ("Remote - United States", False, "", "RETAIN"),
])
def test_verified_restrictions_vs_cached_flags_and_protected_routes(location, cis, explicit, expected):
    v = vacancy(location=location, description="Java backend. Remote work. "
        "Export controls apply to individuals located in sanctioned countries. " + explicit)
    f = assess_application_feasibility(vacancy_text=v.description, location=v.location,
        remote_type="country_limited", work_authorization_requirement="required", location_restrictions=[location])
    company = TargetCompany(name="Synthetic", priority="A", language="russian" if cis else "english",
        cis_employer=cis, relocation_status="unknown", watcher_type="greenhouse", ats="greenhouse",
        job_board_url="https://job-boards.greenhouse.io/synthetic", role_keywords=["java"])
    recommendation = recommend_application(decision=evaluation().decision, feasibility=f, constraints=constraints(),
        company=company, location=v.location, seniority=classify_seniority(v.title))
    result = select_delivery(v, evaluation(), f, company=company, recommendation=recommendation)
    assert recommendation.label == "CHECK_MANUALLY"
    assert result.disposition == expected
    verified_geo = cis and bool(explicit) or "Remote only" in explicit or location == "Remote - United States"
    assert f.geographic_restriction_verified == verified_geo
    assert f.work_authorization_verified == ("must already" in explicit)
    assert f.work_authorization_requirement == ("required" if f.work_authorization_verified else "unknown")
    if not explicit and location != "Remote - United States":
        assert f.unverified_restriction_flags and f.location_restrictions == []
        assert result.employment_evidence == "UNKNOWN"
        assert "unverified" in " ".join(f.warnings).lower()


def test_country_location_alone_is_not_a_work_right_and_verified_us_limit_survives_worldwide_claim():
    f = assess_application_feasibility(vacancy_text="Java backend", location="Spain")
    assert f.work_authorization_requirement == "unknown"
    assert not f.work_authorization_verified and not f.geographic_restriction_verified
    v = vacancy(location="US", description="Java backend. Remote worldwide. Must be based in the US.")
    f = assess_application_feasibility(vacancy_text=v.description, location=v.location, remote_type="worldwide")
    assert f.geographic_restriction_verified and f.remote_type == "country_limited"
    assert select_delivery(v, evaluation(), f).disposition == "RETAIN"


@pytest.mark.parametrize("worldwide", [False, True])
def test_export_licensing_country_lists_do_not_verify_hiring_restrictions(worldwide):
    text = "Java backend. " + ("Remote worldwide. " if worldwide else "") + (
        "Export controls and licensing cover the following excluded countries: Russia, Belarus.")
    f = assess_application_feasibility(
        vacancy_text=text,
        location="Spain", work_authorization_requirement="required", remote_type="country_limited",
        location_restrictions=["Spain", "sanctioned countries"])
    assert f.unverified_restriction_flags
    assert not f.geographic_restriction_verified and not f.work_authorization_verified
    assert f.work_authorization_requirement == "unknown" and f.remote_type == ("worldwide" if worldwide else "unknown")
    result = select_delivery(vacancy(description=text, location="Spain"), evaluation(), f)
    assert result.disposition == ("ROUTINE" if worldwide else "RETAIN")


@pytest.mark.parametrize("text", ["Existing work permit required.", "Applicants need the right to work in New Zealand."])
def test_explicit_work_permit_and_rights_demands_remain_verified_nz_restrictions(text):
    v = vacancy(location="Auckland, New Zealand", description="Java backend. " + text)
    f = assess_application_feasibility(vacancy_text=v.description, location=v.location)
    assert f.work_authorization_verified and f.work_authorization_requirement == "required"
    assert select_delivery(v, evaluation(), f).disposition == "RETAIN"


@pytest.mark.parametrize("code,claim", [
    ("location_constraint", "Must be based in New Zealand"),
    ("employment_condition", "Must have the right to work in New Zealand"),
])
def test_cached_location_warning_is_labeled_unverified_but_verified_source_warning_is_preserved(code, claim):
    from app.telegram.formatter import card_display_sections
    e = evaluation(warning_signals=[{"code": code, "evidence": claim}])
    f = assess_application_feasibility(vacancy_text="Java backend", location="Auckland",
        location_restrictions=["New Zealand"], work_authorization_requirement="required")
    warnings, _ = card_display_sections(e, feasibility=f)
    assert warnings[0].startswith("Some cached/extracted restriction flags are unverified")
    assert warnings[1] == (
        "Hiring countries / contract entity need confirmation; cached geographic restriction is not verified."
        if code == "location_constraint" else
        "An existing work-authorization requirement is not verified; confirm with the employer.")
    proven = assess_application_feasibility(vacancy_text=claim + ".", location="Auckland")
    assert card_display_sections(e, feasibility=proven)[0] == [claim]
