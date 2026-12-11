"""Standalone cover letter generation from a delivered vacancy card.

Independent of ATS Prepare: works for every delivered source (LinkedIn, HH,
Habr, Uzum, Target Companies). Generation runs only on an explicit Telegram
action, reuses the shared cover-letter prompt/validator, and never invents
requirements: when the description is missing the user can paste it as a reply,
or generate from title/employer/location with an explicit notice.

State (pasted description, chosen profile/language) lives in the existing
``telegram_state`` key/value table. Each generated letter is stored verbatim in
``standalone_cover_letters`` so the PDF/DOCX buttons under a message export that
exact version, also after a restart; documents are rendered on demand and never
kept on disk.
"""
from __future__ import annotations

import html
import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.models import VacancyEvaluation
from app.application_language import explicit_application_language
from app.resume_policy import normalize_resume_variant_id
from app.resume_profiles import ResumeProfilesLoadError, load_resume_profiles, resolve_configured_resume_variant
from app.telegram.client import (
    COVER_LETTER_ACTION,
    TelegramInlineButton,
    TelegramRequestError,
    _callback_data,
    map_source_to_code,
)
from app.telegram.resume_retrieval import profile_token

logger = logging.getLogger(__name__)

STATE_PREFIX = "cover_letter:"
REPLY_PREFIX = "cover_letter_reply:"
COLLECT_PREFIX = "cover_letter_collect:"
MAX_DESCRIPTION_CHARS = 20000  # several Telegram messages (4096 chars each)
MIN_DESCRIPTION_CHARS = 40
COLLECT_WINDOW_SECONDS = 600  # a collection whose timer was lost (restart) is finalized on the next action
DEBOUNCE_SECONDS = 4.0  # generation starts this long after the last accepted fragment
LATE_FRAGMENT_SECONDS = 120  # text arriving this soon after generation started gets a notice, never a new request
MISSING_DESCRIPTION_NOTICE = (
    "⚠️ Полное описание вакансии недоступно: письмо составлено только по названию, компании и городу. "
    "Требования работодателя не учтены."
)
_IN_FLIGHT: set[tuple[str, str]] = set()
_IN_FLIGHT_LOCK = threading.Lock()
_COLLECT_LOCK = threading.Lock()  # one finalization per collection, across timers and callbacks


@dataclass(frozen=True)
class CoverLetterVacancy:
    source: str
    external_id: str
    title: str
    company: str | None
    location: str | None
    description: str  # empty when unavailable
    complete: bool  # FULL description available from the source
    evaluation: VacancyEvaluation | None
    recommended_profile: str | None
    profile_warning: str | None = None


def build_vacancy_text(vacancy: CoverLetterVacancy, supplied: str | None) -> tuple[str, str]:
    """Analysis text for the shared prompt; the saved-search query is never included."""
    description = (supplied or "").strip() or vacancy.description.strip()
    completeness = "FULL" if supplied or (vacancy.complete and description) else (
        "PARTIAL" if description else "MINIMAL")
    lines = [f"Title: {vacancy.title}"]
    if vacancy.company:
        lines.append(f"Company: {vacancy.company}")
    if vacancy.location:
        lines.append(f"Location: {vacancy.location}")
    lines.append("Description:")
    lines.append(description or "Not available: only the title, employer and location are known.")
    lines.append(f"Content completeness: {completeness}")
    return "\n".join(lines), completeness


def detect_language(text: str) -> str:
    cyrillic = len(re.findall(r"[а-яё]", text.lower()))
    latin = len(re.findall(r"[a-z]", text.lower()))
    return "ru" if cyrillic > latin else "en"


def default_language(vacancy: CoverLetterVacancy, supplied: str | None) -> str:
    """Letter language when the user has not chosen one (a user choice always wins: see selected_language).

    1. an explicit employer application-language requirement (stored vacancy, then pasted text);
    2. a verified resolved application language;
    3. the verified original vacancy: a complete stored description;
    4. an uncertain fallback (e.g. a possibly translated aggregator listing): pasted text improves it only
       when its language differs from the listing's, so a re-pasted translation is not new evidence;
    5. the pasted description, a partial stored description, Russian for HH, then title and company.
    """
    stored = vacancy.description.strip()
    pasted = (supplied or "").strip()
    for text in (stored, pasted):
        explicit = explicit_application_language(text) if text else None
        if explicit:
            return explicit
    evaluation = vacancy.evaluation
    resolved = getattr(evaluation, "application_language", "") if evaluation is not None else ""
    if resolved in {"ru", "en"}:
        if not getattr(evaluation, "application_language_note", None):
            return resolved
        if pasted and (not stored or detect_language(pasted) != detect_language(stored)):
            return detect_language(pasted)
        return resolved
    if stored and vacancy.complete:
        return detect_language(stored)
    if pasted:
        return detect_language(pasted)
    if stored:
        return detect_language(stored)
    if vacancy.source == "hh-email":
        return "ru"  # HH applications are Russian-language by default
    return detect_language(" ".join(filter(None, [vacancy.title, vacancy.company])))


