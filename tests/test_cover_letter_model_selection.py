"""Standalone cover letter model selection and request settings (LLM mocked, synthetic data only)."""
from __future__ import annotations

import json
import logging

import httpx
import pytest
import respx

from app.application.cover_letter_generation import standalone_profile_text
from app.config import Settings
from app.llm_client import CoverLetterValidationError, LLMClient, standalone_letter_request_options
from tests.test_standalone_letter_quality import (
    BANK_LETTER_RU,
    BANK_VACANCY,
    EN_LETTER,
    PROFILE,
    PROMPT,
    URL,
    _evaluation,
    _generate,
    _letter,
    _request,
)


def _create(model: str, responses):
    route = respx.post(URL).mock(side_effect=responses)
    client = LLMClient(api_url="https://llm.local", api_key="secret", model=model)
    result = client.create_cover_letter(prompt=PROMPT, candidate_profile=PROFILE, vacancy_text=BANK_VACANCY,
                                        analysis=_evaluation(), recommended_resume="java_backend_ru",
                                        preferred_language="en", grammatical_gender="female",
                                        required_language="ru", standalone=_context())
    return result, route


def _context():
    from tests.test_standalone_letter_quality import CONTEXT
    return CONTEXT


@respx.mock
def test_claude_letters_use_low_reasoning_strict_schema_and_no_temperature():
    result, route = _create("anthropic/claude-sonnet-5.5", [_letter(BANK_LETTER_RU)])
    body = _request(route.calls[0])
    assert result.language == "ru" and route.call_count == 1
    assert body["model"] == "anthropic/claude-sonnet-5.5" and body["max_tokens"] == 2048
    assert "temperature" not in body
    assert body["reasoning"] == {"effort": "low"}
    assert body["provider"] == {"require_parameters": True}  # only providers enforcing the schema; same model
    schema = body["response_format"]["json_schema"]
    assert body["response_format"]["type"] == "json_schema" and schema["strict"] is True
    assert set(schema["schema"]["required"]) == {"language", "cover_letter", "used_resume"}
    assert "models" not in body and "route" not in body  # no model fallback


@respx.mock
def test_other_models_keep_the_previous_letter_settings():
    _, route = _create("openai/gpt-4.1-mini", [_letter(BANK_LETTER_RU)])
    body = _request(route.calls[0])
    assert body["temperature"] == 0.3 and body["max_tokens"] == 1100
    assert body["response_format"] == {"type": "json_object"}
    assert "reasoning" not in body and "provider" not in body


@respx.mock
def test_claude_retry_is_bounded_and_keeps_the_same_model():
    masculine = BANK_LETTER_RU.replace("Работала", "Работал").replace("исполняла", "исполнял")
    with pytest.raises(CoverLetterValidationError):
        _create("anthropic/claude-sonnet-5.5", [_letter(masculine), _letter(masculine), _letter(masculine)])
    route = respx.routes[0]
    assert route.call_count == 2
    assert {_request(call)["model"] for call in route.calls} == {"anthropic/claude-sonnet-5.5"}


def test_vacancy_analysis_requests_are_unchanged():
    assert standalone_letter_request_options("anthropic/claude-sonnet-5.5").max_tokens == 2048
    with respx.mock:
        route = respx.post(URL).mock(return_value=httpx.Response(200, json={
            "choices": [{"message": {"content": "{}"}}]}))
        client = LLMClient(api_url="https://llm.local", api_key="secret", model="anthropic/claude-sonnet-5.5")
        client.select_resume_profile(prompt="p")
        body = _request(route.calls[0])
    assert body["temperature"] == 0.0 and body["response_format"] == {"type": "json_object"}
    assert "reasoning" not in body and "provider" not in body


@pytest.mark.parametrize("value,expected", [(None, "base-model"), ("", "base-model"), ("  ", "base-model"),
                                            ("anthropic/claude-sonnet-5.5", "anthropic/claude-sonnet-5.5")])
def test_cover_letter_model_falls_back_to_llm_model(monkeypatch, value, expected):
    monkeypatch.delenv("COVER_LETTER_LLM_MODEL", raising=False)
    if value is not None:
        monkeypatch.setenv("COVER_LETTER_LLM_MODEL", value)
    settings = Settings(_env_file=None, llm_api_url="https://llm.invalid", llm_api_key="synthetic",
                        llm_model="base-model")
    assert settings.standalone_cover_letter_model == expected
    assert settings.llm_model == "base-model"


