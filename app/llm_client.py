import json
import logging
import re
from dataclasses import dataclass, field
from json import JSONDecodeError
from time import perf_counter
from typing import Any

import httpx
from pydantic import ValidationError

from app.models import CoverLetterResult, VacancyEvaluation, VacancyExtraction


class LLMRequestError(Exception):
    """Raised when an LLM API request fails."""


class LLMResponseError(Exception):
    """Raised when an LLM response is malformed or cannot be validated."""


class CoverLetterValidationError(Exception):
    """Raised when cover letter text violates deterministic rules."""


logger = logging.getLogger(__name__)


class LLMClient:
    def __init__(
        self,
        api_url: str,
        api_key: str,
        model: str,
        http_client: httpx.Client | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout or httpx.Timeout(
            connect=10.0,
            read=60.0,
            write=15.0,
            pool=10.0,
        )
        self._provided_client = http_client
        self._owned_client: httpx.Client | None = None
        self.last_timing_events: list[dict[str, Any]] = []

    @property
    def model(self) -> str:
        return self._model

    def close(self) -> None:
        if self._owned_client is not None:
            self._owned_client.close()
            self._owned_client = None

    def extract_vacancy(
        self,
        prompt: str,
        vacancy: str,
        *,
        operation: str = "analysis",
    ) -> VacancyExtraction:
        last_error: Exception | None = None

        for attempt in range(1, 3):
            try:
                raw_content = self._request_content(
                    prompt=prompt,
                    vacancy=vacancy,
                    operation=operation,
                )
                payload = json.loads(raw_content)
                return VacancyExtraction.model_validate(payload)

            except (
                JSONDecodeError,
                ValidationError,
                LLMResponseError,
            ) as exc:
                last_error = exc
                logger.warning(
                    "Invalid LLM response on attempt %d of 2: %s",
                    attempt,
                    type(exc).__name__,
                )

        raise LLMResponseError(
            "LLM returned an invalid response twice."
        ) from last_error

    def select_resume_profile(self, *, prompt: str) -> str:
        return self._request_content(
            prompt=prompt,
            vacancy="Select the best resume profile using the supplied job description.",
            temperature=0.0,
            max_tokens=250,
            operation="resume_selection",
        )

    def create_cover_letter(
        self,
        *,
        prompt: str,
        candidate_profile: str,
        vacancy_text: str,
        analysis: VacancyEvaluation,
        recommended_resume: str,
        preferred_language: str = "en",
        grammatical_gender: str = "neutral",
        operation: str = "cover_letter",
        required_language: str | None = None,
        standalone: "StandaloneLetterContext | None" = None,
    ) -> CoverLetterResult:
        """Prepare mode (default) keeps the short-summary rules; ``standalone`` enables tailored letters."""
        last_error: Exception | None = None
        payload_fields = {
            "candidate_profile": candidate_profile,
            "vacancy_text": vacancy_text,
            # Resume Selector is authoritative; omit the analyzer's compatibility
            # recommendation so the model receives exactly one resume profile ID.
            "analysis": analysis.model_dump(exclude={"recommended_resume"}),
            "recommended_resume": recommended_resume,
            # Russian first-person past tense is gendered and validated against
            # this value; the model must know it to write a compliant letter.
            "grammatical_gender": grammatical_gender,
        }
        if required_language in {"ru", "en"}:
            # Explicit user choice (standalone cover letters); absent for Prepare.
            payload_fields["required_language"] = required_language
        if standalone is not None and standalone.facts_payload is not None:
            payload_fields["career_facts"] = standalone.facts_payload
        user_payload = json.dumps(payload_fields, ensure_ascii=False)

        options = standalone_letter_request_options(self._model) if standalone is not None else None
        for attempt in range(1, 3):
            vacancy_payload = user_payload
            if attempt > 1 and isinstance(last_error, CoverLetterValidationError):
                vacancy_payload = (
                    f"{user_payload}\n\nPrevious draft failed validation: {last_error}. "
                    "Rewrite the cover letter so it complies with that rule. "
                    + (_standalone_retry_hint(str(last_error), grammatical_gender) if standalone is not None else
                       f"{_cover_letter_retry_hint(str(last_error), grammatical_gender)}"
                       "Use at most two highly relevant core technologies. "
                       "Do not dump a long technology list.")
                )
            try:
                raw_content = self._request_content(
                    prompt=prompt,
                    vacancy=vacancy_payload,
                    temperature=0.2 if options is None else options.temperature,
                    max_tokens=500 if options is None else options.max_tokens,
                    operation=operation,
                    extra_payload=None if options is None else options.extra_payload,
                )
                payload = json.loads(raw_content)
                result = CoverLetterResult.model_validate(payload)
                if standalone is not None:
                    result.cover_letter = _normalize_paragraphs(result.cover_letter)
                    _validate_standalone_cover_letter(
                        result=result, vacancy_text=vacancy_text, candidate_profile=candidate_profile,
                        grammatical_gender=grammatical_gender, recommended_resume=recommended_resume,
                        required_language=required_language, context=standalone)
                    return result
                result.cover_letter = " ".join(result.cover_letter.strip().split())
                result.cover_letter, cleaned_count = _apply_soft_cover_letter_cleanup(result.cover_letter)
                if cleaned_count > 0:
                    logger.info("Cleaned %d soft cover-letter phrases", cleaned_count)
                _validate_cover_letter(
                    result=result,
                    vacancy_text=vacancy_text,
                    candidate_profile=candidate_profile,
                    preferred_language=preferred_language,
                    grammatical_gender=grammatical_gender,
                    recommended_resume=recommended_resume,
                    required_language=required_language,
                )
                return result
            except (
                JSONDecodeError,
                ValidationError,
                LLMResponseError,
                CoverLetterValidationError,
            ) as exc:
                last_error = exc
                if isinstance(exc, CoverLetterValidationError):
                    # Rule descriptions only; never the generated letter or profile text.
                    logger.warning(
                        "Cover letter attempt %d of 2 rejected: kind=validation rule=%s",
                        attempt,
                        str(exc)[:200],
                    )
                else:
                    logger.warning(
                        "Cover letter attempt %d of 2 rejected: kind=parse error=%s",
                        attempt,
                        type(exc).__name__,
                    )

        if isinstance(last_error, CoverLetterValidationError):
            raise CoverLetterValidationError(str(last_error)) from last_error
        raise LLMResponseError("LLM returned an invalid cover-letter response twice.") from last_error

    def estimate_salary(self, *, prompt: str, payload: dict) -> str:
        """One request for a rough salary figure (raw JSON text); the caller validates and caches it."""
        return self._request_content(prompt=prompt, vacancy=json.dumps(payload, ensure_ascii=False),
                                     temperature=0.0, max_tokens=120, operation="salary_estimate")

    def create_short_application_answer(
        self,
        *,
        prompt: str,
        vacancy_text: str,
        candidate_profile: str,
        question: str,
        options: list[str],
    ) -> tuple[str, bool]:
        user_payload = json.dumps(
            {
                "candidate_profile": candidate_profile,
                "vacancy_text": vacancy_text,
                "question": question,
                "options": options,
            },
            ensure_ascii=False,
        )
        last_error: Exception | None = None
        for attempt in range(1, 3):
            try:
                raw_content = self._request_content(
                    prompt=prompt,
                    vacancy=user_payload,
                    temperature=0.2,
                    max_tokens=220,
                    operation="application_answer",
                )
                payload = json.loads(raw_content)
                if not isinstance(payload, dict):
                    raise LLMResponseError("Application answer is not a JSON object.")
                answer = str(payload.get("answer") or "").strip()
                confident = payload.get("confident") is True
                return answer, confident
            except (JSONDecodeError, LLMResponseError) as exc:
                last_error = exc
                logger.warning(
                    "Invalid application-answer response on attempt %d of 2: %s",
                    attempt,
                    type(exc).__name__,
                )
        raise LLMResponseError(
            "LLM returned an invalid application-answer response twice."
        ) from last_error

    def _request_content(
        self,
        prompt: str,
        vacancy: str,
        *,
        temperature: float | None = 0.0,
        max_tokens: int = 1200,
        operation: str = "llm",
        extra_payload: dict[str, Any] | None = None,
    ) -> str:
        """``temperature=None`` omits it; ``extra_payload`` adds or replaces top-level request fields."""
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        payload = {
            "model": self._model,
            "response_format": {
                "type": "json_object",
            },
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {
                    "role": "system",
                    "content": prompt,
                },
                {
                    "role": "user",
                    "content": f"Vacancy text:\n{vacancy}\n",
                },
            ],
        }
        if temperature is None:
            del payload["temperature"]
        if extra_payload:
            payload.update(extra_payload)

        endpoint = f"{self._api_url}/chat/completions"
        logger.info("START %s", operation)
        request_started_at = perf_counter()
        response: httpx.Response | None = None
        error_label = ""

        try:
            response = self._send_request(
                endpoint=endpoint,
                headers=headers,
                payload=payload,
            )
            response.raise_for_status()

        except httpx.TimeoutException as exc:
            error_label = "timeout"
            raise LLMRequestError(
                "LLM API request timed out."
            ) from exc

        except httpx.HTTPStatusError as exc:
            error_label = f"http_{exc.response.status_code}"
            raise LLMRequestError(
                f"LLM API returned HTTP {exc.response.status_code}."
            ) from exc

        except httpx.HTTPError as exc:
            error_label = "http_error"
            raise LLMRequestError(
                "LLM API request failed."
            ) from exc

        finally:
            elapsed_ms = int((perf_counter() - request_started_at) * 1000)
            usage = _usage_from_response(response) if response is not None else {}
            event = {
                "operation": operation,
                "model": self._model,
                "elapsed_ms": elapsed_ms,
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "error": error_label or None,
            }
            self.last_timing_events.append(event)
            # Reasoning tokens, provider-reported cost and finish reason only when the provider returns them.
            extras = "".join(f" {key}={usage[key]}" for key in ("reasoning_tokens", "cost", "finish_reason")
                             if usage.get(key) is not None)
            logger.info(
                "END %s +%dms model=%s prompt_tokens=%s completion_tokens=%s total_tokens=%s%s%s",
                operation,
                elapsed_ms,
                self._model,
                usage.get("prompt_tokens", "n/a"),
                usage.get("completion_tokens", "n/a"),
                usage.get("total_tokens", "n/a"),
                extras,
                f" error={error_label}" if error_label else "",
            )

        assert response is not None
        return self._extract_text_content(response)

    def _send_request(
        self,
        endpoint: str,
        headers: dict[str, Any],
        payload: dict[str, Any],
    ) -> httpx.Response:
        client = self._get_http_client()
        return client.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=self._timeout,
        )

    def _get_http_client(self) -> httpx.Client:
        if self._provided_client is not None:
            return self._provided_client
        if self._owned_client is None:
            self._owned_client = httpx.Client(timeout=self._timeout)
        return self._owned_client

    @staticmethod
    def _extract_text_content(response: httpx.Response) -> str:
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMResponseError(
                "LLM API returned a non-JSON response."
            ) from exc

        try:
            choice = data["choices"][0]
            message = choice["message"]
            content = message.get("content")
            finish_reason = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError(
                "Unexpected LLM API response structure."
            ) from exc

        if not isinstance(content, str) or not content.strip():
            raise LLMResponseError(
                "LLM response contained no textual content. "
                f"finish_reason={finish_reason!r}"
            )

        logger.info(
            "LLM response format: chat_completions; length=%d",
            len(content),
        )

        return content.strip()


