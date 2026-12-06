from types import SimpleNamespace
import sqlite3

import pytest

import app.cli as cli
from app.models import VacancyEvaluation
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import build_action_buttons, parse_callback_data, map_source_to_code
from app.telegram.resume_retrieval import profile_token, profile_buttons
from tests.test_resume_registry_markets import registry


class Client:
    def __init__(self):
        self.documents, self.messages, self.answers = [], [], []
    def answer_callback_query(self, callback_id, text=None):
        self.answers.append(text)
    def send_text_message(self, text, **kw):
        self.messages.append((text, kw))
    def send_document(self, **kw):
        self.documents.append(kw)
        return SimpleNamespace(message_id=50, file_id="synthetic")


def database_state(path):
    with sqlite3.connect(path) as db:
        return list(db.iterdump())


def invoke(tmp_path, monkeypatch, *, source="habr", variant="java_backend_ru", action="getcv", token=None,
           sender="123", chat="123", delivered=True):
    profiles = registry(tmp_path)
    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(resume_profiles_path=tmp_path / "profiles.yaml"))
    storage = TelegramDeliveryStorage(tmp_path / "db.sqlite")
    if delivered:
        storage.save_sent(source=source, external_id="1", chat_id="123", message_id=42)
    evaluation = VacancyEvaluation(decision="STRONG_MATCH", summary="Synthetic", recommended_resume="java",
        recommended_cover_template="generic", resume_variant=variant)
    storage.save_prepare_cache(source=source, external_id="1", evaluation_json=evaluation.model_dump_json(),
        analysis_text="Synthetic public vacancy", title="Java Developer", company="Synthetic", location="Remote",
        url="https://example.test/1", content_completeness="FULL")
    client = Client()
    def click(action=action, token=token, sender=sender, chat=chat):
        data = f"{action}:{map_source_to_code(source)}:1" + (":" + token if token else "")
        before = database_state(tmp_path / "db.sqlite")
        cli._process_callback_update(update={"callback_query": dict(id="test", data=data,
            **{"from": {"id": sender}}, message=dict(message_id=42, chat=dict(id=chat), text="Synthetic"))},
            client=client, storage=storage, configured_chat_id="123", application_prepare_cache=SimpleNamespace(
                get_by_identity=lambda *a: pytest.fail("Unexpected cache fallback")),
            application_prepare_service=SimpleNamespace(prepare=lambda **kw: pytest.fail("No Prepare")))
        assert database_state(tmp_path / "db.sqlite") == before
    return profiles, client, click, storage


@pytest.mark.parametrize("source", ["habr", "uzum", "linkedin-email", "target_company:greenhouse:acme",
    "target_company:lever:acme", "target_company:ashby:acme", "target_company:smartrecruiters:Wise",
    "target_company:workable:datacom1"])
def test_retrieve_without_prepare_or_lifecycle_changes(tmp_path, monkeypatch, source):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, source=source)
    click()
    assert len(client.documents) == 1
    assert client.documents[0]["file_path"] == str(profiles.get("java_backend_ru").pdf.resolve())
    assert client.documents[0]["chat_id"] == "123"
    assert storage.get_preparation(source, "1") is None
    assert storage.get_delivery(source, "1").status == "SENT"


def test_resume_retrieval_does_not_attribute_resume_or_method_to_an_applied_attempt(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch)
    storage.apply_terminal_action(source="habr", external_id="1", chat_id="123", new_status="APPLIED",
        previous_status="SENT", action="applied", action_id="confirmed")
    attempt = storage.outcome_store().link("habr", "1")
    click()
    after = storage.outcome_store().read(attempt["attempt_id"])
    assert client.documents
    assert after == attempt and after["resume_profile"] is after["method"] is None


@pytest.mark.parametrize("variant", ["java_backend", "ai_backend", "java_backend_nz", "ai_backend_nz",
    "java_backend_ru", "fintech_backend", "fintech_backend_nz", "fintech_backend_ru", "ai_backend_ru"])
def test_old_canonical_selection_is_not_reinterpreted(tmp_path, monkeypatch, variant):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, variant=variant)
    click()
    assert client.documents[0]["file_path"] == str(profiles.get(variant).pdf.resolve())


def test_manual_profile_menu_and_identical_filenames(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch)
    click("cvmenu")
    assert not client.documents and len(client.messages) == 1
    assert len(client.messages[0][1]["buttons"]) <= 7
    click("getcv", profile_token("fintech_backend_ru"))
    assert client.documents[0]["file_path"] == str(profiles.get("fintech_backend_ru").pdf.resolve())
    assert client.documents[0]["file_path"].endswith("Person_Resume.pdf")
    assert storage.get_prepare_cache("habr", "1")["evaluation_json"].find('"java_backend_ru"') >= 0


@pytest.mark.parametrize("sender,chat,delivered", [("999", "123", True), ("123", "999", True), ("123", "123", False)])
def test_authorization_and_delivered_identity_required(tmp_path, monkeypatch, sender, chat, delivered):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, sender=sender, chat=chat, delivered=delivered)
    click()
    assert not client.documents and not client.messages