def selected_language(vacancy: CoverLetterVacancy, supplied: str | None, chosen: str | None) -> str:
    """The user's explicit language choice, else the resolved default."""
    return chosen if chosen in {"ru", "en"} else default_language(vacancy, supplied)


def _thread_runner(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="cover-letter", daemon=True).start()


def _timer_scheduler(delay: float, job: Callable[[], None]) -> None:
    timer = threading.Timer(delay, job)
    timer.daemon = True
    timer.name = "cover-letter-debounce"
    timer.start()


def _part_text(part) -> str:
    return part.get("text", "") if isinstance(part, dict) else str(part)


def _part_id(part) -> int:
    return int(part.get("id") or 0) if isinstance(part, dict) else 0


class CoverLetterHandler:
    """Caller authorizes the chat and sender before invoking this handler."""

    def __init__(self, *, client, storage, profiles_path: Path,
                 load_vacancy: Callable[[str, str], CoverLetterVacancy | None],
                 generate: Callable[..., object], run: Callable[[Callable[[], None]], None] = _thread_runner,
                 clock: Callable[[], float] | None = None,
                 candidate_name: Callable[[], str | None] = lambda: None, pdf_font_path: Path | None = None,
                 schedule: Callable[[float, Callable[[], None]], None] = _timer_scheduler):
        self._clock = clock or (lambda: time.time())
        self._client = client
        self._storage = storage
        self._profiles_path = profiles_path
        self._load_vacancy = load_vacancy
        self._generate = generate
        self._run = run
        self._candidate_name = candidate_name
        self._pdf_font_path = pdf_font_path
        self._schedule = schedule

    # ------------------------------------------------------------- state

    def _state(self, source: str, external_id: str) -> dict:
        raw = self._storage.get_state(f"{STATE_PREFIX}{source}:{external_id}")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def _save_state(self, source: str, external_id: str, state: dict) -> None:
        self._storage.set_state(f"{STATE_PREFIX}{source}:{external_id}", json.dumps(state, ensure_ascii=False))

    def _collect(self, chat_id: str) -> dict | None:
        raw = self._storage.get_state(f"{COLLECT_PREFIX}{chat_id}")
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            return None
        return data if isinstance(data, dict) and data.get("parts") is not None else None

    def _save_collect(self, chat_id: str, data: dict | None) -> None:
        self._storage.set_state(f"{COLLECT_PREFIX}{chat_id}", json.dumps(data, ensure_ascii=False) if data else "")

    # --------------------------------------------------------- callbacks

    def handle_callback(self, *, op: str | None, source: str, external_id: str, chat_id: str, message_id: int,
                        callback_id: str) -> None:
        def answer(text: str) -> None:
            if callback_id:
                self._client.answer_callback_query(callback_id, text=text)

        try:
            if self._storage.get_message_ref(source=source, external_id=external_id, chat_id=chat_id) is None:
                answer("Вакансия не найдена среди доставленных в этот чат.")
                return
            vacancy = self._load_vacancy(source, external_id)
            if vacancy is None:
                answer("Данные вакансии недоступны.")
                return
            if op and op[0] in "fd" and op[1:].isdigit():
                answer(self._export(source, external_id, int(op[1:]), "pdf" if op[0] == "f" else "docx",
                                    chat_id, message_id))
                return
            state = self._state(source, external_id)
            collect = self._collect(chat_id)
            open_session = collect if collect and collect.get("status", "collecting") in {"collecting", "awaiting"} and (
                collect.get("source"), collect.get("external_id")) == (source, external_id) else None
            pending = open_session if open_session and open_session.get("status", "collecting") == "collecting" else None
            if op == "x":
                cancelled = False
                if open_session:
                    with _COLLECT_LOCK:
                        current = self._collect(chat_id)
                        if current and current.get("status", "collecting") in {"collecting", "awaiting"} and (
                                current.get("source"), current.get("external_id")) == (source, external_id):
                            self._save_collect(chat_id, None)  # pasted messages are kept: nothing was saved
                            cancelled = True
                    status_id = open_session.get("status_id") or open_session.get("prompt_id")
                    if cancelled and status_id:
                        self._edit_status(chat_id, int(status_id), "Ввод описания отменён.")
                answer("Ввод описания отменён" if cancelled else "Нет незавершённого ввода")
                return
            if op is None and pending and self._clock() - float(pending.get("updated") or 0) >= DEBOUNCE_SECONDS:
                # The debounce timer was lost (for example a restart): pressing Cover letter resumes it.
                answer(self._finish_collection(chat_id, int(pending.get("seq") or 0), force=True)
                       or "Генерирую сопроводительное письмо…")
                return
            if op == "go" and pending:
                # Older messages still carry a Generate button: it finalizes the collection immediately.
                answer(self._finish_collection(chat_id, int(pending.get("seq") or 0), force=True)
                       or "Генерирую сопроводительное письмо…")
                return
            if collect and collect.get("status") == "generating" and (
                    collect.get("source"), collect.get("external_id")) == (source, external_id) and op == "go":
                answer("Письмо уже генерируется")
                return
            if op == "go" and open_session and open_session.get("status") == "awaiting":
                # "Generate without description" pressed under the open input prompt: close it first.
                with _COLLECT_LOCK:
                    self._save_collect(chat_id, None)
                prompt_id = int(open_session.get("prompt_id") or 0)
                started = self._start_generation(vacancy, state, chat_id, int(open_session.get("card_id") or 0),
                                                 cleanup_ids=[prompt_id] if prompt_id else [])
                answer("Генерирую сопроводительное письмо…" if started else "Письмо уже генерируется")
                return
            if op == "ask":  # "Replace description" under a letter, or an older "Paste description" button
                self._ask_for_description(vacancy, chat_id, message_id,
                                          offer_without_description=not state.get("description"))
                answer("Вставьте описание вакансии")
                return
            if op and op.startswith("m"):
                self._profile_menu(vacancy, chat_id, message_id, int(op[1:]),
                                   "Выберите профиль резюме для сопроводительного письма.")
                answer("Профили резюме")
                return
            if op and op.startswith("p"):
                profiles = load_resume_profiles(self._profiles_path)
                matches = [p for p in profiles.profiles if profile_token(p.id) == op[1:]]
                if len(matches) != 1:
                    answer("Профиль больше недоступен. Откройте выбор профиля заново.")
                    return
                state["profile"] = matches[0].id
                self._save_state(source, external_id, state)
            elif op in {"ru", "en"}:
                state["language"] = op
                self._save_state(source, external_id, state)
            elif op is None and not vacancy.complete and not state.get("description"):
                # No description: open the input session immediately (no separate "Paste description" step).
                self._ask_for_description(vacancy, chat_id, message_id, offer_without_description=True)
                answer("Вставьте описание вакансии")
                return
            if self._start_generation(vacancy, state, chat_id, message_id):
                answer("Генерирую сопроводительное письмо…")
            else:
                answer("Письмо уже генерируется")
        except ResumeProfilesLoadError:
            answer("Не удалось загрузить конфигурацию профилей резюме. Проверьте RESUME_PROFILES_PATH.")
        except (ValueError, TypeError, KeyError, OSError, TelegramRequestError):
            answer("Не удалось подготовить сопроводительное письмо. Повторите действие.")

    def handle_reply(self, *, chat_id: str, reply_to_message_id: int, message_id: int, text: str,
                     user_id: str | None = None) -> bool:
        """A reply to our description prompt opens a collection; generation starts automatically.

        Telegram splits pastes over 4096 characters into several messages and only
        the first is a reply; the rest are appended by ``handle_text``. Generation
        starts DEBOUNCE_SECONDS after the last fragment; nothing is generated per
        fragment and no confirmation is needed.
        """
        target = self._storage.get_state(f"{REPLY_PREFIX}{chat_id}:{reply_to_message_id}")
        if not target or "\t" not in target:
            return False
        fields = target.split("\t")
        source, external_id = fields[0], fields[1]
        card_message_id = int(fields[2]) if len(fields) > 2 and fields[2].isdigit() else 0
        vacancy = self._load_vacancy(source, external_id)
        if vacancy is None:
            self._client.send_text_message("Данные вакансии недоступны.", chat_id=chat_id,
                                           reply_to_message_id=message_id)
            return True
        current = self._collect(chat_id)
        if current and current.get("status", "collecting") in {"collecting", "awaiting"} and (
                current.get("source"), current.get("external_id")) == (source, external_id) and (
                not user_id or not current.get("user_id") or str(current["user_id"]) == str(user_id)):
            # Telegram clients may send every part of a split paste as a reply to the
            # prompt: a further reply for the open collection is a continuation, never
            # a new session (which would drop the earlier parts and status message).
            return self.handle_text(chat_id=chat_id, message_id=message_id, text=text, user_id=user_id)
        if current and current.get("status") == "generating" and \
                self._clock() - float(current.get("started") or 0) <= LATE_FRAGMENT_SECONDS:
            self._client.send_text_message("Предыдущее описание уже обрабатывается. Дождитесь письма.",
                                           chat_id=chat_id, reply_to_message_id=message_id)
            return True
        part = (text or "").strip()
        token = uuid.uuid4().hex  # timers of an earlier session can never finalize this one
        session = {"source": source, "external_id": external_id, "user_id": user_id, "session": token,
                   "parts": [{"id": message_id, "text": part}], "updated": self._clock(), "seq": 1,
                   "status": "collecting", "prompt_id": reply_to_message_id, "card_id": card_message_id}
        self._save_collect(chat_id, session)
        status = self._client.send_text_message(
            "Описание получено. Письмо будет сгенерировано через несколько секунд; если текст разбит на "
            "несколько сообщений, отправьте остальные части сразу.",
            chat_id=chat_id, buttons=[[self._cancel_button(vacancy)]])
        status_id = int(getattr(status, "message_id", 0) or 0)
        with _COLLECT_LOCK:
            latest = self._collect(chat_id)
            if latest and latest.get("seq") is not None and latest.get("status") == "collecting":
                latest["status_id"] = status_id
                self._save_collect(chat_id, latest)
        self._schedule(DEBOUNCE_SECONDS, lambda: self._finish_collection(chat_id, 1, session=token))
        return True

    def handle_text(self, *, chat_id: str, message_id: int, text: str, user_id: str | None = None) -> bool:
        """Append a follow-up fragment of a split paste to the open collection and restart the debounce."""
        part = (text or "").strip()
        if not part:
            return False
        with _COLLECT_LOCK:
            collect = self._collect(chat_id)
            if collect is None or (user_id and collect.get("user_id") and str(collect["user_id"]) != str(user_id)):
                return False
            status = collect.get("status", "collecting")
            if status == "awaiting":
                if self._clock() - float(collect.get("updated") or 0) > COLLECT_WINDOW_SECONDS:
                    return False
                # First fragment after the prompt: accepted immediately, no reply or button needed. The
                # prompt becomes the single status message.
                collect["status"] = "collecting"
                collect["status_id"] = collect.get("prompt_id")
                status = "collecting"
            if status != "collecting":
                late = (status in {"generating", "done"}
                        and self._clock() - float(collect.get("started") or 0) <= LATE_FRAGMENT_SECONDS)
                if not late:
                    return False
                notice = True
            elif self._clock() - float(collect.get("updated") or 0) > COLLECT_WINDOW_SECONDS:
                return False
            else:
                notice = False
                collect["parts"].append({"id": message_id, "text": part})
                collect["updated"] = self._clock()
                collect["seq"] = int(collect.get("seq") or 0) + 1
                self._save_collect(chat_id, collect)
                seq, token = collect["seq"], collect.get("session")
        if notice:
            # Never appended to a request that already started and never re-generated automatically.
            self._client.send_text_message(
                "Эта часть пришла после начала генерации и не была добавлена. Чтобы учесть полный текст, нажмите "
                "«📝 Заменить описание» под письмом и вставьте описание целиком.",
                chat_id=chat_id, reply_to_message_id=message_id)
            return True
        total = len("\n".join(_part_text(p) for p in collect["parts"]))
        if collect.get("status_id"):
            note = "" if total <= MAX_DESCRIPTION_CHARS else f" Будут использованы первые {MAX_DESCRIPTION_CHARS} символов."
            self._edit_status(chat_id, int(collect["status_id"]),
                              f"Получено частей: {len(collect['parts'])} ({total} символов). Генерация начнётся через "
                              f"несколько секунд после последней части.{note}",
                              buttons=[[self._cancel_button_for(collect)]])
        self._schedule(DEBOUNCE_SECONDS, lambda: self._finish_collection(chat_id, seq, session=token))
        return True

    def _finish_collection(self, chat_id: str, seq: int, *, force: bool = False,
                           session: str | None = None) -> str | None:
        """Debounce target: persist the description, delete the accepted fragments, start one generation.

        Only the latest timer (matching seq) or an explicit Generate press acts; the
        lock and the in-flight guard prevent duplicate generations. Returns a short
        callback answer for the forced path, or None.
        """
        with _COLLECT_LOCK:
            collect = self._collect(chat_id)
            if collect is None or collect.get("status", "collecting") != "collecting":
                return None
            if not force and (int(collect.get("seq") or 0) != seq or collect.get("session") != session):
                return None  # superseded by a later fragment or belongs to an earlier session
            source, external_id = collect["source"], collect["external_id"]
            text = "\n".join(_part_text(p) for p in collect["parts"]).strip()
            if len(text) < MIN_DESCRIPTION_CHARS:
                self._save_collect(chat_id, None)
                if collect.get("status_id"):
                    self._edit_status(chat_id, int(collect["status_id"]),
                                      "Описание слишком короткое. Вставьте полный текст вакансии ответом на запрос.")
                return "Описание слишком короткое"
            try:
                state = self._state(source, external_id)
                state["description"] = text[:MAX_DESCRIPTION_CHARS]  # replaces the previous description
                self._save_state(source, external_id, state)
                if self._state(source, external_id).get("description") != state["description"]:
                    raise OSError("description not persisted")
            except Exception:  # noqa: BLE001 - never delete messages that were not safely stored
                logger.warning("Cover letter description for %s:%s not stored; messages kept", source, external_id)
                if collect.get("status_id"):
                    self._edit_status(chat_id, int(collect["status_id"]),
                                      "Не удалось сохранить описание. Сообщения не удалены; попробуйте ещё раз.")
                return "Не удалось сохранить описание"
            collect["status"] = "generating"
            collect["started"] = self._clock()
            self._save_collect(chat_id, collect)
        # The description is stored: remove exactly the accepted fragments from the chat (bounded, once each).
        for part in collect["parts"]:
            if _part_id(part):
                self._delete(chat_id, _part_id(part), "description fragment")
        vacancy = self._load_vacancy(source, external_id)
        if vacancy is None:
            return "Данные вакансии недоступны."
        cleanup = list(dict.fromkeys(i for i in (collect.get("prompt_id"), collect.get("status_id")) if i))
        if collect.get("status_id"):
            self._edit_status(chat_id, int(collect["status_id"]), "Описание сохранено. Генерирую письмо…")
        started = self._start_generation(vacancy, state, chat_id, int(collect.get("card_id") or 0),
                                         cleanup_ids=[int(i) for i in cleanup])
        return None if started else "Письмо уже генерируется"

    def _cancel_button(self, vacancy: CoverLetterVacancy) -> TelegramInlineButton:
        return TelegramInlineButton(text="✖️ Отмена", callback_data=_callback_data(
            COVER_LETTER_ACTION, map_source_to_code(vacancy.source), vacancy.external_id, action_id="x"))

    def _cancel_button_for(self, collect: dict) -> TelegramInlineButton:
        return TelegramInlineButton(text="✖️ Отмена", callback_data=_callback_data(
            COVER_LETTER_ACTION, map_source_to_code(collect["source"]), collect["external_id"], action_id="x"))

    def _edit_status(self, chat_id: str, message_id: int, text: str, buttons=None) -> None:
        try:
            self._client.edit_message_text(chat_id=chat_id, message_id=message_id, text=html.escape(text),
                                           buttons=buttons or [])
        except Exception:  # noqa: BLE001 - status is cosmetic
            logger.info("Cover letter status message %s not updated", message_id)

    def _delete(self, chat_id: str, message_id: int, kind: str) -> None:
        """One attempt per message; failures are logged without message content."""
        try:
            self._client.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cover letter %s %s not deleted: %s", kind, message_id, type(exc).__name__)

    # ------------------------------------------------------------- views

    def _buttons(self, vacancy: CoverLetterVacancy, *, regenerate: bool, language: str | None = None,
                 incomplete: bool = False, replace: bool = False,
                 letter_id: int | None = None) -> list[list[TelegramInlineButton]]:
        code = map_source_to_code(vacancy.source)

        def button(text: str, op: str) -> TelegramInlineButton:
            return TelegramInlineButton(text=text, callback_data=_callback_data(
                COVER_LETTER_ACTION, code, vacancy.external_id, action_id=op))

        rows = []
        if regenerate:
            other = "en" if language == "ru" else "ru"
            rows.append([button("🔁 Ещё вариант", "go"), button("English" if other == "en" else "Русский", other)])
        if letter_id is not None:
            rows.append([button("📄 PDF", f"f{letter_id}"), button("📝 DOCX", f"d{letter_id}")])
        rows.append([button("Другой профиль", "m0")])
        if incomplete:
            rows.append([button("📝 Вставить описание", "ask")])
        elif replace:
            rows.append([button("📝 Заменить описание", "ask")])
        return rows

    def _offer_options(self, vacancy: CoverLetterVacancy, chat_id: str, message_id: int) -> None:
        code = map_source_to_code(vacancy.source)
        text = (f"Для «{vacancy.title}» нет полного описания вакансии. Вставьте описание — письмо учтёт "
                "требования работодателя. Или сгенерируйте письмо по доступным данным (название, компания, город) "
                "без выдуманных требований.")
        buttons = [
            [TelegramInlineButton(text="📝 Вставить описание", callback_data=_callback_data(
                COVER_LETTER_ACTION, code, vacancy.external_id, action_id="ask"))],
            [TelegramInlineButton(text="✉️ Сгенерировать без описания", callback_data=_callback_data(
                COVER_LETTER_ACTION, code, vacancy.external_id, action_id="go"))],
        ]
        self._client.send_text_message(text, chat_id=chat_id, reply_to_message_id=message_id or None, buttons=buttons)

    def _ask_for_description(self, vacancy: CoverLetterVacancy, chat_id: str, message_id: int, *,
                             offer_without_description: bool = False) -> None:
        """Send the input prompt and open the input session at once: the next pasted text is accepted."""
        code = map_source_to_code(vacancy.source)

        def button(text: str, op: str) -> TelegramInlineButton:
            return TelegramInlineButton(text=text, callback_data=_callback_data(
                COVER_LETTER_ACTION, code, vacancy.external_id, action_id=op))

        row = [button("✉️ Сгенерировать без описания", "go")] if offer_without_description else []
        row.append(button("✖️ Отмена", "x"))
        ref = self._client.send_text_message(
            f"Вставьте описание вакансии «{vacancy.title}»"
            + (f" ({vacancy.company})" if vacancy.company else "")
            + " — можно несколькими сообщениями. Письмо будет сгенерировано автоматически, а вставленный текст "
            "удалён из чата после сохранения.",
            chat_id=chat_id, reply_to_message_id=message_id or None, buttons=[row])
        prompt_id = int(getattr(ref, "message_id", 0) or 0)
        if prompt_id:
            # Replies to the prompt keep working (also for prompts sent before this change).
            self._storage.set_state(f"{REPLY_PREFIX}{chat_id}:{prompt_id}",
                                    f"{vacancy.source}\t{vacancy.external_id}\t{int(message_id or 0)}")
        with _COLLECT_LOCK:
            self._save_collect(chat_id, {
                "source": vacancy.source, "external_id": vacancy.external_id, "user_id": None,
                "session": uuid.uuid4().hex, "parts": [], "updated": self._clock(), "seq": 0,
                "status": "awaiting", "prompt_id": prompt_id, "card_id": int(message_id or 0)})

    def _profile_menu(self, vacancy: CoverLetterVacancy, chat_id: str, message_id: int, page: int, text: str) -> None:
        profiles = load_resume_profiles(self._profiles_path)
        code = map_source_to_code(vacancy.source)
        size = 6
        pages = max(1, (len(profiles.profiles) + size - 1) // size)
        page = min(max(page, 0), pages - 1)
        rows = [[TelegramInlineButton(text=p.id, callback_data=_callback_data(
            COVER_LETTER_ACTION, code, vacancy.external_id, action_id="p" + profile_token(p.id)))]
            for p in profiles.profiles[page * size:(page + 1) * size]]
        nav = [TelegramInlineButton(text=label, callback_data=_callback_data(
            COVER_LETTER_ACTION, code, vacancy.external_id, action_id=f"m{index}"))
            for index, label in ((page - 1, "←"), (page + 1, "→")) if 0 <= index < pages]
        if nav:
            rows.append(nav)
        self._client.send_text_message(text, chat_id=chat_id, reply_to_message_id=message_id or None, buttons=rows)

    # -------------------------------------------------------- generation

    def _start_generation(self, vacancy: CoverLetterVacancy, state: dict, chat_id: str, message_id: int,
                          cleanup_ids: list[int] | None = None) -> bool:
        profiles = load_resume_profiles(self._profiles_path)
        chosen = state.get("profile")
        variant = chosen or (None if vacancy.profile_warning else vacancy.recommended_profile)
        profile = None
        if variant:
            profile, _path, _warning = resolve_configured_resume_variant(profiles, variant)
        if profile is None:
            name = (normalize_resume_variant_id(variant) or variant) if variant else None
            self._profile_menu(vacancy, chat_id, message_id, 0,
                               (f"Профиль резюме {name} не настроен. " if name else
                                "Рекомендация профиля требует ручного выбора. ")
                               + "Выберите профиль для сопроводительного письма.")
            return True
        key = (vacancy.source, vacancy.external_id)
        with _IN_FLIGHT_LOCK:
            if key in _IN_FLIGHT:
                return False
            _IN_FLIGHT.add(key)
        supplied = state.get("description")
        language = selected_language(vacancy, supplied, state.get("language"))
        profile_id = profile.id

        def job() -> None:
            try:
                self._generate_and_send(vacancy, supplied, profile_id, language, chat_id, message_id)
            finally:
                for cleanup_id in cleanup_ids or ():
                    self._delete(chat_id, cleanup_id, "input prompt/status message")
                self._mark_collection_done(chat_id, vacancy)
                with _IN_FLIGHT_LOCK:
                    _IN_FLIGHT.discard(key)

        self._run(job)
        return True

    def _mark_collection_done(self, chat_id: str, vacancy: CoverLetterVacancy) -> None:
        with _COLLECT_LOCK:
            collect = self._collect(chat_id)
            if collect and collect.get("status") == "generating" and (
                    collect.get("source"), collect.get("external_id")) == (vacancy.source, vacancy.external_id):
                collect["status"] = "done"
                collect["parts"] = [{"id": _part_id(p), "text": ""} for p in collect["parts"]]  # text is stored once
                self._save_collect(chat_id, collect)

    def _generate_and_send(self, vacancy: CoverLetterVacancy, supplied: str | None, profile_id: str, language: str,
                           chat_id: str, message_id: int) -> None:
        vacancy_text, completeness = build_vacancy_text(vacancy, supplied)
        incomplete = completeness != "FULL"
        analysis = vacancy.evaluation or _neutral_evaluation()
        try:
            result = self._generate(vacancy_text=vacancy_text, analysis=analysis, profile_id=profile_id,
                                    language=language, location=vacancy.location)
        except Exception as exc:  # noqa: BLE001 - never relay provider errors or secrets to Telegram
            kind, user_text = _generation_failure(exc)
            logger.warning("Cover letter generation failed for %s:%s: kind=%s error=%s%s", vacancy.source,
                           vacancy.external_id, kind, type(exc).__name__,
                           f" rule={str(exc)[:200]}" if kind == "validation" else "")
            self._client.send_text_message(
                user_text, chat_id=chat_id, reply_to_message_id=message_id or None,
                buttons=self._buttons(vacancy, regenerate=True, language=language, incomplete=incomplete))
            return
        header = [f"✉️ Сопроводительное письмо — {html.escape(vacancy.title)}"
                  + (f" ({html.escape(vacancy.company)})" if vacancy.company else ""),
                  f"Профиль: {html.escape(profile_id)} · Язык: {html.escape(result.language.upper())}"]
        if incomplete:
            header.append(html.escape(MISSING_DESCRIPTION_NOTICE))
        elif supplied:
            header.append("Использовано вставленное описание вакансии.")
        text = "\n".join(header) + f"\n\n<pre>{html.escape(result.cover_letter)}</pre>"
        letter_id = None
        save = getattr(self._storage, "save_standalone_cover_letter", None)
        if callable(save):
            try:
                letter_id = save(source=vacancy.source, external_id=vacancy.external_id, title=vacancy.title,
                                 company=vacancy.company, profile_id=profile_id, language=result.language,
                                 cover_letter=result.cover_letter)
            except Exception:  # noqa: BLE001 - the copyable letter is still delivered, without file buttons
                logger.warning("Cover letter for %s:%s not stored; file export unavailable", vacancy.source,
                               vacancy.external_id)
        self._client.send_text_message(
            text, chat_id=chat_id, reply_to_message_id=message_id or None, parse_mode="HTML",
            buttons=self._buttons(vacancy, regenerate=True, language=result.language, incomplete=incomplete,
                                  replace=bool(supplied), letter_id=letter_id))

    def _export(self, source: str, external_id: str, letter_id: int, kind: str, chat_id: str,
                message_id: int) -> str:
        """Send the stored letter version as a PDF/DOCX document; returns the callback answer text."""
        import tempfile
        from datetime import datetime, timezone

        from app.cover_letter_documents import (
            CoverLetterExportError,
            StoredCoverLetter,
            cover_letter_filename,
            render_cover_letter_docx_bytes,
            render_cover_letter_pdf_bytes,
        )

        row = self._storage.get_standalone_cover_letter(letter_id)
        if row is None or (row["source"], row["external_id"]) != (source, external_id):
            return "Это письмо больше недоступно. Сгенерируйте письмо заново."
        try:
            created = datetime.fromisoformat(row["created_at"])
        except (TypeError, ValueError):
            created = datetime.now(timezone.utc)
        name = (self._candidate_name() or "").strip() or None
        letter = StoredCoverLetter(text=row["cover_letter"], language=row["language"], title=row["title"] or "",
                                   company=row["company"], created_at=created, candidate_name=name)
        try:
            data = (render_cover_letter_pdf_bytes(letter, font_path=self._pdf_font_path) if kind == "pdf"
                    else render_cover_letter_docx_bytes(letter))
        except CoverLetterExportError:
            return "PDF сейчас недоступен (не настроен шрифт). Используйте DOCX."
        filename = cover_letter_filename(name, row["company"], kind)
        content_type = ("application/pdf" if kind == "pdf" else
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        with tempfile.TemporaryDirectory(prefix="cover-letter-") as directory:
            path = Path(directory) / filename
            path.write_bytes(data)
            self._client.send_document(file_path=str(path), caption=f"{kind.upper()}: {row['title'] or ''}"[:1000],
                                       content_type=content_type, chat_id=chat_id,
                                       reply_to_message_id=message_id or None)
        return f"{kind.upper()} отправлен"


_VALIDATION_REASONS_RU = (
    ("gendered past-tense", "грамматический род глаголов в русском тексте"),
    ("verb forms", "грамматический род глаголов в русском тексте"),
    ("seven-years wording", "формулировка опыта работы"),
    ("exceeds", "длина письма"),
    ("technolog", "упоминание технологий, не подтверждённых профилем или вакансией"),
    ("language must be", "язык письма"),
    ("used resume", "выбранный профиль резюме"),
)


def _generation_failure(exc: Exception) -> tuple[str, str]:
    """Classify a generation failure and return (kind, actionable Russian user text)."""
    from app.llm_client import CoverLetterValidationError, LLMRequestError, LLMResponseError

    if isinstance(exc, CoverLetterValidationError):
        lower = str(exc).lower()
        reason = next((text for marker, text in _VALIDATION_REASONS_RU if marker in lower), "правила проверки фактов и стиля")
        return "validation", (
            "Письмо не прошло проверку после двух попыток модели (причина: " + reason + "). "
            "Повторная генерация с теми же данными, скорее всего, даст тот же результат: "
            "попробуйте другой язык или профиль либо замените описание вакансии."
        )
    if isinstance(exc, LLMRequestError):
        return "provider", "Сервис генерации сейчас недоступен. Попробуйте ещё раз через минуту."
    if isinstance(exc, LLMResponseError):
        return "parse", "Модель вернула ответ в неверном формате. Можно попробовать ещё раз."
    return "internal", "Не удалось сгенерировать сопроводительное письмо из-за внутренней ошибки. Попробуйте позже."


def _neutral_evaluation() -> VacancyEvaluation:
    from app.models import Decision, RecommendedCoverTemplate, RecommendedResume
    return VacancyEvaluation(decision=Decision.POTENTIAL_MATCH, summary="No stored analysis for this vacancy.",
                             recommended_resume=RecommendedResume.JAVA,
                             recommended_cover_template=RecommendedCoverTemplate.GENERIC)