def _usage_from_response(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {}
    details = usage.get("completion_tokens_details")
    cost = usage.get("cost")
    try:
        finish_reason = data["choices"][0].get("finish_reason")
    except (KeyError, IndexError, TypeError, AttributeError):
        finish_reason = None
    return {
        "prompt_tokens": _as_optional_int(usage.get("prompt_tokens")),
        "completion_tokens": _as_optional_int(usage.get("completion_tokens")),
        "total_tokens": _as_optional_int(usage.get("total_tokens")),
        "reasoning_tokens": _as_optional_int(details.get("reasoning_tokens")) if isinstance(details, dict) else None,
        "cost": round(float(cost), 6) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None,
        "finish_reason": finish_reason if isinstance(finish_reason, str) else None,
    }


def _as_optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None



_SOFT_STYLE_PHRASES = (
    "aligns with my skills",
    "fits your needs",
    "i am open to discussing",
    "i would like to contribute",
    "i believe",
    "i am excited",
    "my passion",
    "perfect fit",
    "dynamic team",
    "cutting-edge",
    "cutting edge",
    "leverage my skills",
    "utilize my experience",
)
_FORBIDDEN_OVERSTATEMENT = (
    "align well with the role",
    "strong alignment with your requirements",
    "excellent match",
)
_FORBIDDEN_PROMPT_LEAKS = (
    "how my experience is relevant to this role",
    "how my experience",
    "concise relevance statement",
    "final self-check",
    "return json only",
)
# The standalone prompt has no "how my experience ..." wording, so a natural closing such as
# "how my experience fits the role" is not a prompt leak there (Prepare keeps the stricter list).
_STANDALONE_PROMPT_LEAKS = tuple(p for p in _FORBIDDEN_PROMPT_LEAKS if p != "how my experience")
_FORBIDDEN_TEMPLATE_STARTERS = (
    "this opportunity aligns",
    "this opportunity",
    "this backend engineering opportunity",
)
_CANDIDATE_SENIORITY_CLAIM_RE = re.compile(
    r"\b(?:i am|i'm|as)\s+(?:a\s+)?(?:senior|lead|principal|staff|architect)\b",
    flags=re.IGNORECASE,
)
_FORBIDDEN_LEVEL_TERMS = (
    "lead developer",
    "backend lead",
    "tech lead",
    "principal",
    "staff engineer",
)
_FORBIDDEN_OWNERSHIP_TERMS = (
    "management experience",
    "team leadership",
    "led teams",
    "managed teams",
    "architecture ownership",
    "owned architecture",
)
_TECH_AREAS: dict[str, tuple[str, ...]] = {
    "jvm_language": ("java", "kotlin"),
    "spring_boot": ("spring boot",),
    "microservices": ("microservices",),
    "distributed_systems": ("distributed systems",),
    "event_driven": ("event-driven", "event driven"),
    "kafka": ("kafka",),
    "postgresql": ("postgresql",),
    "docker": ("docker",),
    "kubernetes": ("kubernetes",),
    "oracle": ("oracle",),
    "concurrency": ("concurrency", "multithreading", "concurrent programming"),
    "grpc": ("grpc",),
    "redis": ("redis",),
}

# Global education safeguard: generated prose must never mention an academic
# credential, regardless of whether the vacancy asks about education or the
# profile happens to contain a matching-looking field of study -- inferring a
# degree claim from interests/experience/markdown is exactly what caused a
# non-IT master's to be voiced as an implied CS credential. Education is only
# ever surfaced through the deterministic ATS dropdown mapping (questions.py).
# Scoped to credential/attendance claims (degree types, "graduated from",
# "studied at ... university") so a university named as an employer (e.g.
# "the University of Auckland") in truthful work history is not blocked.
_EDUCATION_MENTION_RE = re.compile(
    r"\b(?:master'?s?|bachelor'?s?|ph\.?d|doctorate|doctoral|diploma|undergraduate|postgraduate)\b"
    r"|\b(?:academic|university)\s+degree\b"
    r"|\bdegree\s+in\b"
    r"|\b(?:holds?|earned|awarded|has|have)\s+an?\s+degree\b"
    r"|\b(?:studied|study|enrolled|enrolment|enrollment|attended)\b[^.]{0,60}\buniversity\b"
    r"|\bgraduation\b"
    r"|\bgraduated\s+from\b"
    r"|\bgraduate\s+(?:degree|school)\b",
    re.IGNORECASE,
)


def contains_unsupported_education_claim(text: str) -> bool:
    """True when `text` mentions a degree, academic level, or formal education.

    Generated prose fails closed on any such mention: it is never backed by a
    verified degree subject, so it must not be voiced at all.
    """
    return bool(_EDUCATION_MENTION_RE.search(text))


def _validate_cover_letter(
    *,
    result: CoverLetterResult,
    vacancy_text: str,
    candidate_profile: str,
    preferred_language: str,
    grammatical_gender: str,
    recommended_resume: str,
    required_language: str | None = None,
) -> None:
    letter = " ".join(result.cover_letter.strip().split())
    lower = letter.lower()

    if "comfortable with concurrency" in lower and "comfortable with concurrency" not in candidate_profile.lower():
        raise CoverLetterValidationError("Phrase 'comfortable with concurrency' is not allowed by profile.")
    for phrase in _FORBIDDEN_OVERSTATEMENT:
        if phrase in lower:
            raise CoverLetterValidationError(f"Overstated fit phrase detected: {phrase}")
    for phrase in _FORBIDDEN_OWNERSHIP_TERMS:
        if phrase in lower:
            raise CoverLetterValidationError(f"Forbidden ownership phrase detected: {phrase}")
    for phrase in _FORBIDDEN_PROMPT_LEAKS:
        if phrase in lower:
            raise CoverLetterValidationError(f"Prompt/instruction fragment detected: {phrase}")
    for starter in _FORBIDDEN_TEMPLATE_STARTERS:
        if lower.startswith(starter) or f". {starter}" in lower:
            raise CoverLetterValidationError(f"Template starter detected: {starter}")
    if "backend backend" in lower:
        raise CoverLetterValidationError("Duplicated 'backend backend' wording is not allowed.")
    if "6 years" in lower or "six years" in lower:
        raise CoverLetterValidationError("Experience must be around seven years, not six.")
    if "redis" in lower:
        raise CoverLetterValidationError("Redis mention is not allowed without explicit confirmation.")
    if _CANDIDATE_SENIORITY_CLAIM_RE.search(letter):
        raise CoverLetterValidationError("Candidate must not claim Senior/Lead/Principal/Staff/Architect title.")
    for term in _FORBIDDEN_LEVEL_TERMS:
        if re.search(rf"\b{re.escape(term)}\b", lower):
            raise CoverLetterValidationError(f"Forbidden seniority/title term detected: {term}")
    if contains_unsupported_education_claim(letter):
        raise CoverLetterValidationError(
            "Education/degree mentions are not allowed in generated cover letters."
        )

    # Around-seven-years wording must exist explicitly.
    if (
        "around seven years" not in lower
        and "approximately seven years" not in lower
        and "около семи лет" not in lower
    ):
        raise CoverLetterValidationError("Letter must use approximate seven-years wording.")

    language = result.language.lower().strip()
    expected_language = required_language if required_language in {"ru", "en"} else _select_cover_letter_language(
        vacancy_text=vacancy_text,
        preferred_language=preferred_language,
    )
    if language != expected_language:
        raise CoverLetterValidationError(
            f"Cover-letter language must be {expected_language}, got {language}."
        )
    word_count = len(re.findall(r"\b[\w'-]+\b", letter))
    if language == "en" and word_count > 80:
        raise CoverLetterValidationError("English cover letter exceeds 80 words.")
    if language == "ru" and word_count > 90:
        raise CoverLetterValidationError("Russian cover letter exceeds 90 words.")

    sentence_count = _count_complete_sentences(letter)
    if language == "en" and not (3 <= sentence_count <= 5):
        raise CoverLetterValidationError(
            f"English summary must contain 3-5 complete sentences, got {sentence_count}."
        )

    matched_areas = 0
    for patterns in _TECH_AREAS.values():
        if any(re.search(rf"\b{re.escape(term)}\b", lower) for term in patterns):
            matched_areas += 1
    if matched_areas > 4:
        raise CoverLetterValidationError("Cover letter mentions too many technologies.")

    # For incomplete LinkedIn cards enforce neutral language.
    if "content completeness: partial" in vacancy_text.lower() or "content completeness: minimal" in vacancy_text.lower():
        if any(
            marker in lower
            for marker in (
                "strong alignment",
                "align well",
                "excellent match",
                "perfect fit",
            )
        ):
            raise CoverLetterValidationError("Incomplete vacancy requires neutral wording.")
    _validate_lead_title_handling(vacancy_text=vacancy_text, letter=lower)

    # Ensure source of truth includes seven years in candidate profile.
    profile_lower = candidate_profile.lower()
    if (
        "7 years" not in profile_lower
        and "seven years" not in profile_lower
        and "семи лет" not in profile_lower
        and "семь лет" not in profile_lower
    ):
        raise CoverLetterValidationError("Candidate profile does not confirm around seven years.")

    _validate_ru_gender_forms(
        language=language,
        text=letter,
        grammatical_gender=grammatical_gender,
    )
    _validate_technology_origin(letter=lower, candidate_profile=candidate_profile.lower(), vacancy_text=vacancy_text.lower())
    if result.used_resume != recommended_resume:
        raise CoverLetterValidationError(
            f"Cover letter used resume '{result.used_resume}' instead of '{recommended_resume}'."
        )


def _cover_letter_retry_hint(error: str, grammatical_gender: str) -> str:
    """Concrete rewrite guidance for rules the model cannot satisfy from the rule name alone."""
    lower = error.lower()
    if "gendered past-tense" in lower:
        return ("In Russian, use no first-person past-tense verbs at all (no «работал/работала», "
                "«разрабатывал/разрабатывала», «участвовал/участвовала», «занимался/занималась»). "
                "Use present tense or nouns, for example «У меня около семи лет опыта…», "
                "«Мой опыт включает разработку…». ")
    if "must not use masculine" in lower or "must not use feminine" in lower:
        form = "feminine (работала, разрабатывала)" if grammatical_gender == "female" else "masculine (работал, разрабатывал)"
        return f"In Russian, use only {form} first-person past-tense forms, or present tense. "
    if "seven-years wording" in lower:
        return ('Write the experience exactly as "around seven years" in English or «около семи лет» in Russian; '
                "no digits and no other wording. ")
    if "exceeds" in lower and "words" in lower:
        return "Shorten the letter well below the word limit. "
    return ""


def _count_complete_sentences(text: str) -> int:
    parts = [part.strip() for part in re.split(r"[.!?]+", text) if part.strip()]
    return len(parts)


def _select_cover_letter_language(*, vacancy_text: str, preferred_language: str) -> str:
    text = vacancy_text.strip()
    if _looks_like_russian(text):
        return "ru"
    if _looks_like_english(text):
        return "en"
    preferred = preferred_language.strip().lower()
    if preferred in {"ru", "en"}:
        return preferred
    return "en"


def _looks_like_russian(text: str) -> bool:
    return re.search(r"[а-яё]", text.lower()) is not None


def _looks_like_english(text: str) -> bool:
    if _looks_like_russian(text):
        return False
    letters = re.findall(r"[a-zA-Z]", text)
    return len(letters) >= 20


def _validate_ru_gender_forms(*, language: str, text: str, grammatical_gender: str) -> None:
    if language != "ru":
        return
    lower = text.lower()
    female_markers = (r"\bработала\b", r"\bзанималась\b", r"\bучаствовала\b", r"\bразрабатывала\b")
    male_markers = (r"\bработал\b", r"\bзанимался\b", r"\bучаствовал\b", r"\bразрабатывал\b")
    if grammatical_gender == "female":
        if any(re.search(pattern, lower) for pattern in male_markers):
            raise CoverLetterValidationError("Female profile must not use masculine verb forms.")
    elif grammatical_gender == "male":
        if any(re.search(pattern, lower) for pattern in female_markers):
            raise CoverLetterValidationError("Male profile must not use feminine verb forms.")
    else:  # neutral
        if any(re.search(pattern, lower) for pattern in (*female_markers, *male_markers)):
            raise CoverLetterValidationError("Neutral profile must avoid gendered past-tense verbs.")


def _validate_technology_origin(*, letter: str, candidate_profile: str, vacancy_text: str) -> None:
    # Enforce this check when we have a substantial profile payload.
    if len(candidate_profile.strip()) < 120:
        return
    for patterns in _TECH_AREAS.values():
        for term in patterns:
            if re.search(rf"\b{re.escape(term)}\b", letter):
                if term not in candidate_profile and term not in vacancy_text:
                    raise CoverLetterValidationError(
                        f"Technology '{term}' is not present in candidate profile or vacancy."
                    )


def _validate_lead_title_handling(*, vacancy_text: str, letter: str) -> None:
    vacancy_lower = vacancy_text.lower()
    lead_like = any(token in vacancy_lower for token in ("lead", "principal", "staff", "architect", "manager"))
    if not lead_like:
        return
    bad_phrases = (
        "lead position",
        "principal position",
        "staff position",
        "architect position",
        "manager position",
        "backend lead",
        "tech lead",
    )
    if any(phrase in letter for phrase in bad_phrases):
        raise CoverLetterValidationError("Lead-level vacancy title must not be used as candidate positioning.")


def _apply_soft_cover_letter_cleanup(text: str) -> tuple[str, int]:
    cleaned = text
    applied = 0

    # Drop whole awkward/template sentences first to avoid leaving fragments.
    sentence_drop_patterns: tuple[str, ...] = (
        r"[^.?!]*\bhow my experience is relevant to this role\b[^.?!]*[.?!]?",
        r"[^.?!]*\bhow my experience\b[^.?!]*[.?!]?",
        r"[^.?!]*\bthis opportunity aligns\b[^.?!]*[.?!]?",
        r"[^.?!]*\bthis opportunity\b[^.?!]*[.?!]?",
        r"[^.?!]*\bthis backend engineering opportunity\b[^.?!]*[.?!]?",
        r"[^.?!]*\baligns with my skills\b[^.?!]*[.?!]?",
        r"[^.?!]*\bfits your needs\b[^.?!]*[.?!]?",
        r"[^.?!]*\bi am open to discussing\b[^.?!]*[.?!]?",
        r"[^.?!]*\bi would like to contribute\b[^.?!]*[.?!]?",
        r"[^.?!]*\bi am excited to apply\b[^.?!]*[.?!]?",
        r"[^.?!]*\bi am excited\b[^.?!]*[.?!]?",
        r"[^.?!]*\bi believe\b[^.?!]*[.?!]?",
        r"[^.?!]*\bmy passion\b[^.?!]*[.?!]?",
    )
    for pattern in sentence_drop_patterns:
        updated, count = re.subn(pattern, " ", cleaned, flags=re.IGNORECASE)
        if count > 0:
            applied += count
            cleaned = updated

    replacements: tuple[tuple[str, str], ...] = (
        (r"\bperfect fit\b", "relevant fit"),
        (r"\bdynamic team\b", "engineering team"),
        (r"\bcutting-?edge\b", "production"),
        (r"\bleverage my skills\b", "apply my experience"),
        (r"\butilize my experience\b", "apply my experience"),
        (r"\bbackend\s+backend\b", "backend"),
    )
    for pattern, replacement in replacements:
        updated, count = re.subn(pattern, replacement, cleaned, flags=re.IGNORECASE)
        if count > 0:
            applied += count
            cleaned = updated
    for phrase in _SOFT_STYLE_PHRASES:
        updated, count = re.subn(re.escape(phrase), "", cleaned, flags=re.IGNORECASE)
        if count > 0:
            applied += count
            cleaned = updated
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"\s+([.,!?;:])", r"\1", cleaned)
    cleaned = re.sub(r"\.{2,}", ".", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;")
    return cleaned, applied

# ---------------------------------------------------------------------------
# Standalone (user-requested) tailored cover letters

@dataclass(frozen=True)
class StandaloneLetterContext:
    """Verified data the standalone validator checks claims against."""

    facts_payload: dict | None = None
    total_years: float | None = None
    domain_years: tuple[tuple[str, float, tuple[str, ...]], ...] = ()  # (domain, years, keywords)
    technologies: frozenset[str] = frozenset()
    acting_technical_lead: bool = False
    verified_titles: tuple[str, ...] = ()  # job titles actually held, e.g. "Senior Java Developer"
    education_keywords: tuple[str, ...] = ()  # e.g. ("geology", "геолог")
    # Technologies the candidate knows only at a restricted level: name -> levels
    # (limited, personal_project, academic, proof_of_concept, familiarity).
    technology_levels: dict = field(default_factory=dict)
    allowed_links: tuple[str, ...] = ()
    forbidden_patterns: tuple[str, ...] = ()  # verified "do not claim" statements (regex)


@dataclass(frozen=True)
class LetterRequestOptions:
    """Request settings for one standalone-letter model (``temperature=None`` omits it)."""

    temperature: float | None
    max_tokens: int
    extra_payload: dict = field(default_factory=dict)


_LETTER_JSON_SCHEMA = {
    "name": "cover_letter",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["language", "cover_letter", "used_resume"],
        "properties": {
            "language": {"type": "string", "enum": ["ru", "en"]},
            "cover_letter": {"type": "string"},
            "used_resume": {"type": "string"},
        },
    },
}


