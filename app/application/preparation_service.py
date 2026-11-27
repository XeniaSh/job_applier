from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import json
import logging
from time import perf_counter
from typing import Any, Protocol

from app.collectors.email_imap_client import EmailIMAPClient
from app.collectors.linkedin_email_parser import parse_linkedin_email
from app.collectors.linkedin_models import LinkedInEmailVacancy
from app.application.artifact_retention import ArtifactRetentionError, cleanup_generated_artifacts
from app.application.cover_letter_generation import generate_cover_letter_text
from app.cover_letter_documents import CoverLetterArtifacts, generate_cover_letter_artifacts
from app.llm_client import LLMClient
from app.models import CoverLetterResult, VacancyEvaluation
from app.profile_loader import CandidateProfileContext, load_candidate_profile_context
from app.resume_policy import (
    ResumePolicyInput,
    decide_resume_variant,
    normalize_resume_variant_id,
)
from app.resume_profiles import (
    ResumeProfiles,
    ResumeProfilesLoadError,
    load_resume_profiles,
    resolve_configured_resume_variant,
)
from app.vacancy_analyzer import VacancyAnalyzer

logger = logging.getLogger(__name__)

PREPARE_PHASE_ORDER = (
    "resume_generation",
    "application_answers",
    "imap_fetch",
    "analysis",
    "resume_selection",
    "cover_letter",
    "validation",
    "serialization",
)


@dataclass(frozen=True)
class PreparedApplication:
    source: str
    external_id: str
    title: str
    company: str | None
    location: str | None
    url: str
    decision: str
    match_percentage: float | None
    recommended_resume: str
    resume_path: str | None
    cover_letter: str
    language: str
    cover_letter_txt_path: str | None = None
    cover_letter_pdf_path: str | None = None
    resume_variant_reason: str | None = None
    warnings: list[str] = field(default_factory=list)
    timing_breakdown: dict[str, Any] = field(default_factory=dict)


class ApplicationPreparationError(Exception):
    """Raised when preparation cannot continue.

    Carries the same typed resume variant/location-warning context a
    successful selection would, so a caller (Telegram/CLI) can show which
    variant was selected and why without parsing this error's message text.
    """

    def __init__(
        self,
        message: str,
        *,
        resume_variant: str | None = None,
        resume_location_warning: str | None = None,
    ) -> None:
        super().__init__(message)
        self.resume_variant = resume_variant
        self.resume_location_warning = resume_location_warning


class PrepareCacheStore(Protocol):
    def get_prepare_cache(self, source: str, external_id: str) -> dict | None: ...

    def save_prepare_cache(
        self,
        *,
        source: str,
        external_id: str,
        evaluation_json: str | None,
        analysis_text: str,
        title: str | None,
        company: str | None,
        location: str | None,
        url: str | None,
        content_completeness: str | None,
        snippet: str | None = None,
        alert_query: str | None = None,
        email_subject_context: str | None = None,
        email_message_id: str | None = None,
        received_at: str | None = None,
        snippet_source: str | None = None,
        parser_source: str | None = None,
        visible_text: str | None = None,
        vacancy_json: str | None = None,
    ) -> None: ...