def test_standalone_generation_uses_the_cover_letter_model(monkeypatch):
    import app.application.cover_letter_generation as generation
    import app.cli as cli

    monkeypatch.setenv("COVER_LETTER_LLM_MODEL", "anthropic/claude-sonnet-5.5")
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-4.1-mini")
    monkeypatch.setenv("LLM_API_URL", "https://llm.invalid")
    monkeypatch.setenv("LLM_API_KEY", "synthetic")
    seen = {}

    def fake_generate(**kwargs):
        seen["model"] = kwargs["llm_client"].model
        seen["profile"] = kwargs["candidate_profile"]
        return "ok"

    monkeypatch.setattr(generation, "generate_cover_letter_text", fake_generate)
    monkeypatch.setattr("app.candidate_facts.load_candidate_facts", lambda: None)
    assert cli._generate_standalone_cover_letter(vacancy_text=BANK_VACANCY, analysis=_evaluation(),
                                                 profile_id="java_backend_ru", language="ru",
                                                 location=None) == "ok"
    assert seen["model"] == "anthropic/claude-sonnet-5.5"
    assert "## Cover letter style" not in seen["profile"]


def test_profile_letter_style_section_is_removed_for_standalone_letters():
    profile = ("# Profile\n\nName: X\n\n## Cover letter style\n\nKeep cover letters short.\n\n### HeadHunter\n"
               "Usually start with a greeting.\n\n## Skills\n\nJava\n")
    cleaned = standalone_profile_text(profile)
    assert "Keep cover letters short" not in cleaned and "greeting" not in cleaned
    assert "## Skills\n\nJava" in cleaned and "Name: X" in cleaned
    assert standalone_profile_text("## Skills\nJava\n") == "## Skills\nJava\n"


@respx.mock
def test_natural_english_closing_is_not_a_prompt_leak():
    text = EN_LETTER.replace("I would welcome", "I would be glad to discuss how my experience fits the role. "
                                               "I would welcome")
    result, route, exc = _generate([_letter(text, "en", "java_backend")], language="en", resume="java_backend")
    assert exc is None and route.call_count == 1, exc


@respx.mock
@pytest.mark.parametrize("sentence,ok", [
    ("Буду рада обсудить работу в ClickHouse.", True),  # employer name, not a technology claim
    ("У меня есть опыт работы с ClickHouse.", False),
])
def test_employer_name_is_not_treated_as_a_technology_claim(sentence, ok):
    vacancy = BANK_VACANCY.replace("Company: Синтетический банк", "Company: ClickHouse")
    text = BANK_LETTER_RU.replace("Мне близки", f"{sentence} Мне близки")
    responses = [_letter(text)] * (1 if ok else 2)
    _, _, exc = _generate(responses, vacancy=vacancy)
    assert (exc is None) is ok, exc


@respx.mock
def test_reasoning_tokens_cost_and_finish_reason_are_logged(caplog):
    body = {"choices": [{"message": {"content": json.dumps({"language": "ru", "cover_letter": BANK_LETTER_RU,
                                                            "used_resume": "java_backend_ru"},
                                                           ensure_ascii=False)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150, "cost": 0.0123,
                      "completion_tokens_details": {"reasoning_tokens": 0}}}
    with caplog.at_level(logging.INFO, logger="app.llm_client"):
        _create("anthropic/claude-sonnet-5.5", [httpx.Response(200, json=body)])
    end = [r.getMessage() for r in caplog.records if r.getMessage().startswith("END cover_letter")]
    assert end and "reasoning_tokens=0" in end[0] and "cost=0.0123" in end[0] and "finish_reason=stop" in end[0]


def test_calendar_years_are_not_experience_durations():
    from app.llm_client import experience_claims

    assert experience_claims("С августа 2022 года больше года исполняла обязанности") == []
    assert [c[:2] for c in experience_claims("более 8 лет, 2.5 years, 8+ years")] == [("more", 8), ("exact", 8)]


@respx.mock
def test_calendar_year_next_to_acting_lead_is_accepted():
    sentence = "С августа 2022 года больше года исполняла обязанности технического лидера в команде."
    text = BANK_LETTER_RU.replace("Мне близки", f"{sentence} Мне близки")
    _, route, exc = _generate([_letter(text)])
    assert exc is None and route.call_count == 1, exc


@respx.mock
def test_missing_skill_disclaimer_is_rejected_with_a_precise_rewrite_hint():
    text = BANK_LETTER_RU.replace("Мне близки", "С RAG и дообучением моделей я не работала. Мне близки")
    _, route, exc = _generate([_letter(text), _letter(text)])
    assert isinstance(exc, CoverLetterValidationError) and "skill the candidate lacks" in str(exc)
    retry = _request(route.calls[1])["messages"][1]["content"]
    assert "Delete the whole statement about skills" in retry
    respx.reset()
    claim = BANK_LETTER_RU.replace("Мне близки", "Я строила RAG-поиск. Мне близки")
    _, _, exc = _generate([_letter(claim), _letter(claim)])
    assert isinstance(exc, CoverLetterValidationError) and "not verified" in str(exc)