def standalone_letter_request_options(model: str) -> LetterRequestOptions:
    """Model-specific settings for standalone letters; other operations keep their own settings.

    Claude through OpenRouter: reasoning is mandatory there (``enabled: false`` is
    rejected), so the lowest effort keeps it minimal; temperature is not a
    supported parameter. A strict JSON schema with ``require_parameters`` routes
    only to providers that enforce it, so the letter cannot come back as plain
    text. The output limit leaves room for a full Russian letter. Same model
    only: no provider-side model fallback is requested.
    """
    if model.startswith("anthropic/"):
        return LetterRequestOptions(
            temperature=None,
            max_tokens=2048,
            extra_payload={
                "reasoning": {"effort": "low"},
                "response_format": {"type": "json_schema", "json_schema": _LETTER_JSON_SCHEMA},
                "provider": {"require_parameters": True},
            },
        )
    return LetterRequestOptions(temperature=0.3, max_tokens=1100)


_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "fifteen": 15,
    "одного": 1, "один": 1, "двух": 2, "два": 2, "трёх": 3, "трех": 3, "три": 3, "четырёх": 4, "четырех": 4,
    "четыре": 4, "пяти": 5, "пять": 5, "шести": 6, "шесть": 6, "семи": 7, "семь": 7, "восьми": 8, "восемь": 8,
    "девяти": 9, "девять": 9, "десяти": 10, "десять": 10, "одиннадцати": 11, "двенадцати": 12,
}
_QUALIFIERS = {
    "over": "more", "more than": "more", "более": "more", "свыше": "more", "больше": "more",
    "around": "about", "approximately": "about", "about": "about", "roughly": "about", "около": "about",
    "примерно": "about", "порядка": "about", "nearly": "about", "almost": "about", "почти": "about",
}
_YEARS_CLAIM = re.compile(
    r"(?P<q>more than|over|around|approximately|about|roughly|nearly|almost|более|свыше|больше|около|примерно|"
    r"порядка|почти)?\s*(?<![\d.,])(?P<n>\d{1,2}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
    r"(?P<plus>\+)?\s*(?:years?|лет|года|год)\b",
    re.IGNORECASE)