class PreparationService:
    def __init__(
        self,
        *,
        analyzer: VacancyAnalyzer,
        llm_client: LLMClient,
        email_client: EmailIMAPClient,
        resumes_dir: Path,
        artifacts_dir: Path = Path("data/prepared"),
        candidate_name: str = "",
        cover_letter_pdf_font_path: Path | None = None,
        preferred_language: str = "en",
        grammatical_gender: str = "neutral",
        prepare_cache: PrepareCacheStore | None = None,
        allow_imap_fallback: bool = True,
        resume_profiles: ResumeProfiles | None = None,
    ) -> None:
        self._analyzer = analyzer
        self._llm_client = llm_client
        self._email_client = email_client
        # Kept for caller compatibility only -- resume selection always
        # resolves a configured `resume_profiles.yaml` variant now (see
        # `prepare`'s resume_selection phase), never this legacy directory.
        self._resumes_dir = resumes_dir
        self._artifacts_dir = artifacts_dir
        self._candidate_name = candidate_name
        self._cover_letter_pdf_font_path = cover_letter_pdf_font_path
        self._preferred_language = preferred_language
        self._grammatical_gender = grammatical_gender
        self._prepare_cache = prepare_cache
        self._allow_imap_fallback = allow_imap_fallback
        self._resume_profiles = resume_profiles
        self._profile_context: CandidateProfileContext | None = None

    def prepare(self, source: str, external_id: str) -> PreparedApplication:
        if source != "linkedin-email":
            raise ApplicationPreparationError(f"Unsupported source for preparation: {source}")

        prepare_started = perf_counter()
        phase_ms: dict[str, int] = {name: 0 for name in PREPARE_PHASE_ORDER}
        llm_events_before = len(getattr(self._llm_client, "last_timing_events", []))

        logger.info("START resume_generation")
        profile_started = perf_counter()
        profile = self._get_profile_context()
        phase_ms["resume_generation"] = int((perf_counter() - profile_started) * 1000)
        logger.info("END resume_generation +%dms", phase_ms["resume_generation"])

        logger.info("START application_answers")
        phase_ms["application_answers"] = 0
        logger.info("END application_answers +0ms (skipped)")

        cached = self._load_prepare_cache(source, external_id)
        analysis: VacancyEvaluation
        analysis_text: str
        vacancy_meta: _VacancyMeta
        analysis_cached = False
        used_imap_fallback = False

        if _cache_has_usable_vacancy(cached):
            logger.info("START imap_fetch")
            phase_ms["imap_fetch"] = 0
            logger.info("END imap_fetch +0ms (skipped, vacancy cache hit)")

            logger.info("START analysis")
            analysis_started = perf_counter()
            vacancy_meta = _meta_from_cache(cached)
            analysis_text = str(cached["analysis_text"])
            evaluation_json = cached.get("evaluation_json")
            if evaluation_json:
                try:
                    analysis = VacancyEvaluation.model_validate_json(evaluation_json)
                    analysis_cached = True
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "Cached evaluation corrupted for %s:%s; re-analyzing from cached vacancy",
                        source,
                        external_id,
                    )
                    analysis = self._analyzer.analyze(
                        analysis_text,
                        content_completeness=vacancy_meta.content_completeness,
                    )
            else:
                analysis = self._analyzer.analyze(
                    analysis_text,
                    content_completeness=vacancy_meta.content_completeness,
                )
            phase_ms["analysis"] = int((perf_counter() - analysis_started) * 1000)
            logger.info(
                "END analysis +%dms%s",
                phase_ms["analysis"],
                " (cached)" if analysis_cached else " (from vacancy cache)",
            )
        else:
            if not self._allow_imap_fallback:
                raise ApplicationPreparationError(
                    "Cached vacancy is missing. Re-collect LinkedIn emails before preparing."
                )
            logger.info("START imap_fetch")
            imap_started = perf_counter()
            vacancy = self._find_linkedin_vacancy(external_id)
            phase_ms["imap_fetch"] = int((perf_counter() - imap_started) * 1000)
            logger.info("END imap_fetch +%dms", phase_ms["imap_fetch"])
            used_imap_fallback = True
            if vacancy is None:
                raise ApplicationPreparationError(
                    "Не удалось найти данные вакансии в кэше и в последних LinkedIn-письмах."
                )

            logger.info("START analysis")
            analysis_started = perf_counter()
            analysis_text = vacancy.to_analysis_text()
            analysis = self._analyzer.analyze(
                analysis_text,
                content_completeness=vacancy.content_completeness.value,
            )
            vacancy_meta = _VacancyMeta(
                title=vacancy.title,
                company=vacancy.company,
                location=vacancy.location,
                url=vacancy.url,
                content_completeness=vacancy.content_completeness.value,
                snippet=vacancy.snippet,
                alert_query=vacancy.alert_query,
                email_subject_context=vacancy.email_subject_context,
                email_message_id=vacancy.email_message_id,
                received_at=vacancy.received_at.isoformat() if vacancy.received_at else None,
                snippet_source=vacancy.snippet_source,
                parser_source=vacancy.parser_source.value,
                visible_text=vacancy.visible_text,
                vacancy_json=json.dumps(vacancy.to_cache_payload(), ensure_ascii=False),
            )
            phase_ms["analysis"] = int((perf_counter() - analysis_started) * 1000)
            logger.info("END analysis +%dms", phase_ms["analysis"])

        logger.info("START resume_selection")
        selection_started = perf_counter()
        legacy_variant_recomputed = False
        if self._resume_profiles is not None:
            profiles = self._resume_profiles
        else:
            # A configured variant is resolved on every Prepare, injected or
            # not: the same normal, Settings-configured `resume_profiles.yaml`
            # production already loads is loaded here too -- never the
            # legacy, unvalidated `resumes_dir`/`{name}.pdf` lookup.
            try:
                profiles = load_resume_profiles()
            except ResumeProfilesLoadError as exc:
                raise ApplicationPreparationError(
                    f"Resume profiles configuration could not be loaded: {exc}"
                ) from exc

        if analysis.resume_selection_warning:
            raise ApplicationPreparationError(analysis.resume_selection_warning, resume_variant=analysis.resume_variant)
        variant_id = analysis.resume_variant
        if variant_id:
            # An existing canonical choice is still validated against the
            # known/configured variants (honoring legacy aliases), never trusted
            # and passed through as an arbitrary string -- and never
            # silently substituted with a default on mismatch.
            normalized_variant_id = normalize_resume_variant_id(variant_id, profiles.ids)
            if normalized_variant_id is None:
                raise ApplicationPreparationError(
                    f"Cached resume variant {variant_id!r} is unknown or unconfigured."
                )
            variant_id = normalized_variant_id
        else:
            # A pre-migration (or fake-analyzer) evaluation has no computed
            # canonical variant at all -- never silently default to
            # java_backend, and never trust the legacy `recommended_resume`
            # enum: it only matched a bare "ai" substring in `role_type`
            # (e.g. "Retail" contains "ai") and never reliably analyzed
            # responsibilities, so it is an automated legacy guess, not a
            # manual override that deserves deference. Both the AI and the
            # New Zealand dimensions are instead recomputed here through the
            # same shared, deterministic policy used everywhere else (never
            # the LLM) from the cached title/description and STRUCTURED
            # location -- never free-form text. The recomputed choice is
            # persisted back onto `analysis` (and, below, onto the prepare
            # cache) so this vacancy is never recomputed again.
            decision = decide_resume_variant(
                ResumePolicyInput(
                    title=vacancy_meta.title,
                    description=analysis_text,
                    location=vacancy_meta.location,
                ), profiles=profiles.profiles,
            )
            variant_id = decision.variant.value
            if decision.profile_warning:
                raise ApplicationPreparationError(decision.profile_warning, resume_variant=variant_id)
            analysis = analysis.model_copy(
                update={
                    "resume_variant": variant_id,
                    "resume_variant_reason": (
                        "Legacy cached evaluation had no canonical resume variant; recomputed from "
                        f"title/description/location. {decision.reason}"
                    ),
                    "resume_location_warning": decision.location_warning,
                }
            )
            legacy_variant_recomputed = True

        _profile, resume_path, resume_warning = resolve_configured_resume_variant(profiles, variant_id)
        if resume_path is None:
            # The selected resume variant is configured but unusable (or not
            # configured at all): never report this Prepare as PREPARED with
            # no resume attached. Stop here with the actionable,
            # variant-naming warning already produced by
            # `resolve_configured_resume_variant`.
            raise ApplicationPreparationError(
                resume_warning or f"Resume variant '{variant_id}' is unavailable.",
                resume_variant=variant_id,
                resume_location_warning=analysis.resume_location_warning,
            )
        recommended_resume = variant_id
        if analysis.resume_location_warning:
            resume_warning = (
                f"{resume_warning} {analysis.resume_location_warning}"
                if resume_warning
                else analysis.resume_location_warning
            )
        phase_ms["resume_selection"] = int((perf_counter() - selection_started) * 1000)
        logger.info("END resume_selection +%dms", phase_ms["resume_selection"])

        logger.info("START cover_letter")
        cover_started = perf_counter()
        cover_result = self._build_cover_letter(
            analysis_text=analysis_text,
            analysis=analysis,
            recommended_resume=recommended_resume,
            profile=profile,
            location=vacancy_meta.location,
        )
        phase_ms["cover_letter"] = int((perf_counter() - cover_started) * 1000)
        logger.info("END cover_letter +%dms", phase_ms["cover_letter"])

        logger.info("START validation")
        validation_started = perf_counter()
        _validate_prepared_cover_letter(cover_result)
        phase_ms["validation"] = int((perf_counter() - validation_started) * 1000)
        logger.info("END validation +%dms", phase_ms["validation"])

        logger.info("START serialization")
        serialization_started = perf_counter()
        artifact_result = self._generate_cover_letter_artifacts(
            source=source,
            external_id=external_id,
            language=cover_result.language,
            cover_letter=cover_result.cover_letter,
        )
        if not analysis_cached or used_imap_fallback or legacy_variant_recomputed:
            self._store_prepare_cache(
                source=source,
                external_id=external_id,
                analysis=analysis,
                analysis_text=analysis_text,
                meta=vacancy_meta,
            )
        phase_ms["serialization"] = int((perf_counter() - serialization_started) * 1000)
        logger.info("END serialization +%dms", phase_ms["serialization"])

        warnings: list[str] = []
        if vacancy_meta.content_completeness in {"PARTIAL", "MINIMAL"}:
            warnings.append("Описание вакансии неполное — требуется открыть LinkedIn")
        if resume_warning:
            warnings.append(resume_warning)
        if artifact_result.pdf_error:
            logger.warning("%s", artifact_result.pdf_error)
        warnings.extend(_collect_warning_nuances(analysis.nuances))

        llm_events = list(getattr(self._llm_client, "last_timing_events", []))[llm_events_before:]
        total_ms = int((perf_counter() - prepare_started) * 1000)
        model = getattr(self._llm_client, "model", "unknown")
        timing_breakdown = {
            "llm_calls": len(llm_events),
            "model": model,
            "analysis_cached": analysis_cached,
            "imap_fallback": used_imap_fallback,
            "phases_ms": phase_ms,
            "llm_events": llm_events,
            "total_ms": total_ms,
        }
        logger.info(
            "Prepare timing breakdown llm_calls=%d model=%s analysis_cached=%s imap_fallback=%s "
            "resume_generation=%dms application_answers=%dms imap_fetch=%dms analysis=%dms "
            "resume_selection=%dms cover_letter=%dms validation=%dms serialization=%dms total=%dms",
            timing_breakdown["llm_calls"],
            model,
            analysis_cached,
            used_imap_fallback,
            phase_ms.get("resume_generation", 0),
            phase_ms.get("application_answers", 0),
            phase_ms.get("imap_fetch", 0),
            phase_ms.get("analysis", 0),
            phase_ms.get("resume_selection", 0),
            phase_ms.get("cover_letter", 0),
            phase_ms.get("validation", 0),
            phase_ms.get("serialization", 0),
            total_ms,
        )
        for event in llm_events:
            logger.info(
                "Prepare LLM call operation=%s latency_ms=%s prompt_tokens=%s completion_tokens=%s total_tokens=%s",
                event.get("operation"),
                event.get("elapsed_ms"),
                event.get("prompt_tokens", "n/a"),
                event.get("completion_tokens", "n/a"),
                event.get("total_tokens", "n/a"),
            )

        return PreparedApplication(
            source=source,
            external_id=external_id,
            title=vacancy_meta.title,
            company=vacancy_meta.company,
            location=vacancy_meta.location,
            url=vacancy_meta.url,
            decision=analysis.decision.value,
            match_percentage=analysis.match_percentage,
            recommended_resume=recommended_resume,
            resume_path=str(resume_path) if resume_path is not None else None,
            cover_letter=cover_result.cover_letter,
            language=cover_result.language,
            cover_letter_txt_path=str(artifact_result.txt_path) if artifact_result.txt_path is not None else None,
            cover_letter_pdf_path=str(artifact_result.pdf_path) if artifact_result.pdf_path is not None else None,
            resume_variant_reason=analysis.resume_variant_reason,
            warnings=_dedupe_preserve(warnings),
            timing_breakdown=timing_breakdown,
        )

    def _get_profile_context(self) -> CandidateProfileContext:
        if self._profile_context is None:
            self._profile_context = load_candidate_profile_context(
                preferred_language=self._preferred_language,
                grammatical_gender=self._grammatical_gender,
            )
        return self._profile_context

    def _load_prepare_cache(self, source: str, external_id: str) -> dict | None:
        if self._prepare_cache is None:
            return None
        try:
            return self._prepare_cache.get_prepare_cache(source, external_id)
        except Exception:  # noqa: BLE001
            logger.warning("Failed to read prepare cache for %s:%s", source, external_id)
            return None

    def _store_prepare_cache(
        self,
        *,
        source: str,
        external_id: str,
        analysis: VacancyEvaluation,
        analysis_text: str,
        meta: _VacancyMeta,
    ) -> None:
        if self._prepare_cache is None:
            return
        try:
            self._prepare_cache.save_prepare_cache(
                source=source,
                external_id=external_id,
                evaluation_json=analysis.model_dump_json(),
                analysis_text=analysis_text,
                title=meta.title,
                company=meta.company,
                location=meta.location,
                url=meta.url,
                content_completeness=meta.content_completeness,
                snippet=meta.snippet,
                alert_query=meta.alert_query,
                email_subject_context=meta.email_subject_context,
                email_message_id=meta.email_message_id,
                received_at=meta.received_at,
                snippet_source=meta.snippet_source,
                parser_source=meta.parser_source,
                visible_text=meta.visible_text,
                vacancy_json=meta.vacancy_json,
            )
        except Exception:  # noqa: BLE001
            logger.warning("Failed to write prepare cache for %s:%s", source, external_id)

    def _find_linkedin_vacancy(self, external_id: str) -> LinkedInEmailVacancy | None:
        messages = self._email_client.fetch_linkedin_messages()
        for message in messages:
            try:
                vacancies = parse_linkedin_email(message)
            except Exception:  # noqa: BLE001
                continue
            for vacancy in vacancies:
                if vacancy.external_id == external_id:
                    return vacancy
        return None

    def _build_cover_letter(
        self,
        *,
        analysis_text: str,
        analysis: VacancyEvaluation,
        recommended_resume: str,
        profile: CandidateProfileContext,
        location: str | None = None,
    ) -> CoverLetterResult:
        return generate_cover_letter_text(
            llm_client=self._llm_client,
            candidate_profile=profile.text,
            vacancy_text=analysis_text,
            analysis=analysis,
            recommended_resume=recommended_resume,
            preferred_language=profile.preferred_language,
            grammatical_gender=profile.grammatical_gender,
            location=location,
        )

    def _generate_cover_letter_artifacts(
        self,
        *,
        source: str,
        external_id: str,
        language: str,
        cover_letter: str,
    ) -> CoverLetterArtifacts:
        try:
            cleanup_generated_artifacts(self._artifacts_dir)
        except (ArtifactRetentionError, OSError) as exc:
            logger.warning("Generated artifact cleanup skipped: %s", exc)
        try:
            return generate_cover_letter_artifacts(
                base_dir=self._artifacts_dir,
                source=source,
                external_id=external_id,
                candidate_name=self._candidate_name,
                language=language,
                cover_letter_text=cover_letter,
                font_path=self._cover_letter_pdf_font_path,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to generate cover letter artifacts for %s:%s: %s",
                source,
                external_id,
                exc,
            )
            return CoverLetterArtifacts(
                txt_path=None,
                pdf_path=None,
                pdf_error=f"cover letter artifacts failed: {exc}",
            )


