"""TARGET_COMPANIES_ENABLED and APPLICATION_PREPARE_ENABLED: independent phase-1 switches."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.cli as cli
from app.config import Settings, TelegramSettings, application_prepare_enabled
from app.storage.telegram_delivery import STATUS_APPLIED, STATUS_SENT, STATUS_SKIPPED, TelegramDeliveryStorage
from app.telegram.application_prepare import TelegramPrepareState, run_explicit_application_prepare
from app.telegram.client import (
    APPLICATION_PREPARE_BUTTON_TEXT,
    build_action_buttons,
    map_source_to_code,
    source_supports_application_prepare,
)
from app.telegram.destinations import configured_telegram_chat_ids
from tests.test_resume_registry_markets import registry
from tests.test_run_target_companies import _run_cycle, _vacancy

PREPARE = "APPLICATION_PREPARE_ENABLED"
TARGET = "TARGET_COMPANIES_ENABLED"
SR = "SMARTRECRUITERS_PREPARE_ENABLED"
LINKEDIN_CHAT, TARGET_CHAT = "111", "222"
GH = "target_company:greenhouse:agoda"
ATS_SOURCES = {
    GH: "https://job-boards.greenhouse.io/agoda/jobs/1",
    "target_company:lever:qonto": "https://jobs.lever.co/qonto/1",
    "target_company:ashby:acme": "https://jobs.ashbyhq.com/acme/1",
}


@pytest.fixture(autouse=True)
def isolated_configuration(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in (PREPARE, TARGET, SR):
        monkeypatch.delenv(name, raising=False)


def forbidden(*args, **kwargs):
    raise AssertionError("Disabled feature must stop before downstream infrastructure.")


def labels(source, url, external_id="1"):
    return [b.text for row in build_action_buttons(source, external_id, url) for b in row]


# --- Defaults -----------------------------------------------------------------

def test_both_switches_default_to_true():
    settings = Settings(llm_api_url="https://llm.invalid", llm_api_key="synthetic", llm_model="synthetic")
    assert settings.target_companies_enabled is True
    assert settings.application_prepare_enabled is True
    assert application_prepare_enabled() is True
    assert all(source_supports_application_prepare(source) for source in ATS_SOURCES)


@pytest.mark.parametrize("value,expected", [("false", False), ("0", False), ("true", True), ("1", True)])
def test_switches_parse_from_environment(monkeypatch, value, expected):
    monkeypatch.setenv(PREPARE, value)
    monkeypatch.setenv(TARGET, value)
    settings = Settings(llm_api_url="https://llm.invalid", llm_api_key="synthetic", llm_model="synthetic")
    assert settings.target_companies_enabled is expected
    assert application_prepare_enabled() is expected


def test_unreadable_prepare_configuration_fails_closed(monkeypatch):
    import app.config as config

    monkeypatch.setattr(config, "PrepareFeatureSettings", lambda: (_ for _ in ()).throw(OSError("synthetic")))
    assert application_prepare_enabled() is False


# --- Target Companies discovery switch -----------------------------------------

def test_disabled_target_cycle_makes_no_config_cache_or_board_access(monkeypatch, tmp_path):
    for name in ("load_target_companies_config", "load_domain_policy", "load_candidate_constraints",
                 "TargetCompanyAnalysisCache", "GreenhouseTargetWatcher", "LeverTargetWatcher",
                 "AshbyTargetWatcher", "SmartRecruitersTargetWatcher", "TelegramClient"):
        monkeypatch.setattr(cli, name, forbidden)
    settings = SimpleNamespace(target_companies_enabled=False,
                               telegram=TelegramSettings(chat_id=LINKEDIN_CHAT, target_companies_chat_id=TARGET_CHAT))
    watcher = SimpleNamespace(watch=forbidden)
    result = cli._run_target_companies_cycle(
        settings=settings, analyzer=SimpleNamespace(analyze=forbidden), deliveries=None,
        config_path=tmp_path / "missing.yaml", cache_path=tmp_path / "missing-cache.json",
        watcher=watcher, lever_watcher=watcher, ashby_watcher=watcher, smartrecruiters_watcher=watcher,
        datacom_watcher=watcher, telegram_client=SimpleNamespace(send_vacancy_card=forbidden))
    assert result.enabled is False and result.skip_reason == "disabled"
    # The chat stays authorized for callbacks on already delivered cards.
    assert configured_telegram_chat_ids(settings.telegram) == frozenset({LINKEDIN_CHAT, TARGET_CHAT})


def test_disabled_switches_are_logged_once_at_startup(monkeypatch, capsys):
    monkeypatch.setenv(PREPARE, "false")
    cli._log_feature_switches(SimpleNamespace(target_companies_enabled=False))
    out = capsys.readouterr().out
    assert "Target companies: discovery disabled (TARGET_COMPANIES_ENABLED=false)" in out
    assert "Application prepare: disabled (APPLICATION_PREPARE_ENABLED=false)" in out
    monkeypatch.delenv(PREPARE)
    cli._log_feature_switches(SimpleNamespace(target_companies_enabled=True))
    assert capsys.readouterr().out == ""


def test_target_discovery_runs_with_prepare_disabled_and_cards_have_no_prepare(monkeypatch, tmp_path):
    monkeypatch.setenv(PREPARE, "false")
    vacancy = _vacancy()
    result, analyzer, telegram, deliveries = _run_cycle(monkeypatch, tmp_path, vacancies=[vacancy])
    assert result.enabled is True and len(telegram.cards) == 1
    card = telegram.cards[0]
    card_labels = labels(card.source, card.url, card.external_id)  # as TelegramClient.send_vacancy_card renders it
    assert APPLICATION_PREPARE_BUTTON_TEXT not in card_labels
    assert {"✅ Applied", "⏭ Skip", "📎 Get resume", "Other profile", "✉️ Cover letter"} <= set(card_labels)
    assert deliveries.get_message_ref(source=vacancy.source, external_id=vacancy.external_id,
                                      chat_id=TARGET_CHAT) is not None


def test_target_discovery_with_prepare_enabled_keeps_prepare(monkeypatch, tmp_path):
    result, _, telegram, _ = _run_cycle(monkeypatch, tmp_path, vacancies=[_vacancy()])
    assert result.enabled is True
    card = telegram.cards[0]
    assert APPLICATION_PREPARE_BUTTON_TEXT in labels(card.source, card.url, card.external_id)


# --- Existing Target Companies cards keep non-browser actions --------------------

class Client:
    def __init__(self):
        self.answers, self.edits, self.messages, self.documents = [], [], [], []

    def answer_callback_query(self, callback_id, text=None):
        self.answers.append(text)

    def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)

    def edit_message_reply_markup(self, **kwargs):
        self.edits.append(kwargs)

    def delete_message(self, **kwargs):
        pass

    def send_text_message(self, text, **kwargs):
        self.messages.append((text, kwargs))
        return SimpleNamespace(message_id=500 + len(self.messages), chat_id=TARGET_CHAT)

    def send_document(self, **kwargs):
        self.documents.append(kwargs)
        return SimpleNamespace(message_id=50, file_id="synthetic")


def seed_target_card(storage, external_id):
    from app.models import VacancyEvaluation

    url = f"https://job-boards.greenhouse.io/agoda/jobs/{external_id}"
    storage.save_sent(source=GH, external_id=external_id, chat_id=TARGET_CHAT, message_id=42)
    storage.upsert_application_history(source=GH, external_id=external_id, title="Backend Engineer", company="Agoda",
                                       location="Bangkok", url=url, decision="STRONG_MATCH",
                                       decision_reason="Synthetic match", recommended_resume="java")
    evaluation = VacancyEvaluation(decision="STRONG_MATCH", summary="Synthetic", recommended_resume="java",
                                   recommended_cover_template="generic", resume_variant="java_backend")
    storage.save_prepare_cache(source=GH, external_id=external_id, evaluation_json=evaluation.model_dump_json(),
                               analysis_text="Title: Backend Engineer\nDescription:\nBuild Java payment services.",
                               title="Backend Engineer", company="Agoda", location="Bangkok", url=url,
                               content_completeness="FULL")
    return url


def test_existing_target_cards_keep_non_browser_actions_with_both_switches_off(monkeypatch, tmp_path):
    monkeypatch.setenv(PREPARE, "false")
    monkeypatch.setenv(TARGET, "false")
    profiles = registry(tmp_path)
    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(resume_profiles_path=tmp_path / "profiles.yaml"))
    generated = []
    monkeypatch.setattr(cli, "_generate_standalone_cover_letter", lambda **kw: generated.append(kw) or SimpleNamespace(
        language=kw["language"], cover_letter="I am a Java Backend Engineer.", used_resume=kw["profile_id"]))
    real_handler = cli._cover_letter_handler
    monkeypatch.setattr(cli, "_cover_letter_handler", lambda **kw: real_handler(**kw, run=lambda job: job()))
    import app.application.autofill.browser as browser

    monkeypatch.setattr(browser, "sync_playwright", forbidden)
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    url = seed_target_card(storage, "1")
    seed_target_card(storage, "2")
    allowed = configured_telegram_chat_ids(TelegramSettings(chat_id=LINKEDIN_CHAT,
                                                            target_companies_chat_id=TARGET_CHAT))
    client = Client()
    code = map_source_to_code(GH)

    def click(data):
        cli._process_callback_update(
            update={"callback_query": {"id": "cb", "data": data, "from": {"id": TARGET_CHAT}, "message": {
                "message_id": 42, "chat": {"id": TARGET_CHAT}, "text": "Backend Engineer\nAgoda",
                "reply_markup": {"inline_keyboard": [[{"text": "Open vacancy", "url": url}]]}}}},
            client=client, storage=storage, configured_chat_id=LINKEDIN_CHAT, allowed_chat_ids=allowed,
            undo_window_seconds=600, application_prepare_service=SimpleNamespace(prepare=forbidden))

    click(f"applied:{code}:1")
    delivery = storage.get_delivery(GH, "1")
    assert delivery.status == STATUS_APPLIED and storage.get_history_status(GH, "1") == STATUS_APPLIED
    click(f"undo:{code}:1:{delivery.last_action_id}")
    assert storage.get_delivery(GH, "1").status == STATUS_SENT
    restored = [b.text for row in client.edits[-1]["buttons"] for b in row]
    assert APPLICATION_PREPARE_BUTTON_TEXT not in restored and "✅ Applied" in restored

    click(f"skip:{code}:2")
    assert storage.get_delivery(GH, "2").status == STATUS_SKIPPED

    click(f"getcv:{code}:1")
    assert len(client.documents) == 1
    assert client.documents[0]["file_path"] == str(profiles.get("java_backend").pdf.resolve())
    assert client.documents[0]["chat_id"] == TARGET_CHAT

    click(f"cvmenu:{code}:1")
    assert client.messages and client.messages[-1][1].get("buttons")

    click(f"cl:{code}:1")
    assert len(generated) == 1 and "Build Java payment services." in generated[0]["vacancy_text"]
    assert "Действие недоступно для этого чата" not in client.answers


# --- ATS Prepare switch --------------------------------------------------------

@pytest.mark.parametrize("sr_enabled", ["true", "false"])
def test_disabled_prepare_hides_button_for_every_ats_including_smartrecruiters(monkeypatch, sr_enabled):
    from tests.application.autofill.test_smartrecruiters_resolver import ID, POSTING, SOURCE

    monkeypatch.setenv(PREPARE, "false")
    monkeypatch.setenv(SR, sr_enabled)
    for source, url in {**ATS_SOURCES, SOURCE: POSTING}.items():
        external_id = ID if source == SOURCE else "1"
        assert not source_supports_application_prepare(source)
        assert APPLICATION_PREPARE_BUTTON_TEXT not in labels(source, url, external_id)
        assert labels(source, url, external_id)[-7:] == ["✅ Applied", "⏭ Skip", "📎 Get resume", "Other profile",
                                                         "✉️ Cover letter", "💰 Salary", "🔗 Open vacancy"]


def test_enabled_prepare_still_respects_smartrecruiters_switch(monkeypatch):
    from tests.application.autofill.test_smartrecruiters_resolver import ID, POSTING, SOURCE

    monkeypatch.setenv(PREPARE, "true")
    monkeypatch.setenv(SR, "false")
    assert APPLICATION_PREPARE_BUTTON_TEXT not in labels(SOURCE, POSTING, ID)
    for source, url in ATS_SOURCES.items():
        assert APPLICATION_PREPARE_BUTTON_TEXT in labels(source, url)
    monkeypatch.setenv(SR, "true")
    assert APPLICATION_PREPARE_BUTTON_TEXT in labels(SOURCE, POSTING, ID)


def test_linkedin_llm_prepare_is_not_an_ats_prepare_and_is_unaffected(monkeypatch):
    monkeypatch.setenv(PREPARE, "false")
    assert "🛠 Prepare" in labels("linkedin-email", "https://www.linkedin.com/jobs/view/1")


@pytest.mark.parametrize("source", list(ATS_SOURCES))
def test_old_prepare_callback_is_rejected_in_handler_without_browser(monkeypatch, tmp_path, source):
    import app.application.autofill.browser as browser

    monkeypatch.setenv(PREPARE, "false")
    monkeypatch.setattr(browser, "sync_playwright", forbidden)
    monkeypatch.setattr(cli, "default_review_registry", forbidden)
    monkeypatch.setattr(cli, "TargetCompanyAnalysisCache", forbidden)
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.save_sent(source=source, external_id="1", chat_id=TARGET_CHAT, message_id=42)
    client = Client()
    cli._process_callback_update(
        update={"callback_query": {"id": "cb", "data": f"prepapp:{map_source_to_code(source)}:1", "message": {
            "message_id": 42, "chat": {"id": TARGET_CHAT}, "text": "card",
            "reply_markup": {"inline_keyboard": [[{"text": "Open", "url": ATS_SOURCES[source]}]]}}}},
        client=client, storage=storage, configured_chat_id=TARGET_CHAT,
        application_prepare_service=SimpleNamespace(prepare=forbidden), application_prepare_sync=True)
    assert client.answers == [cli.APPLICATION_PREPARE_DISABLED_TEXT]
    assert client.messages == []
    assert storage.get_delivery(source, "1").status == STATUS_SENT


def test_direct_prepare_orchestration_is_blocked_when_disabled(monkeypatch):
    monkeypatch.setenv(PREPARE, "false")
    downstream = SimpleNamespace(prepare=forbidden, get_by_identity=forbidden)
    outcome = run_explicit_application_prepare(source=GH, external_id="1", prepare_service=downstream,
                                               recommendation_lookup=downstream)
    assert outcome.state is TelegramPrepareState.FAILED