_STANDALONE_TECHNOLOGIES = (
    "java", "kotlin", "scala", "groovy", "spring boot", "spring", "hibernate", "jpa", "microservices", "kafka",
    "rabbitmq", "activemq", "postgresql", "oracle", "mysql", "mongodb", "cassandra", "clickhouse", "greenplum",
    "redis", "elasticsearch", "docker", "kubernetes", "openshift", "wildfly", "jboss", "tomcat", "apache wicket",
    "wicket", "grpc", "graphql", "aws", "gcp", "azure", "terraform", "camunda", "spark", "hadoop", "python", "golang",
    "c#", ".net", "react", "angular", "vue", "node.js", "langchain", "openai", "llm",
    "groovy", "liquibase", "gradle", "ibm mq", "soap", "grafana", "prometheus", "gitlab", "n8n", "restate",
    "fortran", "splunk", "rag", "embeddings", "vector database", "mcp", "fine-tuning", "fine tuning",
)
# Sentence context required for a technology known only at a restricted level.
_LEVEL_CONTEXT = {
    "personal_project": re.compile(r"personal|pet project|side project|own project|job applier|github|личн\w* проект|"
                                   r"собственн\w* проект|пет-проект", re.IGNORECASE),
    "academic": re.compile(r"research|scientific|science|astronom|observatory|academ|научн|астроном|обсерватор|"
                           r"исследовательск", re.IGNORECASE),
    "proof_of_concept": re.compile(r"explor|proof of concept|prototype|evaluat|pilot|investigat|исследу|изуча|прототип|"
                                   r"пилот|пробн", re.IGNORECASE),
    "familiarity": re.compile(r"familiar|basic understanding|знаком|базов\w* представлен", re.IGNORECASE),
    "limited": re.compile(r".", re.IGNORECASE),  # any context, but see _EXAGGERATION
}
_EXAGGERATION = re.compile(
    r"expert|expertise|extensive|deep|advanced|strong|senior|administ|architect|design\w*\b[^.\n]{0,40}\b(?:topolog|"
    r"cluster|index|schema|exchange)|configur|tun(?:ed|ing)|optimi[sz]|years of|эксперт|глубок|обширн|продвинут|"
    r"администр|проектирова\w*[^.\n]{0,40}(?:топологи|кластер|индекс)|настраива|настроил|оптимизир", re.IGNORECASE)
