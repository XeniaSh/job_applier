"""Standalone cover letter generation from delivered vacancy cards (LLM mocked)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.cli as cli
from app.models import CoverLetterResult, VacancyEvaluation
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import build_action_buttons, map_source_to_code, parse_callback_data
from app.telegram.cover_letter_actions import MISSING_DESCRIPTION_NOTICE, build_vacancy_text, CoverLetterVacancy
from app.telegram.resume_retrieval import profile_token
from tests.test_resume_registry_markets import registry

CHAT = "123"


class Client:
    def __init__(self):
        self.messages, self.answers = [], []
        self._next = 500

    def answer_callback_query(self, callback_id, text=None):
        self.answers.append(text)

    def send_text_message(self, text, **kw):
        self._next += 1
        self.messages.append((text, kw))
        return SimpleNamespace(message_id=self._next, chat_id=CHAT)


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.profiles = registry(tmp_path)
        monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(resume_profiles_path=tmp_path / "profiles.yaml"))
        self.storage = TelegramDeliveryStorage(tmp_path / "db.sqlite")
        self.client = Client()
        self.calls: list[dict] = []
        self.fail = False

        def generate(**kwargs):
            self.calls.append(kwargs)
            if self.fail:
                raise RuntimeError("provider said: secret-token")
            text = "Здравствуйте! Я Java Backend Engineer." if kwargs["language"] == "ru" else "I am a Java Backend Engineer."
            return CoverLetterResult(language=kwargs["language"], cover_letter=text, used_resume=kwargs["profile_id"])

        monkeypatch.setattr(cli, "_generate_standalone_cover_letter", generate)
        real = cli._cover_letter_handler
        # Synchronous for tests; production runs generation on a background thread.
        monkeypatch.setattr(cli, "_cover_letter_handler",
                            lambda **kw: real(**kw, run=lambda job: job()))

    def vacancy(self, source, external_id, *, title, company, analysis_text, completeness, variant="java_backend_ru",
                warning=None, location="Moscow", delivered=True):
        if delivered:
            self.storage.save_sent(source=source, external_id=external_id, chat_id=CHAT, message_id=42)
        evaluation = VacancyEvaluation(decision="POTENTIAL_MATCH", summary="s", recommended_resume="java",
                                       recommended_cover_template="generic", resume_variant=variant,
                                       resume_selection_warning=warning)
        self.storage.save_prepare_cache(source=source, external_id=external_id,
                                        evaluation_json=evaluation.model_dump_json(), analysis_text=analysis_text,
                                        title=title, company=company, location=location,
                                        url=f"https://example.test/{external_id}", content_completeness=completeness)

    def click(self, source, external_id, op=None, *, sender=CHAT, prepare_cache=None):
        data = f"cl:{map_source_to_code(source)}:{external_id}" + (f":{op}" if op else "")
        cli._process_callback_update(
            update={"callback_query": {"id": "cb", "data": data, "from": {"id": sender},
                                       "message": {"message_id": 42, "chat": {"id": CHAT}, "text": "card"}}},
            client=self.client, storage=self.storage, configured_chat_id=CHAT,
            application_prepare_cache=prepare_cache,
            application_prepare_service=SimpleNamespace(prepare=lambda **kw: pytest.fail("No Prepare")))

    def reply(self, reply_to, text, *, sender=CHAT):
        cli._process_text_reply({"message_id": 900, "chat": {"id": CHAT}, "from": {"id": sender}, "text": text,
                                 "reply_to_message": {"message_id": reply_to}},
                                client=self.client, storage=self.storage, allowed_chat_ids=frozenset({CHAT}))

    def last(self):
        return self.client.messages[-1]


RU_DESCRIPTION = ("Мы ищем Java-разработчика для развития платёжной платформы. Требования: Java 17, Spring Boot, "
                  "PostgreSQL, опыт работы с микросервисами.")


def test_complete_russian_vacancy_generates_immediately_in_russian(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.vacancy("habr", "h1", title="Java-разработчик", company="Пример", completeness="FULL",
                analysis_text=f"Title: Java-разработчик\nCompany: Пример\nDescription:\n{RU_DESCRIPTION}\n"
                              "Source URL: https://example.test/h1")
    env.click("habr", "h1")
    (call,) = env.calls
    assert call["language"] == "ru" and call["profile_id"] == "java_backend_ru"
    assert RU_DESCRIPTION in call["vacancy_text"] and "Content completeness: FULL" in call["vacancy_text"]
    assert "Source URL" not in call["vacancy_text"]
    text, kw = env.last()
    assert kw["parse_mode"] == "HTML" and "<pre>Здравствуйте!" in text and MISSING_DESCRIPTION_NOTICE not in text
    ops = [parse_callback_data(b.callback_data)[3] for row in kw["buttons"] for b in row]
    assert ops == ["go", "en", "m0"]  # regenerate, switch to English, another profile


def test_incomplete_english_vacancy_offers_paste_or_generate_without_description(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.vacancy("linkedin-email", "l1", title="Senior Java Developer", company="Acme", completeness="PARTIAL",
                location="Berlin", variant="java_backend",
                analysis_text="Title: Senior Java Developer\nDescription:\n<not available in LinkedIn email>\n"
                              "Alert query: java\nSource URL: x")
    env.click("linkedin-email", "l1")
    assert env.calls == []  # no LLM before an explicit choice
    text, kw = env.last()
    assert "нет полного описания" in text
    assert [parse_callback_data(b.callback_data)[3] for row in kw["buttons"] for b in row] == ["ask", "go"]
    env.click("linkedin-email", "l1", "go")
    (call,) = env.calls
    assert call["language"] == "en"
    assert "Not available: only the title, employer and location are known." in call["vacancy_text"]
    assert "Content completeness: MINIMAL" in call["vacancy_text"] and "Alert query" not in call["vacancy_text"]
    assert MISSING_DESCRIPTION_NOTICE in env.last()[0]


def test_hh_title_only_defaults_to_russian_and_language_can_be_switched(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.vacancy("hh-email", "ru-1", title="Senior Java Developer", company="X5 Tech", completeness="MINIMAL",
                analysis_text="Title: Senior Java Developer\nDescription:\n<not available in LinkedIn email>\n")
    env.click("hh-email", "ru-1", "go")
    env.click("hh-email", "ru-1", "en")
    env.click("hh-email", "ru-1", "go")  # the explicit choice persists for regeneration
    assert [c["language"] for c in env.calls] == ["ru", "en", "en"]


def test_pasted_description_is_associated_with_the_right_vacancy(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    for external_id, title in (("ru-1", "Senior Java Developer"), ("ru-2", "Kotlin Developer")):
        env.vacancy("hh-email", external_id, title=title, company="Acme", completeness="MINIMAL",
                    analysis_text=f"Title: {title}\nDescription:\n<not available in LinkedIn email>\n")
    env.click("hh-email", "ru-1", "ask")
    prompt_1 = env.client._next
    assert env.last()[1]["force_reply"] is True
    env.click("hh-email", "ru-2", "ask")
    prompt_2 = env.client._next
    english = "We are hiring a Kotlin developer to build payment services with Kotlin, Spring Boot and PostgreSQL."
    env.reply(prompt_2, english)
    (call,) = env.calls
    assert english in call["vacancy_text"] and "Title: Kotlin Developer" in call["vacancy_text"]
    assert call["language"] == "en" and "Content completeness: FULL" in call["vacancy_text"]
    assert "Использовано вставленное описание" in env.last()[0]
    env.reply(prompt_1, RU_DESCRIPTION)
    assert "Title: Senior Java Developer" in env.calls[-1]["vacancy_text"] and env.calls[-1]["language"] == "ru"


def test_unrelated_text_unauthorized_sender_and_short_paste_are_ignored(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.vacancy("hh-email", "ru-1", title="Senior Java Developer", company="Acme", completeness="MINIMAL",
                analysis_text="Title: Senior Java Developer\n")
    env.click("hh-email", "ru-1", "ask")
    prompt = env.client._next
    env.reply(777, RU_DESCRIPTION)  # reply to some other message
    env.reply(prompt, RU_DESCRIPTION, sender="999")  # another sender
    cli._process_text_reply({"message_id": 1, "chat": {"id": CHAT}, "from": {"id": CHAT}, "text": "hello"},
                            client=env.client, storage=env.storage, allowed_chat_ids=frozenset({CHAT}))
    env.reply(prompt, "too short")
    assert env.calls == [] and "слишком короткое" in env.last()[0]


@pytest.mark.parametrize("source", ["hh-email", "uzum", "target_company:workable:datacom1",
                                    "target_company:greenhouse:acme"])
def test_works_for_sources_without_ats_prepare(tmp_path, monkeypatch, source):
    env = Env(tmp_path, monkeypatch)
    env.vacancy(source, "1", title="Java Developer", company="Acme", completeness="FULL",
                analysis_text="Title: Java Developer\nDescription:\nBuild backend services in Java and Kotlin for "
                              "payments.\n")
    env.click(source, "1")
    assert len(env.calls) == 1 and "<pre>" in env.last()[0]
    labels = [b.text for row in build_action_buttons(source, "1", "https://example.test/1") for b in row]
    assert "✉️ Cover letter" in labels and "📎 Get resume" in labels


def test_missing_or_unconfirmed_profile_requires_manual_choice(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.vacancy("habr", "h1", title="Java-разработчик", company="Пример", completeness="FULL", variant="ghost_profile",
                analysis_text=f"Title: Java-разработчик\nDescription:\n{RU_DESCRIPTION}\n")
    env.click("habr", "h1")
    assert env.calls == [] and "не настроен" in env.last()[0]
    token = profile_token("ai_backend")
    env.click("habr", "h1", f"p{token}")
    assert env.calls[-1]["profile_id"] == "ai_backend"
    env.vacancy("habr", "h2", title="Java", company="X", completeness="FULL", warning="select manually",
                analysis_text=f"Title: Java\nDescription:\n{RU_DESCRIPTION}\n")
    env.click("habr", "h2")
    assert len(env.calls) == 1 and "ручного выбора" in env.last()[0]


def test_undelivered_vacancy_and_llm_failure_are_handled(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.vacancy("habr", "h1", title="Java", company="X", completeness="FULL", delivered=False,
                analysis_text=f"Title: Java\nDescription:\n{RU_DESCRIPTION}\n")
    env.click("habr", "h1")
    assert env.calls == [] and "не найдена" in env.client.answers[-1]
    env.vacancy("habr", "h2", title="Java", company="X", completeness="FULL",
                analysis_text=f"Title: Java\nDescription:\n{RU_DESCRIPTION}\n")
    env.fail = True
    env.click("habr", "h2")
    text, kw = env.last()
    assert "Не удалось сгенерировать" in text and "secret-token" not in text and kw["buttons"]


def test_card_button_callback_round_trip_and_no_lifecycle_change(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.vacancy("hh-email", "ru-139930707", title="Senior Backend Developer Kotlin", company="Экомобайл",
                completeness="MINIMAL", analysis_text="Title: x\n")
    (button,) = [b for row in build_action_buttons("hh-email", "ru-139930707", "https://hh.ru/vacancy/139930707")
                 for b in row if b.text == "✉️ Cover letter"]
    assert parse_callback_data(button.callback_data) == ("cl", "hh-email", "ru-139930707", None)
    with pytest.raises(ValueError):
        parse_callback_data("cl:he:ru-1:rm-rf")
    env.click("hh-email", "ru-139930707", "go")
    assert env.storage.get_delivery("hh-email", "ru-139930707").status == "SENT"
    assert env.storage.get_preparation("hh-email", "ru-139930707") is None


def test_vacancy_text_never_adds_requirements_for_title_only_cards():
    vacancy = CoverLetterVacancy(source="hh-email", external_id="ru-1", title="System Architect (Java)",
                                 company="iFuture", location="Saint Petersburg", description="", complete=False,
                                 evaluation=None, recommended_profile="java_backend_ru")
    text, completeness = build_vacancy_text(vacancy, None)
    assert completeness == "MINIMAL" and text.splitlines() == [
        "Title: System Architect (Java)", "Company: iFuture", "Location: Saint Petersburg", "Description:",
        "Not available: only the title, employer and location are known.", "Content completeness: MINIMAL"]


def test_required_language_overrides_text_detection_in_shared_validator():
    from app.llm_client import CoverLetterValidationError, _validate_cover_letter
    letter = ("I am a Java Backend Engineer with around seven years of experience building backend services with "
              "Java. I have built integrations for production systems. My experience is relevant to this Java "
              "developer role.")
    kwargs = dict(result=CoverLetterResult(language="en", cover_letter=letter, used_resume="java_backend_ru"),
                  vacancy_text="Title: Java-разработчик\nContent completeness: MINIMAL",
                  candidate_profile="Java Backend Engineer with around seven years of experience in Java.",
                  preferred_language="en", grammatical_gender="neutral", recommended_resume="java_backend_ru")
    with pytest.raises(CoverLetterValidationError, match="must be ru"):
        _validate_cover_letter(**kwargs)
    _validate_cover_letter(**kwargs, required_language="en")
