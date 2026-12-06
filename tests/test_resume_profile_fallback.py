"""Only registered resume profiles are recommended; missing regional variants use the closest one."""
from __future__ import annotations

from types import SimpleNamespace

import app.cli as cli
from app.models import VacancyEvaluation
from app.resume_policy import ResumePolicyInput, closest_profile, decide_resume_variant
from app.resume_profiles import is_missing_profile_warning, resolve_recommended_profile
from tests.test_resume_registry_markets import registry
from tests.test_standalone_cover_letter import Env

RU_AI = ResumePolicyInput(title="LLM Engineer", application_language="ru",
                          responsibilities=["Интеграция LLM в продукт", "Build LLM integrations"])


def test_russian_ai_vacancy_recommends_the_registered_ai_profile(tmp_path):
    profiles = registry(tmp_path, omit=["ai_backend_ru"])
    decision = decide_resume_variant(RU_AI, profiles=profiles.profiles)
    assert decision.variant.value == "ai_backend" and decision.profile_warning is None
    assert profiles.get(decision.variant.value) is not None  # registered


def test_exact_registered_variants_are_unchanged(tmp_path):
    profiles = registry(tmp_path)
    assert decide_resume_variant(RU_AI, profiles=profiles.profiles).variant.value == "ai_backend_ru"
    java_ru = decide_resume_variant(ResumePolicyInput(title="Java-разработчик", application_language="ru"),
                                    profiles=profiles.profiles)
    assert java_ru.variant.value == "java_backend_ru" and java_ru.profile_note is None
    nz_ai = decide_resume_variant(ResumePolicyInput(title="AI Engineer", location="Auckland, New Zealand",
                                                    responsibilities=["Build LLM integrations"]), profiles=profiles.profiles)
    assert nz_ai.variant.value == "ai_backend_nz"


def test_closest_profile_order(tmp_path):
    profiles = registry(tmp_path, omit=["ai_backend_ru", "ai_backend", "ai_backend_nz"]).profiles
    assert closest_profile(profiles, "ai", "ru").id == "java_backend_ru"  # no AI resume: same market's Java resume
    only_intl = registry(tmp_path / "b", omit=["ai_backend_ru"]).profiles
    assert closest_profile(only_intl, "ai", "ru").id == "ai_backend"  # specialization before region
    assert closest_profile(only_intl, "ai", "ru", preferred_language="ru").id == "ai_backend"


def test_stored_recommendations_resolve_and_unknown_ids_stay_manual(tmp_path):
    profiles = registry(tmp_path, omit=["ai_backend_ru"])
    assert resolve_recommended_profile(profiles, "ai_backend_ru")[0] == "ai_backend"
    assert resolve_recommended_profile(profiles, "java_backend_ru") == ("java_backend_ru", None)
    assert resolve_recommended_profile(profiles, "ghost_profile") == (None, None)  # never guessed
    assert is_missing_profile_warning("Recommended ai/ru/ru resume is not configured; select a profile manually.")
    assert not is_missing_profile_warning("Multiple ai/ru/ru profiles are configured; select a profile manually.")


def test_card_evaluation_uses_a_registered_profile_without_the_stale_warning(tmp_path, monkeypatch):
    profiles = registry(tmp_path, omit=["ai_backend_ru"])
    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(resume_profiles_path=tmp_path / "profiles.yaml",
                                                                 candidate_preferred_language="en"))
    monkeypatch.setattr(cli, "_load_configured_resume_profiles", lambda settings: profiles)
    stored = VacancyEvaluation(decision="POTENTIAL_MATCH", summary="s", recommended_resume="java_ai",
                               recommended_cover_template="generic", resume_variant="ai_backend_ru",
                               resume_selection_warning="Recommended ai/ru/ru resume is not configured; select a profile manually.")
    shown = cli._resolved_resume_evaluation(stored)  # noqa: SLF001
    assert shown.resume_variant == "ai_backend" and shown.resume_selection_warning is None
    ambiguous = stored.model_copy(update={"resume_variant": "java_backend_ru",
                                          "resume_selection_warning": "Multiple java/ru/ru profiles are configured; select a profile manually."})
    assert cli._resolved_resume_evaluation(ambiguous).resume_selection_warning.startswith("Multiple")  # noqa: SLF001


def test_cover_letter_for_a_russian_llm_vacancy_needs_no_manual_choice(tmp_path, monkeypatch):
    import yaml

    env = Env(tmp_path, monkeypatch)
    config = tmp_path / "profiles.yaml"  # the Env registry without the Russian AI resume
    payload = yaml.safe_load(config.read_text())
    payload["profiles"] = [p for p in payload["profiles"] if p["id"] != "ai_backend_ru"]
    config.write_text(yaml.safe_dump(payload))
    description = ("Ищем LLM-инженера для интеграции языковых моделей в продукт. Требования: Python, API, "
                   "опыт интеграции LLM.")
    env.vacancy("hh-email", "llm-1", title="LLM Engineer", company="Пример", completeness="FULL",
                variant="ai_backend_ru",
                warning="Recommended ai/ru/ru resume is not configured; select a profile manually.",
                analysis_text=f"Title: LLM Engineer\nDescription:\n{description}\n")
    env.click("hh-email", "llm-1")
    (call,) = env.calls
    assert call["profile_id"] == "ai_backend" and call["language"] == "ru"  # Russian letter, international AI resume
    assert not any("ручного выбора" in text or "Выберите профиль" in text for text, _ in env.client.messages)