_HANDS_ON = re.compile(r"\b(?:built|implemented|developed|used|worked|designed|deployed|разрабатыва|реализова|"
                       r"использова|работала|работал|внедр)", re.IGNORECASE)
_HIGH_LOAD = re.compile(r"high[- ]?load|highload|высоконагруж", re.IGNORECASE)
_FILLER = (
    "where java is important", "this experience is relevant to the role", "my experience is relevant",
    "где важны", "этот опыт соответствует требованиям", "соответствует требованиям вакансии",
)
_ACTING_LEAD = re.compile(
    r"\bacting (?:as )?(?:the )?(?:technical|tech) lead\b|\bacted as (?:a |the )?(?:technical|tech) lead\b|"
    r"\b(?:technical|tech) lead (?:duties|responsibilities)\b|"
    r"исполня\w* обязанност\w* (?:технического лидера|техлида|тимлида|tech lead|team lead)",
    re.IGNORECASE)


_GREETING = re.compile(
    r"^\s*(?:hello|hi|hey|dear\b|greetings|good (?:morning|afternoon|evening)|to whom it may concern|"
    r"здравствуйте|добрый (?:день|вечер)|доброе утро|приветствую|привет\b|уважаем)", re.IGNORECASE)
# Common Russian adverbial participles (деепричастия); "-вшись"/"-вши" forms are caught generically.
_RU_GERUND = re.compile(
    r"\b(?:имея|обладая|работая|являясь|будучи|используя|применяя|участвуя|разрабатывая|создавая|поддерживая|"
    r"обеспечивая|развивая|занимаясь|учитывая|опираясь|руководствуясь|выполняя|отвечая|внедряя|проектируя|"
    r"сопровождая|решая|анализируя|интегрируя|мигрируя|координируя|управляя|исполняя|получив|освоив|завершив|"
    r"приняв|поработав|реализовав|разработав|создав|пройдя|набравшись|\w+вшись|\w{3,}вши)\b", re.IGNORECASE)
