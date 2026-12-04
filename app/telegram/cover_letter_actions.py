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
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.models import VacancyEvaluation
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
COLLECT_WINDOW_SECONDS = 600  # follow-up parts of a split paste are appended within this window
MISSING_DESCRIPTION_NOTICE = (
    "⚠️ Полное описание вакансии недоступно: письмо составлено только по названию, компании и городу. "
    "Требования работодателя не учтены."
)
_IN_FLIGHT: set[tuple[str, str]] = set()
_IN_FLIGHT_LOCK = threading.Lock()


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
    """Russian for HH and Russian-language descriptions, English for English ones."""
    if supplied and supplied.strip():
        return detect_language(supplied)
    if vacancy.description.strip():
        return detect_language(vacancy.description)
    if vacancy.source == "hh-email":
        return "ru"  # HH applications are Russian-language by default
    return detect_language(" ".join(filter(None, [vacancy.title, vacancy.company])))


def _thread_runner(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="cover-letter", daemon=True).start()


class CoverLetterHandler:
    """Caller authorizes the chat and sender before invoking this handler."""

    def __init__(self, *, client, storage, profiles_path: Path,
                 load_vacancy: Callable[[str, str], CoverLetterVacancy | None],
                 generate: Callable[..., object], run: Callable[[Callable[[], None]], None] = _thread_runner,
                 clock: Callable[[], float] | None = None,
                 candidate_name: Callable[[], str | None] = lambda: None, pdf_font_path: Path | None = None):
        self._clock = clock or (lambda: time.time())
        self._client = client
        self._storage = storage
        self._profiles_path = profiles_path
        self._load_vacancy = load_vacancy
        self._generate = generate
        self._run = run
        self._candidate_name = candidate_name
        self._pdf_font_path = pdf_font_path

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
        return data if isinstance(data, dict) and data.get("parts") else None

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
            pending = collect if collect and (collect.get("source"), collect.get("external_id")) == (
                source, external_id) else None
            if op == "x":
                if pending:
                    self._save_collect(chat_id, None)
                answer("Ввод описания отменён" if pending else "Нет незавершённого ввода")
                return
            if op == "go" and pending:
                text = "\n".join(pending["parts"]).strip()
                if len(text) < MIN_DESCRIPTION_CHARS:
                    answer("Описание слишком короткое")
                    return
                # A new description replaces the previous one only when the user confirms.
                state["description"] = text[:MAX_DESCRIPTION_CHARS]
                self._save_state(source, external_id, state)
                self._save_collect(chat_id, None)
            if op == "ask":
                self._ask_for_description(vacancy, chat_id, message_id)
                answer("Вставьте описание ответом на сообщение")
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
                self._offer_options(vacancy, chat_id, message_id)
                answer("Описание вакансии неполное")
                return
            if self._start_generation(vacancy, state, chat_id, message_id):
                answer("Генерирую сопроводительное письмо…")
            else:
                answer("Письмо уже генерируется")
        except ResumeProfilesLoadError:
            answer("Не удалось загрузить конфигурацию профилей резюме. Проверьте RESUME_PROFILES_PATH.")
        except (ValueError, TypeError, KeyError, OSError, TelegramRequestError):
            answer("Не удалось подготовить сопроводительное письмо. Повторите действие.")

    def handle_reply(self, *, chat_id: str, reply_to_message_id: int, message_id: int, text: str) -> bool:
        """Start collecting a description for the vacancy whose prompt this replies to.

        Telegram splits pastes over 4096 characters into several messages and only
        the first is a reply; the rest are appended by ``handle_text`` within the
        collection window. Nothing is generated until the user presses Generate.
        """
        target = self._storage.get_state(f"{REPLY_PREFIX}{chat_id}:{reply_to_message_id}")
        if not target or "\t" not in target:
            return False
        source, external_id = target.split("\t", 1)
        vacancy = self._load_vacancy(source, external_id)
        if vacancy is None:
            self._client.send_text_message("Данные вакансии недоступны.", chat_id=chat_id,
                                           reply_to_message_id=message_id)
            return True
        part = (text or "").strip()
        self._save_collect(chat_id, {"source": source, "external_id": external_id, "parts": [part],
                                     "updated": self._clock()})
        code = map_source_to_code(source)

        def button(label: str, op: str) -> TelegramInlineButton:
            return TelegramInlineButton(text=label, callback_data=_callback_data(
                COVER_LETTER_ACTION, code, external_id, action_id=op))

        self._client.send_text_message(
            f"Описание для «{vacancy.title}» получено ({len(part)} символов). Если Telegram разбил текст на "
            "несколько сообщений, остальные части будут добавлены автоматически. Затем нажмите «Сгенерировать».",
            chat_id=chat_id, reply_to_message_id=message_id,
            buttons=[[button("✉️ Сгенерировать", "go"), button("✖️ Отмена", "x")]])
        return True

    def handle_text(self, *, chat_id: str, message_id: int, text: str) -> bool:
        """Append a follow-up part of a split paste to the open collection, if any."""
        collect = self._collect(chat_id)
        if collect is None or self._clock() - float(collect.get("updated") or 0) > COLLECT_WINDOW_SECONDS:
            return False
        part = (text or "").strip()
        if not part:
            return False
        collect["parts"].append(part)
        collect["updated"] = self._clock()
        self._save_collect(chat_id, collect)
        total = len("\n".join(collect["parts"]))
        note = "" if total <= MAX_DESCRIPTION_CHARS else f" Будут использованы первые {MAX_DESCRIPTION_CHARS} символов."
        self._client.send_text_message(f"Добавлена часть {len(collect['parts'])}: всего {total} символов.{note}",
                                       chat_id=chat_id, reply_to_message_id=message_id)
        return True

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

    def _ask_for_description(self, vacancy: CoverLetterVacancy, chat_id: str, message_id: int) -> None:
        ref = self._client.send_text_message(
            f"Ответьте на это сообщение полным текстом вакансии «{vacancy.title}»"
            + (f" ({vacancy.company})" if vacancy.company else "")
            + ". Длинный текст можно отправить несколькими сообщениями подряд; новое описание заменит прежнее "
            "после нажатия «Сгенерировать».",
            chat_id=chat_id, reply_to_message_id=message_id or None, force_reply=True)
        prompt_id = int(getattr(ref, "message_id", 0) or 0)
        if prompt_id:
            self._storage.set_state(f"{REPLY_PREFIX}{chat_id}:{prompt_id}", f"{vacancy.source}\t{vacancy.external_id}")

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

    def _start_generation(self, vacancy: CoverLetterVacancy, state: dict, chat_id: str, message_id: int) -> bool:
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
        language = state.get("language") or default_language(vacancy, supplied)
        profile_id = profile.id

        def job() -> None:
            try:
                self._generate_and_send(vacancy, supplied, profile_id, language, chat_id, message_id)
            finally:
                with _IN_FLIGHT_LOCK:
                    _IN_FLIGHT.discard(key)

        self._run(job)
        return True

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