@dataclass(frozen=True)
class _VacancyMeta:
    title: str
    company: str | None
    location: str | None
    url: str
    content_completeness: str
    snippet: str | None = None
    alert_query: str | None = None
    email_subject_context: str | None = None
    email_message_id: str | None = None
    received_at: str | None = None
    snippet_source: str | None = None
    parser_source: str | None = None
    visible_text: str | None = None
    vacancy_json: str | None = None


def _cache_has_usable_vacancy(cached: dict | None) -> bool:
    if not cached:
        return False
    analysis_text = str(cached.get("analysis_text") or "").strip()
    if analysis_text:
        return True
    vacancy_json = cached.get("vacancy_json")
    return bool(vacancy_json and str(vacancy_json).strip())


def _meta_from_cache(cached: dict) -> _VacancyMeta:
    analysis_text = str(cached.get("analysis_text") or "").strip()
    vacancy_json = cached.get("vacancy_json")
    payload: dict[str, Any] = {}
    if vacancy_json:
        try:
            loaded = json.loads(str(vacancy_json))
            if isinstance(loaded, dict):
                payload = loaded
                if not analysis_text:
                    analysis_text = str(payload.get("analysis_text") or "").strip()
        except Exception:  # noqa: BLE001
            payload = {}
    if not analysis_text:
        raise ApplicationPreparationError("Cached vacancy is missing analysis text.")
    # Keep analysis_text on the cache dict for callers that already loaded it.
    cached["analysis_text"] = analysis_text
    return _VacancyMeta(
        title=str(cached.get("title") or payload.get("title") or "Untitled"),
        company=cached.get("company") if cached.get("company") is not None else payload.get("company"),
        location=cached.get("location") if cached.get("location") is not None else payload.get("location"),
        url=str(cached.get("url") or payload.get("url") or ""),
        content_completeness=str(
            cached.get("content_completeness") or payload.get("content_completeness") or "PARTIAL"
        ),
        snippet=cached.get("snippet") if cached.get("snippet") is not None else payload.get("snippet"),
        alert_query=cached.get("alert_query") or payload.get("alert_query"),
        email_subject_context=cached.get("email_subject_context") or payload.get("email_subject_context"),
        email_message_id=cached.get("email_message_id") or payload.get("email_message_id"),
        received_at=cached.get("received_at") or payload.get("received_at"),
        snippet_source=cached.get("snippet_source") or payload.get("snippet_source"),
        parser_source=cached.get("parser_source") or payload.get("parser_source"),
        visible_text=cached.get("visible_text") or payload.get("visible_text"),
        vacancy_json=str(vacancy_json) if vacancy_json else None,
    )


def _validate_prepared_cover_letter(cover_result: CoverLetterResult) -> None:
    text = (cover_result.cover_letter or "").strip()
    if not text:
        raise ApplicationPreparationError("Cover letter validation failed: empty text")
    if not (cover_result.language or "").strip():
        raise ApplicationPreparationError("Cover letter validation failed: missing language")


def _collect_warning_nuances(nuances: list[str]) -> list[str]:
    result: list[str] = []
    for nuance in nuances:
        text = nuance.lower()
        if "локац" in text or "country" in text or "филиппин" in text:
            result.append("Локация требует дополнительного уточнения")
        if "роль уровня lead" in text:
            result.append("Роль уровня Lead — стоит проверить ожидания по управлению и архитектурной ответственности")
    return result


def _dedupe_preserve(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        normalized = " ".join(item.strip().split())
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(normalized)
    return out