_BUREAUCRATIC = (
    "в рамках данной", "в целях обеспечения", "осуществлять деятельность", "осуществляла деятельность",
    "является приоритетным", "данная вакансия", "ваша компания является", "ведущей компанией", "лидер рынка",
    "your esteemed company", "i am thrilled", "i am very excited", "dream job", "industry-leading company",
    "although i have no experience", "i have no experience with", "у меня нет опыта", "хотя у меня нет опыта",
)


def _normalize_paragraphs(text: str) -> str:
    """Keep paragraph breaks (blank lines), collapse other whitespace."""
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", (text or "").strip())]
    return "\n\n".join(p for p in paragraphs if p)


def _profile_years(candidate_profile: str) -> float | None:
    match = re.search(r"(\d{1,2})\+?\s+years? of (?:commercial|professional|industry)", candidate_profile, re.IGNORECASE)
    if match:
        return float(match.group(1))
    lowered = candidate_profile.lower()
    for word, value in _NUMBER_WORDS.items():
        if re.search(rf"\b{word} years\b|\b{word} лет\b", lowered):
            return float(value)
    return None


def experience_claims(text: str) -> list[tuple[str, int, bool, str]]:
    """(qualifier kind, years, has_plus, following context) for every 'N years' claim in a letter."""
    claims = []
    for match in _YEARS_CLAIM.finditer(text):
        raw = match.group("n").lower()
        years = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
        kind = _QUALIFIERS.get((match.group("q") or "").lower(), "exact")
        context = text[max(0, match.start() - 60):match.end() + 60].lower()
        claims.append((kind, years, bool(match.group("plus")), context))
    return claims


_CLAUSE_BREAK = re.compile(r"[,.;:!?()\n—–]|\bиз них\b|\bincluding\b|\bвключая\b|\bof which\b", re.IGNORECASE)


def _claim_clauses(text: str) -> list[str]:
    """Lower-cased clause around each "N years" claim (same order as ``experience_claims``)."""
    clauses = []
    for match in _YEARS_CLAIM.finditer(text):
        before = [m.end() for m in _CLAUSE_BREAK.finditer(text, 0, match.start())]
        after = _CLAUSE_BREAK.search(text, match.end())
        clauses.append(text[(before[-1] if before else 0):(after.start() if after else len(text))].lower())
    return clauses


_PROJECT_SCOPE = re.compile(r"\bproject|\brole\b|\bteam\b|\bposition\b|\bat (?:a|the|my)\b|проект|команд|роли|"
                            r"позици|должност|компани", re.IGNORECASE)
_EDUCATION_RU = re.compile(r"диплом|окончил\w*|высше\w* образовани|магистр|бакалавр|аспирант|кандидат\w* наук|"
                           r"университет\w*|\bвуз", re.IGNORECASE)
_UNVERIFIABLE_DEGREE = re.compile(r"ph\.?\s?d|doctorate|doctoral|кандидат\w* наук|аспирантур|master'?s|bachelor'?s|"
                                  r"магистр|бакалавр", re.IGNORECASE)
