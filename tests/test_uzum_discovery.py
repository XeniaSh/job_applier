"""Uzum regular discovery with mock HTTP and synthetic isolated runtime state."""
import json
from types import SimpleNamespace

import httpx
import pytest

import app.cli as cli
from app.collectors.uzum_discovery import UzumDiscovery, UzumDiscoveryConfig
from app.config import Settings
from app.models import VacancyEvaluation
from app.storage.seen_jobs import SeenJobsStorage
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import build_action_buttons, map_code_to_source, parse_callback_data
from tests.test_uzum_public import detail, listing


def source(tmp_path, *, title="Senior Java Backend Engineer", ids=("1958",), budget=5, was_delivered=lambda _: False):
    now, elapsed, calls = [10000.0], [0.0], []
    payload = {"detail": detail(title), "listing": listing(ids, title=title), "fail": False}
    def handler(request):
        calls.append(str(request.url))
        assert request.method == "GET" and not request.url.path.startswith("/api/")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nDisallow: /api/")
        if payload["fail"]:
            return httpx.Response(403, text="synthetic access restriction")
        return httpx.Response(200, text=payload["listing"] if request.url.path.endswith("vacancies") else payload["detail"])
    client = httpx.Client(transport=httpx.MockTransport(handler))
    config = UzumDiscoveryConfig(state_dir=tmp_path, interval_seconds=300, detail_ttl_seconds=3600,
        max_detail_requests=budget)
    adapter = UzumDiscovery(config, was_delivered=was_delivered, client=client, clock=lambda: now[0],
        monotonic=lambda: elapsed[0], sleep=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    return SimpleNamespace(adapter=adapter, now=now, payload=payload, calls=calls, client=client, config=config)


def test_interval_detail_cache_restart_and_expired_description_refresh(tmp_path):
    s = source(tmp_path)
    first = s.adapter.collect()
    assert len(first) == 1 and len(s.calls) == 3
    assert s.adapter.collect() == [] and len(s.calls) == 3
    s.now[0] += 300
    again = s.adapter.collect()
    assert again == first and len(s.calls) == 5  # robots + current listing; cached body
    assert s.adapter.diagnostics["detail_cache_hits"] == 1
    restarted = UzumDiscovery(s.config, was_delivered=lambda _: False, client=s.client, clock=lambda: s.now[0])
    assert restarted.collect() == []
    s.now[0] += 3600
    s.payload["detail"] = detail("Senior Java Backend Engineer").replace("Kafka", "Kafka и LLM API integration")
    changed = s.adapter.collect()
    assert changed[0].description != first[0].description
    assert s.adapter.diagnostics["detail_requests"] == 1
    s.client.close()


def test_cached_details_do_not_consume_budget_and_starve_new_jobs(tmp_path):
    s = source(tmp_path, ids=("1958", "1959"), budget=1)
    assert len(s.adapter.collect()) == 1
    s.now[0] += 300
    assert len(s.adapter.collect()) == 2
    assert s.adapter.diagnostics["detail_cache_hits"] == 1
    assert s.adapter.diagnostics["detail_requests"] == 1
    s.client.close()


def test_delivered_and_terminal_ids_are_not_refetched(tmp_path):
    s = source(tmp_path, was_delivered=lambda _: True)
    assert s.adapter.collect() == []
    assert len(s.calls) == 2
    s.client.close()


def test_http_failure_keeps_cache_but_never_emits_stale_jobs(tmp_path):
    s = source(tmp_path)
    s.adapter.collect()
    cached = dict(s.adapter.state["details"])
    s.now[0] += 300
    s.payload["fail"] = True
    with pytest.raises(ValueError, match="public listing unavailable"):
        s.adapter.collect()
    assert s.adapter.state["details"] == cached
    assert s.adapter.collect() == []
    s.client.close()


@pytest.mark.parametrize("variant", ["java_backend", "java_backend_nz", "ai_backend", "ai_backend_nz"])
def test_shared_analysis_delivery_retry_dedup_manual_buttons_and_all_resume_profiles(tmp_path, monkeypatch, variant):
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    seen = SeenJobsStorage(tmp_path / "jobs.db")
    s = source(tmp_path / "uzum", was_delivered=lambda job_id: storage.get_message_ref(
        source="uzum", external_id=job_id, chat_id="synthetic") is not None)
    monkeypatch.setattr(cli, "TelegramDeliveryStorage", lambda: storage)
    analysis_calls, cards = [], []
    class Analyzer:
        def analyze(self, text, **kwargs):
            analysis_calls.append(text)
            return VacancyEvaluation(decision="STRONG_MATCH", summary="Synthetic backend match", recommended_resume="java",
                recommended_cover_template="generic", resume_variant=variant, requirement_logic_version=2)
    def process():
        p = cli._collect_pipeline_items(collectors=[cli.RuntimeCollector("uzum", s.adapter.collect)],
            safe_error_formatter=lambda *a: "synthetic error")
        cli._analyze_pipeline_items(analyzer=Analyzer(), seen_jobs=seen, pipeline=p, limit=3,
            skip_seen=True, mark_seen=True, analysis_lookup=storage.get_prepare_cache)
        return p
    first = process()
    assert first.items[0].telegram_eligible  # Known CIS employer, unknown country/entity remains manual.
    assert first.items[0].delivery_selection.employment_evidence == "UNKNOWN"
    def failed_send(card):
        raise cli.TelegramRequestError("synthetic failed send")
    cli._deliver_pipeline_items(pipeline=first, deliveries=storage,
        telegram_client=SimpleNamespace(send_vacancy_card=failed_send), chat_id="synthetic")
    s.now[0] += 300
    retried = process()
    cli._deliver_pipeline_items(pipeline=retried, deliveries=storage, chat_id="synthetic",
        telegram_client=SimpleNamespace(send_vacancy_card=lambda card: cards.append(card) or SimpleNamespace(message_id=1)))
    assert len(analysis_calls) == len(cards) == 1
    assert cards[0].recommended_resume == variant
    assert cards[0].employment_route == "Manual confirmation required"
    assert storage.get_history_status("uzum", "1958") == "SENT"
    assert storage.list_application_history(limit=1, source="uzum")[0].recommended_resume == variant
    s.now[0] += 300
    assert process().items == []
    s.client.close()


@pytest.mark.parametrize("action", ["prepare", "prepapp", "resume", "copy"])
def test_manual_source_callbacks_never_enter_prepare_or_artifact_runtime(action):
    answers = []
    cli._process_callback_update(update={"callback_query": {"id": "cb", "data": f"{action}:uz:1958",
        "message": {"message_id": 1, "chat": {"id": "synthetic"}}}}, configured_chat_id="synthetic",
        client=SimpleNamespace(answer_callback_query=lambda *a, **kwargs: answers.append(kwargs)), storage=SimpleNamespace())
    assert answers == [{"text": "Для Uzum доступен только ручной отклик"}]


def test_source_identity_and_action_buttons_are_discovery_only():
    assert map_code_to_source("uz") == "uzum"
    buttons = build_action_buttons("uzum", "1958", "https://people.uzum.com/career/ru/vacancies/1958")
    actions = [parse_callback_data(b.callback_data)[0] for row in buttons for b in row if b.callback_data]
    assert actions == ["applied", "skip", "getcv", "cvmenu", "cl", "sal"]


def test_default_off_and_configuration_failure_do_not_disable_other_collectors(tmp_path, monkeypatch):
    monkeypatch.delenv("UZUM_DISCOVERY_ENABLED", raising=False)
    settings = Settings(_env_file=None, llm_api_url="https://synthetic.invalid", llm_api_key="synthetic",
        llm_model="synthetic", linkedin_email_enabled=False, greenhouse_boards=["synthetic"])
    args = dict(settings=settings, analyzer=None, seen_jobs=None, email_client=None)
    assert not settings.uzum_discovery_enabled
    assert [c.name for c in cli._build_runtime_collectors(**args)] == ["greenhouse"]
    settings.uzum_discovery_enabled = True
    settings.uzum_discovery_config_path = tmp_path / "missing.yaml"
    assert [c.name for c in cli._build_runtime_collectors(**args, deliveries=SimpleNamespace())] == ["greenhouse"]
    config_path = tmp_path / "uzum.yaml"
    config_path.write_text("state_dir: " + str(tmp_path / "state") + "\n")
    settings.uzum_discovery_config_path = config_path
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    enabled = cli._build_runtime_collectors(**args, deliveries=storage)
    assert [c.name for c in enabled] == ["greenhouse", "uzum"]
    assert not (tmp_path / "state").exists()  # Registration never fetches or creates state.


def test_corrupt_state_fails_visibly_without_reset(tmp_path):
    path = tmp_path / "discovery.json"
    path.write_text(json.dumps({"version": 2, "details": {}}))
    before = path.read_bytes()
    with pytest.raises(ValueError, match="invalid Uzum discovery state"):
        UzumDiscovery(UzumDiscoveryConfig(state_dir=tmp_path), was_delivered=lambda _: False)
    assert path.read_bytes() == before


def test_domain_policy_is_reapplied_to_cached_details(tmp_path, monkeypatch):
    import app.collectors.uzum_public as reader
    from app.company_watch.domain_policy import DomainPolicy
    s = source(tmp_path)
    assert len(s.adapter.collect()) == 1
    s.now[0] += 300
    monkeypatch.setattr(reader, "load_domain_policy", lambda: DomainPolicy(
        excluded_domains=["gambling"], employer_domains={"Uzum": ["gambling"]}))
    assert s.adapter.collect() == []
    assert s.adapter.diagnostics["detail_cache_hits"] == 1
    s.client.close()


def test_source_failure_is_sanitized_and_does_not_stop_other_collectors(tmp_path):
    s = source(tmp_path)
    s.payload["fail"] = True
    continued = []
    pipeline = cli._collect_pipeline_items(collectors=[cli.RuntimeCollector("uzum", s.adapter.collect),
        cli.RuntimeCollector("greenhouse", lambda: continued.append(True) or [])], safe_error_formatter=lambda source, exc:
        cli._format_collector_error(source=source, exc=exc, imap_host="unused", secrets=[]))
    assert pipeline.items[0].source == "uzum" and pipeline.items[0].error_stage == "collect"
    assert pipeline.items[0].error == "Uzum collection failed: ValueError"
    assert continued == [True]
    assert len(s.calls) == 2
    s.client.close()


def test_approved_mixed_staff_title_uses_shared_filter_and_preserves_title(tmp_path):
    s = source(tmp_path, title="Senior/Staff Java Engineer (Uzum Market)")
    jobs = s.adapter.collect()
    assert len(jobs) == 1 and jobs[0].title == "Senior/Staff Java Engineer (Uzum Market)"
    assert len(s.calls) == 3
    s.client.close()


@pytest.mark.parametrize("action,status", [("applied", "APPLIED"), ("skip", "SKIPPED")])
def test_uzum_history_callbacks_and_undo_keep_identity_and_manual_buttons(tmp_path, action, status):
    s = source(tmp_path / "source")
    v = s.adapter.collect()[0]
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.save_sent(source="uzum", external_id=v.external_id, chat_id="synthetic", message_id=1)
    storage.upsert_application_history(source="uzum", external_id=v.external_id, title=v.title, company=v.company,
        location=v.location, url=v.url, decision="STRONG_MATCH", decision_reason="synthetic", recommended_resume="java_backend")
    evaluation = VacancyEvaluation(decision="STRONG_MATCH", summary="synthetic", recommended_resume="java",
        recommended_cover_template="generic", resume_variant="java_backend", requirement_logic_version=2)
    storage.save_prepare_cache(source="uzum", external_id=v.external_id, evaluation_json=evaluation.model_dump_json(),
        analysis_text=v.to_analysis_text(), title=v.title, company=v.company, location=v.location,
        url=v.url, content_completeness="FULL")
    edits = []
    client = SimpleNamespace(answer_callback_query=lambda *a, **kwargs: None,
        edit_message_text=lambda **kwargs: edits.append(kwargs), delete_message=lambda **kwargs: None)
    def callback(data):
        cli._process_callback_update(update={"callback_query": {"id": "cb", "data": data,
            "message": {"message_id": 1, "chat": {"id": "synthetic"}}}}, client=client, storage=storage,
            configured_chat_id="synthetic", undo_window_seconds=600)
    callback(f"{action}:uz:{v.external_id}")
    row = storage.get_delivery("uzum", v.external_id)
    assert row.status == status
    callback(f"undo:uz:{v.external_id}:{row.last_action_id}")
    assert storage.get_delivery("uzum", v.external_id).status == "SENT"
    assert "CHECK_MANUALLY" in edits[-1]["text"]
    assert not any("prepare" in (b.callback_data or "") or "prepapp" in (b.callback_data or "")
        for buttons in edits[-1]["buttons"] for b in buttons)
    s.client.close()
