"""Automatic cover letter generation after a pasted description, and safe deletion of pasted text.

Telegram and the LLM are mocked; no real message is deleted.
"""
from __future__ import annotations

import json
import logging

from app.telegram.client import parse_callback_data
from app.telegram.cover_letter_actions import LATE_FRAGMENT_SECONDS
from tests.test_standalone_cover_letter import RU_DESCRIPTION, Env

CARD = 42


def _env(tmp_path, monkeypatch):
    import app.telegram.cover_letter_actions as actions

    monkeypatch.setattr(actions, "_IN_FLIGHT", set())
    env = Env(tmp_path, monkeypatch)
    env.vacancy("hh-email", "ru-1", title="Middle Java Developer", company="Банк", completeness="MINIMAL",
                analysis_text="Title: Middle Java Developer\nDescription:\n<not available in LinkedIn email>\n")
    env.click("hh-email", "ru-1", "ask")
    env.prompt = env.client._next
    return env


def _state(env):
    return env.storage.get_state("cover_letter:hh-email:ru-1") or ""


def test_single_message_generates_automatically_and_cleans_up(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    status_id = env.prompt  # the prompt itself becomes the single status message
    assert env.client._next == env.prompt  # no extra message was sent
    assert env.calls == [] and env.client.deleted == []  # nothing before the debounce
    assert RU_DESCRIPTION not in env.last()[0]  # the paste is never quoted back
    env.fire()
    (call,) = env.calls
    assert RU_DESCRIPTION in call["vacancy_text"] and RU_DESCRIPTION in _state(env)
    # Accepted fragment, the input prompt and the temporary status are removed; the card never is.
    assert env.client.deleted == [901, env.prompt] and CARD not in env.client.deleted
    letter, kw = env.last()
    assert "<pre>" in letter and kw["reply_to_message_id"] == CARD
    ops = [parse_callback_data(b.callback_data)[3] for row in kw["buttons"] for b in row]
    assert ops[:4] == ["go", "en", "f1", "d1"] and "ask" in ops  # regenerate, language, PDF/DOCX, replace


def test_multiple_fragments_one_request_in_order_and_debounce_reset(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    parts = ["Часть 1: " + RU_DESCRIPTION, "Часть 2: требования Kafka и Kubernetes.", "Часть 3: код-ревью."]
    env.reply(env.prompt, parts[0], message_id=901)
    first_timer = env.timers.pop()
    env.reply(None, parts[1], message_id=902)
    env.reply(None, parts[2], message_id=903)
    first_timer()  # superseded by later fragments: does nothing
    assert env.calls == []
    env.fire()
    (call,) = env.calls
    text = call["vacancy_text"]
    assert text.index("Часть 1") < text.index("Часть 2") < text.index("Часть 3")
    assert env.client.deleted[:3] == [901, 902, 903]


def test_cancel_before_generation_keeps_messages_and_makes_no_request(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.click("hh-email", "ru-1", "x")
    env.fire()
    assert env.calls == [] and env.client.deleted == [] and "description" not in _state(env)
    assert "отменён" in env.client.answers[-1]


def test_duplicate_generate_presses_and_timer_produce_one_request(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.deferred = []  # hold the background generation to simulate overlap
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.click("hh-email", "ru-1", "go")  # older Generate button pressed during collection
    env.fire()  # the debounce timer fires too
    env.click("hh-email", "ru-1", "go")
    assert len(env.deferred) == 1 and "уже генерируется" in env.client.answers[-1]
    env.deferred.pop()()
    assert len(env.calls) == 1


def test_late_fragment_gets_a_notice_and_never_a_new_request(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.fire()
    env.now[0] += 5
    env.reply(None, "Опоздавшая часть описания", message_id=905)
    assert len(env.calls) == 1 and 905 not in env.client.deleted
    assert "не была добавлена" in env.last()[0] and "Заменить описание" in env.last()[0]
    env.now[0] += LATE_FRAGMENT_SECONDS + 1
    count = len(env.client.messages)
    env.reply(None, "Обычное сообщение позже", message_id=906)
    assert len(env.client.messages) == count and 906 not in env.client.deleted


def test_persistence_failure_deletes_nothing(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    original = env.storage.set_state

    def failing(key, value):
        if key.startswith("cover_letter:hh-email"):
            raise OSError("disk full")
        return original(key, value)

    monkeypatch.setattr(env.storage, "set_state", failing)
    env.fire()
    assert env.calls == [] and env.client.deleted == []
    assert "Сообщения не удалены" in env.client.edits[-1][1]


def test_deletion_refused_continues_without_logging_the_description(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    env = _env(tmp_path, monkeypatch)
    env.client.fail_delete = True
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.fire()
    assert len(env.calls) == 1 and RU_DESCRIPTION in _state(env)
    assert "not deleted" in caplog.text and RU_DESCRIPTION not in caplog.text


def test_unrelated_messages_and_other_users_are_never_collected_or_deleted(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.reply(777, "Ответ на карточку, а не описание", message_id=800)  # reply to another message: ignored
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.reply(None, "Сообщение другого пользователя", message_id=902, sender="999")
    env.fire()
    assert env.client.deleted[0] == 901 and 800 not in env.client.deleted and 902 not in env.client.deleted
    assert "другого пользователя" not in env.calls[0]["vacancy_text"]


def test_generation_failure_keeps_the_description_for_a_retry(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.fail = True
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.fire()
    assert "внутренней ошибки" in env.last()[0] and RU_DESCRIPTION in _state(env)
    env.fail = False
    env.click("hh-email", "ru-1", "go")  # retry without pasting again
    assert len(env.calls) == 2 and RU_DESCRIPTION in env.calls[-1]["vacancy_text"]


def test_exported_document_matches_the_auto_generated_letter(tmp_path, monkeypatch):
    from tests.test_cover_letter_export import _Docs, _docx_text

    env = _env(tmp_path, monkeypatch)
    docs = _Docs(env.client)
    monkeypatch.setattr("app.cli._cover_letter_candidate_name", lambda: None)
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.fire()
    env.click("hh-email", "ru-1", "d1")
    assert "Здравствуйте! Я Java Backend Engineer." in _docx_text(docs.documents[0].data)


def test_restart_during_debounce_resumes_from_cover_letter_without_repasting(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.timers.clear()  # the process restarted: the in-memory timer is gone, the session is persisted
    assert env.client.deleted == [] and env.calls == []  # nothing deleted before the description is saved
    env.now[0] += 10
    env.click("hh-email", "ru-1")  # pressing Cover letter again finalizes the stored collection
    assert len(env.calls) == 1 and RU_DESCRIPTION in _state(env) and 901 in env.client.deleted


def test_interruption_after_deletion_keeps_the_saved_description(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.deferred = []  # the generation job never runs: the process stopped after deleting the paste
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)
    env.fire()
    assert 901 in env.client.deleted and RU_DESCRIPTION in _state(env) and env.calls == []
    import app.telegram.cover_letter_actions as actions

    actions._IN_FLIGHT.clear()  # a new process has no in-flight generations
    env.deferred = None
    env.now[0] += LATE_FRAGMENT_SECONDS + 1
    env.click("hh-email", "ru-1")  # Cover letter after restart: uses the stored description
    assert len(env.calls) == 1 and RU_DESCRIPTION in env.calls[0]["vacancy_text"]


def test_split_paste_sent_entirely_as_replies_is_one_collection(tmp_path, monkeypatch):
    """Production 2026-12-04: Telegram sent both parts of a long paste as replies to the prompt."""
    env = _env(tmp_path, monkeypatch)
    first = "Часть 1: " + RU_DESCRIPTION + " " + "А" * 3000
    second = "Часть 2: требования к опыту с LLM и интеграциями."
    env.reply(env.prompt, first, message_id=1240)
    status_id = env.prompt  # the prompt is the single status message
    env.reply(env.prompt, second, message_id=1241)  # also a reply: a continuation, not a new session
    assert env.client._next == env.prompt  # no additional message was sent
    assert env.calls == [] and env.client.deleted == []
    env.fire()  # both timers; only the latest acts
    (call,) = env.calls
    text = call["vacancy_text"]
    assert "Часть 1" in text and "Часть 2" in text and text.index("Часть 1") < text.index("Часть 2")
    state = _state(env)
    assert "Часть 1" in state and "Часть 2" in state  # nothing dropped from the saved description
    assert env.client.deleted == [1240, 1241, status_id] and CARD not in env.client.deleted


def test_timer_of_an_earlier_session_cannot_finalize_a_newer_one(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.vacancy("hh-email", "ru-2", title="Kotlin Developer", company="X", completeness="MINIMAL",
                analysis_text="Title: Kotlin Developer\nDescription:\n<not available in LinkedIn email>\n")
    env.reply(env.prompt, RU_DESCRIPTION, message_id=901)  # session for ru-1
    stale_timer = env.timers.pop()
    env.click("hh-email", "ru-2", "ask")
    prompt_2 = env.client._next
    env.reply(prompt_2, "Описание второй вакансии: Kotlin, Spring Boot, PostgreSQL, Kafka и микросервисы.",
              message_id=905)  # replaces the ru-1 collection with a new session for ru-2
    stale_timer()  # same sequence number 1, but a different session
    assert env.calls == [] and 905 not in env.client.deleted
    env.fire()
    (call,) = env.calls
    assert "Kotlin Developer" in call["vacancy_text"] and 905 in env.client.deleted


# --- Cover letter opens the description input immediately (no "Paste description" step) ---

def _fresh(tmp_path, monkeypatch, *, description=None):
    import app.telegram.cover_letter_actions as actions

    monkeypatch.setattr(actions, "_IN_FLIGHT", set())
    env = Env(tmp_path, monkeypatch)
    env.vacancy("hh-email", "ru-1", title="Middle Java Developer", company="Банк", completeness="MINIMAL",
                analysis_text="Title: Middle Java Developer\nDescription:\n<not available in LinkedIn email>\n")
    if description:
        env.storage.set_state("cover_letter:hh-email:ru-1", json.dumps({"description": description}))
    return env


def _ops(kw):
    return [parse_callback_data(b.callback_data)[3] for row in kw["buttons"] for b in row]


def test_cover_letter_opens_input_and_accepts_plain_paste_without_a_button(tmp_path, monkeypatch):
    env = _fresh(tmp_path, monkeypatch)
    env.click("hh-email", "ru-1")  # Cover letter
    prompt = env.client._next
    text, kw = env.last()
    assert "Вставьте описание вакансии" in text and _ops(kw) == ["go", "x"]  # no "Paste description" button
    assert env.calls == []
    env.reply(None, "Часть 1: " + RU_DESCRIPTION, message_id=901)  # plain message, not a reply
    env.reply(None, "Часть 2: Kafka и Kubernetes.", message_id=902)
    assert env.client._next == prompt  # the prompt became the status message; nothing else was sent
    env.fire()
    (call,) = env.calls
    assert call["vacancy_text"].index("Часть 1") < call["vacancy_text"].index("Часть 2")
    assert env.client.deleted == [901, 902, prompt] and CARD not in env.client.deleted


def test_generate_without_description_closes_the_input(tmp_path, monkeypatch):
    env = _fresh(tmp_path, monkeypatch)
    env.click("hh-email", "ru-1")
    prompt = env.client._next
    env.click("hh-email", "ru-1", "go")
    (call,) = env.calls
    assert "Content completeness: MINIMAL" in call["vacancy_text"] and prompt in env.client.deleted
    count = len(env.client.messages)
    env.reply(None, "Сообщение после генерации без описания", message_id=950)
    assert len(env.calls) == 1 and len(env.client.messages) == count and 950 not in env.client.deleted


def test_cancel_closes_the_open_input_and_keeps_messages(tmp_path, monkeypatch):
    env = _fresh(tmp_path, monkeypatch)
    env.click("hh-email", "ru-1")
    prompt = env.client._next
    env.click("hh-email", "ru-1", "x")
    assert "отменён" in env.client.answers[-1] and env.client.edits[-1] == (prompt, "Ввод описания отменён.")
    env.reply(None, RU_DESCRIPTION, message_id=960)
    env.fire()
    assert env.calls == [] and env.client.deleted == []


def test_replace_description_offers_only_cancel(tmp_path, monkeypatch):
    env = _fresh(tmp_path, monkeypatch, description=RU_DESCRIPTION)
    env.click("hh-email", "ru-1", "ask")  # "Replace description" under a letter (also older "Paste" buttons)
    assert _ops(env.last()[1]) == ["x"]
    env.reply(None, "Новое описание: Kotlin, Spring Boot и PostgreSQL для логистики.", message_id=970)
    env.fire()
    assert "Новое описание" in env.calls[-1]["vacancy_text"] and "Новое описание" in _state(env)


def test_open_input_survives_a_restart(tmp_path, monkeypatch):
    env = _fresh(tmp_path, monkeypatch)
    env.click("hh-email", "ru-1")
    prompt = env.client._next
    env.timers.clear()  # process restart: only persisted state remains
    env.reply(None, RU_DESCRIPTION, message_id=980)  # a new handler instance accepts the paste
    env.fire()
    assert len(env.calls) == 1 and env.client.deleted == [980, prompt]


def test_complete_vacancy_still_generates_immediately(tmp_path, monkeypatch):
    env = _fresh(tmp_path, monkeypatch, description=RU_DESCRIPTION)
    env.click("hh-email", "ru-1")  # a saved description exists: no input prompt
    assert len(env.calls) == 1 and "Вставьте описание" not in env.last()[0]