_PRESENT_SELF_TITLE = re.compile(r"\b(?:i am|i'm)\s+(?:a|an|the)?\s*$|(?:^|\s)я\s*(?:—|-|являюсь)?\s*$", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    return [p for p in re.split(r"(?<=[.!?])\s+|\n+", text) if p.strip()]


def _strip_verified_titles(letter: str, titles: tuple[str, ...]) -> str:
    """Remove verified job titles stated as roles held; a present-tense self-claim stays and is rejected."""
    result = letter
    for title in titles:
        pattern = re.compile(re.escape(title), re.IGNORECASE)
        for match in list(pattern.finditer(result)):
            if not _PRESENT_SELF_TITLE.search(result[max(0, match.start() - 12):match.start()]):
                result = result[:match.start()] + " " * len(title) + result[match.end():]
    return result


def _validate_education(letter: str, keywords: tuple[str, ...]) -> None:
    for sentence in _sentences(letter):
        if not (contains_unsupported_education_claim(sentence) or _EDUCATION_RU.search(sentence)):
            continue
        verified = keywords and any(k.lower() in sentence.lower() for k in keywords)
        if not verified or _UNVERIFIABLE_DEGREE.search(sentence):
            raise CoverLetterValidationError("Education/degree mentions must match the verified education.")


def _claim_consistent(kind: str, years: int, plus: bool, actual: float) -> bool:
    if kind == "more":  # "more than five years" is false for exactly five
        return actual - 2 <= years < actual
    if plus:  # "5+ years" includes five
        return actual - 2 <= years <= actual
    if kind == "about":
        return abs(years - actual) <= 0.75
    return abs(years - actual) <= 0.5


def _scope_claim_consistent(kind: str, years: int, plus: bool, scope: tuple) -> bool:
    # Acting leadership is stored as a verified minimum ("for more than a year"), not an exact span.
    if scope[0] == "acting_technical_lead" and (kind == "more" or plus):
        return years <= scope[1]
    return _claim_consistent(kind, years, plus, scope[1])


def _validate_experience_wording(letter: str, *, candidate_profile: str, context: StandaloneLetterContext) -> None:
    """Each "N years" claim must match total experience, a verified scope it names, or stay inside one.

    Scopes are verified domains, employment periods and acting leadership. A
    duration in a project/role context that names no verified scope (for
    example "worked on a project for two years") is not total experience; it
    must not exceed the longest verified employment span.
    """
    total = context.total_years if context.total_years is not None else _profile_years(candidate_profile)
    for (kind, years, plus, around), clause in zip(experience_claims(letter), _claim_clauses(letter)):
        scopes = [d for d in context.domain_years if any(k and k.lower() in clause for k in (d[0], *d[2]))]
        if any(_scope_claim_consistent(kind, years, plus, scope) for scope in scopes):
            continue
        # A duration in the same clause as one verified scope ("more than five years in insurance") is that
        # scope's duration, never total experience; several scopes together may describe the total.
        if scopes and len({scope[0] for scope in scopes}) == 1:
            raise CoverLetterValidationError(
                f"Experience wording does not match the verified {scopes[0][0]} experience "
                f"({scopes[0][1]:.1f} years).")
        if total is not None and _claim_consistent(kind, years, plus, total):
            continue
        if _PROJECT_SCOPE.search(around):
            bound = max([d[1] for d in context.domain_years] or ([total] if total else [0.0]))
            if years <= bound + 0.25 and kind != "more" or (kind == "more" and years < bound):
                continue
            raise CoverLetterValidationError("Project or role duration exceeds the verified employment.")
        if total is None:
            raise CoverLetterValidationError("Experience duration is not verified by the candidate facts.")
        raise CoverLetterValidationError(
            f"Experience wording does not match the verified experience (about {total:.1f} years).")


_NEGATION = re.compile(r"(?<!\w)(?:не|нет|без|no|not|never|without|haven't|hasn't|didn't)(?!\w)", re.IGNORECASE)
_EXPERIENCE_CLAIM = re.compile(r"experience|expertise|familiar|опыт|знаком|владе", re.IGNORECASE)


def _without_employer_mentions(letter: str, employer: str | None) -> str:
    """Drop the employer's name (for example ClickHouse) from sentences that claim no experience with it."""
    name = (employer or "").strip()
    if len(name) < 3:
        return letter
    pattern = re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w])", re.IGNORECASE)
    kept = []
    for sentence in _sentences(letter):
        if pattern.search(sentence) and not (_HANDS_ON.search(sentence) or _EXPERIENCE_CLAIM.search(sentence)):
            sentence = pattern.sub(" ", sentence)
        kept.append(sentence)
    return "\n".join(kept)


def _vacancy_employer(vacancy_text: str) -> str | None:
    match = re.search(r"(?im)^company:[ \t]*(.+?)[ \t]*$", vacancy_text or "")
    return match.group(1) if match else None


def _validate_technologies(letter: str, *, candidate_profile: str, context: StandaloneLetterContext,
                           employer: str | None = None) -> None:
    """Commercial technologies are unrestricted; restricted levels need their context; others are rejected.

    With a facts file the facts are the only source (the profile may name
    technologies in "never claim" lists); without one the profile text is used.
    A vacancy mention is never evidence of candidate experience. The employer's
    name is not a technology claim unless the sentence claims experience with it.
    """
    letter = _without_employer_mentions(letter, employer)
    lower = letter.lower()
    known = set(context.technologies)
    if context.facts_payload is None:
        known |= {t for t in _STANDALONE_TECHNOLOGIES
                  if re.search(rf"(?<![\w.]){re.escape(t)}(?![\w])", candidate_profile.lower())}
    for term in _STANDALONE_TECHNOLOGIES:
        pattern = rf"(?<![\w.]){re.escape(term)}(?![\w])"
        if not re.search(pattern, lower):
            continue
        if term in known or (term == "spring" and "spring boot" in known) or (
                term == "wicket" and "apache wicket" in known):
            continue
        levels = context.technology_levels.get(term)
        if not levels:
            # Still rejected either way; a denial ("I have not worked with RAG") only gets a precise reason.
            if any(re.search(pattern, s.lower()) and _NEGATION.search(s) for s in _sentences(letter)):
                raise CoverLetterValidationError(
                    f"Letter mentions a skill the candidate lacks ('{term}'); remove that statement.")
            raise CoverLetterValidationError(f"Technology '{term}' is not verified for the candidate.")
        for sentence in _sentences(letter):
            if not re.search(pattern, sentence.lower()):
                continue
            allowed = False
            for level in levels:
                if not _LEVEL_CONTEXT[level].search(sentence):
                    continue
                if level == "limited" and _EXAGGERATION.search(sentence):
                    continue
                if level == "familiarity" and _HANDS_ON.search(sentence):
                    continue
                allowed = True
            if not allowed:
                raise CoverLetterValidationError(
                    f"Technology '{term}' overstates the verified experience ({', '.join(sorted(levels))}).")


