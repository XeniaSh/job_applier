"""Read-only vacancy/profile resolution; no prepare, browser, LLM or lifecycle writes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.models import VacancyEvaluation
from app.resume_policy import normalize_resume_variant_id
from app.resume_profiles import load_resume_profiles, resolve_configured_resume_variant, ResumeProfilesLoadError
from app.telegram.client import (
    TelegramRequestError, TelegramInlineButton, _callback_data, map_source_to_code,
)


def profile_token(profile_id: str) -> str:
    return hashlib.blake2s(profile_id.encode(), digest_size=4).hexdigest()


def profile_buttons(profiles, source: str, external_id: str, page: int = 0):
    code = map_source_to_code(source)
    size = 6
    pages = (len(profiles.profiles) + size - 1) // size
    if not 0 <= page < pages:
        raise ValueError("Invalid profile page")
    rows = [[TelegramInlineButton(text=p.id,
        callback_data=_callback_data("getcv", code, external_id, action_id=profile_token(p.id)))]
        for p in profiles.profiles[page * size:(page + 1) * size]]
    nav = []
    for index, label in ((page - 1, "←"), (page + 1, "→")):
        if 0 <= index < pages:
            nav.append(TelegramInlineButton(text=label,
                callback_data=_callback_data("cvmenu", code, external_id, action_id=str(index))))
    if nav:
        rows.append(nav)
    return rows


def handle_resume_retrieval(*, action: str, token: str | None, source: str, external_id: str,
                          chat_id: str, message_id: int, callback_id: str, client, storage,
                          profiles_path: Path, analysis_cache=None, preferred_language: str = "en") -> None:
    """Caller authorizes the chat AND sender before invoking this handler."""
    def answer(text):
        if callback_id:
            client.answer_callback_query(callback_id, text=text)

    def menu(profiles, text, page=0):
        client.send_text_message(text, chat_id=chat_id,
            reply_to_message_id=message_id if message_id > 0 else None,
            buttons=profile_buttons(profiles, source, external_id, page))

    try:
        # A callback is a reference to an already delivered identity, never a
        # file path, arbitrary cache identity or a new vacancy retrieval request.
        if storage.get_message_ref(source=source, external_id=external_id, chat_id=chat_id) is None:
            answer("Вакансия не найдена среди доставленных в этот чат.")
            return
        try:
            profiles = load_resume_profiles(profiles_path)
        except ResumeProfilesLoadError:
            answer("Не удалось загрузить конфигурацию профилей резюме. Проверьте RESUME_PROFILES_PATH.")
            return
        if action == "cvmenu":
            menu(profiles, "Выберите профиль резюме. Это не изменит рекомендацию или статус вакансии.", int(token or 0))
            answer("Профили резюме")
            return
        if token:
            matches = [p for p in profiles.profiles if profile_token(p.id) == token]
            if len(matches) != 1:
                answer("Профиль больше недоступен. Откройте Other profile заново.")
                return
            variant = matches[0].id
        else:
            variant = None
            selection_warning = None
            prep = storage.get_preparation(source, external_id)
            if prep is not None and prep.resume_name:
                variant = prep.resume_name
            if not variant:
                record = storage.get_prepare_cache(source, external_id)
                evaluation = None
                if record and record.get("evaluation_json"):
                    evaluation = VacancyEvaluation.model_validate_json(record["evaluation_json"])
                elif analysis_cache is not None:
                    cached = analysis_cache.get_by_identity(source, external_id)
                    evaluation = cached.evaluation if cached else None
                if evaluation is not None:
                    # Preserve existing canonical choices, including the old
                    # four-profile decisions. Never re-score/reclassify on click.
                    variant = evaluation.resume_variant or normalize_resume_variant_id(evaluation.recommended_resume.value)
                    selection_warning = evaluation.resume_selection_warning
            if variant:
                # A missing variant (e.g. ai_backend_ru) resolves to the closest registered profile, as on the card.
                from app.resume_profiles import is_missing_profile_warning, resolve_recommended_profile
                resolved, _note = resolve_recommended_profile(profiles, variant, preferred_language)
                if resolved is not None:
                    variant = resolved
                    if is_missing_profile_warning(selection_warning):
                        selection_warning = None
            if not variant or selection_warning:
                menu(profiles, "Рекомендация резюме требует ручного выбора; сохранённые данные не изменены.")
                answer("Выберите профиль вручную")
                return
        profile, path, warning = resolve_configured_resume_variant(profiles, variant)
        if path is None:
            # Never relay parser exceptions or local paths to Telegram.
            name = profile.id if profile else normalize_resume_variant_id(variant) or "recommended"
            menu(profiles, f"Резюме {name} не настроено или PDF отсутствует/невалиден. Выберите другой профиль вручную.")
            answer("Рекомендованный PDF недоступен")
            return
        client.send_document(file_path=str(path), caption=f"Резюме: {profile.id}",
            chat_id=chat_id, reply_to_message_id=message_id if message_id > 0 else None)
        answer("Резюме отправлено")
    except (ValueError, TypeError, KeyError, OSError, TelegramRequestError, json.JSONDecodeError):
        answer("Не удалось получить резюме. Проверьте конфигурацию и повторите действие.")