@pytest.mark.parametrize("variant,remove", [("ai_backend_ru", True), ("not_configured", False)])
def test_missing_pdf_or_profile_is_explicit_and_offers_manual_menu(tmp_path, monkeypatch, variant, remove):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, variant=variant)
    if remove:
        profiles.get(variant).pdf.unlink()
    click()
    assert not client.documents and len(client.messages) == 1
    assert "Выберите" in client.messages[0][0]
    assert str(tmp_path) not in repr(client.messages) + repr(client.answers)


@pytest.mark.parametrize("token", ["../../private", "/etc/passwd", "java_backend_ru", "ffffffff"])
def test_user_token_never_becomes_a_path(tmp_path, monkeypatch, token):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch)
    click("getcv", token)
    assert not client.documents


def test_callback_size_uuid_menu_pagination_and_discovery_only_buttons(tmp_path):
    profiles = registry(tmp_path)
    uid = "12345678-1234-1234-1234-123456789abc"
    for page in (0, 1):
        for row in profile_buttons(profiles, "target_company:ashby:acme", uid, page):
            for button in row:
                assert len(button.callback_data.encode()) <= 64
                assert parse_callback_data(button.callback_data)[2] == uid
    for source in ("habr", "uzum"):
        buttons = build_action_buttons(source, "1", "https://example.test/1")
        labels = [b.text for row in buttons for b in row]
        assert "📎 Get resume" in labels and not any("Prepare" in text for text in labels)


def test_invalid_configuration_is_sanitized(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch)
    (tmp_path / "profiles.yaml").write_text("private: [broken")
    click()
    assert not client.documents and "RESUME_PROFILES_PATH" in client.answers[-1]
    assert str(tmp_path) not in repr(client.answers)


def test_ats_identity_cache_fallback_is_read_only(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, source="target_company:ashby:acme")
    evaluation = VacancyEvaluation.model_validate_json(storage.get_prepare_cache("target_company:ashby:acme", "1")["evaluation_json"])
    # An ATS card predating the shared SQLite snapshot still has its analysis
    # in the existing JSON cache. No new analysis or cache write is needed.
    monkeypatch.setattr(storage, "get_prepare_cache", lambda *a: None)
    from app.telegram.resume_retrieval import handle_resume_retrieval
    before = database_state(tmp_path / "db.sqlite")
    handle_resume_retrieval(action="getcv", token=None, source="target_company:ashby:acme", external_id="1",
        chat_id="123", message_id=42, callback_id="test", client=client, storage=storage,
        profiles_path=tmp_path / "profiles.yaml",
        analysis_cache=SimpleNamespace(get_by_identity=lambda *a: SimpleNamespace(evaluation=evaluation)))
    assert client.documents[0]["file_path"] == str(profiles.get("java_backend_ru").pdf.resolve())
    assert database_state(tmp_path / "db.sqlite") == before


def test_unconfigured_optional_ru_ai_recommendation_offers_manual_selection(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch, variant="ai_backend_ru")
    config = tmp_path / "profiles.yaml"
    import yaml
    payload = yaml.safe_load(config.read_text())
    payload["profiles"] = [p for p in payload["profiles"] if p["id"] != "ai_backend_ru"]
    config.write_text(yaml.safe_dump(payload))
    click()  # the missing Russian AI variant resolves to the closest registered profile, without a menu
    assert client.documents[0]["file_path"] == str(profiles.get("ai_backend").pdf.resolve()) and not client.messages
    click("getcv", profile_token("java_backend_ru"))  # Other profile still works
    assert client.documents[1]["file_path"] == str(profiles.get("java_backend_ru").pdf.resolve())


def test_ats_prepare_keeps_existing_cached_resume_choice(tmp_path, monkeypatch):
    profiles, client, click, storage = invoke(tmp_path, monkeypatch)
    evaluation = VacancyEvaluation.model_validate_json(storage.get_prepare_cache("habr", "1")["evaluation_json"])
    evaluation = evaluation.model_copy(update={"resume_variant": "java_backend"})
    captured = []
    def builder(*a, **kw):
        captured.append(kw["resume_variant_override"])
        return object()
    monkeypatch.setattr("app.application.explicit_prepare_runtime.build_prepare_application_service", builder)
    monkeypatch.setattr(cli, "run_explicit_application_prepare", lambda **kw: SimpleNamespace(prepare_result=None, text="Synthetic"))
    cli._dispatch_target_company_application_prepare(source="target_company:greenhouse:acme", external_id="1",
        client=client, storage=storage, chat_id="123", message_id=42, answer_once=lambda *a: None,
        prepare_service=None, analysis_cache=SimpleNamespace(get_by_identity=lambda *a: SimpleNamespace(evaluation=evaluation)), sync=True)
    assert captured == ["java_backend"]