def _copies_vacancy(letter: str, vacancy_text: str, window: int = 10) -> bool:
    words = re.findall(r"\w+", vacancy_text.lower())
    if len(words) < window:
        return False
    grams = {" ".join(words[i:i + window]) for i in range(len(words) - window + 1)}
    letter_words = re.findall(r"\w+", letter.lower())
    return any(" ".join(letter_words[i:i + window]) in grams for i in range(len(letter_words) - window + 1))


def _validate_standalone_cover_letter(*, result: CoverLetterResult, vacancy_text: str, candidate_profile: str,
                                      grammatical_gender: str, recommended_resume: str,
                                      required_language: str | None, context: StandaloneLetterContext) -> None:
    letter = result.cover_letter
    lower = letter.lower()
    language = result.language.lower().strip()
    expected = required_language if required_language in {"ru", "en"} else _select_cover_letter_language(
        vacancy_text=vacancy_text, preferred_language="en")
    if language != expected:
        raise CoverLetterValidationError(f"Cover-letter language must be {expected}, got {language}.")
    if language == "en" and re.search(r"[а-яё]", lower):
        raise CoverLetterValidationError("English letter contains Russian text; translate the job title.")
    for phrase in (*_STANDALONE_PROMPT_LEAKS, *_FORBIDDEN_OVERSTATEMENT, *_FILLER):
        if phrase in lower:
            raise CoverLetterValidationError(f"Generic or prompt phrase detected: {phrase}")
    if _GREETING.search(letter):
        raise CoverLetterValidationError("Letter must not start with a greeting or salutation.")
    if language == "ru":
        gerund = _RU_GERUND.search(letter)
        if gerund:
            raise CoverLetterValidationError(f"Russian adverbial participle detected: {gerund.group(0)}")
    for phrase in _BUREAUCRATIC:
        if phrase in lower:
            raise CoverLetterValidationError(f"Bureaucratic, enthusiastic or missing-skill phrase detected: {phrase}")
    if _HIGH_LOAD.search(letter):
        raise CoverLetterValidationError("High-load claims are not allowed.")
    _validate_education(letter, context.education_keywords)
    without_titles = _strip_verified_titles(letter, context.verified_titles)
    without_acting_lead = _ACTING_LEAD.sub(" ", without_titles) if context.acting_technical_lead else without_titles
    if _ACTING_LEAD.search(letter) and not context.acting_technical_lead:
        raise CoverLetterValidationError("Acting Technical Lead experience is not verified.")
    if _CANDIDATE_SENIORITY_CLAIM_RE.search(without_acting_lead) or re.search(
            r"\b(?:я|как)\s+(?:senior|lead|principal|staff|architect|тимлид|техлид|архитектор)\b", without_acting_lead, re.IGNORECASE):
        raise CoverLetterValidationError("Candidate must not claim Senior/Lead/Principal/Staff/Architect title.")
    for term in _FORBIDDEN_OWNERSHIP_TERMS:
        if term in lower:
            raise CoverLetterValidationError(f"Forbidden ownership phrase detected: {term}")
    _validate_technologies(letter, candidate_profile=candidate_profile, context=context,
                           employer=_vacancy_employer(vacancy_text))
    for url in re.findall(r"(?:https?://)?(?:www\.)?github\.com/[\w./-]+|https?://\S+", letter):
        cleaned = url.rstrip(".,;)").removeprefix("https://").removeprefix("http://").removeprefix("www.")
        if not any(cleaned == link.removeprefix("https://").removeprefix("http://").removeprefix("www.")
                   for link in context.allowed_links):
            raise CoverLetterValidationError("Links must come from the verified candidate facts.")
    for pattern in context.forbidden_patterns:
        if re.search(pattern, letter, re.IGNORECASE):
            raise CoverLetterValidationError("Letter claims functionality the candidate facts mark as not implemented.")
    _validate_experience_wording(letter, candidate_profile=candidate_profile, context=context)
    complete = "content completeness: full" in vacancy_text.lower()
    words = len(re.findall(r"\b[\w'-]+\b", letter))
    limit = (230 if language == "ru" else 220) if complete else (130 if language == "ru" else 120)
    if words > limit:
        raise CoverLetterValidationError(f"Cover letter exceeds {limit} words.")
    if _count_complete_sentences(letter) < 3:
        raise CoverLetterValidationError("Cover letter must contain at least 3 complete sentences.")
    if _copies_vacancy(letter, vacancy_text):
        raise CoverLetterValidationError("Cover letter copies text from the vacancy description.")
    _validate_ru_gender_forms(language=language, text=letter, grammatical_gender=grammatical_gender)
    if result.used_resume != recommended_resume:
        raise CoverLetterValidationError(
            f"Cover letter used resume '{result.used_resume}' instead of '{recommended_resume}'.")


def _standalone_retry_hint(error: str, grammatical_gender: str) -> str:
    lower = error.lower()
    if "experience wording" in lower or "duration is not verified" in lower:
        return ("State total experience only as career_facts.total_experience_years supports (for example "
                "\"over N years\" / «более N лет» when N is below it, or \"around N years\" / «около N лет»), and "
                "domain years only as listed in domain_experience. ")
    if "skill the candidate lacks" in lower:
        return ("Delete the whole statement about skills or experience the candidate does not have; write only "
                "about verified work. ")
    if "not verified for the candidate" in lower:
        return "Remove that technology: name only career_facts.verified_technologies or profile technologies. "
    if "russian text" in lower:
        return "Translate the vacancy title and every Russian word into natural English. "
    if "exceeds" in lower:
        return "Shorten the letter: keep two or three concrete, relevant facts. "
    if "greeting" in lower:
        return "Remove the greeting or salutation; start directly with relevant experience or a concrete fact. "
    if "adverbial participle" in lower:
        return ("Rewrite without any деепричастия or деепричастные обороты: use finite verbs, for example "
                "«Я участвовала в миграции…» instead of «Участвуя в миграции…». ")
    if "bureaucratic" in lower:
        return "Use plain, direct wording: no bureaucratic phrases, compliments, enthusiasm or missing-skill remarks. "
    if "copies text" in lower:
        return "Describe the candidate's own work in your own words; do not reuse vacancy sentences. "
    if "masculine" in lower or "feminine" in lower or "gendered" in lower:
        return _cover_letter_retry_hint(error, grammatical_gender)
    return ""
