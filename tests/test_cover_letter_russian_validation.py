"""Incident 2026-12-02: Russian standalone cover letters rejected for neutral grammatical gender (LLM mocked)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import respx

from app.llm_client import CoverLetterValidationError, LLMClient, LLMRequestError, LLMResponseError
from app.telegram.cover_letter_actions import _generation_failure
from tests.test_llm_client import _SHORT_VALID_EN_SUMMARY, _chat_response, _evaluation

URL = "https://llm.local/chat/completions"
PROFILE = Path("profiles/candidate_profile.md").read_text(encoding="utf-8")  # public tracked profile
VACANCY = ("Title: Java-разработчик\nCompany: Синтетическая компания\nDescription:\n"
           "Разработка backend-сервисов на Java и Spring Boot, интеграции, PostgreSQL.\n"
           "Content completeness: FULL")
RU_PAST_MASC = ("Здравствуйте! Я Java Backend Engineer, у меня около семи лет опыта коммерческой разработки. "
                "Я разрабатывал backend-сервисы на Java и Spring Boot и работал с интеграциями. "
                "Мой опыт соответствует вакансии Java-разработчик.")
RU_PAST_FEM = RU_PAST_MASC.replace("разрабатывал", "разрабатывала").replace("работал ", "работала ")
RU_NUMERIC_YEARS = ("Здравствуйте! Я Java Backend Engineer с опытом около 7 лет. Создаю backend-сервисы на Java "
                    "и Spring Boot. Мой опыт соответствует вакансии Java-разработчик.")
RU_NEUTRAL = ("Здравствуйте! Я Java Backend Engineer, у меня около семи лет опыта коммерческой backend-разработки. "
              "Мой основной стек — Java и Spring Boot, опыт включает production-сервисы и интеграции. "
              "Мой опыт соответствует вакансии Java-разработчик.")


def _letter(text: str, language: str = "ru", resume: str = "java_backend_ru"):
    return _chat_response(json.dumps({"language": language, "cover_letter": text, "used_resume": resume},
                                     ensure_ascii=False))


def _generate(route_responses, *, gender="neutral", language="ru", resume="java_backend_ru", vacancy=VACANCY):
    route = respx.post(URL).mock(side_effect=route_responses)
    client = LLMClient(api_url="https://llm.local", api_key="secret", model="test-model")
    try:
        result = client.create_cover_letter(
            prompt=Path("prompts/create_cover_letter.md").read_text(encoding="utf-8"),
            candidate_profile=PROFILE, vacancy_text=vacancy, analysis=_evaluation(), recommended_resume=resume,
            preferred_language="en", grammatical_gender=gender, required_language=language)
        return result, route, None
    except Exception as exc:  # noqa: BLE001
        return None, route, exc


def _user_content(call) -> str:
    return json.loads(call.request.content)["messages"][1]["content"]


def _user_payload(call) -> dict:
    # The client sends "Vacancy text:\n<json payload>\n" (plus retry guidance on attempt 2).
    content = _user_content(call).removeprefix("Vacancy text:\n")
    return json.loads(content.split("\n\nPrevious draft failed validation:")[0])


# --- Reproduction of the incident ------------------------------------------------

@respx.mock
def test_incident_reproduction_gendered_russian_letters_fail_twice_for_neutral_profile(caplog):
    caplog.set_level(logging.WARNING)
    result, route, exc = _generate([_letter(RU_PAST_MASC), _letter(RU_PAST_FEM)])
    assert result is None and isinstance(exc, CoverLetterValidationError)
    assert "Neutral profile must avoid gendered past-tense verbs" in str(exc)
    assert route.call_count == 2  # one automatic retry, exactly as in production
    # Internal logs now name the failure kind and rule, never the letter text.
    assert caplog.text.count("kind=validation rule=Neutral profile must avoid gendered past-tense verbs") == 2
    assert "разрабатывал" not in caplog.text and "Здравствуйте" not in caplog.text


# --- Fix: the model is told the constraint and gets actionable retry guidance -----

@respx.mock
def test_payload_carries_grammatical_gender_and_prompt_explains_russian_rules():
    _, route, _ = _generate([_letter(RU_NEUTRAL)])
    payload = _user_payload(route.calls[0])
    assert payload["grammatical_gender"] == "neutral" and payload["required_language"] == "ru"
    system = json.loads(route.calls[0].request.content)["messages"][0]["content"]
    assert '"grammatical_gender"' in system and "no first-person past-tense verbs at all" in system
    assert "«около семи лет»" in system


@respx.mock
def test_russian_regeneration_after_gender_rejection_succeeds_with_actionable_hint():
    result, route, exc = _generate([_letter(RU_PAST_MASC), _letter(RU_NEUTRAL)])
    assert exc is None and result.language == "ru" and result.cover_letter.startswith("Здравствуйте!")
    assert route.call_count == 2
    retry = _user_content(route.calls[1])
    assert "Previous draft failed validation: Neutral profile must avoid gendered past-tense verbs" in retry
    assert "use no first-person past-tense verbs at all" in retry and "«У меня около семи лет опыта…»" in retry


@respx.mock
def test_numeric_years_rejection_gets_exact_wording_hint():
    result, route, exc = _generate([_letter(RU_NUMERIC_YEARS), _letter(RU_NEUTRAL)])
    assert exc is None and route.call_count == 2
    assert "«около семи лет» in Russian; no digits" in _user_content(route.calls[1])


@respx.mock
@pytest.mark.parametrize("gender,good,bad,hint", [
    ("female", RU_PAST_FEM, RU_PAST_MASC, "feminine (работала, разрабатывала)"),
    ("male", RU_PAST_MASC, RU_PAST_FEM, "masculine (работал, разрабатывал)"),
])
def test_explicit_gender_keeps_strict_validation_and_specific_hint(gender, good, bad, hint):
    result, route, exc = _generate([_letter(good)], gender=gender)
    assert exc is None and route.call_count == 1
    respx.reset()
    result, route, exc = _generate([_letter(bad), _letter(good)], gender=gender)
    assert exc is None and route.call_count == 2 and hint in _user_content(route.calls[1])


@respx.mock
def test_validation_is_not_weakened_for_neutral_profile():
    # A gendered letter still fails; fabricated technology still fails.
    _, _, exc = _generate([_letter(RU_PAST_FEM), _letter(RU_PAST_FEM)])
    assert isinstance(exc, CoverLetterValidationError)
    respx.reset()
    redis = RU_NEUTRAL.replace("Java и Spring Boot", "Java и Redis")
    _, _, exc = _generate([_letter(redis), _letter(redis)])
    assert isinstance(exc, CoverLetterValidationError) and "Redis" in str(exc)


# --- No regression: English and ATS/Prepare -------------------------------------

@respx.mock
def test_english_standalone_generation_unchanged():
    result, route, exc = _generate([_letter(_SHORT_VALID_EN_SUMMARY, language="en", resume="java_backend")],
                                   language="en", resume="java_backend",
                                   vacancy="Title: Senior Java Developer\nContent completeness: MINIMAL")
    assert exc is None and result.language == "en" and route.call_count == 1
    payload = _user_payload(route.calls[0])
    assert payload["required_language"] == "en" and payload["grammatical_gender"] == "neutral"


@respx.mock
def test_ats_prepare_path_without_required_language_unchanged():
    route = respx.post(URL).mock(side_effect=[_letter(_SHORT_VALID_EN_SUMMARY, language="en", resume="java")])
    client = LLMClient(api_url="https://llm.local", api_key="secret", model="test-model")
    result = client.create_cover_letter(prompt="PROMPT", candidate_profile=PROFILE,
                                        vacancy_text="Senior Java Developer at Synthetic", analysis=_evaluation(),
                                        recommended_resume="java")
    assert result.language == "en" and route.call_count == 1
    payload = _user_payload(route.calls[0])
    assert "required_language" not in payload and payload["recommended_resume"] == "java"


# --- User-facing error mapping ---------------------------------------------------

def test_validation_failure_message_is_actionable_not_retry():
    kind, text = _generation_failure(CoverLetterValidationError("Neutral profile must avoid gendered past-tense verbs."))
    assert kind == "validation" and "грамматический род" in text
    assert "скорее всего, даст тот же результат" in text and "Попробуйте ещё раз" not in text


@pytest.mark.parametrize("exc,kind,fragment", [
    (LLMRequestError("HTTP 503 secret-token"), "provider", "недоступен"),
    (LLMResponseError("invalid twice"), "parse", "неверном формате"),
    (RuntimeError("secret-token"), "internal", "внутренней ошибки"),
])
def test_provider_parse_and_internal_failures_are_distinguished(exc, kind, fragment):
    got_kind, text = _generation_failure(exc)
    assert got_kind == kind and fragment in text and "secret-token" not in text
