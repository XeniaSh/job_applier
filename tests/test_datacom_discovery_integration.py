import httpx
import pytest
import respx
import yaml

import app.cli as cli
from app.company_watch.analysis_cache import TargetCompanyAnalysisCache
from app.company_watch.config_loader import DEFAULT_TARGET_COMPANIES_PATH, load_target_companies_config
from app.company_watch.watchers.datacom import DATACOM_FEED, DATACOM_SOURCE
from app.storage.telegram_delivery import TelegramDeliveryStorage
from tests.company_watch.watchers.test_datacom import row
from tests.test_run_target_companies import (
    _CountingAnalyzer, _FakeTelegram, _constraints, _set_base_env,
    _ashby_vacancy, _fake_ashby_watcher,
)
from tests.test_standalone_resume_retrieval import invoke
from app.telegram.resume_retrieval import profile_token


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    # Load just the approved employer before switching into isolated runtime data.
    datacom = next(c for c in load_target_companies_config(DEFAULT_TARGET_COMPANIES_PATH).companies
                   if c.name == "Datacom")
    _set_base_env(monkeypatch, tmp_path, target_chat_id="222")
    config = tmp_path / "companies.yaml"
    config.write_text(yaml.safe_dump({"companies": [datacom.model_dump()]}))
    monkeypatch.setattr(cli, "load_candidate_constraints", lambda path: _constraints())
    monkeypatch.setattr(cli, "_TARGET_COMPANY_SENT_IN_PROCESS", set())
    monkeypatch.delenv("DATACOM_DISCOVERY_ENABLED", raising=False)
    analyzer, client = _CountingAnalyzer(), _FakeTelegram()
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    def cycle():
        return cli._run_target_companies_cycle(
            settings=cli.Settings(), analyzer=analyzer, deliveries=storage,
            config_path=config, cache_path=tmp_path / "cache.json", telegram_client=client,
        )
    return cycle, analyzer, client, storage


@respx.mock
def test_default_off_makes_no_feed_analysis_or_delivery_calls(runtime):
    cycle, analyzer, client, storage = runtime
    assert cli.Settings().datacom_discovery_enabled is False
    result = cycle()
    assert not result.enabled and not respx.calls
    assert analyzer.calls == [] and client.cards == []


@respx.mock
def test_opt_in_reuses_cache_and_delivery_dedup_and_keeps_unknown_visa_manual(runtime, monkeypatch, tmp_path):
    cycle, analyzer, client, storage = runtime
    monkeypatch.setenv("DATACOM_DISCOVERY_ENABLED", "true")
    route = respx.get(DATACOM_FEED).mock(return_value=httpx.Response(200, json={"jobs": [row(), row(city="Wellington")]}))
    first = cycle()
    assert first.enabled and first.watched == first.sent == 1
    assert first.provider_funnels["workable"].raw_fetched == 2
    assert len(analyzer.calls) == len(client.cards) == 1
    assert "employee vs independent contractor unconfirmed" in analyzer.calls[0]
    assert client.cards[0].employment_route == "Manual confirmation required"
    cache = TargetCompanyAnalysisCache(tmp_path / "cache.json")
    cache.load()
    record = cache.get_by_identity(DATACOM_SOURCE, "73C0CC240E")
    assert record.recommendation.label == "CHECK_MANUALLY"
    assert record.feasibility.visa_sponsorship == "unknown"
    assert storage.get_message_ref(source=DATACOM_SOURCE, external_id="73C0CC240E", chat_id="222")
    cli._TARGET_COMPANY_SENT_IN_PROCESS.clear()  # Verify persisted dedup, not just process memory.
    second = cycle()
    assert second.sent == 0 and second.dropped_delivered == 1
    assert len(analyzer.calls) == len(client.cards) == 1 and route.call_count == 2


@respx.mock
def test_public_access_error_isolated_without_analysis(runtime, monkeypatch):
    cycle, analyzer, client, storage = runtime
    monkeypatch.setenv("DATACOM_DISCOVERY_ENABLED", "true")
    route = respx.get(DATACOM_FEED).mock(return_value=httpx.Response(403))
    result = cycle()
    assert result.enabled and result.provider_funnels["workable"].watcher_errors == 1
    assert route.call_count == 1 and analyzer.calls == [] and client.cards == []


@respx.mock
def test_datacom_failure_does_not_stop_existing_provider(runtime, monkeypatch, tmp_path):
    cycle, analyzer, client, storage = runtime
    monkeypatch.setenv("DATACOM_DISCOVERY_ENABLED", "true")
    config = tmp_path / "companies.yaml"
    payload = yaml.safe_load(config.read_text())
    payload["companies"].append({
        "name": "Synthetic", "priority": "A", "language": "english",
        "relocation_status": "mixed_check_per_role", "watcher_type": "ashby", "ats": "ashby",
        "job_board_url": "https://jobs.ashbyhq.com/synthetic", "role_title_keywords": ["backend"],
    })
    config.write_text(yaml.safe_dump(payload))
    monkeypatch.setattr(cli, "AshbyTargetWatcher", lambda: _fake_ashby_watcher([
        _ashby_vacancy(company="Synthetic", slug="synthetic", external_id="unaffected")]))
    respx.get(DATACOM_FEED).mock(return_value=httpx.Response(403))
    result = cycle()
    assert result.provider_funnels["workable"].watcher_errors == 1
    assert result.sent == 1 and client.cards[0].company == "Synthetic"


@respx.mock
def test_failed_delivery_retries_from_shared_analysis_cache(runtime, monkeypatch):
    cycle, analyzer, client, storage = runtime
    monkeypatch.setenv("DATACOM_DISCOVERY_ENABLED", "true")
    respx.get(DATACOM_FEED).mock(return_value=httpx.Response(200, json={"jobs": [row()]}))
    client.fail = True
    first = cycle()
    assert first.sent == 0 and first.send_errors == 1 and len(analyzer.calls) == 1
    client.fail = False
    second = cycle()
    assert second.sent == 1 and second.cache_hits == 1 and len(analyzer.calls) == 1


def test_datacom_get_resume_and_other_profile_use_existing_read_only_callbacks(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, source=DATACOM_SOURCE, variant="java_backend_nz")
    click()
    assert client.documents[-1]["file_path"] == str(profiles.get("java_backend_nz").pdf.resolve())
    click("cvmenu")
    assert client.messages and client.messages[-1][1]["buttons"]
    click("getcv", profile_token("ai_backend_nz"))
    assert client.documents[-1]["file_path"] == str(profiles.get("ai_backend_nz").pdf.resolve())


@pytest.mark.parametrize("action", ["prepapp", "prepare"])
def test_forged_datacom_prepare_is_blocked_before_any_application_work(tmp_path, monkeypatch, action):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, source=DATACOM_SOURCE)
    click(action)
    assert client.documents == [] and client.messages == []
    assert "ручной" in client.answers[-1]
