from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from datetime import date, datetime, timezone
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from urllib.parse import urlsplit
import hashlib
import heapq
import html
import inspect
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from typing import Any, Callable

import typer
from pydantic import ValidationError

from app.collectors.hh_client import HHClient
from app.collectors.hh_collector import DEFAULT_HH_QUERIES, HHCollector, HHCollectReport
from app.collectors.greenhouse_collector import GreenhouseCollectionError, GreenhouseCollector
from app.collectors.habr_discovery import (
    POTENTIAL_QUOTA_KEY as HABR_POTENTIAL_QUOTA_KEY,
    POTENTIAL_REVIEW_INFO as HABR_POTENTIAL_REVIEW_INFO,
    POTENTIAL_REVIEW_ROUTE as HABR_POTENTIAL_REVIEW_ROUTE,
    HabrDiscovery,
    HabrPolicy,
    load_habr_config,
    potential_review_note as habr_potential_review_note,
)
from app.collectors.uzum_discovery import UzumDiscovery, load_uzum_config
from app.company_watch.watchers.datacom import (
    DATACOM_SOURCE, DatacomTargetWatcher, DatacomWatchResult,
    is_datacom_target, is_datacom_vacancy_url,
)
from app.application.prepare_application import BLOCKED_SKIP
from app.company_watch.analysis_cache import (
    DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH,
    TargetCompanyAnalysisCache,
    vacancy_description_hash,
)
from app.company_watch.application_recommendation import (
    RECOMMENDATION_APPLY_NOW,
    RECOMMENDATION_CHECK_MANUALLY,
    RECOMMENDATION_LABELS,
    RECOMMENDATION_SKIP,
    ApplicationRecommendation,
    allows_autonomous_application_workflow,
    recommend_application,
)
from app.company_watch.candidate_constraints import (
    DEFAULT_CANDIDATE_CONSTRAINTS_PATH,
    CandidateConstraints,
    CandidateConstraintsLoadError,
    load_candidate_constraints,
)
from app.company_watch.config_loader import (
    DEFAULT_TARGET_COMPANIES_PATH,
    TargetCompaniesConfigLoadError,
    load_target_companies_config,
)
from app.company_watch.feasibility import (
    FEASIBILITY_LABELS,
    ApplicationFeasibility,
    assess_application_feasibility,
)
from app.company_watch.models import TargetCompany
from app.company_watch.domain_policy import DomainPolicy, excluded_domain_reason, load_domain_policy
from app.company_watch.delivery_priority import employment_priority
from app.company_watch.selection_policy import (
    DeliverySelection,
    apply_cached_technical_evidence,
    is_priority_market,
    select_delivery,
)
from app.company_watch.manual_review import (
    MANUAL_REVIEW,
    MANUAL_REVIEW_INFO,
    MANUAL_REVIEW_ROUTE,
    NZ_QUOTA_STATE_KEY,
    NZ_REVIEW,
    NZ_REVIEW_INFO,
    NZ_REVIEW_ROUTE,
    MANUAL_REVIEW_SOURCE,
    QUOTA_STATE_KEY,
    RESEARCH_QUOTA_STATE_KEY,
    RESEARCH_REVIEW,
    RESEARCH_REVIEW_INFO,
    RESEARCH_REVIEW_ROUTE,
    ManualReviewQuota,
    adjust_incomplete_evaluation,
    assess_manual_review,
    assess_nz_review,
    assess_research_review,
)
from app.research_roles import research_seniority
from app.company_watch.hh_route import (
    HH_CHECK_MANUALLY,
    HH_INFO,
    HH_LANGUAGE_AGNOSTIC_INFO,
    HH_LANGUAGE_AGNOSTIC_LABEL,
    HH_LANGUAGE_AGNOSTIC_QUOTA_KEY,
    HH_LANGUAGE_AGNOSTIC_ROUTE,
    HH_LOCATION_NOTE,
    HH_ROUTE,
    HH_SOURCE,
    from_language_agnostic_search,
    hh_title_decision,
    load_language_agnostic_searches,
    route_hh_vacancy,
)
from app.company_watch.preanalysis_ranking import rank_title_for_analysis
from app.company_watch.seniority import (
    SENIORITY_LABELS,
    SeniorityClassification,
    classify_seniority,
)
from app.company_watch.watchers.greenhouse import (
    GreenhouseCompanyError,
    GreenhouseTargetWatcher,
    is_greenhouse_target,
)
from app.company_watch.watchers.lever import LeverTargetWatcher, is_lever_target
from app.company_watch.watchers.ashby import AshbyTargetWatcher, is_ashby_target
from app.company_watch.watchers.smartrecruiters import (
    SmartRecruitersTargetWatcher,
    SmartRecruitersWatchResult,
    is_smartrecruiters_target,
    resolve_smartrecruiters_slug,
)
from app.company_watch.wise_eligibility import (
    CORRECTION_EXPLICIT_REFUSAL,
    CORRECTION_LOCAL_TRANSFER_ONLY,
    WISE_UNKNOWN_SPONSORSHIP_WARNING,
    detect_wise_sponsorship_correction,
    is_wise_smartrecruiters_source,
    wise_application_display_info,
)
from app.collectors.email_imap_client import (
    MESSAGE_KIND_HH,
    EmailAuthenticationError,
    EmailConnectionError,
    EmailIMAPClient,
)
from app.collectors.hh_email_collector import HHEmailCollector
from app.collectors.linkedin_email_collector import (
    LinkedInEmailCollectReport,
    LinkedInEmailCollector,
    LinkedInProcessedVacancy,
    LinkedInSyncDiagnostics,
)
from app.collectors.linkedin_email_parser import extract_email_text_parts, parse_linkedin_email
from app.collectors.title_filter import evaluate_title, is_mixed_senior_staff
from app.collectors.vacancy_collector import Collector, CollectorResult, NormalizedVacancy, VacancyCollector, vacancy_identity
from app.application.preparation_service import (
    ApplicationPreparationError,
    PreparedApplication,
    PreparationService,
)
from app.application.resume_cache_service import KNOWN_RESUME_NAMES, ResumeCacheService
from app.cover_letter_documents import resolve_cover_letter_artifact_paths
from app.memory_release import current_rss_mib, release_freed_heap
from app.config import Settings, application_prepare_enabled
from app.formatter import format_evaluation_ru
from app.llm_client import CoverLetterValidationError, LLMClient, LLMRequestError, LLMResponseError
from app.models import Decision, VacancyEvaluation
from app.prompt_loader import PromptLoadError, load_analysis_prompt
from app.resume_profiles import ResumeProfiles, load_resume_profiles
from app.skills_profile_loader import SkillsProfileLoadError, load_candidate_skills
from app.storage.seen_jobs import DEFAULT_DB_PATH, SeenJobsStorage
from app.storage.imap_checkpoint import ImapCheckpointStorage, ReadOnlyImapCheckpointStorage
from app.storage.pending_vacancies import PendingVacancyStorage
from app.storage.telegram_delivery import (
    ALLOWED_STATUSES,
    STATUS_APPLIED,
    STATUS_PREPARE_REQUESTED,
    STATUS_PREPARING,
    STATUS_PREPARED,
    STATUS_PREPARATION_FAILED,
    STATUS_SENT,
    STATUS_SKIPPED,
    STATUS_TARGET_SEND_PENDING,
    TARGET_SEND_CLAIM_STATUSES,
    TelegramDeliveryStorage,
)
from app.telegram.client import (
    APPLICATION_PREPARE_ACTION,
    REVIEW_DONE_CALLBACK_PREFIX,
    SALARY_ACTION,
    TelegramClient,
    TelegramMessageNotModifiedError,
    TelegramRequestError,
    _callback_data,
    build_action_buttons,
    build_archived_buttons,
    build_loading_buttons,
    build_loading_text,
    build_prepare_failed_buttons,
    build_prepared_application_buttons,
    build_ready_text,
    build_review_done_buttons,
    is_definite_non_delivery,
    map_source_to_code,
    parse_callback_data,
    parse_review_done_session_id,
    source_supports_application_prepare,
    validate_linkedin_job_url,
)
from app.telegram.destinations import (
    TelegramDestination,
    TelegramDestinationConfigError,
    configured_telegram_chat_ids,
    resolve_telegram_chat_id,
)
from app.telegram.resume_retrieval import handle_resume_retrieval
from app.telegram.cover_letter_actions import CoverLetterHandler, CoverLetterVacancy
from app.resume_policy import normalize_resume_variant_id
from app.telegram.application_prepare import (
    FAILED_TEXT,
    STARTING_TEXT,
    format_application_prepare_completed_text,
    format_review_done_response_text,
    format_review_done_terminal_text,
    run_explicit_application_prepare,
)
from app.application.autofill.greenhouse_url import is_canonical_greenhouse_hosted_url
from app.application.autofill.lever_url import is_canonical_lever_hosted_url
from app.application.autofill.ashby_url import is_canonical_ashby_hosted_url
from app.application.autofill.review_session import ReviewSessionRegistry, default_review_registry
from app.telegram.formatter import (
    card_display_sections,
    format_archived_vacancy_html,
    format_preparation_failed_html,
    format_preparation_interrupted_html,
    format_telegram_card_html,
)
from app.telegram.models import (
    TelegramDeliveryRecord,
    TelegramInlineButton,
    TelegramResumeCacheRecord,
    TelegramVacancyCard,
)
from app.vacancy_analyzer import VacancyAnalyzer
from app.application.autofill.cli import register_autofill_command

app = typer.Typer(help="Personal job vacancy analyzer.")
logger = logging.getLogger(__name__)

register_autofill_command(app)


def _load_vacancy_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Не удалось прочитать файл вакансии: {path}") from exc

    if not text.strip():
        raise ValueError("Файл вакансии пустой. Добавьте описание вакансии в UTF-8.")
    return text


def build_analyzer(settings: Settings) -> VacancyAnalyzer:
    llm_client = LLMClient(
        api_url=settings.llm_api_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
    )
    return VacancyAnalyzer(
        llm_client=llm_client,
        skills_loader=load_candidate_skills,
        prompt_loader=load_analysis_prompt,
        resume_profiles=_load_configured_resume_profiles(settings),
    )


def _resolved_resume_evaluation(evaluation):
    """Evaluation whose recommended resume is a registered profile (closest available for a missing
    variant such as ai_backend_ru); a stale "not configured" warning is dropped. Never invents a
    profile; on any registry problem the evaluation is returned unchanged."""
    from app.resume_profiles import is_missing_profile_warning, resolve_recommended_profile

    if evaluation is None:
        return evaluation
    try:
        settings = Settings()
        profiles = _load_configured_resume_profiles(settings)
        variant = evaluation.resume_variant or normalize_resume_variant_id(evaluation.recommended_resume.value)
        resolved, _note = resolve_recommended_profile(
            profiles, variant, getattr(settings, "candidate_preferred_language", "en") or "en")
    except Exception:  # noqa: BLE001 - display only; the stored evaluation stays as it is
        return evaluation
    if resolved is None:
        return evaluation
    warning = evaluation.resume_selection_warning
    if is_missing_profile_warning(warning):
        warning = None
    return evaluation.model_copy(update={"resume_variant": resolved, "resume_selection_warning": warning})


def _load_configured_resume_profiles(settings: Settings) -> ResumeProfiles:
    return load_resume_profiles(settings.resume_profiles_path)


@app.command("review")
def review(
    vacancy_file: Path = typer.Argument(..., help="Path to UTF-8 vacancy file."),
    json_output: bool = typer.Option(False, "--json", help="Print raw validated JSON."),
) -> None:
    try:
        vacancy_text = _load_vacancy_text(vacancy_file)
    except ValueError as exc:
        typer.secho(str(exc), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(
            f"Отсутствует обязательная конфигурация LLM: {exc}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2) from exc

    analyzer = build_analyzer(settings)
    try:
        result = analyzer.analyze(vacancy_text)
    except (SkillsProfileLoadError, PromptLoadError) as exc:
        typer.secho(f"Ошибка загрузки файлов: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    except LLMRequestError as exc:
        typer.secho(f"Ошибка LLM запроса: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    except LLMResponseError as exc:
        typer.secho(f"Ошибка валидации ответа LLM: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    if json_output:
        typer.echo(result.model_dump_json(indent=2))
        return

    typer.echo(format_evaluation_ru(result))


@app.command("collect-hh")
def collect_hh(
    limit: int = typer.Option(20, "--limit", min=1, help="Maximum new vacancies to analyze."),
    query: list[str] | None = typer.Option(None, "--query", help="Override default HH queries."),
    include_ignore: bool = typer.Option(False, "--include-ignore", help="Print IGNORE results too."),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(
            f"Отсутствует обязательная конфигурация LLM: {exc}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2) from exc

    analyzer = build_analyzer(settings)
    hh_client = HHClient(user_agent=settings.hh_user_agent)
    seen_jobs = SeenJobsStorage()
    collector = HHCollector(hh_client=hh_client, analyzer=analyzer, seen_jobs=seen_jobs)

    selected_queries = list(query) if query else list(DEFAULT_HH_QUERIES)
    report = collector.collect_and_analyze(queries=selected_queries, limit=limit)

    if report.successful_searches == 0:
        typer.secho("Не удалось выполнить поиск вакансий HH.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    _print_processed_results(report=report, include_ignore=include_ignore)
    _print_summary(report)


def _print_processed_results(report: HHCollectReport, include_ignore: bool) -> None:
    for item in report.processed:
        decision = item.evaluation.decision.value
        if decision not in {"STRONG_MATCH", "POTENTIAL_MATCH", "IGNORE"}:
            continue
        if decision == "IGNORE" and not include_ignore:
            continue

        stack_value = (
            f"{item.evaluation.match_percentage:.1f}%"
            if item.evaluation.match_percentage is not None
            else "n/a"
        )
        typer.echo(
            "\n".join(
                [
                    f"Решение: {decision}",
                    f"Вакансия: {item.title}",
                    f"Компания: {item.company}",
                    f"URL: {item.url}",
                    f"Совпадение по стеку: {stack_value}",
                    _format_short_list("Пробелы", item.evaluation.gaps, limit=3),
                    _format_short_list("Нюансы", item.evaluation.nuances, limit=3),
                    f"Рекомендуемое резюме: {item.evaluation.recommended_resume.value}",
                    "",
                ]
            ).strip()
        )


def _format_short_list(title: str, values: list[str], limit: int) -> str:
    cleaned = []
    seen = set()
    for value in values:
        normalized = " ".join(value.strip().split()).lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
        if len(cleaned) >= limit:
            break
    if not cleaned:
        return f"{title}: нет"
    rendered = [f"{title}:"]
    rendered.extend([f"- {item}" for item in cleaned])
    return "\n".join(rendered)


def _print_summary(report: HHCollectReport) -> None:
    typer.echo(
        "\n".join(
            [
                f"Найдено новых вакансий: {report.new_found}",
                f"Проанализировано: {report.analyzed}",
                f"Сильных совпадений: {report.strong_matches}",
                f"Потенциальных совпадений: {report.potential_matches}",
                f"Пропущено: {report.ignored}",
                f"Ошибок: {report.errors + report.search_errors}",
            ]
        )
    )


def _build_linkedin_email_collector(
    *,
    settings: Settings,
    analyzer: VacancyAnalyzer,
    seen_jobs: SeenJobsStorage,
    email_client: EmailIMAPClient,
    bootstrap_lookback_days: int | None = None,
    pending_store: PendingVacancyStorage | None = None,
) -> LinkedInEmailCollector:
    checkpoint_storage = ImapCheckpointStorage()
    kwargs = {
        "email_client": email_client,
        "analyzer": analyzer,
        "seen_jobs": seen_jobs,
    }
    signature = inspect.signature(LinkedInEmailCollector)
    parameters = signature.parameters
    if "checkpoint_storage" in parameters:
        kwargs["checkpoint_storage"] = checkpoint_storage
    if "incremental_enabled" in parameters:
        kwargs["incremental_enabled"] = settings.linkedin_email_incremental_enabled
    if "bootstrap_message_limit" in parameters:
        kwargs["bootstrap_message_limit"] = settings.linkedin_email_bootstrap_message_limit
    if "bootstrap_lookback_days" in parameters:
        kwargs["bootstrap_lookback_days"] = bootstrap_lookback_days or settings.linkedin_email_bootstrap_lookback_days
    if "batch_size" in parameters:
        kwargs["batch_size"] = settings.linkedin_email_batch_size
    if pending_store is not None and "pending_store" in parameters:
        kwargs["pending_store"] = pending_store
    return LinkedInEmailCollector(**kwargs)


def _build_email_client(settings: Settings, *, mark_as_read: bool | None = None) -> EmailIMAPClient:
    return EmailIMAPClient(
        host=settings.linkedin_email_imap_host,
        port=settings.linkedin_email_imap_port,
        username=settings.linkedin_email_username,
        password=settings.linkedin_email_password,
        folder=settings.linkedin_email_folder,
        search_days=settings.linkedin_email_search_days,
        mark_as_read=settings.linkedin_email_mark_as_read if mark_as_read is None else mark_as_read,
        socket_timeout_seconds=settings.linkedin_email_imap_timeout_seconds,
        collection_timeout_seconds=settings.linkedin_email_collection_timeout_seconds,
    )


def _build_hh_email_client(settings: Settings) -> EmailIMAPClient:
    """Same IMAP account as LinkedIn email, HH folder; never marks, moves or deletes mail."""
    return EmailIMAPClient(
        host=settings.linkedin_email_imap_host,
        port=settings.linkedin_email_imap_port,
        username=settings.linkedin_email_username,
        password=settings.linkedin_email_password,
        folder=settings.hh_email_folder,
        search_days=settings.hh_email_bootstrap_lookback_days,
        mark_as_read=False,
        socket_timeout_seconds=settings.linkedin_email_imap_timeout_seconds,
        collection_timeout_seconds=settings.linkedin_email_collection_timeout_seconds,
        message_kind=MESSAGE_KIND_HH,
    )


def _build_hh_email_collector(*, settings: Settings, pending_store, checkpoint_storage=None) -> HHEmailCollector:
    # Independent of LINKEDIN_EMAIL_MARK_AS_READ. Preview never marks (it never persists).
    return HHEmailCollector(
        _build_hh_email_client(settings),
        checkpoint_storage if checkpoint_storage is not None else ImapCheckpointStorage(),
        pending_store,
        bootstrap_lookback_days=settings.hh_email_bootstrap_lookback_days,
        bootstrap_message_limit=settings.hh_email_bootstrap_message_limit,
        batch_size=settings.hh_email_batch_size,
        mark_as_read=bool(getattr(settings, "hh_email_mark_as_read", False)),
    )


def _build_runtime_collectors(
    *,
    settings: Settings,
    analyzer: VacancyAnalyzer,
    seen_jobs: SeenJobsStorage,
    email_client: EmailIMAPClient,
    deliveries: TelegramDeliveryStorage | None = None,
    pending_store: PendingVacancyStorage | None = None,
) -> list[RuntimeCollector]:
    """Regular-run collectors. LINKEDIN_EMAIL_ENABLED=false only skips email discovery."""
    runtime_collectors: list[RuntimeCollector] = []
    if settings.linkedin_email_enabled:
        linkedin_collector = _build_linkedin_email_collector(
            settings=settings,
            analyzer=analyzer,
            seen_jobs=seen_jobs,
            email_client=email_client,
            pending_store=pending_store,
        )
        runtime_collectors.append(
            RuntimeCollector(
                name="linkedin-email",
                collect_fn=linkedin_collector.collect,
                diagnostics_fn=getattr(linkedin_collector, "last_sync_diagnostics", None),
            )
        )
    else:
        _run_log(
            "linkedin-email: disabled (LINKEDIN_EMAIL_ENABLED=false); skipping email discovery, ATS discovery continues",
            component="main",
        )
    if getattr(settings, "hh_email_enabled", False):
        if pending_store is None:
            _run_log("hh-email: unavailable (durable backlog required)", component="main")
        else:
            hh_collector = _build_hh_email_collector(settings=settings, pending_store=pending_store)
            runtime_collectors.append(RuntimeCollector(name=HH_SOURCE, collect_fn=hh_collector.collect,
                                                       hh_email=hh_collector))
    if settings.greenhouse_boards:
        greenhouse_collector = GreenhouseCollector(boards=settings.greenhouse_boards)
        runtime_collectors.append(RuntimeCollector(name="greenhouse", collect_fn=greenhouse_collector.collect))
    if getattr(settings, "habr_discovery_enabled", False):
        try:
            if deliveries is None:
                raise ValueError("Habr requires shared delivery history")
            from app.company_watch.manual_review import ManualReviewQuota

            habr_config = load_habr_config(settings.habr_discovery_config_path)
            habr = HabrDiscovery(habr_config,
                review_quota=ManualReviewQuota(deliveries, limit=habr_config.potential_review_daily_limit,
                    state_key=HABR_POTENTIAL_QUOTA_KEY,
                    timezone_name=getattr(settings, "linkedin_manual_review_timezone", "Pacific/Auckland")),
                was_sent=lambda vacancy: (
                    deliveries.get_message_ref(source="habr", external_id=vacancy.external_id,
                        chat_id=_telegram_destination_chat_id(settings)) is not None
                    or deliveries.get_history_status("habr", vacancy.external_id) in {STATUS_APPLIED, STATUS_SKIPPED}),
                eligible_decision=lambda decision: _meets_telegram_min_match(decision, settings.telegram.job_feed.min_match),
                log=_component_log("habr"))
            runtime_collectors.append(RuntimeCollector(name="habr", collect_fn=habr.collect, habr_discovery=habr))
        except Exception as exc:  # configuration failure must not disable other sources
            _run_log(f"Habr unavailable: configuration_error={type(exc).__name__}", component="habr")
    if getattr(settings, "uzum_discovery_enabled", False):
        try:
            if deliveries is None:
                raise ValueError("Uzum requires shared delivery history")
            uzum = UzumDiscovery(load_uzum_config(settings.uzum_discovery_config_path),
                was_delivered=lambda job_id: (
                    deliveries.get_message_ref(source="uzum", external_id=job_id,
                        chat_id=_telegram_destination_chat_id(settings)) is not None
                    or deliveries.get_history_status("uzum", job_id) in {STATUS_APPLIED, STATUS_SKIPPED}),
                log=_component_log("uzum"))
            runtime_collectors.append(RuntimeCollector(name="uzum", collect_fn=uzum.collect))
        except Exception as exc:
            _run_log(f"Uzum unavailable: configuration_error={type(exc).__name__}", component="uzum")
    return runtime_collectors


def _linkedin_account_key(username: str) -> str:
    digest = hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


@app.command("collect-linkedin-email")
def collect_linkedin_email(
    limit: int = typer.Option(20, "--limit", min=1, help="Maximum new vacancies to analyze."),
    include_ignore: bool = typer.Option(False, "--include-ignore", help="Print IGNORE results too."),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse emails and print metadata without LLM analysis and without mark seen.",
    ),
    rescan: bool = typer.Option(False, "--rescan", help="Run bounded historical scan without changing checkpoint."),
    reset_imap_checkpoint: bool = typer.Option(
        False,
        "--reset-imap-checkpoint",
        help="Reset saved IMAP UID checkpoint before collection.",
    ),
    since_days: int | None = typer.Option(
        None,
        "--since-days",
        min=1,
        help="Override bounded lookback window for bootstrap/rescan.",
    ),
    parser_trace: bool = typer.Option(False, "--parser-trace", help="Print detailed parser card-boundary diagnostics."),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(
            f"Отсутствует обязательная конфигурация LLM: {exc}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2) from exc

    analyzer = build_analyzer(settings)
    seen_jobs = SeenJobsStorage()
    email_client = _build_email_client(settings)
    collector = _build_linkedin_email_collector(
        settings=settings,
        analyzer=analyzer,
        seen_jobs=seen_jobs,
        email_client=email_client,
        bootstrap_lookback_days=since_days,
    )
    if reset_imap_checkpoint:
        collector.reset_checkpoint()

    try:
        report = collector.collect_and_analyze(
            limit=limit,
            dry_run=dry_run,
            skip_seen=True,
            mark_seen=True,
            analyze_in_dry_run=False,
            rescan=rescan,
        )
    except (EmailConnectionError, EmailAuthenticationError) as exc:
        _ = exc
        typer.secho("Ошибка подключения к почте LinkedIn alerts.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    if not dry_run:
        _sync_application_history(report.processed)
    diagnostics_method = getattr(collector, "last_sync_diagnostics", None)
    if callable(diagnostics_method):
        _print_linkedin_sync_diagnostics(diagnostics_method(), verbose=False, parser_trace=parser_trace)
    _print_linkedin_results(report=report, include_ignore=include_ignore, dry_run=dry_run)
    _print_linkedin_summary(report)


@app.command("collect-greenhouse")
def collect_greenhouse(
    limit: int = typer.Option(20, "--limit", min=1, help="Maximum new vacancies to analyze."),
    board: list[str] | None = typer.Option(None, "--board", help="Board slug or full board URL."),
    include_ignore: bool = typer.Option(False, "--include-ignore", help="Print IGNORE results too."),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(
            f"Отсутствует обязательная конфигурация LLM: {exc}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2) from exc

    selected_boards = list(board) if board else list(settings.greenhouse_boards)
    if not selected_boards:
        typer.secho(
            "GREENHOUSE_BOARDS не задан. Укажите --board или GREENHOUSE_BOARDS в .env.",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2)

    analyzer = build_analyzer(settings)
    seen_jobs = SeenJobsStorage()
    collector = GreenhouseCollector(boards=selected_boards)
    try:
        collected = collector.collect()
    except GreenhouseCollectionError as exc:
        typer.secho(f"Ошибка Greenhouse collection: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    report, _per_source, _analysis = _analyze_collected_vacancies(
        analyzer=analyzer,
        seen_jobs=seen_jobs,
        vacancies=collected,
        limit=limit,
        skip_seen=True,
        mark_seen=True,
    )
    _sync_application_history(report.processed)
    _print_linkedin_results(report=report, include_ignore=include_ignore, dry_run=False)
    _print_linkedin_summary(report)


def _console_safe_text(value: object, *, encoding: str | None = None) -> str:
    text = "" if value is None else str(value)
    resolved = encoding or getattr(sys.stdout, "encoding", None) or "utf-8"
    return text.encode(resolved, errors="replace").decode(resolved, errors="replace")


def _safe_echo(message: str = "", *, err: bool = False) -> None:
    typer.echo(_console_safe_text(message), err=err)


@app.command("collect-target-companies-greenhouse")
def collect_target_companies_greenhouse(
    config: Path = typer.Option(
        DEFAULT_TARGET_COMPANIES_PATH,
        "--config",
        help="Path to target companies YAML.",
    ),
    show_vacancies: bool = typer.Option(
        False,
        "--show-vacancies",
        help="Print vacancies to the console.",
    ),
    limit: int = typer.Option(
        30,
        "--limit",
        min=1,
        help="Max vacancies to print to the console.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        help="Write all vacancies to a UTF-8 JSONL file.",
    ),
    titles_by_company: bool = typer.Option(
        False,
        "--titles-by-company",
        help="Print grouped vacancy titles by company.",
    ),
    titles_limit_per_company: int = typer.Option(
        30,
        "--titles-limit-per-company",
        min=1,
        help="Max titles to print per company.",
    ),
    company: list[str] | None = typer.Option(
        None,
        "--company",
        help="Run only these company names. Repeatable.",
    ),
    debug_errors: bool = typer.Option(
        False,
        "--debug-errors",
        help="Print detailed Greenhouse error diagnostics.",
    ),
    max_attempts: int = typer.Option(
        3,
        "--max-attempts",
        min=1,
        help="Max Greenhouse board request attempts per company.",
    ),
    delay_seconds: float = typer.Option(
        1.0,
        "--delay-seconds",
        min=0.0,
        help="Delay in seconds between Greenhouse companies.",
    ),
) -> None:
    try:
        loaded = load_target_companies_config(config)
    except TargetCompaniesConfigLoadError as exc:
        typer.secho(_console_safe_text(str(exc)), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    try:
        selected_companies = _select_target_companies(loaded.companies, company)
    except ValueError as exc:
        typer.secho(_console_safe_text(str(exc)), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    greenhouse_count = sum(1 for item in selected_companies if is_greenhouse_target(item))
    result = GreenhouseTargetWatcher(
        max_attempts=max_attempts,
        delay_between_companies_seconds=delay_seconds,
    ).watch(selected_companies)

    _safe_echo(f"Companies in config: {len(loaded.companies)}")
    if company:
        _safe_echo(f"Selected companies: {len(selected_companies)}")
    _safe_echo(f"Greenhouse companies: {greenhouse_count}")
    _safe_echo(f"Raw vacancies fetched: {result.raw_fetched}")
    _safe_echo(f"Vacancies after filtering: {len(result.vacancies)}")
    _safe_echo(f"Vacancies found: {len(result.vacancies)}")
    _safe_echo(f"Errors: {len(result.errors)}")

    _safe_echo("")
    _safe_echo("Vacancies by company:")
    vacancy_counts: dict[str, int] = {}
    for vacancy in result.vacancies:
        name = vacancy.company or "unknown"
        vacancy_counts[name] = vacancy_counts.get(name, 0) + 1
    if vacancy_counts:
        for name in sorted(vacancy_counts):
            _safe_echo(f"  {name}: {vacancy_counts[name]}")
    else:
        _safe_echo("  (none)")

    _safe_echo("")
    _safe_echo("Errors by company:")
    _print_company_errors(result.errors, debug=debug_errors)

    if titles_by_company:
        _print_titles_by_company(
            vacancies=result.vacancies,
            vacancy_counts=vacancy_counts,
            limit=titles_limit_per_company,
        )

    if show_vacancies:
        visible = result.vacancies[:limit]
        for vacancy in visible:
            _safe_echo("")
            _safe_echo(f"company: {vacancy.company or ''}")
            _safe_echo(f"title: {vacancy.title}")
            _safe_echo(f"location: {vacancy.location or ''}")
            _safe_echo(f"url: {vacancy.url}")
            _safe_echo(f"source: {vacancy.source}")
            _safe_echo(f"external_id: {vacancy.external_id}")
        if len(result.vacancies) > limit:
            _safe_echo("")
            _safe_echo(
                f"Showing {limit} of {len(result.vacancies)} vacancies. "
                "Use --limit or --output to inspect more."
            )

    if output is not None:
        try:
            with output.open("w", encoding="utf-8") as handle:
                for vacancy in result.vacancies:
                    payload = {
                        "company": vacancy.company,
                        "title": vacancy.title,
                        "location": vacancy.location,
                        "url": vacancy.url,
                        "source": vacancy.source,
                        "external_id": vacancy.external_id,
                        "description": vacancy.description,
                    }
                    handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError as exc:
            typer.secho(
                _console_safe_text(f"Cannot write output file: {output}"),
                err=True,
                fg=typer.colors.RED,
            )
            raise typer.Exit(code=1) from exc
        _safe_echo("")
        _safe_echo(f"Wrote {len(result.vacancies)} vacancies to {output}")


_ANALYZE_SORT_CHOICES = ("source-order", "score")
_ANALYZE_SELECTION_ORDER_CHOICES = ("source", "relevance")
_ANALYZE_DECISION_CHOICES = tuple(item.value for item in Decision)
_ANALYZE_FEASIBILITY_CHOICES = FEASIBILITY_LABELS
_ANALYZE_RECOMMENDATION_CHOICES = RECOMMENDATION_LABELS
_ANALYZE_SENIORITY_CHOICES = SENIORITY_LABELS
_RUN_TARGET_COMPANY_ANALYZE_LIMIT = 30
_RUN_TARGET_COMPANY_ANALYZE_LIMIT_PER_COMPANY = 10


@app.command("analyze-target-companies-greenhouse")
def analyze_target_companies_greenhouse(
    config: Path = typer.Option(
        DEFAULT_TARGET_COMPANIES_PATH,
        "--config",
        help="Path to target companies YAML.",
    ),
    company: list[str] | None = typer.Option(
        None,
        "--company",
        help="Analyze only these company names. Repeatable.",
    ),
    analyze_limit: int = typer.Option(
        30,
        "--analyze-limit",
        "--limit",
        min=1,
        help="Max vacancies to analyze. Safety guard against large LLM batches.",
    ),
    analyze_limit_per_company: int | None = typer.Option(
        None,
        "--analyze-limit-per-company",
        min=1,
        help="Max vacancies to analyze per company after prefilter.",
    ),
    selection_order: str | None = typer.Option(
        None,
        "--selection-order",
        help="How to pick vacancies inside a company: source or relevance. "
        "Default is source, or relevance when --analyze-limit-per-company is set.",
    ),
    show_selection_ranking: bool = typer.Option(
        False,
        "--show-selection-ranking",
        help="Print pre-analysis ranking for selected vacancies.",
    ),
    sort_by: str = typer.Option(
        "source-order",
        "--sort-by",
        help="Sort analyzed results by source-order or score.",
    ),
    min_score: float | None = typer.Option(
        None,
        "--min-score",
        help="Show only analyzed vacancies with score >= this value.",
    ),
    decision: list[str] | None = typer.Option(
        None,
        "--decision",
        help="Show only these decisions. Repeatable.",
    ),
    feasibility: list[str] | None = typer.Option(
        None,
        "--feasibility",
        help="Show only these application feasibility values. Repeatable.",
    ),
    recommendation: list[str] | None = typer.Option(
        None,
        "--recommendation",
        help="Show only these application recommendations. Repeatable.",
    ),
    seniority: list[str] | None = typer.Option(
        None,
        "--seniority",
        help="Show only these seniority labels. Repeatable.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        help="Write filtered analysis results to a UTF-8 JSON file.",
    ),
    cache: Path = typer.Option(
        DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH,
        "--cache",
        help="Path to Target Companies analysis cache JSON.",
    ),
    no_cache: bool = typer.Option(
        False,
        "--no-cache",
        help="Disable reading and writing the analysis cache.",
    ),
    refresh_cache: bool = typer.Option(
        False,
        "--refresh-cache",
        help="Ignore existing cache entries, but write new results.",
    ),
) -> None:
    try:
        sort_by_normalized = _normalize_analyze_sort_by(sort_by)
        selected_decisions = _normalize_analyze_decisions(decision)
        selected_feasibilities = _normalize_analyze_feasibilities(feasibility)
        selected_recommendations = _normalize_analyze_recommendations(recommendation)
        selected_seniorities = _normalize_analyze_seniorities(seniority)
        selection_order_normalized = _normalize_analyze_selection_order(
            selection_order,
            per_company_limit=analyze_limit_per_company is not None,
        )
    except ValueError as exc:
        typer.secho(_console_safe_text(str(exc)), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    try:
        loaded = load_target_companies_config(config)
    except TargetCompaniesConfigLoadError as exc:
        typer.secho(_console_safe_text(str(exc)), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    try:
        selected_companies = _select_target_companies(loaded.companies, company)
    except ValueError as exc:
        typer.secho(_console_safe_text(str(exc)), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    try:
        constraints = load_candidate_constraints(DEFAULT_CANDIDATE_CONSTRAINTS_PATH)
    except CandidateConstraintsLoadError as exc:
        typer.secho(_console_safe_text(str(exc)), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    greenhouse_count = sum(1 for item in selected_companies if is_greenhouse_target(item))
    watch_result = GreenhouseTargetWatcher().watch(selected_companies)
    to_analyze = _select_target_company_analysis_vacancies(
        watch_result.vacancies,
        analyze_limit=analyze_limit,
        analyze_limit_per_company=analyze_limit_per_company,
        selection_order=selection_order_normalized,
    )
    selected_by_company = _count_vacancies_by_company(to_analyze)

    _safe_echo(f"Companies in config: {len(loaded.companies)}")
    if company:
        _safe_echo(f"Selected companies: {len(selected_companies)}")
    _safe_echo(f"Greenhouse companies: {greenhouse_count}")
    _safe_echo(f"Raw vacancies fetched: {watch_result.raw_fetched}")
    _safe_echo(f"Vacancies after prefilter: {len(watch_result.vacancies)}")
    _safe_echo("Selected for analysis by company:")
    if selected_by_company:
        for name in sorted(selected_by_company):
            _safe_echo(f"  {name}: {selected_by_company[name]}")
    else:
        _safe_echo("  (none)")
    if analyze_limit_per_company is None:
        _safe_echo(f"Analyzing {len(to_analyze)} vacancies (analyze-limit: {analyze_limit})")
    else:
        _safe_echo(
            f"Analyzing {len(to_analyze)} vacancies "
            f"(analyze-limit: {analyze_limit}, analyze-limit-per-company: {analyze_limit_per_company}, "
            f"selection-order: {selection_order_normalized})"
        )
    if show_selection_ranking:
        _print_target_company_selection_ranking(to_analyze)

    read_cache = not no_cache and not refresh_cache
    write_cache = not no_cache
    analysis_cache: TargetCompanyAnalysisCache | None = None
    if read_cache or write_cache:
        analysis_cache = TargetCompanyAnalysisCache(cache)
        analysis_cache.load()

    analyzer = None
    companies_by_name = {item.name.casefold(): item for item in selected_companies}

    def get_analyzer():
        nonlocal analyzer
        if analyzer is not None:
            return analyzer
        try:
            settings = Settings()
        except ValidationError as exc:
            typer.secho(
                _console_safe_text(f"Missing required LLM configuration: {exc}"),
                err=True,
                fg=typer.colors.RED,
            )
            raise typer.Exit(code=2) from exc
        try:
            analyzer = build_analyzer(settings)
        except (SkillsProfileLoadError, PromptLoadError) as exc:
            typer.secho(
                _console_safe_text(f"Failed to load analysis files: {exc}"),
                err=True,
                fg=typer.colors.RED,
            )
            raise typer.Exit(code=1) from exc
        return analyzer

    analyzed_items, analyze_stats = _analyze_target_company_vacancies(
        to_analyze,
        get_analyzer=get_analyzer,
        constraints=constraints,
        companies_by_name=companies_by_name,
        analysis_cache=analysis_cache,
        read_cache=read_cache,
        write_cache=write_cache,
    )
    cache_hits = analyze_stats.cache_hits
    cache_misses = analyze_stats.cache_misses
    analysis_errors = analyze_stats.analysis_errors
    decision_counts_before: dict[str, int] = {name: 0 for name in _ANALYZE_DECISION_CHOICES}
    analyzed_by_company: dict[str, int] = {}
    for item in analyzed_items:
        if item.evaluation is None:
            continue
        decision_counts_before[item.evaluation.decision.value] = (
            decision_counts_before.get(item.evaluation.decision.value, 0) + 1
        )
        company_name = item.vacancy.company or "unknown"
        analyzed_by_company[company_name] = analyzed_by_company.get(company_name, 0) + 1

    filters_applied = (
        min_score is not None
        or bool(selected_decisions)
        or bool(selected_feasibilities)
        or bool(selected_recommendations)
        or bool(selected_seniorities)
    )
    shown_items = _filter_target_company_analysis_items(
        _sort_target_company_analysis_items(analyzed_items, sort_by=sort_by_normalized),
        min_score=min_score,
        decisions=selected_decisions,
        feasibilities=selected_feasibilities,
        recommendations=selected_recommendations,
        seniorities=selected_seniorities,
    )
    decision_counts_after = {name: 0 for name in _ANALYZE_DECISION_CHOICES}
    feasibility_counts_before = {name: 0 for name in _ANALYZE_FEASIBILITY_CHOICES}
    feasibility_counts_after = {name: 0 for name in _ANALYZE_FEASIBILITY_CHOICES}
    recommendation_counts_before = {name: 0 for name in _ANALYZE_RECOMMENDATION_CHOICES}
    recommendation_counts_after = {name: 0 for name in _ANALYZE_RECOMMENDATION_CHOICES}
    seniority_counts_before = {name: 0 for name in _ANALYZE_SENIORITY_CHOICES}
    seniority_counts_after = {name: 0 for name in _ANALYZE_SENIORITY_CHOICES}
    for item in analyzed_items:
        if item.feasibility is not None:
            feasibility_counts_before[item.feasibility.label] = (
                feasibility_counts_before.get(item.feasibility.label, 0) + 1
            )
        if item.recommendation is not None:
            recommendation_counts_before[item.recommendation.label] = (
                recommendation_counts_before.get(item.recommendation.label, 0) + 1
            )
        if item.seniority is not None:
            seniority_counts_before[item.seniority.label] = (
                seniority_counts_before.get(item.seniority.label, 0) + 1
            )
    for item in shown_items:
        if item.evaluation is None:
            continue
        decision_counts_after[item.evaluation.decision.value] = (
            decision_counts_after.get(item.evaluation.decision.value, 0) + 1
        )
        if item.feasibility is not None:
            feasibility_counts_after[item.feasibility.label] = (
                feasibility_counts_after.get(item.feasibility.label, 0) + 1
            )
        if item.recommendation is not None:
            recommendation_counts_after[item.recommendation.label] = (
                recommendation_counts_after.get(item.recommendation.label, 0) + 1
            )
        if item.seniority is not None:
            seniority_counts_after[item.seniority.label] = (
                seniority_counts_after.get(item.seniority.label, 0) + 1
            )

    for item in shown_items:
        if item.evaluation is None:
            _safe_echo("")
            _safe_echo(f"[ERROR] {item.vacancy.company or 'unknown'} - {item.vacancy.title}")
            _safe_echo(f"Error: {item.error or 'analysis failed'}")
            continue
        _print_target_company_analysis_vacancy(
            item.vacancy,
            item.evaluation,
            feasibility=item.feasibility,
            recommendation=item.recommendation,
            seniority=item.seniority,
            delivery_selection=item.delivery_selection,
        )

    analyzed_count = sum(decision_counts_before.values())
    _safe_echo("")
    _safe_echo(f"Vacancies after prefilter: {len(watch_result.vacancies)}")
    _safe_echo(f"Vacancies analyzed: {analyzed_count}")
    _safe_echo(f"Cache hits: {cache_hits}")
    _safe_echo(f"Cache misses: {cache_misses}")
    _safe_echo(f"Results shown: {len(shown_items)}")
    _safe_echo(f"Watcher errors: {len(watch_result.errors)}")
    if analysis_errors:
        _safe_echo(f"Analysis errors: {analysis_errors}")

    _safe_echo("")
    _safe_echo("Decisions:")
    _print_decision_counts(decision_counts_before)
    _safe_echo("")
    _safe_echo("Feasibility:")
    _print_named_counts(feasibility_counts_before, _ANALYZE_FEASIBILITY_CHOICES)
    if filters_applied:
        _safe_echo("")
        _safe_echo("Decisions after filters:")
        _print_decision_counts(decision_counts_after)
        _safe_echo("")
        _safe_echo("Feasibility after filters:")
        _print_named_counts(feasibility_counts_after, _ANALYZE_FEASIBILITY_CHOICES)

    _safe_echo("")
    _safe_echo("Recommendations:")
    _print_named_counts(recommendation_counts_before, _ANALYZE_RECOMMENDATION_CHOICES)
    if filters_applied:
        _safe_echo("")
        _safe_echo("Recommendations after filters:")
        _print_named_counts(recommendation_counts_after, _ANALYZE_RECOMMENDATION_CHOICES)

    _safe_echo("")
    _safe_echo("Seniority:")
    _print_named_counts(seniority_counts_before, _ANALYZE_SENIORITY_CHOICES)
    if filters_applied:
        _safe_echo("")
        _safe_echo("Seniority after filters:")
        _print_named_counts(seniority_counts_after, _ANALYZE_SENIORITY_CHOICES)

    _safe_echo("")
    _safe_echo("Analyzed by company:")
    if analyzed_by_company:
        for name in sorted(analyzed_by_company):
            _safe_echo(f"  {name}: {analyzed_by_company[name]}")
    else:
        _safe_echo("  (none)")

    _safe_echo("")
    _safe_echo("Errors by company:")
    _print_company_errors(watch_result.errors, debug=False)

    if output is not None:
        document = {
            "vacancies": [_target_company_analysis_payload(item) for item in shown_items],
            "errors": [
                {
                    "company_name": item.company_name,
                    "message": item.message,
                    "slug": item.slug,
                    "endpoint": item.endpoint,
                    "status_code": item.status_code,
                    "error_type": item.error_type,
                    "attempts": item.attempts,
                    "response_snippet": item.response_snippet,
                }
                for item in watch_result.errors
            ],
        }
        try:
            output.write_text(
                json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            typer.secho(
                _console_safe_text(f"Cannot write output file: {output}"),
                err=True,
                fg=typer.colors.RED,
            )
            raise typer.Exit(code=1) from exc
        _safe_echo("")
        _safe_echo(f"Wrote {len(shown_items)} analyzed vacancies to {output}")


@dataclass
class _TargetCompanyAnalysisItem:
    vacancy: NormalizedVacancy
    evaluation: VacancyEvaluation | None
    error: str | None = None
    feasibility: ApplicationFeasibility | None = None
    recommendation: ApplicationRecommendation | None = None
    seniority: SeniorityClassification | None = None
    from_cache: bool = False
    delivery_selection: DeliverySelection | None = None

    @property
    def score(self) -> float | None:
        if self.evaluation is None:
            return None
        return self.evaluation.match_percentage


@dataclass
class _TargetCompanyAnalyzeStats:
    cache_hits: int = 0
    cache_misses: int = 0
    analysis_errors: int = 0


@dataclass
class _ProviderFunnelCounts:
    """Value-free per-provider counters for the Target Companies cycle.

    Only counts, never titles/URLs/candidate data/error text, so this is safe
    to log at any verbosity (TASK-089).
    """

    configured_companies: int = 0
    raw_fetched: int = 0
    title_prefilter_pass: int = 0
    watcher_errors: int = 0
    post_gate_candidates: int = 0
    selected: int = 0
    analyzed: int = 0
    sent: int = 0


@dataclass
class _TargetCompanyOutcomeCounts:
    """Value-free aggregate outcome counters for a Target Companies cycle.

    Buckets reuse existing terminal reasons from `recommend_application`/
    `_should_send_target_company_item` — this only labels them, it does not
    add new eligibility policy. Counts only, never titles/URLs/candidate
    data/error text/company names.
    """

    eligible: int = 0
    sent: int = 0
    send_errors: int = 0
    llm_ignore: int = 0
    cached_skip: int = 0
    excluded_seniority: int = 0
    missing_languages: int = 0
    work_auth: int = 0
    analysis_error: int = 0
    other_skip: int = 0
    retained: int = 0


@dataclass
class _TargetCompaniesCycleResult:
    enabled: bool
    skip_reason: str | None = None
    chat_id: str | None = None
    watched: int = 0
    dropped_delivered: int = 0
    dropped_cached_skip: int = 0
    dropped_unsupported_form: int = 0
    dropped_domain_policy: int = 0
    dropped_retained: int = 0
    selected: int = 0
    analyzed: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    sent: int = 0
    send_errors: int = 0
    provider_funnels: dict[str, _ProviderFunnelCounts] = field(default_factory=dict)
    outcome_counts: _TargetCompanyOutcomeCounts = field(default_factory=_TargetCompanyOutcomeCounts)


def _analyze_target_company_vacancy(
    vacancy: NormalizedVacancy,
    *,
    get_analyzer: Callable[[], VacancyAnalyzer],
    constraints: CandidateConstraints,
    companies_by_name: dict[str, TargetCompany],
    analysis_cache: TargetCompanyAnalysisCache | None,
    read_cache: bool,
    write_cache: bool,
) -> _TargetCompanyAnalysisItem:
    if read_cache and analysis_cache is not None:
        cached = analysis_cache.get(vacancy)
        if cached is not None:
            current = _current_target_company_policy(
                vacancy, evaluation=cached.evaluation, constraints=constraints,
                companies_by_name=companies_by_name, from_cache=True,
            )
            if write_cache and analysis_cache.refresh_policy(vacancy, feasibility=current.feasibility,
                    recommendation=current.recommendation, seniority=current.seniority,
                    delivery_selection=current.delivery_selection.to_record()):
                analysis_cache.save()
            return current

    try:
        evaluation = get_analyzer().analyze(
            vacancy.to_analysis_text(),
            content_completeness="FULL",
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("%s vacancy %s failed: %s", vacancy.source, vacancy.external_id, exc)
        return _TargetCompanyAnalysisItem(vacancy=vacancy, evaluation=None, error=str(exc))

    item = _current_target_company_policy(
        vacancy, evaluation=evaluation, constraints=constraints, companies_by_name=companies_by_name,
    )
    if write_cache and analysis_cache is not None:
        analysis_cache.put(vacancy, evaluation=evaluation, feasibility=item.feasibility,
                           recommendation=item.recommendation, seniority=item.seniority,
                           delivery_selection=item.delivery_selection.to_record())
        analysis_cache.save()
    return item


def _current_target_company_policy(
    vacancy: NormalizedVacancy, *, evaluation: VacancyEvaluation,
    constraints: CandidateConstraints, companies_by_name: dict[str, TargetCompany],
    from_cache: bool = False,
) -> _TargetCompanyAnalysisItem:
    """Refresh derived policy in memory; preserve cached technical scores/CVs."""
    evaluation = apply_cached_technical_evidence(vacancy, evaluation)
    assessment = assess_application_feasibility(
        vacancy_text=vacancy.to_analysis_text(),
        location=vacancy.location,
        visa_sponsorship=evaluation.visa_sponsorship,
        relocation_support=evaluation.relocation_support,
        remote_type=evaluation.remote_type,
        work_authorization_requirement=evaluation.work_authorization_requirement,
        language_requirements=evaluation.language_requirements,
        location_restrictions=evaluation.location_restrictions,
    )
    wise_correction = None
    if is_wise_smartrecruiters_source(vacancy.source):
        wise_correction = detect_wise_sponsorship_correction(vacancy.to_analysis_text())
        if wise_correction is not None:
            # The shared scan false-positives on "visa sponsorship" inside
            # the refusal/transfer/local-only wording. Reclassify from the
            # original normalized facts only: no raw text or restriction is
            # rescanned, so no denial can be re-read as a positive signal.
            # The original restriction list is restored after classification.
            corrected = assess_application_feasibility(
                location=vacancy.location,
                visa_sponsorship=wise_correction.visa_override or assessment.visa_sponsorship,
                relocation_support=wise_correction.relocation_override or assessment.relocation_support,
                remote_type=assessment.remote_type,
                work_authorization_requirement=assessment.work_authorization_requirement,
                language_requirements=assessment.language_requirements,
                alternative_remote_route=assessment.alternative_remote_route,
            )
            assessment = dataclass_replace(corrected, location_restrictions=assessment.location_restrictions,
                remote_type=assessment.remote_type, work_authorization_requirement=assessment.work_authorization_requirement,
                geographic_restriction_verified=assessment.geographic_restriction_verified,
                work_authorization_verified=assessment.work_authorization_verified,
                unverified_restriction_flags=assessment.unverified_restriction_flags)
    target_company = companies_by_name.get((vacancy.company or "").casefold())
    seniority_result = classify_seniority(vacancy.title)
    recommendation_result = recommend_application(
        decision=evaluation.decision,
        feasibility=assessment,
        constraints=constraints,
        company=target_company,
        location=vacancy.location,
        seniority=seniority_result,
    )
    if wise_correction is not None and recommendation_result.label != RECOMMENDATION_SKIP:
        if (wise_correction.category == CORRECTION_EXPLICIT_REFUSAL and constraints.requires_visa_sponsorship
                and not assessment.alternative_remote_route):
            # Keep the Wise-specific qualified-refusal guard as well as the
            # shared policy. Never turn visa transfer into general sponsorship.
            recommendation_result = ApplicationRecommendation(
                label=RECOMMENDATION_SKIP,
                reasons=["Wise posting explicitly states visa sponsorship is not offered"],
            )
        elif (
            wise_correction.category == CORRECTION_LOCAL_TRANSFER_ONLY
            and recommendation_result.label == RECOMMENDATION_APPLY_NOW
        ):
            # Only APPLY_NOW is demoted; technical IGNORE, seniority,
            # language and work-auth SKIPs were returned above untouched.
            # Candidate's local status is unknown: other boosts (remote,
            # relocation) must not promote a local/transfer-only posting.
            recommendation_result = ApplicationRecommendation(
                label=RECOMMENDATION_CHECK_MANUALLY,
                reasons=["Wise posting is local-candidates/visa-transfer-only; check eligibility manually"],
            )
    return _TargetCompanyAnalysisItem(
        vacancy=vacancy,
        evaluation=evaluation,
        feasibility=assessment,
        recommendation=recommendation_result,
        seniority=seniority_result,
        from_cache=from_cache,
        delivery_selection=select_delivery(vacancy, evaluation, assessment, company=target_company,
                                           recommendation=recommendation_result),
    )


def _analyze_target_company_vacancies(
    vacancies: list[NormalizedVacancy],
    *,
    get_analyzer: Callable[[], VacancyAnalyzer],
    constraints: CandidateConstraints,
    companies_by_name: dict[str, TargetCompany],
    analysis_cache: TargetCompanyAnalysisCache | None,
    read_cache: bool,
    write_cache: bool,
) -> tuple[list[_TargetCompanyAnalysisItem], _TargetCompanyAnalyzeStats]:
    stats = _TargetCompanyAnalyzeStats()
    analyzed_items: list[_TargetCompanyAnalysisItem] = []
    for vacancy in vacancies:
        item = _analyze_target_company_vacancy(
            vacancy,
            get_analyzer=get_analyzer,
            constraints=constraints,
            companies_by_name=companies_by_name,
            analysis_cache=analysis_cache,
            read_cache=read_cache,
            write_cache=write_cache,
        )
        if item.from_cache:
            stats.cache_hits += 1
        else:
            stats.cache_misses += 1
            if item.error is not None:
                stats.analysis_errors += 1
        analyzed_items.append(item)
    return analyzed_items, stats


def _is_unchanged_cached_skip(
    vacancy: NormalizedVacancy,
    analysis_cache: TargetCompanyAnalysisCache | None,
    *, constraints: CandidateConstraints, companies_by_name: dict[str, TargetCompany],
) -> bool:
    if analysis_cache is None:
        return False
    cached = analysis_cache.get(vacancy)
    if cached is None:
        return False
    current = _current_target_company_policy(
        vacancy, evaluation=cached.evaluation, constraints=constraints, companies_by_name=companies_by_name,
    )
    return current.recommendation.label == RECOMMENDATION_SKIP


def _has_unchanged_cached_analysis(
    vacancy: NormalizedVacancy,
    analysis_cache: TargetCompanyAnalysisCache | None,
) -> bool:
    """True when the description-hash-keyed cache already has a result.

    Used only to deprioritize (never exclude) a candidate during selection —
    cached SKIP entries are dropped earlier by `_is_unchanged_cached_skip`,
    so a hit here is always a non-SKIP result that must stay selectable for
    Telegram delivery retry.
    """
    if analysis_cache is None:
        return False
    return analysis_cache.get(vacancy) is not None


_TARGET_COMPANY_GREENHOUSE_SOURCE_PREFIX = "target_company:greenhouse:"
_TARGET_COMPANY_LEVER_SOURCE_PREFIX = "target_company:lever:"
_TARGET_COMPANY_ASHBY_SOURCE_PREFIX = "target_company:ashby:"
_TARGET_COMPANY_SMARTRECRUITERS_SOURCE_PREFIX = "target_company:smartrecruiters:"
_GREENHOUSE_HOSTED_HOST_SUFFIX = ".greenhouse.io"
_GREENHOUSE_HOSTED_HOST_EXACT = "greenhouse.io"
_LEVER_HOSTED_HOST_SUFFIX = ".lever.co"
_LEVER_HOSTED_HOST_EXACT = "lever.co"
_ASHBY_HOSTED_HOST_EXACT = "jobs.ashbyhq.com"
_SMARTRECRUITERS_HOSTED_HOST_EXACT = "jobs.smartrecruiters.com"
# This Target Companies integration is approved for Wise only: any other
# SmartRecruiters board (e.g. Canva, already configured elsewhere) must be
# ignored at runtime even if present in target_companies.yaml.
_APPROVED_SMARTRECRUITERS_BOARD_SLUGS = frozenset({"wise"})


def _has_unconfirmed_application_form(vacancy: NormalizedVacancy) -> bool:
    """Stage 1 delivery gate only: True when we cannot yet confirm the
    application form is supported without a browser (see
    `greenhouse_url.is_canonical_greenhouse_hosted_url`,
    `lever_url.is_canonical_lever_hosted_url`, and
    `ashby_url.is_canonical_ashby_hosted_url`). This is not a
    recommendation and must never be treated as SKIP — a custom-domain
    Greenhouse embed may still work once an adapter/heuristic can confirm
    it; we just can't tell before Telegram delivery today. For Ashby there
    is no autofill adapter at all yet: a recognized canonical public job URL
    is only a delivery eligibility signal (this is Ashby's own job-board
    shape, safe to send), never confirmation that an Ashby application-form
    adapter exists or that autofill is supported. The gate below recognizes Wise's own
    public posting URL shape (jobs.smartrecruiters.com/Wise/{posting-id})
    for the matching vacancy external_id as a delivery signal. The registered
    Wise Prepare path separately revalidates fresh identity and the rendered form.
    """
    if vacancy.source == DATACOM_SOURCE:
        # Public discovery link only; never a Workable Prepare capability.
        return not is_datacom_vacancy_url(vacancy.url, vacancy.external_id)
    if vacancy.source.startswith(_TARGET_COMPANY_LEVER_SOURCE_PREFIX):
        return not is_canonical_lever_hosted_url(vacancy.url)
    if vacancy.source.startswith(_TARGET_COMPANY_ASHBY_SOURCE_PREFIX):
        return not is_canonical_ashby_hosted_url(vacancy.url)
    if vacancy.source.startswith(_TARGET_COMPANY_SMARTRECRUITERS_SOURCE_PREFIX):
        return not (
            is_wise_smartrecruiters_source(vacancy.source)
            and _is_canonical_wise_smartrecruiters_url(vacancy.url, posting_id=vacancy.external_id)
        )
    return not is_canonical_greenhouse_hosted_url(vacancy.url)


def _is_canonical_wise_smartrecruiters_url(url: str, *, posting_id: str) -> bool:
    """True only for `https://jobs.smartrecruiters.com/Wise/{posting_id}[-slug]`.

    Rejects the api.smartrecruiters.com host, /apply or referral paths, any
    other SmartRecruiters board, and any posting id mismatch — this is a
    delivery eligibility signal only, never application-form confirmation.
    """
    if not url or not posting_id or not posting_id.strip():
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    # Exact netloc rejects userinfo and explicit ports.
    if parsed.netloc != _SMARTRECRUITERS_HOSTED_HOST_EXACT:
        return False
    if parsed.query or parsed.fragment:
        return False
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 2:
        return False
    board_part, posting_part = parts
    if board_part != "Wise":
        return False
    return posting_part == posting_id or posting_part.startswith(f"{posting_id}-")


def _target_company_form_provider(source: str) -> str:
    """Deterministic ATS classification from the discovery source prefix.

    Falls back to "unknown" for any source outside the Target Companies
    watchers so the diagnostic never guesses at an unrecognized provider.
    """
    if source == DATACOM_SOURCE:
        return "workable"
    if source.startswith(_TARGET_COMPANY_GREENHOUSE_SOURCE_PREFIX):
        return "greenhouse"
    if source.startswith(_TARGET_COMPANY_LEVER_SOURCE_PREFIX):
        return "lever"
    if source.startswith(_TARGET_COMPANY_ASHBY_SOURCE_PREFIX):
        return "ashby"
    if source.startswith(_TARGET_COMPANY_SMARTRECRUITERS_SOURCE_PREFIX):
        return "smartrecruiters"
    return "unknown"


def _target_company_source_company(vacancy: NormalizedVacancy) -> str:
    _, _, suffix = vacancy.source.rpartition(":")
    return suffix or (vacancy.company or "unknown")


def _unsupported_application_form_reason(provider: str, url: str) -> str:
    """Deterministic, groupable form-family reason for the drop diagnostic.

    Distinguishes a custom domain (the common Greenhouse embed case) from a
    canonical host with an unrecognized path shape, without duplicating the
    is_canonical_*_hosted_url gate decision itself.
    """
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    if provider == "greenhouse":
        if host != _GREENHOUSE_HOSTED_HOST_EXACT and not host.endswith(_GREENHOUSE_HOSTED_HOST_SUFFIX):
            return "greenhouse_custom_domain"
        return "greenhouse_non_canonical_path"
    if provider == "lever":
        if host != _LEVER_HOSTED_HOST_EXACT and not host.endswith(_LEVER_HOSTED_HOST_SUFFIX):
            return "lever_custom_domain"
        return "lever_non_canonical_path"
    if provider == "ashby":
        if host != _ASHBY_HOSTED_HOST_EXACT:
            return "ashby_custom_domain"
        return "ashby_non_canonical_path"
    if provider == "smartrecruiters":
        if host != _SMARTRECRUITERS_HOSTED_HOST_EXACT:
            return "smartrecruiters_custom_domain"
        return "smartrecruiters_non_canonical_path"
    return "unknown_provider_unconfirmed_form"


def _log_unsupported_application_form_drop(vacancy: NormalizedVacancy) -> None:
    """Structured diagnostic for a Target Companies vacancy dropped by the
    unconfirmed-application-form gate. Only non-sensitive source/provider/URL
    diagnostics are logged — vacancy.description and candidate/profile data
    must never appear here.
    """
    provider = _target_company_form_provider(vacancy.source)
    reason = _unsupported_application_form_reason(provider, vacancy.url)
    try:
        parsed = urlsplit(vacancy.url)
        url_host = parsed.hostname or ""
        url_path = parsed.path or ""
    except ValueError:
        url_host = ""
        url_path = ""
    _run_log(
        "Target companies: unsupported_form "
        f"provider={provider} "
        f"source_company={_target_company_source_company(vacancy)} "
        f"source={vacancy.source} "
        f"external_id={vacancy.external_id} "
        f"reason={reason} "
        f"url_host={url_host} "
        f"url_path={url_path}",
        component="main",
    )


def _target_companies_run_chat_id(settings: Settings) -> str:
    return str(settings.telegram.target_companies_chat_id or "").strip()


_OUTCOME_IGNORE_REASON = "technical decision is IGNORE"
_OUTCOME_LEAD_MANAGER_REASON = "lead/manager role is not target IC backend role"
_OUTCOME_EXCLUDED_SENIORITY_REASON_RE = re.compile(r"^seniority .+ is excluded$")
_OUTCOME_MISSING_LANGUAGE_REASON_PREFIX = "required language not in known languages:"
_OUTCOME_WORK_AUTH_REASON = "local work authorization required without visa/relocation support"


def _classify_target_company_skip_outcome(reasons: list[str]) -> str:
    """Maps an existing SKIP recommendation's reasons (see
    `_hard_blockers`/`recommend_application` in application_recommendation.py)
    to one value-free outcome bucket. Reuses the exact reason strings already
    produced there; adds no new eligibility policy.
    """
    if _OUTCOME_IGNORE_REASON in reasons:
        return "llm_ignore"
    if _OUTCOME_LEAD_MANAGER_REASON in reasons or any(
        _OUTCOME_EXCLUDED_SENIORITY_REASON_RE.match(reason) for reason in reasons
    ):
        return "excluded_seniority"
    if any(reason.startswith(_OUTCOME_MISSING_LANGUAGE_REASON_PREFIX) for reason in reasons):
        return "missing_languages"
    if _OUTCOME_WORK_AUTH_REASON in reasons or "required visa sponsorship is explicitly not offered" in reasons:
        return "work_auth"
    return "other_skip"


def _target_company_outcome_counts(
    analyzed_items: list[_TargetCompanyAnalysisItem],
    *,
    dropped_cached_skip: int,
    sent: int,
    send_errors: int,
) -> _TargetCompanyOutcomeCounts:
    counts = _TargetCompanyOutcomeCounts(
        cached_skip=dropped_cached_skip,
        sent=sent,
        send_errors=send_errors,
    )
    for item in analyzed_items:
        if item.evaluation is None or item.recommendation is None:
            counts.analysis_error += 1
            continue
        if _should_send_target_company_item(item):
            counts.eligible += 1
            continue
        if (item.recommendation.label != RECOMMENDATION_SKIP and item.delivery_selection is not None
                and item.delivery_selection.disposition == "RETAIN"):
            counts.retained += 1
            continue
        bucket = _classify_target_company_skip_outcome(item.recommendation.reasons)
        setattr(counts, bucket, getattr(counts, bucket) + 1)
    return counts


def _log_target_company_outcomes(counts: _TargetCompanyOutcomeCounts) -> None:
    """One value-free diagnostic line: aggregate outcome counts only, never
    titles/URLs/candidate data/error text/company names.
    """
    _run_log(
        "Target companies outcomes: "
        f"eligible={counts.eligible} "
        f"sent={counts.sent} "
        f"llm_ignore={counts.llm_ignore} "
        f"cached_skip={counts.cached_skip} "
        f"excluded_seniority={counts.excluded_seniority} "
        f"missing_languages={counts.missing_languages} "
        f"work_auth={counts.work_auth} "
        f"analysis_error={counts.analysis_error} "
        f"other_skip={counts.other_skip} "
        f"retained={counts.retained} "
        f"send_errors={counts.send_errors}",
        component="main",
    )


def _log_provider_funnel(provider: str, counts: _ProviderFunnelCounts) -> None:
    """One value-free diagnostic line per provider (TASK-089): counts only,
    never titles/URLs/candidate data/error text/company names.
    """
    _run_log(
        f"Target companies funnel[{provider}]: "
        f"configured={counts.configured_companies} "
        f"raw_fetched={counts.raw_fetched} "
        f"title_prefilter_pass={counts.title_prefilter_pass} "
        f"watcher_errors={counts.watcher_errors} "
        f"post_gate_candidates={counts.post_gate_candidates} "
        f"selected={counts.selected} "
        f"analyzed={counts.analyzed} "
        f"sent={counts.sent}",
        component="main",
    )


def _is_approved_smartrecruiters_company(company: TargetCompany) -> bool:
    """Runtime allowlist: only the verified Wise board may be collected,
    even though SmartRecruiters is also configured for other companies
    (e.g. Canva) in target_companies.yaml.
    """
    try:
        slug = resolve_smartrecruiters_slug(company)
    except ValueError:
        return False
    return slug.lower() in _APPROVED_SMARTRECRUITERS_BOARD_SLUGS


def _log_smartrecruiters_bounds(result: SmartRecruitersWatchResult) -> None:
    """One value-free diagnostic line: Wise-only pagination/detail bound
    truncation and job-level fetch error count, never titles/URLs/bodies.
    """
    _run_log(
        "Target companies smartrecruiters bounds: "
        f"pages_truncated={result.pages_truncated} "
        f"detail_truncated={result.detail_truncated} "
        f"job_errors={len(result.job_errors)}",
        component="main",
    )


def _run_watch_stage(provider: str, companies: list[Any], watch: Callable[[list[Any]], Any]) -> Any:
    """Run one ATS watcher with sanitized start/done/failed progress logs."""
    _run_log(f"Collect start: source=ats:{provider} companies={len(companies)}", component="main")
    started = time.monotonic()
    try:
        result = watch(companies)
    except Exception as exc:
        _run_log(
            f"Collect failed: source=ats:{provider} error_type={type(exc).__name__} "
            f"elapsed_ms={max(0, int((time.monotonic() - started) * 1000))}",
            component="main",
        )
        raise
    _run_log(
        f"Collect done: source=ats:{provider} vacancies={len(result.vacancies)} errors={len(result.errors)} "
        f"elapsed_ms={max(0, int((time.monotonic() - started) * 1000))}",
        component="main",
    )
    return result


TARGET_COMPANIES_LAST_ATTEMPT_KEY = "target_companies_last_attempt"
_TARGET_COMPANIES_RUN_LOCK = threading.Lock()


def _target_companies_due(deliveries: TelegramDeliveryStorage, *, interval: int, now: float) -> bool:
    """Due when never attempted, the interval has elapsed, or the stored time is unusable/in the future."""
    raw = deliveries.get_state(TARGET_COMPANIES_LAST_ATTEMPT_KEY)
    try:
        last = float(raw) if raw is not None else None
    except ValueError:
        last = None
    return last is None or not 0 <= now - last < interval


def _maybe_run_target_companies_cycle(
    *,
    settings: Settings,
    analyzer: VacancyAnalyzer,
    deliveries: TelegramDeliveryStorage,
    verbose: bool = False,
    clock: Callable[[], float] = time.time,
) -> _TargetCompaniesCycleResult | None:
    """Run Target Companies on its own interval (default 60 min) from the pipeline thread.

    Same pattern as Habr/Uzum: the attempt time is persisted before the run (also
    across restarts), so a failing run is not retried on every 5-minute email cycle.
    A non-blocking lock prevents overlapping runs. Analysis limits, caches and
    pending candidates are unchanged: whatever exceeds the per-run limits is
    picked up by the next run.
    """
    if not getattr(settings, "target_companies_enabled", True):
        return None
    interval = int(getattr(settings, "target_companies_interval_seconds", 3600))
    now = clock()
    if not _target_companies_due(deliveries, interval=interval, now=now):
        return None
    if not _TARGET_COMPANIES_RUN_LOCK.acquire(blocking=False):
        _run_log("Target companies: skipped (previous run still in progress)", component="main")
        return None
    try:
        deliveries.set_state(TARGET_COMPANIES_LAST_ATTEMPT_KEY, f"{now:.3f}")
        return _run_target_companies_cycle(settings=settings, analyzer=analyzer, deliveries=deliveries,
                                           verbose=verbose)
    finally:
        _TARGET_COMPANIES_RUN_LOCK.release()
        # The run's job-board payloads are already freed; return the pages to the OS.
        before = current_rss_mib()
        if release_freed_heap():
            _run_log(f"Target companies memory: rss_before_release={before}MiB "
                     f"rss_after_release={current_rss_mib()}MiB", component="main")


def _run_target_companies_cycle(
    *,
    settings: Settings,
    analyzer: VacancyAnalyzer,
    deliveries: TelegramDeliveryStorage,
    verbose: bool = False,
    config_path: Path = DEFAULT_TARGET_COMPANIES_PATH,
    cache_path: Path = DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH,
    constraints_path: Path = DEFAULT_CANDIDATE_CONSTRAINTS_PATH,
    analyze_limit: int = _RUN_TARGET_COMPANY_ANALYZE_LIMIT,
    analyze_limit_per_company: int | None = _RUN_TARGET_COMPANY_ANALYZE_LIMIT_PER_COMPANY,
    watcher: GreenhouseTargetWatcher | None = None,
    lever_watcher: LeverTargetWatcher | None = None,
    ashby_watcher: AshbyTargetWatcher | None = None,
    smartrecruiters_watcher: SmartRecruitersTargetWatcher | None = None,
    datacom_watcher: DatacomTargetWatcher | None = None,
    telegram_client: TelegramClient | None = None,
) -> _TargetCompaniesCycleResult:
    if not getattr(settings, "target_companies_enabled", True):
        # Checked before config, cache or job-board access. The chat ID stays
        # authorized so delivered Target Companies cards keep their actions.
        return _TargetCompaniesCycleResult(enabled=False, skip_reason="disabled")
    chat_id = _target_companies_run_chat_id(settings)
    if not chat_id:
        return _TargetCompaniesCycleResult(enabled=False, skip_reason="missing_chat_id")

    try:
        loaded = load_target_companies_config(config_path)
    except TargetCompaniesConfigLoadError as exc:
        _run_log(f"Target companies: skipped (failed to load config: {exc})", component="main")
        return _TargetCompaniesCycleResult(enabled=False, skip_reason="config_load_error")

    try:
        domain_policy = load_domain_policy(config_path.parent / "discovery_policy.yaml")
    except (ValueError, OSError) as exc:
        _run_log(f"Target companies: skipped (domain policy: {type(exc).__name__})", component="main")
        return _TargetCompaniesCycleResult(enabled=False, skip_reason="domain_policy_load_error")
    allowed_companies = [
        item for item in loaded.companies
        if not excluded_domain_reason(company=item.name, policy=domain_policy)
    ]
    _run_log(f"Target companies domain policy: companies_excluded={len(loaded.companies) - len(allowed_companies)}",
             component="main")
    greenhouse_companies = [item for item in allowed_companies if is_greenhouse_target(item)]
    lever_companies = [item for item in allowed_companies if is_lever_target(item)]
    ashby_companies = [item for item in allowed_companies if is_ashby_target(item)]
    datacom_companies = [item for item in allowed_companies if is_datacom_target(item)] if getattr(
        settings, "datacom_discovery_enabled", False
    ) else []
    smartrecruiters_companies = [
        item
        for item in allowed_companies
        if is_smartrecruiters_target(item) and _is_approved_smartrecruiters_company(item)
    ]
    if not any((greenhouse_companies, lever_companies, ashby_companies,
                smartrecruiters_companies, datacom_companies)):
        _run_log("Target companies: skipped (no supported target companies)", component="main")
        return _TargetCompaniesCycleResult(enabled=False, skip_reason="no_supported_target_companies")

    try:
        constraints = load_candidate_constraints(constraints_path)
    except CandidateConstraintsLoadError as exc:
        _run_log(f"Target companies: skipped (failed to load constraints: {exc})", component="main")
        return _TargetCompaniesCycleResult(enabled=False, skip_reason="constraints_load_error")

    try:
        target_chat_id = _telegram_destination_chat_id(settings, TelegramDestination.TARGET_COMPANIES)
    except TelegramDestinationConfigError as exc:
        _run_log(f"Target companies: skipped ({exc})", component="main")
        return _TargetCompaniesCycleResult(enabled=False, skip_reason="missing_chat_id")

    target_client = telegram_client or _telegram_client_for(
        settings,
        TelegramDestination.TARGET_COMPANIES,
    )
    analysis_cache = TargetCompanyAnalysisCache(cache_path)
    analysis_cache.load()
    companies_by_name = {
        item.name.casefold(): item
        for item in (*greenhouse_companies, *lever_companies, *ashby_companies,
                     *smartrecruiters_companies, *datacom_companies)
    }
    greenhouse_watch_result = _run_watch_stage(
        "greenhouse", greenhouse_companies, (watcher or GreenhouseTargetWatcher()).watch
    )
    lever_watch_result = _run_watch_stage("lever", lever_companies, (lever_watcher or LeverTargetWatcher()).watch)
    ashby_watch_result = _run_watch_stage("ashby", ashby_companies, (ashby_watcher or AshbyTargetWatcher()).watch)
    datacom_watch_result = (
        _run_watch_stage("workable", datacom_companies, (datacom_watcher or DatacomTargetWatcher()).watch)
        if datacom_companies else DatacomWatchResult([], [])
    )
    if smartrecruiters_watcher is None and smartrecruiters_companies:
        smartrecruiters_watcher = SmartRecruitersTargetWatcher(
            page_limit=100, max_pages=10, max_detail_fetches=100
        )
    smartrecruiters_watch_result = (
        _run_watch_stage("smartrecruiters", smartrecruiters_companies, smartrecruiters_watcher.watch)
        if smartrecruiters_watcher is not None
        else SmartRecruitersWatchResult(vacancies=[], errors=[])
    )
    watched_vacancies = [
        *greenhouse_watch_result.vacancies,
        *lever_watch_result.vacancies,
        *ashby_watch_result.vacancies,
        *smartrecruiters_watch_result.vacancies,
        *datacom_watch_result.vacancies,
    ]
    watch_errors = [
        *greenhouse_watch_result.errors,
        *lever_watch_result.errors,
        *ashby_watch_result.errors,
        *smartrecruiters_watch_result.errors,
        *datacom_watch_result.errors,
    ]

    availability_counts, unavailable = _update_target_company_availability(
        deliveries, analysis_cache, watched_vacancies,
        (("greenhouse", greenhouse_watch_result), ("lever", lever_watch_result), ("ashby", ashby_watch_result),
         ("workable", datacom_watch_result), ("smartrecruiters", smartrecruiters_watch_result)))

    provider_funnels: dict[str, _ProviderFunnelCounts] = {
        "greenhouse": _ProviderFunnelCounts(
            configured_companies=len(greenhouse_companies),
            raw_fetched=greenhouse_watch_result.raw_fetched,
            title_prefilter_pass=len(greenhouse_watch_result.vacancies),
            watcher_errors=len(greenhouse_watch_result.errors),
        ),
        "lever": _ProviderFunnelCounts(
            configured_companies=len(lever_companies),
            raw_fetched=lever_watch_result.raw_fetched,
            title_prefilter_pass=len(lever_watch_result.vacancies),
            watcher_errors=len(lever_watch_result.errors),
        ),
        "ashby": _ProviderFunnelCounts(
            configured_companies=len(ashby_companies),
            raw_fetched=ashby_watch_result.raw_fetched,
            title_prefilter_pass=len(ashby_watch_result.vacancies),
            watcher_errors=len(ashby_watch_result.errors),
        ),
        "smartrecruiters": _ProviderFunnelCounts(
            configured_companies=len(smartrecruiters_companies),
            raw_fetched=smartrecruiters_watch_result.raw_fetched,
            title_prefilter_pass=smartrecruiters_watch_result.title_matched_count,
            watcher_errors=len(smartrecruiters_watch_result.errors) + len(smartrecruiters_watch_result.job_errors),
        ),
        "workable": _ProviderFunnelCounts(
            configured_companies=len(datacom_companies),
            raw_fetched=datacom_watch_result.raw_fetched,
            title_prefilter_pass=len(datacom_watch_result.vacancies),
            watcher_errors=len(datacom_watch_result.errors),
        ),
    }

    candidates: list[NormalizedVacancy] = []
    dropped_delivered = 0
    dropped_cached_skip = 0
    dropped_unsupported_form = 0
    dropped_domain_policy = 0
    dropped_retained = 0
    policy_cache_changed = False
    dropped_unavailable = 0
    dropped_repost = 0
    review_pool: list[_TargetCompanyAnalysisItem] = []
    from app.company_watch.reposts import equivalence_index, find_protected_equivalent, find_protected_original
    repost_index = analysis_cache.repost_index()
    current_equivalents = equivalence_index(watched_vacancies)  # current listings only; nothing persisted
    dropped_equivalent = 0

    def is_protected(source: str, external_id: str) -> bool:
        return (_target_company_already_delivered(deliveries, source=source, external_id=external_id,
                                                  chat_id=target_chat_id)
                or deliveries.get_history_status(source, external_id) in {"APPLIED", "SKIPPED"})
    for vacancy in watched_vacancies:
        if (vacancy.source, str(vacancy.external_id)) in unavailable:
            dropped_unavailable += 1  # explicitly closed or past its deadline: no analysis, no delivery
            continue
        if excluded_domain_reason(company=vacancy.company, source=vacancy.source,
                                  text=vacancy.description or "", policy=domain_policy):
            dropped_domain_policy += 1
            continue
        # Delivered cards keep their identity/history, but their Prepare lookup
        # must see the same current policy as rediscovery. No LLM or resend.
        cached = analysis_cache.get(vacancy)
        if cached is not None:
            current = _current_target_company_policy(vacancy, evaluation=cached.evaluation,
                constraints=constraints, companies_by_name=companies_by_name, from_cache=True)
            policy_cache_changed |= analysis_cache.refresh_policy(vacancy, feasibility=current.feasibility,
                recommendation=current.recommendation, seniority=current.seniority,
                delivery_selection=current.delivery_selection.to_record())
        if _target_company_already_delivered(
            deliveries,
            source=vacancy.source,
            external_id=vacancy.external_id,
            chat_id=target_chat_id,
        ):
            dropped_delivered += 1
            continue
        original = find_protected_original(vacancy, repost_index, is_protected)
        if original is not None:
            # Same board, employer, title, location and exact description as a vacancy already delivered,
            # applied to or skipped: a repost under a new id. No analysis, no delivery, no review lane.
            dropped_repost += 1
            continue
        if find_protected_equivalent(vacancy, current_equivalents, is_protected=is_protected,
                                     protected_original=lambda other: find_protected_original(other, repost_index,
                                                                                              is_protected)):
            # Same role under an equivalent title ("Software Developer" = "Software Engineer") with the same
            # substantive description as a current listing already delivered/applied/skipped (or its repost).
            dropped_equivalent += 1
            continue
        if (cached is not None and current.recommendation.label != RECOMMENDATION_SKIP
                and current.delivery_selection.disposition == "RETAIN"):
            dropped_retained += 1
            review_pool.append(current)  # the review lane may still take it (no LLM; cached analysis)
            continue
        if _is_unchanged_cached_skip(vacancy, analysis_cache, constraints=constraints,
                                   companies_by_name=companies_by_name):
            dropped_cached_skip += 1
            continue
        if _has_unconfirmed_application_form(vacancy):
            dropped_unsupported_form += 1
            _log_unsupported_application_form_drop(vacancy)
            continue
        candidates.append(vacancy)
        provider_funnels[_target_company_form_provider(vacancy.source)].post_gate_candidates += 1

    if policy_cache_changed:
        analysis_cache.save()  # persisted before any card/active Prepare control is sent

    selection_order = _normalize_analyze_selection_order(
        None,
        per_company_limit=analyze_limit_per_company is not None,
    )
    def current_priority(vacancy: NormalizedVacancy) -> tuple[int, int, int]:
        """Analysis scheduling only: New Zealand employment locations first, whether or not sponsorship is
        stated; then the existing employment priority (delivery ordering is unchanged)."""
        cached = analysis_cache.get(vacancy)
        assessment = None
        if cached is not None:
            assessment = _current_target_company_policy(
                vacancy, evaluation=cached.evaluation, constraints=constraints,
                companies_by_name=companies_by_name,
            ).feasibility
        return (_target_company_nz_analysis_rank(vacancy), *employment_priority(
            vacancy, company=companies_by_name.get((vacancy.company or "").casefold()), feasibility=assessment,
        ))

    to_analyze = _select_target_company_analysis_vacancies(
        candidates,
        analyze_limit=analyze_limit,
        analyze_limit_per_company=analyze_limit_per_company,
        selection_order=selection_order,
        deprioritize=lambda vacancy: _has_unchanged_cached_analysis(vacancy, analysis_cache),
        prefer_freshness=True,
        priority_key=current_priority,
    )
    for vacancy in to_analyze:
        provider_funnels[_target_company_form_provider(vacancy.source)].selected += 1
    analyzed_items, analyze_stats = _analyze_target_company_vacancies(
        to_analyze,
        get_analyzer=lambda: analyzer,
        constraints=constraints,
        companies_by_name=companies_by_name,
        analysis_cache=analysis_cache,
        read_cache=True,
        write_cache=True,
    )
    for item in analyzed_items:
        if item.evaluation is not None:
            provider_funnels[_target_company_form_provider(item.vacancy.source)].analyzed += 1

    sent = 0
    send_errors = 0
    for item in sorted(analyzed_items, key=lambda item: employment_priority(
        item.vacancy, company=companies_by_name.get((item.vacancy.company or "").casefold()), feasibility=item.feasibility,
    )):
        if not _should_send_target_company_item(item):
            continue
        if _deliver_target_company_item(
            item,
            deliveries=deliveries,
            telegram_client=target_client,
            chat_id=target_chat_id,
        ):
            sent += 1
            provider_funnels[_target_company_form_provider(item.vacancy.source)].sent += 1
        else:
            send_errors += 1

    review_pool.extend(item for item in analyzed_items if item.evaluation is not None
                       and item.delivery_selection is not None and item.delivery_selection.disposition == "RETAIN")
    review_counts = _deliver_target_company_review_lane(
        settings=settings, items=review_pool, deliveries=deliveries, analysis_cache=analysis_cache,
        telegram_client=target_client, chat_id=target_chat_id, domain_policy=domain_policy)
    sent += review_counts.get("sent", 0)
    send_errors += review_counts.get("send_errors", 0)

    outcome_counts = _target_company_outcome_counts(
        analyzed_items,
        dropped_cached_skip=dropped_cached_skip,
        sent=sent,
        send_errors=send_errors,
    )
    result = _TargetCompaniesCycleResult(
        enabled=True,
        chat_id=target_chat_id,
        watched=len(watched_vacancies),
        dropped_delivered=dropped_delivered,
        dropped_cached_skip=dropped_cached_skip,
        dropped_unsupported_form=dropped_unsupported_form,
        dropped_domain_policy=dropped_domain_policy,
        dropped_retained=dropped_retained,
        selected=len(to_analyze),
        analyzed=sum(1 for item in analyzed_items if item.evaluation is not None),
        cache_hits=analyze_stats.cache_hits,
        cache_misses=analyze_stats.cache_misses,
        sent=sent,
        send_errors=send_errors,
        provider_funnels=provider_funnels,
        outcome_counts=outcome_counts,
    )
    _run_log(
        "Target companies: "
        f"watched={result.watched} "
        f"dropped_delivered={result.dropped_delivered} "
        f"dropped_cached_skip={result.dropped_cached_skip} "
        f"dropped_unsupported_form={result.dropped_unsupported_form} "
        f"dropped_domain_policy={result.dropped_domain_policy} "
        f"retained_cached={result.dropped_retained} "
        f"selected={result.selected} "
        f"analyzed={result.analyzed} "
        f"cache_hits={result.cache_hits} "
        f"cache_misses={result.cache_misses} "
        f"sent={result.sent} "
        f"send_errors={result.send_errors}",
        component="main",
    )
    _run_log("Target companies availability: " + " ".join(f"{k}={v}" for k, v in availability_counts.items())
             + f" dropped_unavailable={dropped_unavailable} dropped_repost={dropped_repost}"
             + f" dropped_equivalent={dropped_equivalent}", component="main")
    for provider_name in ("greenhouse", "lever", "ashby", "smartrecruiters"):
        _log_provider_funnel(provider_name, provider_funnels[provider_name])
    if datacom_companies:
        _log_provider_funnel("workable", provider_funnels["workable"])
    _log_smartrecruiters_bounds(smartrecruiters_watch_result)
    _log_target_company_outcomes(outcome_counts)
    if verbose:
        for error in watch_errors:
            _run_log(f"Target companies watcher error: {error.company_name}: {error.message}", component="main")
    if telegram_client is None:
        close_client = getattr(target_client, "close", None)
        if callable(close_client):
            try:
                close_client()
            except Exception:  # noqa: BLE001
                pass
    return result


_WATCH_SOURCE_PREFIX = {"greenhouse": "target_company:greenhouse", "lever": "target_company:lever",
                        "ashby": "target_company:ashby", "smartrecruiters": "target_company:smartrecruiters"}


def _update_target_company_availability(deliveries, analysis_cache, watched_vacancies, results,
                                        now: datetime | None = None) -> tuple[dict[str, int], set[tuple[str, str]]]:
    """Availability from responses discovery already fetched; never an extra request or LLM call.

    Complete, successful boards update presence for tracked identities (title-matched now, or cached
    before); failed boards only record the failure. Explicit closure or a passed deadline in a listed
    vacancy's text marks it and excludes it from analysis and delivery. Errors here never stop discovery.
    """
    from app.company_watch.availability import AvailabilityStore, explicit_state

    counts = {"boards_ok": 0, "boards_failed": 0, "boards_suspicious": 0, "open": 0, "absent_once": 0, "closed": 0,
              "reopened": 0, "explicit_closed": 0, "expired": 0}
    unavailable: set[tuple[str, str]] = set()
    try:
        store = AvailabilityStore(deliveries)
        tracked: dict[str, set[str]] = analysis_cache.identities_by_source()
        for vacancy in watched_vacancies:
            tracked.setdefault(vacancy.source, set()).add(str(vacancy.external_id))
        for provider, result in results:
            for source, ids in (getattr(result, "seen_ids", None) or {}).items():
                observed = store.observe_board(source, ids, tracked.get(source, set()), now=now)
                counts["boards_suspicious" if observed.get("suspicious") else "boards_ok"] += 1
                for key in ("open", "absent_once", "closed", "reopened"):
                    counts[key] += observed[key]
            for error in getattr(result, "errors", []) or []:
                slug = getattr(error, "slug", None)
                source = ("target_company:workable:datacom1" if provider == "workable"
                          else f"{_WATCH_SOURCE_PREFIX[provider]}:{slug.lower() if provider in {'ashby', 'smartrecruiters'} else slug}"
                          if slug else None)
                if source:
                    store.board_failed(source, now=now)
                counts["boards_failed"] += 1
        today = (now or datetime.now(timezone.utc)).date()
        for vacancy in watched_vacancies:
            state, reason = explicit_state(vacancy.description or "", today)
            if state:
                store.mark_explicit(vacancy.source, str(vacancy.external_id), state, reason, now=now)
                unavailable.add((vacancy.source, str(vacancy.external_id)))
                counts["explicit_closed" if state == "CLOSED" else "expired"] += 1
    except Exception as exc:  # noqa: BLE001 - availability is advisory; discovery continues
        _run_log(f"Target companies availability skipped: {type(exc).__name__}", component="main")
    return counts, unavailable


def _deliver_target_company_review_lane(*, settings, items, deliveries, analysis_cache, telegram_client, chat_id,
                                        domain_policy, now: datetime | None = None) -> dict[str, int]:
    """Bounded manual-review lane for STRONG matches held back only because sponsorship is not stated.

    Disabled when the daily limit is 0. The activation time is persisted on the first enabled run, so
    only vacancies analysed after it qualify (historical cache entries never do). A quota slot is
    reserved before each send and released when the send fails; deferred candidates stay eligible on
    later days while they remain open. No LLM calls; existing delivery deduplication applies.
    """
    from app.company_watch.availability import AvailabilityStore
    from app.company_watch.manual_review import ManualReviewQuota
    from app.company_watch.review_lane import ACTIVATION_KEY, QUOTA_KEY, assess_review_lane

    limit = int(getattr(settings, "target_companies_review_daily_limit", 0) or 0)
    counts = {"eligible": 0, "sent": 0, "deferred": 0, "send_errors": 0}
    if limit <= 0:
        return counts
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    activated_at = deliveries.get_state(ACTIVATION_KEY)
    if not activated_at:
        deliveries.set_state(ACTIVATION_KEY, stamp)
        activated_at = stamp
    availability = AvailabilityStore(deliveries)
    quota = ManualReviewQuota(deliveries, limit=limit, state_key=QUOTA_KEY,
                              timezone_name=getattr(settings, "linkedin_manual_review_timezone", "Pacific/Auckland"),
                              clock=(lambda: now.timestamp()) if now is not None else time.time)
    candidates, reasons = [], {}
    seen: set[tuple[str, str]] = set()
    for item in items:
        vacancy = item.vacancy
        key = (vacancy.source, str(vacancy.external_id))
        if key in seen:
            continue
        seen.add(key)
        assessment = assess_review_lane(
            vacancy=vacancy, evaluation=item.evaluation, feasibility=item.feasibility,
            selection=item.delivery_selection, recommendation=item.recommendation,
            domain_reason=excluded_domain_reason(company=vacancy.company or "", source=vacancy.source,
                                                 text=vacancy.description or "", policy=domain_policy),
            history_status=deliveries.get_history_status(vacancy.source, vacancy.external_id),
            delivered=_target_company_already_delivered(deliveries, source=vacancy.source,
                                                        external_id=vacancy.external_id, chat_id=chat_id),
            availability=availability.reconsideration_status(vacancy.source, str(vacancy.external_id), now=now),
            analyzed_at=analysis_cache.analyzed_at(vacancy), activated_at=activated_at)
        if assessment.eligible:
            candidates.append((assessment.rank, item))
        else:
            reasons[assessment.reason.split(":")[0]] = reasons.get(assessment.reason.split(":")[0], 0) + 1
    counts["eligible"] = len(candidates)
    for _rank, item in sorted(candidates, key=lambda pair: pair[0]):
        identity = f"{item.vacancy.source}:{item.vacancy.external_id}"
        if not quota.reserve(identity):
            counts["deferred"] += 1
            continue
        if _deliver_target_company_item(item, deliveries=deliveries, telegram_client=telegram_client, chat_id=chat_id,
                                        review_lane=True):
            counts["sent"] += 1
        else:
            if _target_company_send_claim(deliveries, item.vacancy, chat_id) is None:
                quota.release(identity)  # definite failures never consume the daily quota
            # An ambiguous send keeps its slot: the card may have arrived.
            counts["send_errors"] += 1
    _run_log("Target companies review lane: " + " ".join(f"{k}={v}" for k, v in counts.items())
             + f" limit={limit} remaining={quota.remaining()} not_eligible="
             + (",".join(f"{k}:{v}" for k, v in sorted(reasons.items())) or "0"), component="main")
    return counts


def _target_company_send_claim(deliveries, vacancy, chat_id) -> str | None:
    """TARGET_SEND_PENDING/UNCERTAIN when an unresolved send claim exists for this vacancy."""
    lookup = getattr(deliveries, "get_send_claim", None)
    status = lookup(source=vacancy.source, external_id=str(vacancy.external_id), chat_id=chat_id) if callable(lookup) else None
    return status if status in TARGET_SEND_CLAIM_STATUSES else None


def _should_send_target_company_item(item: _TargetCompanyAnalysisItem) -> bool:
    if item.evaluation is None or item.evaluation.decision == Decision.IGNORE or item.recommendation is None:
        return False
    return (allows_autonomous_application_workflow(item.recommendation)
            and (item.delivery_selection is None or item.delivery_selection.disposition == "ROUTINE"))


_TARGET_COMPANY_SENT_IN_PROCESS: set[tuple[str, str, str]] = set()


def _target_company_sent_key(source: str, external_id: str, chat_id: str) -> tuple[str, str, str]:
    return (source, str(external_id), str(chat_id))


def _mark_target_company_sent_in_process(source: str, external_id: str, chat_id: str) -> None:
    _TARGET_COMPANY_SENT_IN_PROCESS.add(_target_company_sent_key(source, external_id, chat_id))


def _was_target_company_sent_in_process(source: str, external_id: str, chat_id: str) -> bool:
    return _target_company_sent_key(source, external_id, chat_id) in _TARGET_COMPANY_SENT_IN_PROCESS


def _target_company_already_delivered(
    deliveries: TelegramDeliveryStorage,
    *,
    source: str,
    external_id: str,
    chat_id: str,
) -> bool:
    if _was_target_company_sent_in_process(source, external_id, chat_id):
        return True
    return deliveries.get_message_ref(source=source, external_id=external_id, chat_id=chat_id) is not None


@contextmanager
def _target_company_delivery_lock(deliveries):
    """Serialise check-send-record across processes (hourly service and the operator's reconsideration).

    An advisory lock file next to the delivery database; without a database path (test doubles) a no-op.
    """
    db_path = getattr(deliveries, "_db_path", None)
    if db_path is None:
        yield
        return
    import fcntl

    with open(Path(f"{db_path}.target-delivery.lock"), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _deliver_target_company_item(
    item: _TargetCompanyAnalysisItem,
    *,
    deliveries: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
    chat_id: str,
    review_lane: bool = False,
) -> bool:
    """``review_lane``: an eligible manual-review card (checked by the caller); never a technical IGNORE.

    The already-delivered check, the send and the delivery record run under one inter-process lock,
    so the hourly cycle and an operator reconsideration can never send the same vacancy twice.
    """
    with _target_company_delivery_lock(deliveries):
        return _deliver_target_company_item_locked(item, deliveries=deliveries, telegram_client=telegram_client,
                                                   chat_id=chat_id, review_lane=review_lane)


def _deliver_target_company_item_locked(
    item: _TargetCompanyAnalysisItem,
    *,
    deliveries: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
    chat_id: str,
    review_lane: bool = False,
) -> bool:
    from app.company_watch.review_lane import REVIEW_NOTE, REVIEW_ROUTE

    vacancy = item.vacancy
    evaluation = item.evaluation
    if evaluation is None:
        return False
    if review_lane:
        if evaluation.decision == Decision.IGNORE or evaluation.technical_blockers:
            return False
    elif not _should_send_target_company_item(item):
        return False
    if _target_company_already_delivered(deliveries, source=vacancy.source,
                                        external_id=vacancy.external_id, chat_id=chat_id):
        return False
    # Durable send ownership before the Telegram request: if the process dies after Telegram accepts the
    # card but before save_sent, the placeholder (message_id 0) keeps every later cycle from re-sending it.
    claim = getattr(deliveries, "claim_send", None)
    claimed = callable(claim)
    if claimed and not claim(source=vacancy.source, external_id=vacancy.external_id, chat_id=chat_id,
                             status=STATUS_TARGET_SEND_PENDING):
        return False
    deliveries.upsert_application_history(
        source=vacancy.source,
        external_id=vacancy.external_id,
        title=vacancy.title,
        company=vacancy.company,
        location=vacancy.location,
        url=vacancy.url,
        decision=evaluation.decision.value,
        decision_reason=evaluation.decision_reason,
        recommended_resume=evaluation.resume_variant or evaluation.recommended_resume.value,
    )
    save_snapshot = getattr(deliveries, "save_prepare_cache", None)
    if callable(save_snapshot):
        save_snapshot(source=vacancy.source, external_id=vacancy.external_id,
            evaluation_json=evaluation.model_dump_json(), analysis_text=vacancy.to_analysis_text(),
            title=vacancy.title, company=vacancy.company, location=vacancy.location, url=vacancy.url,
            content_completeness=vacancy.content_completeness or "FULL",
            vacancy_json=json.dumps({"application_recommendation": item.recommendation.label,
                "recommendation_reasons": item.recommendation.reasons,
                "delivery_selection": item.delivery_selection.to_record() if item.delivery_selection else None,
                "description_hash": vacancy_description_hash(vacancy)}, ensure_ascii=False))
    evaluation = _resolved_resume_evaluation(evaluation)
    warnings, info_items = card_display_sections(evaluation, feasibility=item.feasibility)
    if review_lane:
        warnings = [REVIEW_NOTE, *(w for w in warnings if w != REVIEW_NOTE)]  # first: the formatter keeps three
    if is_wise_smartrecruiters_source(vacancy.source):
        # Prepended: the formatter keeps only the first 3 warnings / 5 infos.
        wise_correction = detect_wise_sponsorship_correction(vacancy.to_analysis_text())
        if wise_correction is not None:
            warnings = [wise_correction.warning, *(w for w in warnings if w != wise_correction.warning)]
        elif item.feasibility is not None and item.feasibility.visa_sponsorship == "unknown":
            warnings = [
                WISE_UNKNOWN_SPONSORSHIP_WARNING,
                *(w for w in warnings if w != WISE_UNKNOWN_SPONSORSHIP_WARNING),
            ]
        info_items = wise_application_display_info(vacancy.source, info_items)
    card = TelegramVacancyCard(
        source=vacancy.source,
        external_id=vacancy.external_id,
        decision=evaluation.decision.value,
        title=vacancy.title,
        company=vacancy.company,
        location=vacancy.location,
        url=vacancy.url,
        match_percentage=evaluation.match_percentage,
        gaps=evaluation.gaps,
        nuances=evaluation.nuances,
        warnings=warnings,
        info_items=info_items,
        recommended_resume=evaluation.resume_variant or evaluation.recommended_resume.value,
        employment_route=(REVIEW_ROUTE if review_lane else
                          "Manual confirmation required" if item.recommendation is None
                          or item.recommendation.label == RECOMMENDATION_CHECK_MANUALLY
                          else "Support stated in posting; verify personal eligibility"),
        content_completeness=vacancy.content_completeness or "FULL",
        decision_reason=evaluation.decision_reason,
    )
    try:
        message_ref = telegram_client.send_vacancy_card(card)
    except (TelegramRequestError, ValueError) as exc:
        from app.stored_delivery import is_ambiguous_send_error

        ambiguous = is_ambiguous_send_error(exc)
        if claimed and ambiguous:
            # Telegram may have delivered it: never retried automatically (resolve-target-delivery).
            deliveries.mark_send_claim_uncertain(source=vacancy.source, external_id=vacancy.external_id,
                                                 chat_id=chat_id)
        elif claimed:  # an explicit refusal or a request that never left: a later cycle may retry
            deliveries.release_send_claim(source=vacancy.source, external_id=vacancy.external_id,
                                          chat_id=chat_id, status=STATUS_TARGET_SEND_PENDING)
        logger.error(
            "Telegram send failed for target company job %s%s: %s",
            vacancy.external_id,
            " (AMBIGUOUS: kept as TARGET_SEND_UNCERTAIN; resolve with resolve-target-delivery)" if ambiguous else "",
            _format_telegram_error(exc, secrets=[]),
        )
        return False
    # Remember before save_sent: a persistence failure must not re-send this card in the same
    # process; across restarts the TARGET_SEND_PENDING placeholder prevents a re-send.
    _mark_target_company_sent_in_process(vacancy.source, vacancy.external_id, chat_id)
    try:
        deliveries.save_sent(
            source=vacancy.source,
            external_id=vacancy.external_id,
            chat_id=chat_id,
            message_id=message_ref.message_id,
        )
        deliveries.mark_history_status(
            source=vacancy.source,
            external_id=vacancy.external_id,
            status="SENT",
            timestamp_field="sent_at",
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Target company job %s was sent to Telegram (message_id=%s) "
            "but the delivery record was not saved (the send claim stays; "
            "resolve-target-delivery --delivered): %s",
            vacancy.external_id,
            message_ref.message_id,
            exc,
        )
    return True


def _normalize_analyze_sort_by(value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in _ANALYZE_SORT_CHOICES:
        allowed = ", ".join(_ANALYZE_SORT_CHOICES)
        raise ValueError(f"Invalid --sort-by: {value}. Expected {allowed}.")
    return normalized


def _normalize_analyze_decisions(values: list[str] | None) -> frozenset[str]:
    if not values:
        return frozenset()
    selected: set[str] = set()
    invalid: list[str] = []
    for raw in values:
        normalized = raw.strip().upper()
        if normalized in _ANALYZE_DECISION_CHOICES:
            selected.add(normalized)
        else:
            invalid.append(raw)
    if invalid:
        allowed = ", ".join(_ANALYZE_DECISION_CHOICES)
        raise ValueError("Invalid --decision: " + ", ".join(invalid) + f". Expected {allowed}.")
    return frozenset(selected)


def _normalize_analyze_feasibilities(values: list[str] | None) -> frozenset[str]:
    if not values:
        return frozenset()
    selected: set[str] = set()
    invalid: list[str] = []
    for raw in values:
        normalized = raw.strip().upper()
        if normalized in _ANALYZE_FEASIBILITY_CHOICES:
            selected.add(normalized)
        else:
            invalid.append(raw)
    if invalid:
        allowed = ", ".join(_ANALYZE_FEASIBILITY_CHOICES)
        raise ValueError("Invalid --feasibility: " + ", ".join(invalid) + f". Expected {allowed}.")
    return frozenset(selected)


def _normalize_analyze_recommendations(values: list[str] | None) -> frozenset[str]:
    if not values:
        return frozenset()
    selected: set[str] = set()
    invalid: list[str] = []
    for raw in values:
        normalized = raw.strip().upper()
        if normalized in _ANALYZE_RECOMMENDATION_CHOICES:
            selected.add(normalized)
        else:
            invalid.append(raw)
    if invalid:
        allowed = ", ".join(_ANALYZE_RECOMMENDATION_CHOICES)
        raise ValueError("Invalid --recommendation: " + ", ".join(invalid) + f". Expected {allowed}.")
    return frozenset(selected)


def _normalize_analyze_seniorities(values: list[str] | None) -> frozenset[str]:
    if not values:
        return frozenset()
    selected: set[str] = set()
    invalid: list[str] = []
    for raw in values:
        normalized = raw.strip().upper()
        if normalized in _ANALYZE_SENIORITY_CHOICES:
            selected.add(normalized)
        else:
            invalid.append(raw)
    if invalid:
        allowed = ", ".join(_ANALYZE_SENIORITY_CHOICES)
        raise ValueError("Invalid --seniority: " + ", ".join(invalid) + f". Expected {allowed}.")
    return frozenset(selected)


def _sort_target_company_analysis_items(
    items: list[_TargetCompanyAnalysisItem],
    *,
    sort_by: str,
) -> list[_TargetCompanyAnalysisItem]:
    if sort_by != "score":
        return list(items)
    return [
        item
        for _, item in sorted(
            enumerate(items),
            key=lambda pair: (
                pair[1].score is None,
                -(pair[1].score or 0.0),
                pair[0],
            ),
        )
    ]


def _filter_target_company_analysis_items(
    items: list[_TargetCompanyAnalysisItem],
    *,
    min_score: float | None,
    decisions: frozenset[str],
    feasibilities: frozenset[str],
    recommendations: frozenset[str],
    seniorities: frozenset[str],
) -> list[_TargetCompanyAnalysisItem]:
    shown: list[_TargetCompanyAnalysisItem] = []
    for item in items:
        if decisions and (item.evaluation is None or item.evaluation.decision.value not in decisions):
            continue
        if min_score is not None and (item.score is None or item.score < min_score):
            continue
        if feasibilities and (item.feasibility is None or item.feasibility.label not in feasibilities):
            continue
        if recommendations and (item.recommendation is None or item.recommendation.label not in recommendations):
            continue
        if seniorities and (item.seniority is None or item.seniority.label not in seniorities):
            continue
        shown.append(item)
    return shown


def _print_decision_counts(counts: dict[str, int]) -> None:
    _print_named_counts(counts, _ANALYZE_DECISION_CHOICES)


def _print_named_counts(counts: dict[str, int], names: tuple[str, ...]) -> None:
    for name in names:
        _safe_echo(f"  {name}: {counts.get(name, 0)}")


def _target_company_analysis_payload(item: _TargetCompanyAnalysisItem) -> dict[str, object]:
    vacancy = item.vacancy
    evaluation = item.evaluation
    payload: dict[str, object] = {
        "company": vacancy.company,
        "title": vacancy.title,
        "location": vacancy.location,
        "url": vacancy.url,
        "source": vacancy.source,
        "external_id": vacancy.external_id,
        "score": item.score,
        "decision": evaluation.decision.value if evaluation is not None else None,
        "reasons": _analysis_reasons_payload(evaluation),
        "application_feasibility": item.feasibility.label if item.feasibility else None,
        "visa_sponsorship": item.feasibility.visa_sponsorship if item.feasibility else None,
        "relocation_support": item.feasibility.relocation_support if item.feasibility else None,
        "remote_type": item.feasibility.remote_type if item.feasibility else None,
        "work_authorization_requirement": (
            item.feasibility.work_authorization_requirement if item.feasibility else None
        ),
        "language_requirements": item.feasibility.language_requirements if item.feasibility else [],
        "location_restrictions": item.feasibility.location_restrictions if item.feasibility else [],
        "feasibility_warnings": item.feasibility.warnings if item.feasibility else [],
        "geographic_restriction_verified": item.feasibility.geographic_restriction_verified if item.feasibility else False,
        "work_authorization_verified": item.feasibility.work_authorization_verified if item.feasibility else False,
        "unverified_restriction_flags": item.feasibility.unverified_restriction_flags if item.feasibility else False,
        "application_recommendation": item.recommendation.label if item.recommendation else None,
        "recommendation_reasons": item.recommendation.reasons if item.recommendation else [],
        "delivery_selection": item.delivery_selection.to_record() if item.delivery_selection else None,
        "technical_blockers": evaluation.technical_blockers if evaluation else [],
        "technical_review_points": evaluation.technical_review_points if evaluation else [],
        "seniority": item.seniority.label if item.seniority else None,
        "seniority_reasons": item.seniority.reasons if item.seniority else [],
    }
    if evaluation is not None:
        payload["match_percentage"] = evaluation.match_percentage
        payload["decision_reason"] = evaluation.decision_reason
        payload["matched_points"] = evaluation.matched_points
    if item.error:
        payload["error"] = item.error
    return payload


def _analysis_reasons_payload(evaluation: VacancyEvaluation | None) -> dict[str, object]:
    if evaluation is None:
        return {"matched": [], "decision_reason": None, "rejected_because": None}
    rejected = evaluation.decision_reason if evaluation.decision == Decision.IGNORE else None
    return {
        "matched": evaluation.matched_points,
        "decision_reason": evaluation.decision_reason or None,
        "rejected_because": rejected or None,
    }


def _print_target_company_analysis_vacancy(
    vacancy: NormalizedVacancy,
    evaluation: VacancyEvaluation,
    *,
    feasibility: ApplicationFeasibility | None = None,
    recommendation: ApplicationRecommendation | None = None,
    seniority: SeniorityClassification | None = None,
    delivery_selection: DeliverySelection | None = None,
) -> None:
    score = _format_analysis_score(evaluation.match_percentage)
    company_name = vacancy.company or "unknown"
    feasibility_label = feasibility.label if feasibility is not None else "UNCLEAR"
    recommendation_label = recommendation.label if recommendation is not None else "CHECK_MANUALLY"
    seniority_label = seniority.label if seniority is not None else "UNKNOWN"
    _safe_echo("")
    _safe_echo(
        f"[{evaluation.decision.value}] {score} | [FEASIBILITY: {feasibility_label}] "
        f"| [RECOMMENDATION: {recommendation_label}]"
    )
    _safe_echo(f"{company_name} - {vacancy.title}")
    _safe_echo(f"Location: {vacancy.location or ''}")
    _safe_echo(f"Seniority: {seniority_label}")
    if delivery_selection is not None:
        _safe_echo(f"Delivery: {delivery_selection.disposition} — {delivery_selection.reason}")
    matched = [item.strip() for item in evaluation.matched_points if item.strip()]
    if matched:
        _safe_echo(f"Matched: {', '.join(matched[:4])}")
    # VacancyEvaluation has no dedicated hard-filter field; IGNORE uses decision_reason.
    reason = " ".join(evaluation.decision_reason.split()) if evaluation.decision_reason else ""
    if evaluation.decision == Decision.IGNORE and reason:
        _safe_echo(f"Rejected because: {reason}")
    elif reason:
        _safe_echo(f"Reasons: {reason}")
    if feasibility is not None and feasibility.warnings:
        _safe_echo(f"Feasibility: {'; '.join(feasibility.warnings)}")
    if recommendation is not None and recommendation.reasons:
        _safe_echo(f"Recommendation reasons: {'; '.join(recommendation.reasons)}")
    _safe_echo(f"URL: {vacancy.url}")


def _format_analysis_score(value: float | None) -> str:
    if value is None:
        return "n/a"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.1f}"


def _target_company_vacancy_freshness_rank(vacancy: NormalizedVacancy) -> tuple[int, float]:
    """Sortable freshness key: newer `published_at` sorts first.

    A missing or malformed date is treated as oldest (sorts last) rather than
    freshest, so a vacancy with no date can't jump ahead of ones with a known
    recent date -- it only loses ties against other dateless vacancies, which
    still fall back to the stable index tiebreak.
    """
    parsed = _parse_action_timestamp(vacancy.published_at)
    if parsed is None:
        return (1, 0.0)
    return (0, -parsed.timestamp())


def _target_company_nz_analysis_rank(vacancy: NormalizedVacancy) -> int:
    """0 for a New Zealand employment location (the vacancy's own location, never headquarters), else 1."""
    from app.resume_policy import ResumePolicyInput, decide_resume_variant

    return 0 if decide_resume_variant(ResumePolicyInput(location=vacancy.location)).is_nz else 1


def _select_target_company_analysis_vacancies(
    vacancies: list[NormalizedVacancy],
    *,
    analyze_limit: int,
    analyze_limit_per_company: int | None,
    selection_order: str = "source",
    deprioritize: Callable[[NormalizedVacancy], bool] | None = None,
    prefer_freshness: bool = False,
    priority_key: Callable[[NormalizedVacancy], tuple[int, ...]] | None = None,
) -> list[NormalizedVacancy]:
    """Pick vacancies to analyze under the global and per-company caps.

    `deprioritize` (used by the runtime cycle to push candidates with an
    unchanged cached analysis behind never-analyzed ones) never excludes a
    vacancy — it only breaks ties so fresh candidates drain first within the
    cap; deprioritized vacancies remain selectable once slots remain.

    `prefer_freshness` adds `published_at` as a relevance tiebreaker, ahead of
    source order, within a company's candidates. It's opt-in (used by the
    runtime cycle only) because the standalone analyze-target-companies
    CLI documents and tests that relevance ties keep source order.

    Selection is provider-fair: candidates are grouped by ATS provider (via
    `_target_company_form_provider`) before being grouped by company, and the
    final pick round-robins across providers in alphabetical order (not
    collection order, so a large Greenhouse backlog collected first can't
    consistently claim the budget ahead of Lever/Ashby/future providers) and,
    within each provider's turn, across its companies -- same as the
    per-company round-robin below. A provider with no more candidates in a
    round is simply skipped, so its unused turns flow to the remaining
    providers without any fixed per-provider quota.
    """
    if analyze_limit_per_company is None:
        if deprioritize is None and priority_key is None:
            return list(vacancies)[:analyze_limit]
        ranked = sorted(
            enumerate(vacancies),
            key=lambda pair: (priority_key(pair[1]) if priority_key else (0, 0),
                              bool(deprioritize(pair[1])) if deprioritize else False, pair[0]),
        )
        return [vacancy for _, vacancy in ranked][:analyze_limit]
    grouped_by_provider: dict[str, dict[str, list[tuple[int, NormalizedVacancy]]]] = {}
    for index, vacancy in enumerate(vacancies):
        provider = _target_company_form_provider(vacancy.source)
        company_name = vacancy.company or "unknown"
        grouped_by_provider.setdefault(provider, {}).setdefault(company_name, []).append((index, vacancy))

    provider_queues: list[list[NormalizedVacancy]] = []
    for provider in sorted(grouped_by_provider):
        ranked_by_company: list[list[NormalizedVacancy]] = []
        for items in grouped_by_provider[provider].values():
            if selection_order == "relevance":
                ranked = sorted(
                    items,
                    key=lambda pair: (
                        priority_key(pair[1]) if priority_key else (0, 0),
                        bool(deprioritize(pair[1])) if deprioritize else False,
                        -rank_title_for_analysis(pair[1].title).score,
                        _target_company_vacancy_freshness_rank(pair[1]) if prefer_freshness else 0,
                        pair[0],
                    ),
                )
            else:
                ranked = sorted(
                    items,
                    key=lambda pair: (
                        priority_key(pair[1]) if priority_key else (0, 0),
                        bool(deprioritize(pair[1])) if deprioritize else False,
                        pair[0],
                    ),
                )
            ranked_by_company.append([vacancy for _, vacancy in ranked][:analyze_limit_per_company])
        provider_queues.append(_round_robin_interleave(ranked_by_company))

    selected = _round_robin_interleave(provider_queues)
    if priority_key is not None:
        selected.sort(key=priority_key)  # stable: retains provider fairness within a priority tier
    return selected[:analyze_limit]


def _round_robin_interleave(
    ranked_queues: list[list[NormalizedVacancy]],
) -> list[NormalizedVacancy]:
    """Round-robin merge so no single queue exhausts the budget.

    Each queue is already ranked/capped by the caller; this only decides the
    pick order across queues, taking one candidate per queue per round in the
    order given until every queue is exhausted. A queue with nothing left in
    a round is skipped, so its turn flows to the remaining queues. Used both
    to interleave companies within a provider and, nested, to interleave
    providers themselves.
    """
    selected: list[NormalizedVacancy] = []
    round_index = 0
    while True:
        added_this_round = False
        for queue in ranked_queues:
            if round_index < len(queue):
                selected.append(queue[round_index])
                added_this_round = True
        if not added_this_round:
            return selected
        round_index += 1


def _print_target_company_selection_ranking(vacancies: list[NormalizedVacancy]) -> None:
    _safe_echo("Selection ranking:")
    if not vacancies:
        _safe_echo("  (none)")
        return
    for vacancy in vacancies:
        company_name = vacancy.company or "unknown"
        score = rank_title_for_analysis(vacancy.title).score
        _safe_echo(f"  {company_name} | {score} | {vacancy.title}")


def _normalize_analyze_selection_order(value: str | None, *, per_company_limit: bool) -> str:
    if value is None or not str(value).strip():
        return "relevance" if per_company_limit else "source"
    normalized = str(value).strip().lower()
    if normalized not in _ANALYZE_SELECTION_ORDER_CHOICES:
        allowed = ", ".join(_ANALYZE_SELECTION_ORDER_CHOICES)
        raise ValueError(f"Invalid --selection-order: {value}. Expected {allowed}.")
    return normalized


def _count_vacancies_by_company(vacancies: list[NormalizedVacancy]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for vacancy in vacancies:
        name = vacancy.company or "unknown"
        counts[name] = counts.get(name, 0) + 1
    return counts


def _select_target_companies(
    companies: list[TargetCompany],
    names: list[str] | None,
) -> list[TargetCompany]:
    if not names:
        return companies
    requested = [name.strip() for name in names if name.strip()]
    if not requested:
        return companies

    by_key = {item.name.casefold(): item for item in companies}
    selected: list[TargetCompany] = []
    missing: list[str] = []
    seen: set[str] = set()
    for name in requested:
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        match = by_key.get(key)
        if match is None:
            missing.append(name)
        else:
            selected.append(match)
    if missing:
        raise ValueError("Unknown company: " + ", ".join(missing))
    return selected


def _print_company_errors(errors: list[GreenhouseCompanyError], *, debug: bool) -> None:
    if not errors:
        _safe_echo("  (none)")
        return
    if not debug:
        for error in errors:
            _safe_echo(f"  {error.company_name}: {error.message}")
        return
    for error in errors:
        _safe_echo(f"  {error.company_name}:")
        if error.slug:
            _safe_echo(f"    slug: {error.slug}")
        if error.endpoint:
            _safe_echo(f"    endpoint: {error.endpoint}")
        if error.status_code is not None:
            _safe_echo(f"    status_code: {error.status_code}")
        if error.error_type:
            _safe_echo(f"    error_type: {error.error_type}")
        if error.attempts is not None:
            _safe_echo(f"    attempts: {error.attempts}")
        _safe_echo(f"    message: {error.message}")
        if error.response_snippet:
            _safe_echo(f"    response_snippet: {error.response_snippet}")


def _print_titles_by_company(
    *,
    vacancies: list[NormalizedVacancy],
    vacancy_counts: dict[str, int],
    limit: int,
) -> None:
    grouped: dict[str, list[str]] = {}
    seen: dict[str, set[str]] = {}
    for vacancy in vacancies:
        name = vacancy.company or "unknown"
        title = vacancy.title
        if name not in grouped:
            grouped[name] = []
            seen[name] = set()
        if title in seen[name]:
            continue
        seen[name].add(title)
        grouped[name].append(title)

    _safe_echo("")
    if not grouped:
        _safe_echo("Titles by company:")
        _safe_echo("  (none)")
        return

    for name in sorted(grouped):
        titles = grouped[name]
        count = vacancy_counts.get(name, len(titles))
        _safe_echo("")
        _safe_echo(f"Company: {name} ({count})")
        visible = titles[:limit]
        for title in visible:
            _safe_echo(f"  - {title}")
        remaining = len(titles) - len(visible)
        if remaining > 0:
            _safe_echo(f"  ... and {remaining} more")


@app.command("reset-imap-checkpoint")
def reset_imap_checkpoint(
    folder: str | None = typer.Option(None, "--folder", help="Mailbox folder (defaults to configured folder)."),
) -> None:
    settings = Settings()
    checkpoint_storage = ImapCheckpointStorage()
    removed = checkpoint_storage.reset(
        source=LinkedInEmailCollector.SOURCE,
        account_key=_linkedin_account_key(settings.linkedin_email_username),
        folder=folder or settings.linkedin_email_folder,
    )
    if removed:
        typer.echo("IMAP checkpoint reset.")
    else:
        typer.echo("IMAP checkpoint not found.")


@app.command("recover-linkedin-email-uids")
def recover_linkedin_email_uids(
    first_uid: int = typer.Option(..., "--first-uid", min=1, help="First IMAP UID of the affected range."),
    last_uid: int = typer.Option(..., "--last-uid", min=1, help="Last IMAP UID of the affected range (inclusive)."),
    expected_uidvalidity: str = typer.Option(
        ..., "--expected-uidvalidity",
        help="UIDVALIDITY recorded when the range was observed; on mismatch nothing is read or queued.",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report unseen vacancies without queuing them."),
) -> None:
    """Queue still-unseen vacancies from an explicit UID range for the regular run.

    Never changes the IMAP checkpoint, never analyzes and never sends Telegram
    messages. Already-seen identities and queued entries are not duplicated.
    """
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    if last_uid < first_uid:
        typer.secho("--last-uid must be >= --first-uid", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2)
    lock = _JobApplierLock(Path("data/job_applier.lock"))
    if not lock.acquire():
        typer.echo("Job Applier is running; stop it before recovery.")
        raise typer.Exit(code=1)
    try:
        seen_jobs = SeenJobsStorage()
        pending_store = PendingVacancyStorage()
        collector = _build_linkedin_email_collector(
            settings=settings,
            analyzer=build_analyzer(settings),
            seen_jobs=seen_jobs,
            email_client=_build_email_client(settings),
            pending_store=pending_store,
        )
        try:
            report = collector.recover_uid_range(
                first_uid, last_uid, expected_uidvalidity=expected_uidvalidity, dry_run=dry_run,
            )
        except (EmailConnectionError, EmailAuthenticationError) as exc:
            typer.secho(f"IMAP recovery failed: {type(exc).__name__}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        except ValueError as exc:
            typer.secho(f"Recovery refused: {exc}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        prefix = "DRY RUN " if dry_run else ""
        typer.echo(
            f"{prefix}LinkedIn recovery UID {first_uid}:{last_uid}: "
            + " ".join(f"{key}={value}" for key, value in report.items())
        )
        typer.echo(f"Pending backlog: {pending_store.counts(_PENDING_SOURCE).total}")
    finally:
        lock.release()


@app.command("linkedin-manual-review-preview")
def linkedin_manual_review_preview() -> None:
    """Show today's bounded CHECK_MANUALLY selection from recent LinkedIn RETAIN.

    Uses stored evaluations only: no LLM call, no Telegram send, no quota use.
    """
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    report = _run_linkedin_manual_review(settings=settings, deliveries=TelegramDeliveryStorage(), telegram_client=None,
                                         chat_id=_telegram_destination_chat_id(settings), dry_run=True)
    if not report.enabled:
        typer.echo("Manual review disabled (LINKEDIN_MANUAL_REVIEW_DAILY_LIMIT=0 or constraints unavailable).")
        return
    typer.echo(f"Day {report.day}: quota used {report.used_before}/{report.limit}; "
               f"lookback {settings.linkedin_manual_review_lookback_days} days")
    order = {MANUAL_REVIEW: 0, "QUOTA_EXHAUSTED": 1}
    for outcome in sorted(report.outcomes, key=lambda o: order.get(o.outcome, 2)):
        typer.echo(f"{outcome.outcome:18} {outcome.external_id} {outcome.title} — {outcome.reason}")
    typer.echo("Totals: " + " ".join(f"{k}={v}" for k, v in sorted(report.counts().items())))


@app.command("resolve-target-delivery")
def resolve_target_delivery(
    identity: str | None = typer.Argument(None, help="<source>:<external_id>; omit to list unresolved send claims"),
    delivered: bool | None = typer.Option(None, "--delivered/--not-delivered",
                                          help="Your finding after checking the Target Companies chat"),
    message_id: int = typer.Option(0, "--message-id", min=0, help="Telegram message id of the card, if known"),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db-path"),
) -> None:
    """Resolve a Target Companies send interrupted or failed ambiguously (never retried automatically).

    --delivered records the card as sent; --not-delivered removes the claim so a later ordinary cycle
    (or reconsideration with --retry-interrupted) may deliver it. Never sends anything itself. Runs under
    the delivery lock, so an in-flight send (claim -> Telegram -> record) is never shown or resolved.
    Review-lane quota: --delivered changes nothing; --not-delivered releases the vacancy's slot only if
    it is in today's ledger (an earlier day's slot is history; a later re-delivery reserves normally).
    """
    from app.company_watch.manual_review import ManualReviewQuota
    from app.company_watch.review_lane import QUOTA_KEY

    deliveries = TelegramDeliveryStorage(db_path)
    if identity is None:
        with _target_company_delivery_lock(deliveries):
            claims = deliveries.list_target_send_claims()
        for source, external_id, chat, status, claimed_at in claims:
            typer.echo(f"{status:22} {claimed_at} {source}:{external_id} chat={chat}")
        typer.echo(f"Unresolved Target Companies send claims: {len(claims)}")
        return
    if delivered is None:
        typer.echo("Choose --delivered or --not-delivered after checking Telegram")
        raise typer.Exit(2)
    source, _, external_id = identity.rpartition(":")
    settings = Settings()
    chat_id = _telegram_destination_chat_id(settings, TelegramDestination.TARGET_COMPANIES)
    with _target_company_delivery_lock(deliveries):
        resolved = bool(source) and deliveries.resolve_target_send_claim(
            source=source, external_id=external_id, chat_id=chat_id, delivered=delivered, message_id=message_id)
        if resolved and not delivered:
            ManualReviewQuota(deliveries, limit=int(settings.target_companies_review_daily_limit or 0),
                              state_key=QUOTA_KEY, timezone_name=settings.linkedin_manual_review_timezone
                              ).release(identity)
    if not resolved:
        typer.echo(f"No unresolved send claim for {identity}")
        raise typer.Exit(1)
    typer.echo(f"{identity}: " + ("recorded as delivered" if delivered else "claim removed; may be delivered again"))


@app.command("reconsider-target-companies")
def reconsider_target_companies(
    ids: list[str] = typer.Option([], "--id", help="Vacancy identity (<source>:<id> or bare id); repeatable"),
    rule: str | None = typer.Option(None, "--rule", help="Select A/B candidates affected by one corrected rule: "
                                    "language-blocker, skill-gap, stack or geography"),
    limit: int = typer.Option(..., "--limit", min=1, max=10, help="Mandatory maximum number of sends/analyses"),
    execute_run: bool = typer.Option(False, "--execute/--dry-run", help="Default: read-only dry run"),
    allow_analysis: bool = typer.Option(False, "--allow-analysis", help="Permit paid analysis for group B"),
    retry_interrupted: bool = typer.Option(False, "--retry-interrupted", help="Retry CLAIMED/FAILED (ambiguous) vacancies; only after confirming in Telegram "
                                           "that the original card did not arrive"),
    show: str = typer.Option("AB", "--show", help="Groups to list in the report (e.g. ABCDE)"),
    db_path: Path = typer.Option(Path("data/jobs.db"), "--db", hidden=True),
) -> None:
    """Reconsider stored Target Companies decisions under the current policies.

    Dry run: classifies every listed vacancy with a stored analysis into A (deterministic, no LLM),
    B (needs one fresh analysis), C (mismatch/excluded), D (closed/stale) and E (delivered, applied,
    skipped or repost); no writes, sends or LLM calls. --execute needs --id or --rule and is the
    explicit authorization for historical vacancies; it uses the ordinary delivery path and the
    review lane's daily quota, and never writes the analysis cache.
    """
    import app.reconsider_target_companies as recon
    from app.company_watch.reconsideration import GROUP_LABELS, RULES

    if rule is not None and rule not in RULES:
        typer.echo(f"Unknown rule {rule!r}; expected one of {', '.join(RULES)}")
        raise typer.Exit(2)
    if execute_run and not (ids or rule):
        typer.echo("--execute requires explicit --id values or one --rule")
        raise typer.Exit(2)
    settings = Settings()
    deliveries = TelegramDeliveryStorage(db_path)
    chat_id = _telegram_destination_chat_id(settings, TelegramDestination.TARGET_COMPANIES)
    loaded = load_target_companies_config(DEFAULT_TARGET_COMPANIES_PATH)
    policy = load_domain_policy(DEFAULT_TARGET_COMPANIES_PATH.parent / "discovery_policy.yaml")
    allowed = [c for c in loaded.companies if not excluded_domain_reason(company=c.name, policy=policy)]
    by_name = {c.name.casefold(): c for c in allowed}
    constraints = load_candidate_constraints(DEFAULT_CANDIDATE_CONSTRAINTS_PATH)
    cache = TargetCompanyAnalysisCache(DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH)
    cache.load()
    lane_limit = settings.target_companies_review_daily_limit
    candidates = recon.assess(listings=recon.collect_listings(allowed), cache=cache, deliveries=deliveries,
                              chat_id=chat_id, constraints=constraints, companies_by_name=by_name,
                              domain_policy=policy, lane_limit=lane_limit)
    selected = recon.select(candidates, ids=set(ids), rule=rule)
    counts: dict[str, int] = {}
    if execute_run:
        counts = recon.execute(
            selected, limit=limit, deliveries=deliveries, chat_id=chat_id,
            telegram_client=_telegram_client_for(settings, TelegramDestination.TARGET_COMPANIES), settings=settings,
            allow_analysis=allow_analysis, analyzer_factory=lambda: build_analyzer(settings),
            reassess=lambda c, fresh: recon.reassess_with(c, fresh, constraints=constraints,
                                                          companies_by_name=by_name, lane_limit=lane_limit),
            retry_interrupted=retry_interrupted)
    groups = {g: sum(1 for c in candidates if c.assessment.group == g) for g in GROUP_LABELS}
    typer.echo("Reconsideration " + ("EXECUTE" if execute_run else "DRY RUN (no writes, sends or LLM calls)"))
    typer.echo("Groups: " + " | ".join(f"{g} {GROUP_LABELS[g]}: {n}" for g, n in groups.items()))
    for candidate in candidates:
        if candidate.assessment.group in show.upper() or candidate in selected:
            typer.echo(recon.describe(candidate))
    paid = [c for c in selected if c.assessment.needs_llm][:limit] if selected else []
    typer.echo(f"Selected: {len(selected)} | paid analyses this batch: {len(paid) if allow_analysis or not execute_run else 0}"
               + (" | " + " ".join(f"{k}={v}" for k, v in counts.items()) if counts else ""))


@app.command("deliver-stored-vacancy")
def deliver_stored_vacancy(
    source: str = typer.Option(..., "--source", help="hh-email, habr or linkedin-email"),
    external_id: str = typer.Option(..., "--id", help="Stored vacancy id"),
    dry_run: bool = typer.Option(True, "--dry-run/--send", help="Default: strictly read-only preview"),
    allow_potential_for: str | None = typer.Option(None, "--allow-potential-for",
                                                   help="Vacancy id allowed below the STRONG threshold"),
    allow_lead_for: str | None = typer.Option(None, "--allow-lead-for",
                                              help="Vacancy id allowed despite a Lead/Tech Lead title"),
    db_path: Path = typer.Option(Path("data/jobs.db"), "--db", hidden=True),
    chat_id_override: str | None = typer.Option(None, "--chat-id", hidden=True),
) -> None:
    """Deliver ONE stored vacancy through the normal path after re-checking current safeguards.

    No LLM, mailbox, getUpdates, checkpoint, discovery-cache or quota access.
    Exit codes: 0 eligible/sent, 1 not eligible/not sent, 2 invalid request,
    3 ambiguous send outcome (claim kept; verify in Telegram, never auto-retried).
    """
    import app.stored_delivery as stored_delivery

    overrides: set[str] = set()
    for flag, value, kind in (("--allow-potential-for", allow_potential_for, stored_delivery.OVERRIDE_POTENTIAL),
                              ("--allow-lead-for", allow_lead_for, stored_delivery.OVERRIDE_LEAD)):
        if value is None:
            continue
        if value != external_id:
            typer.secho(f"{flag} must name the same vacancy id as --id ({external_id}); refusing", err=True,
                        fg=typer.colors.RED)
            raise typer.Exit(code=2)
        overrides.add(kind)
    if chat_id_override is not None:
        chat_id = chat_id_override
        settings = None
    else:
        try:
            settings = Settings()
        except ValidationError as exc:
            typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=2) from exc
        chat_id = _telegram_destination_chat_id(settings)
    try:
        stored = stored_delivery.load_stored_vacancy(db_path, source, external_id)
        constraints = load_candidate_constraints()
    except (stored_delivery.StoredVacancyError, CandidateConstraintsLoadError) as exc:
        typer.secho(f"Refused: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    closed = stored_delivery.habr_expired(db_path.parent / "habr", external_id) if source == "habr" else None
    tracked = None
    if source.startswith("target_company:"):
        from app.company_watch.availability import CLOSED, EXPIRED, AvailabilityStore
        tracked = AvailabilityStore(TelegramDeliveryStorage(db_path)).get(source, external_id)
        if tracked.state in {CLOSED, EXPIRED}:
            closed = True  # confirmed by job-board evidence; UNKNOWN keeps the previous behaviour
    assessment = stored_delivery.assess_stored_vacancy(
        stored, chat_id=chat_id, overrides=overrides, constraints=constraints, policy=load_domain_policy(),
        closed=closed, companies=_priority_companies())
    availability = (f"{tracked.state.lower()} ({tracked.reason}; last confirmed {tracked.last_seen or 'never'})"
                    if tracked is not None else
                    "closed/expired (stored source state)" if closed else
                    "unknown (Habr detail page last seen open in stored state; recheck before applying)"
                    if closed is False else "unknown")
    vacancy = stored.vacancy
    typer.echo(f"Vacancy: {source}:{external_id} — {vacancy.title} | {vacancy.company or '?'} | "
               f"{vacancy.location or '?'}")
    typer.echo(f"URL: {vacancy.url}")
    typer.echo(f"Snapshot: {stored.verification}")
    typer.echo(f"First discovery: {stored.first_seen_at or 'unknown'}; {stored_delivery.publication_note(stored)}; "
               f"availability: {availability}")
    typer.echo(f"Stored evaluation: {stored.evaluation.decision.value} — {stored.evaluation.decision_reason}")
    typer.echo(f"History: {stored.history_status or 'none'}; delivered to this chat: "
               f"{'yes' if str(chat_id) in stored.delivered_chats else 'no'}")
    typer.echo(f"Overrides used: {'; '.join(assessment.overrides_used) or 'none'}")
    typer.echo(f"Route if sent: {HH_ROUTE if source == 'hh-email' else assessment.route}")
    typer.echo(("ELIGIBLE: " if assessment.eligible else "NOT ELIGIBLE: ") + "; ".join(assessment.reasons))
    if dry_run:
        typer.echo("Dry run: nothing was written or sent.")
        raise typer.Exit(code=0 if assessment.eligible else 1)
    if not assessment.eligible:
        raise typer.Exit(code=1)

    item = PipelineItem(source=source, vacancy=vacancy, identity=f"{source}:{external_id}", storage_source=source,
                        storage_external_id=external_id, analysis_result=assessment.evaluation,
                        telegram_eligible=True, manual_review=True)
    if assessment.hh_route is not None:
        route = assessment.hh_route
        item.feasibility, item.recommendation, item.delivery_selection = route.feasibility, route.recommendation, \
            route.selection
        item.manual_review_route, item.manual_review_info = HH_ROUTE, HH_INFO
        item.manual_review_note = f"{assessment.info[0]} {HH_LOCATION_NOTE}"
    else:
        item.delivery_selection = DeliverySelection("RECOVERY", "MATCH", "UNKNOWN",
                                                    "User-approved recovery: " + "; ".join(assessment.reasons))
        item.manual_review_route = assessment.route
        item.manual_review_info, item.manual_review_note = assessment.info[0], assessment.info[1]

    if not stored_delivery.claim_delivery(db_path, source, external_id, chat_id):
        typer.echo("Not sent: already delivered, claimed by another sender, or decided by the user.")
        raise typer.Exit(code=1)
    storage = TelegramDeliveryStorage(db_path=db_path)

    class _ClaimAwareStorage:
        """The normal storage, except that our own pending claim does not count as a delivery."""

        def __getattr__(self, name):
            return getattr(storage, name)

        def get_message_ref(self, *, source: str, external_id: str, chat_id: str):  # noqa: A002
            if (source, external_id, str(chat_id)) == (item.source, item.storage_external_id, str(chat_id_value)):
                return None
            return storage.get_message_ref(source=source, external_id=external_id, chat_id=chat_id)

    chat_id_value = chat_id
    base_client = _telegram_client_for(settings) if settings is not None else None
    if base_client is None:
        stored_delivery.release_claim(db_path, source, external_id, chat_id)
        typer.secho("Refused: sending requires the production Telegram configuration", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2)

    class _RecordingClient:
        error: BaseException | None = None

        def send_vacancy_card(self, card):
            try:
                return base_client.send_vacancy_card(card)
            except Exception as exc:  # noqa: BLE001 - classified below, re-raised for the normal path
                _RecordingClient.error = exc
                raise

    _deliver_pipeline_items(pipeline=PipelineResult(items=[item]), deliveries=_ClaimAwareStorage(),
                            telegram_client=_RecordingClient(), chat_id=chat_id,
                            owned_claims=frozenset({(source, external_id, str(chat_id))}))
    if item.telegram_delivered:
        typer.echo("Sent through the normal delivery path; history status SENT recorded.")
        return
    if _RecordingClient.error is not None and stored_delivery.is_ambiguous_send_error(_RecordingClient.error):
        stored_delivery.mark_claim_uncertain(db_path, source, external_id, chat_id)
        typer.secho("AMBIGUOUS: Telegram may have delivered the card. The claim is kept as RECOVERY_UNCERTAIN "
                    "and nothing will be retried; check the chat before any further action.", fg=typer.colors.YELLOW)
        raise typer.Exit(code=3)
    stored_delivery.release_claim(db_path, source, external_id, chat_id)
    typer.echo(f"Not sent: {item.error or 'already delivered or decided'}; claim released.")
    raise typer.Exit(code=1)


def _readonly_exists(sql: str, params: tuple) -> bool:
    """Read-only lookup in the runtime database; never creates tables or rows."""
    db_path = Path("data/jobs.db")
    if not db_path.exists():
        return False
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            return conn.execute(sql, params).fetchone() is not None
    except sqlite3.Error:
        return False


@app.command("hh-email-preview")
def hh_email_preview(
    eml: list[Path] = typer.Option(None, "--eml", help="Replay local .eml files instead of reading the mailbox."),
    folder: str | None = typer.Option(None, "--folder", help="Mailbox folder (defaults to HH_EMAIL_FOLDER)."),
) -> None:
    """Show how HH saved-search emails would be routed, without any side effect.

    Read-only mailbox (EXAMINE + BODY.PEEK), no checkpoint change, no backlog
    write, no seen marks, no LLM call and no Telegram send.
    """
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    if folder:
        settings = settings.model_copy(update={"hh_email_folder": folder})
    if not settings.hh_email_enabled:
        typer.echo("Note: HH_EMAIL_ENABLED=false; `run` does not collect HH. Preview only.")
    collector = _build_hh_email_collector(settings=settings, pending_store=None,
                                          checkpoint_storage=ReadOnlyImapCheckpointStorage())
    if eml:
        report = _hh_replay_eml_files(eml)
    else:
        try:
            report = collector.preview()
        except (EmailConnectionError, EmailAuthenticationError) as exc:
            typer.secho(f"HH IMAP preview failed: {type(exc).__name__}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1) from exc
        typer.echo(f"Folder {report.folder!r}: mode={report.mode} uidvalidity={report.uidvalidity} "
                   f"checkpoint={report.checkpoint_before} searched={report.searched}")
    typer.echo(f"Messages={report.messages_matched} rejected={report.rejected} parse_errors={report.parse_errors} "
               f"extracted={report.extracted} duplicates={report.duplicates} "
               f"cross_site_merged={report.cross_site_merged} unique={report.unique}")
    try:
        constraints = load_candidate_constraints()
    except CandidateConstraintsLoadError:
        typer.secho("Candidate constraints unavailable; HH routing fails closed.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)
    try:
        profiles = _load_configured_resume_profiles(settings).profiles
    except Exception:  # noqa: BLE001 - preview still routes without a resume registry
        profiles = None
    policy = load_domain_policy()
    companies = _priority_companies()
    chat_id = ""
    try:
        chat_id = _telegram_destination_chat_id(settings)
    except Exception:  # noqa: BLE001
        pass
    rows: list[tuple[int, int, str]] = []
    totals: dict[str, int] = {}
    would_send = 0
    for vacancy in report.vacancies:
        result = route_hh_vacancy(
            vacancy, constraints=constraints, company=companies.get((vacancy.company or "").casefold()),
            domain_reason=excluded_domain_reason(company=vacancy.company or "", source=vacancy.source,
                                                 text=vacancy.description or "", policy=policy),
            profiles=profiles)
        delivered = _readonly_exists("select 1 from telegram_deliveries where source = ? and external_id = ?",
                                     (HH_SOURCE, vacancy.external_id))
        seen = _readonly_exists("select 1 from seen_jobs where source = ? and external_id = ?",
                                (HH_SOURCE, vacancy.external_id))
        state = " [already delivered]" if delivered else " [seen]" if seen else ""
        if result.disposition == HH_CHECK_MANUALLY and not delivered and not seen:
            would_send += 1
        totals[result.disposition] = totals.get(result.disposition, 0) + 1
        salary = f" | {vacancy.snippet}" if vacancy.snippet else ""
        order = {HH_CHECK_MANUALLY: 0, "RETAIN": 1, "SKIP": 2}.get(result.disposition, 3)
        rows.append((order, result.gate.tier, f"{result.disposition:14} {vacancy.external_id} {vacancy.title} | "
                     f"{vacancy.company or '-'} | {vacancy.location or '-'}{salary} — {result.reason}{state}"))
    for _, _, line in sorted(rows, key=lambda row: (row[0], row[1])):
        typer.echo(line)
    typer.echo("Totals: " + " ".join(f"{k}={v}" for k, v in sorted(totals.items()))
               + f"; would send now: {would_send} CHECK_MANUALLY card(s) to the general discovery chat"
               + ("" if chat_id else " (chat not configured)"))


def _hh_replay_eml_files(paths: list[Path]):
    from email import message_from_bytes
    from email.utils import parsedate_to_datetime

    from app.collectors.email_imap_client import ImapSyncResult, RawEmailMessage, classify_hh_message

    messages = []
    rejected = 0
    for index, path in enumerate(paths, start=1):
        message = message_from_bytes(path.read_bytes())
        try:
            received = parsedate_to_datetime(message.get("Date")) if message.get("Date") else None
        except (TypeError, ValueError):
            received = None
        raw = RawEmailMessage(uid=str(index), message_id=str(message.get("Message-ID") or index),
                              from_address=str(message.get("From") or ""), subject=str(message.get("Subject") or ""),
                              received_at=received, email_message=message)
        accepted, _reason = classify_hh_message(raw)
        if accepted:
            messages.append(raw)
        else:
            rejected += 1

    class _Replay:
        folder = "replay"
        username = "replay"

        def fetch_linkedin_messages_sync(self, **_kwargs):
            return ImapSyncResult(
                mode="replay", checkpoint_before=None, checkpoint_after=None, highest_uid_seen=None, uidvalidity=None,
                uidvalidity_changed=False, searched_uids=len(paths), fetch_attempted=len(paths),
                fetch_succeeded=len(paths), decode_succeeded=len(paths), rejected_sender=0, rejected_subject=rejected,
                messages_matched=len(messages), messages_fetched=len(paths), search_criteria="replay",
                rejection_events=[], classification_counts={}, classification_events=[], timings_ms={},
                messages=messages)

    return HHEmailCollector(_Replay(), ReadOnlyImapCheckpointStorage(Path("/nonexistent/replay.db")),
                            None).preview()


@app.command("send-linkedin-telegram")
def send_linkedin_telegram(
    limit: int = typer.Option(20, "--limit", min=1),
    include_strong: bool = typer.Option(True, "--include-strong/--no-include-strong"),
    include_potential: bool = typer.Option(True, "--include-potential/--no-include-potential"),
    dry_run: bool = typer.Option(False, "--dry-run"),
    verbose: bool = typer.Option(False, "--verbose"),
    backfill: bool = typer.Option(False, "--backfill"),
    rescan: bool = typer.Option(False, "--rescan", help="Run bounded historical scan without changing checkpoint."),
    reset_imap_checkpoint: bool = typer.Option(
        False,
        "--reset-imap-checkpoint",
        help="Reset saved IMAP UID checkpoint before collection.",
    ),
    since_days: int | None = typer.Option(
        None,
        "--since-days",
        min=1,
        help="Override bounded lookback window for bootstrap/rescan.",
    ),
    parser_trace: bool = typer.Option(False, "--parser-trace", help="Print detailed parser card-boundary diagnostics."),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc

    if not dry_run:
        _require_telegram_settings(settings)
        telegram_client = _telegram_client_for(settings, TelegramDestination.LINKEDIN)
    else:
        telegram_client = None

    analyzer = build_analyzer(settings)
    seen_jobs = SeenJobsStorage()
    deliveries = TelegramDeliveryStorage()
    email_client = _build_email_client(settings)
    collector = _build_linkedin_email_collector(
        settings=settings,
        analyzer=analyzer,
        seen_jobs=seen_jobs,
        email_client=email_client,
        bootstrap_lookback_days=since_days,
    )
    if reset_imap_checkpoint:
        collector.reset_checkpoint()

    try:
        report = collector.collect_and_analyze(
            limit=limit,
            dry_run=dry_run,
            skip_seen=(not dry_run and not backfill),
            analyze_in_dry_run=dry_run,
            mark_seen=False,
            rescan=rescan,
        )
    except (EmailConnectionError, EmailAuthenticationError) as exc:
        _ = exc
        typer.secho("Ошибка подключения к почте LinkedIn alerts.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    if not dry_run:
        _sync_application_history(report.processed)
    diagnostics_method = getattr(collector, "last_sync_diagnostics", None)
    if callable(diagnostics_method):
        _print_linkedin_sync_diagnostics(diagnostics_method(), verbose=verbose, parser_trace=parser_trace)
    for item in report.processed:
        if item.evaluation is None:
            if verbose and item.skipped_by_prefilter:
                reason = _quote_log_text(item.decision_reason or "Title does not contain an allowed Java/backend role signal")
                typer.echo(f'SKIP PREFILTERED title="{_quote_log_text(item.title)}" reason="{reason}"')
            continue
        seen_info = seen_jobs.is_seen("linkedin-email", item.external_id)
        delivered_info = deliveries.was_sent(
            "linkedin-email",
            item.external_id,
            _telegram_destination_chat_id(settings),
        )
        if seen_info:
            report.already_seen += 1
            if dry_run and verbose:
                typer.echo(f"INFO ALREADY_SEEN {item.title}")
        if delivered_info:
            report.already_delivered += 1
            if dry_run and verbose:
                typer.echo(f"INFO ALREADY_DELIVERED {item.title}")

        decision = item.evaluation.decision.value
        if decision == "STRONG_MATCH" and not include_strong:
            if verbose:
                typer.echo(f"SKIP {decision} {item.title}")
            continue
        if decision == "POTENTIAL_MATCH" and not include_potential:
            if verbose:
                typer.echo(f"SKIP {decision} {item.title}")
            continue
        if not _meets_telegram_min_match(decision, settings.telegram.job_feed.min_match):
            if verbose:
                typer.echo(f"SKIP {decision} {item.title}")
            continue

        try:
            from app.telegram.formatter import format_telegram_card_html

            card_evaluation = _resolved_resume_evaluation(item.evaluation)
            warnings, info_items = card_display_sections(card_evaluation)
            card = TelegramVacancyCard(
                source=map_source_to_code("linkedin-email"),
                external_id=item.external_id,
                decision=decision,
                title=item.title,
                company=item.company,
                location=item.location,
                url=item.url,
                match_percentage=item.evaluation.match_percentage,
                gaps=item.evaluation.gaps,
                nuances=item.evaluation.nuances,
                warnings=warnings,
                info_items=info_items,
                recommended_resume=card_evaluation.resume_variant or card_evaluation.recommended_resume.value,
                content_completeness=item.content_completeness,
                decision_reason=item.evaluation.decision_reason,
            )
            formatted_card = format_telegram_card_html(card)
        except ValueError as exc:
            report.send_errors += 1
            logger.error("Telegram card prepare failed for job %s: %s", item.external_id, exc)
            continue

        report.prepared_cards += 1

        if dry_run:
            if verbose:
                typer.echo(f"WOULD_SEND {decision} {item.title}")
            typer.echo("--------------------------------")
            typer.echo(formatted_card)
            continue

        if delivered_info:
            if verbose:
                typer.echo(f"SKIP ALREADY_DELIVERED {item.title}")
            continue

        try:
            message_ref = telegram_client.send_vacancy_card(card)  # type: ignore[union-attr]
        except (TelegramRequestError, ValueError) as exc:
            report.send_errors += 1
            logger.error(
                "Telegram send failed for job %s: %s",
                item.external_id,
                _format_telegram_error(exc, secrets=[]),
            )
            continue

        deliveries.save_sent(
            source="linkedin-email",
            external_id=item.external_id,
            chat_id=_telegram_destination_chat_id(settings),
            message_id=message_ref.message_id,
        )
        deliveries.mark_history_status(
            source="linkedin-email",
            external_id=item.external_id,
            status="SENT",
            timestamp_field="sent_at",
        )
        report.sent += 1

    typer.echo(f"Найдено писем: {report.emails_found}")
    typer.echo(f"Извлечено вакансий: {report.vacancies_extracted}")
    typer.echo(f"Уникальных вакансий: {report.unique_vacancies}")
    typer.echo(f"Уже в seen_jobs: {report.already_seen}")
    typer.echo(f"Проанализировано: {report.analyzed}")
    typer.echo(f"Подготовлено карточек: {report.prepared_cards}")
    typer.echo(f"Отправлено в Telegram: {report.sent}")
    typer.echo(f"Уже отправлялись: {report.already_delivered}")
    typer.echo(f"Ошибок отправки: {report.send_errors}")


@app.command("prepare-telegram-applications")
def prepare_telegram_applications(
    limit: int = typer.Option(10, "--limit", min=1),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc

    if not dry_run:
        _require_telegram_settings(settings)
        telegram_client = _telegram_client_for(settings, TelegramDestination.LINKEDIN)
    else:
        telegram_client = None

    analyzer = build_analyzer(settings)
    llm_client = LLMClient(
        api_url=settings.llm_api_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
    )
    resume_profiles = _load_configured_resume_profiles(settings)
    email_client = _build_email_client(settings, mark_as_read=False)
    storage = TelegramDeliveryStorage()
    service = PreparationService(
        analyzer=analyzer,
        llm_client=llm_client,
        email_client=email_client,
        resumes_dir=settings.resumes_dir,
        artifacts_dir=settings.prepared_artifacts_dir,
        candidate_name=settings.candidate_name,
        cover_letter_pdf_font_path=settings.cover_letter_pdf_font_path,
        preferred_language=settings.candidate_preferred_language,
        grammatical_gender=settings.candidate_grammatical_gender,
        prepare_cache=storage,
        resume_profiles=resume_profiles,
    )
    result = _prepare_requested_applications(
        settings=settings,
        service=service,
        storage=storage,
        telegram_client=telegram_client,
        limit=limit,
        dry_run=dry_run,
        print_dry_run_items=dry_run,
        timing_logger=None,
    )

    typer.echo(f"В очереди: {result.queue_items}")
    typer.echo(f"Сгенерировано пакетов: {result.generated_packages}")
    typer.echo(f"Подготовлено успешно: {result.prepared_successfully}")
    typer.echo(f"Отправлено в Telegram: {result.telegram_sent}")
    typer.echo(f"Ошибок: {result.errors_count}")
    typer.echo(f"PDF отправлено из кэша: {result.pdf_cached}")
    typer.echo(f"PDF загружено заново: {result.pdf_uploaded}")
    typer.echo(f"PDF отсутствует: {result.pdf_missing}")
    typer.echo(f"Ошибок PDF: {result.pdf_errors}")


@app.command("run")
def run_pipeline(
    verbose: bool = typer.Option(False, "--verbose"),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    _require_telegram_settings(settings)

    lock = _JobApplierLock(
        Path("data/job_applier.lock"),
        log_fn=_component_log("main") if verbose else None,
    )
    if not lock.acquire():
        typer.echo("Job Applier is already running.")
        raise typer.Exit(code=1)

    analyzer = build_analyzer(settings)
    llm_client = LLMClient(
        api_url=settings.llm_api_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
    )
    resume_profiles = _load_configured_resume_profiles(settings)
    email_client = _build_email_client(settings)
    seen_jobs = SeenJobsStorage()
    deliveries = TelegramDeliveryStorage()
    pending_store = PendingVacancyStorage()
    hh_language_agnostic = _hh_language_agnostic_lane(settings, deliveries) if settings.hh_email_enabled else None
    runtime_collectors = _build_runtime_collectors(
        settings=settings,
        analyzer=analyzer,
        seen_jobs=seen_jobs,
        email_client=email_client,
        deliveries=deliveries,
        pending_store=pending_store,
    )
    collectors: list[Collector] = runtime_collectors
    _log_feature_switches(settings)
    telegram_client = _telegram_client_for(settings, TelegramDestination.LINKEDIN)
    _recover_and_requeue_abandoned_preparations(
        settings=settings,
        storage=deliveries,
        telegram_client=telegram_client,
    )
    callback_resume_cache = ResumeCacheService(
        resumes_dir=settings.resumes_dir,
        storage=deliveries,
        telegram_client=telegram_client,
        resume_paths={profile.id: profile.pdf for profile in resume_profiles.profiles},
    )
    preparation_service = PreparationService(
        analyzer=analyzer,
        llm_client=llm_client,
        email_client=email_client,
        resumes_dir=settings.resumes_dir,
        artifacts_dir=settings.prepared_artifacts_dir,
        candidate_name=settings.candidate_name,
        cover_letter_pdf_font_path=settings.cover_letter_pdf_font_path,
        preferred_language=settings.candidate_preferred_language,
        grammatical_gender=settings.candidate_grammatical_gender,
        prepare_cache=deliveries,
        resume_profiles=resume_profiles,
    )

    interval = max(1, int(settings.pipeline_interval_seconds))
    poll_interval = max(1, int(settings.telegram_poll_interval_seconds))
    offset_raw = deliveries.get_state("telegram_update_offset")
    offset = int(offset_raw) if offset_raw and offset_raw.isdigit() else None
    prepare_stop_event = threading.Event()
    prepare_wakeup_event = threading.Event()
    prepare_thread = threading.Thread(
        target=_prepare_worker_loop,
        kwargs={
            "settings": settings,
            "service": preparation_service,
            "telegram_client": telegram_client,
            "stop_event": prepare_stop_event,
            "wakeup_event": prepare_wakeup_event,
            "verbose": verbose,
        },
        name="prepare-worker",
        daemon=True,
    )
    if verbose:
        _run_log(f"Worker thread daemon={prepare_thread.daemon}", component="main")
    prepare_thread.start()

    cleanup_scheduler = _CleanupScheduler()
    cleanup_stop_event = threading.Event()
    cleanup_thread = threading.Thread(
        target=_cleanup_worker_loop,
        kwargs={
            "telegram_client": telegram_client,
            "scheduler": cleanup_scheduler,
            "stop_event": cleanup_stop_event,
        },
        name="cleanup-worker",
        daemon=True,
    )
    cleanup_thread.start()

    _run_log("Job Applier started.", component="main")
    _run_log("Press Ctrl+C to stop.", component="main")
    _run_log("Poller started.", component="poller")

    def _poll_callbacks_now(*, timeout: int) -> None:
        nonlocal offset
        try:
            offset, prepare_requests = _poll_telegram_actions_once(
                client=telegram_client,
                storage=deliveries,
                configured_chat_id=str(_telegram_destination_chat_id(settings)),
                allowed_chat_ids=configured_telegram_chat_ids(settings.telegram),
                offset=offset,
                timeout=timeout,
                resumes_dir=settings.resumes_dir,
                artifacts_dir=settings.prepared_artifacts_dir,
                resume_cache_service=callback_resume_cache,
                timing_logger=_component_log("poller") if verbose else None,
                undo_window_seconds=settings.undo_window_seconds,
                cleanup_scheduler=cleanup_scheduler,
                application_prepare_sync=False,
            )
            if prepare_requests > 0:
                _run_log("Prepare request received", component="poller")
                prepare_wakeup_event.set()
        except TelegramRequestError as exc:
            details = _format_telegram_error(exc, secrets=_runtime_secrets(settings))
            _run_log(f"Telegram poll failed:\n  {details}", component="poller")
            if timeout > 0:
                time.sleep(poll_interval)

    def _pipeline_worker_loop() -> None:
        # Cycles run on their own thread so collect/analyze/deliver never delays
        # the Telegram callback loop. The first cycle always completes before the
        # stop event is checked, mirroring the previous inline behaviour.
        next_cycle_monotonic = 0.0
        while True:
            now = time.monotonic()
            if now >= next_cycle_monotonic:
                try:
                    cycle_start = time.monotonic()
                    collect_start = time.monotonic()
                    pipeline_result = _collect_pipeline_items(
                        collectors=collectors,
                        safe_error_formatter=lambda source, exc: _format_collector_error(
                            source=source,
                            exc=exc,
                            imap_host=settings.linkedin_email_imap_host,
                            secrets=_runtime_secrets(settings),
                        ),
                    )
                    collect_ms = max(0, int((time.monotonic() - collect_start) * 1000))
                    analyze_start = time.monotonic()
                    _analyze_pipeline_items(
                        analyzer=analyzer,
                        seen_jobs=seen_jobs,
                        pipeline=pipeline_result,
                        limit=20,
                        skip_seen=True,
                        mark_seen=True,
                        verbose=verbose,
                        telegram_min_match=settings.telegram.job_feed.min_match,
                        analysis_lookup=deliveries.get_prepare_cache,
                        pending_store=pending_store,
                        hh_language_agnostic=hh_language_agnostic,
                    )
                    analyze_ms = max(0, int((time.monotonic() - analyze_start) * 1000))
                    telegram_start = time.monotonic()
                    _deliver_pipeline_items(
                        pipeline=pipeline_result,
                        deliveries=deliveries,
                        telegram_client=telegram_client,
                        chat_id=_telegram_destination_chat_id(settings),
                    )
                    telegram_ms = max(0, int((time.monotonic() - telegram_start) * 1000))
                    _log_habr_outcome(pipeline_result)
                    _settle_pending_items(pipeline=pipeline_result, pending_store=pending_store)
                    manual_report = None
                    try:
                        manual_report = _run_linkedin_manual_review(
                            settings=settings, deliveries=deliveries, telegram_client=telegram_client,
                            chat_id=_telegram_destination_chat_id(settings),
                        )
                    except Exception as exc:  # noqa: BLE001 - never blocks the cycle or other sources
                        _run_log(f"Manual review failed: {type(exc).__name__}", component="main")
                    nz_report = None
                    try:
                        nz_report = _run_linkedin_manual_review(
                            settings=settings, deliveries=deliveries, telegram_client=telegram_client,
                            chat_id=_telegram_destination_chat_id(settings), lane="nz",
                        )
                    except Exception as exc:  # noqa: BLE001 - never blocks the cycle or other sources
                        _run_log(f"NZ review failed: {type(exc).__name__}", component="main")
                    research_report = None
                    try:  # last: only identities no earlier route or lane delivered (docs/research-software.md)
                        research_report = _run_linkedin_manual_review(
                            settings=settings, deliveries=deliveries, telegram_client=telegram_client,
                            chat_id=_telegram_destination_chat_id(settings), lane="research",
                        )
                    except Exception as exc:  # noqa: BLE001 - never blocks the cycle or other sources
                        _run_log(f"Research review failed: {type(exc).__name__}", component="main")
                    try:  # language-agnostic HH cards kept by an exhausted daily limit (own ledger)
                        hh_backlog = _run_hh_language_agnostic_backlog(
                            settings=settings, deliveries=deliveries, telegram_client=telegram_client,
                            chat_id=_telegram_destination_chat_id(settings), lane=hh_language_agnostic)
                        if any(hh_backlog.values()):
                            _run_log("HH language-agnostic backlog: " + " ".join(
                                f"{key}={value}" for key, value in hh_backlog.items()), component="main")
                    except Exception as exc:  # noqa: BLE001 - never blocks the cycle or other sources
                        _run_log(f"HH language-agnostic backlog failed: {type(exc).__name__}", component="main")
                    _log_delivery_decisions(pipeline_result, manual_report, nz_report, research_report)
                    for pending_source in sorted(_PENDING_SOURCES):
                        pending_counts = pending_store.counts(pending_source)
                        if pending_counts.total:
                            _run_log(
                                f"Pending: source={pending_source} backlog={pending_counts.total} "
                                f"retrying={pending_counts.retrying}",
                                component="main",
                            )
                    for collector in runtime_collectors:
                        if getattr(collector, "hh_email", None) is not None:
                            _log_hh_cycle(pipeline_result, collector.hh_email, pending_store)
                    cycle_ms = max(0, int((time.monotonic() - cycle_start) * 1000))

                    pipeline_result.validate_accounting()
                    diagnostics_by_source = {
                        collector.name: collector.diagnostics()
                        for collector in runtime_collectors
                    }
                    for source_name, source_diag in diagnostics_by_source.items():
                        line = _email_message_summary(source_name, source_diag)
                        if line and not pipeline_result.has_collect_error(source_name):
                            _run_log(line, component="main")
                    source_names = _ordered_sources(pipeline_result.sources())
                    for source_name in source_names:
                        if pipeline_result.has_collect_error(source_name):
                            failed_message = pipeline_result.collect_error_message(source_name)
                            _run_log(f"{source_name}: failed — {failed_message}", component="main")
                            continue
                        _run_log(
                            f"{source_name}: extracted={pipeline_result.extracted(source_name)} "
                            f"unique={pipeline_result.unique(source_name)} "
                            f"new={pipeline_result.new(source_name) - pipeline_result.reconsidered(source_name)} "
                            f"already_seen={pipeline_result.already_seen(source_name)} "
                            f"invalid_identity={pipeline_result.invalid_identity(source_name)} "
                            f"prefiltered={pipeline_result.title_filtered(source_name)} "
                            f"errors={pipeline_result.errors_before_analysis(source_name)} "
                            f"reconsidered={pipeline_result.reconsidered(source_name)}",
                            component="main",
                        )
                        source_diag = diagnostics_by_source.get(source_name)
                        if source_diag is not None:
                            if source_diag.sync_mode == "incremental" and source_diag.messages_fetched == 0:
                                _run_log(
                                    f"{source_name}: checked new_messages=0 checkpoint={source_diag.checkpoint_after or source_diag.checkpoint_before or 0}"
                                    ,
                                    component="main",
                                )
                            elif verbose:
                                _run_log(
                                    f"{source_name}: mode={source_diag.sync_mode} "
                                    f"checkpoint_before={source_diag.checkpoint_before or 0} "
                                    f"checkpoint_after={source_diag.checkpoint_after or 0} "
                                    f"highest_uid_seen={source_diag.highest_uid_seen or 0} "
                                    f"searched_uids={source_diag.searched_uids} "
                                    f"fetch_attempted={source_diag.fetch_attempted} "
                                    f"fetch_succeeded={source_diag.fetch_succeeded} "
                                    f"decode_succeeded={source_diag.decode_succeeded} "
                                    f"rejected_sender={source_diag.rejected_sender} "
                                    f"rejected_subject={source_diag.rejected_subject} "
                                    f"parse_errors={source_diag.parse_errors} "
                                    f"messages_parsed={source_diag.messages_parsed} "
                                    f"matched={source_diag.messages_matched} "
                                    f"fetched={source_diag.messages_fetched} "
                                    f"extracted={source_diag.vacancies_extracted} "
                                    f"search_criteria={source_diag.search_criteria or 'n/a'} "
                                    f"checkpoint_advanced={source_diag.checkpoint_advanced} "
                                    f"uidvalidity_changed={source_diag.uidvalidity_changed}",
                                    component="main",
                                )
                                if source_diag.classification_counts:
                                    counts_line = " ".join(
                                        f"{reason}={count}"
                                        for reason, count in sorted(source_diag.classification_counts.items())
                                    )
                                    _run_log(f"{source_name}: classification_counts {counts_line}", component="main")
                                if source_diag.extraction_stats:
                                    stats = source_diag.extraction_stats
                                    _run_log(
                                        f"{source_name}: extraction_stats "
                                        f"cards_found={stats.get('cards_found', 0)} "
                                        f"cards_with_description={stats.get('cards_with_description', 0)} "
                                        f"cards_with_real_snippet={stats.get('cards_with_real_snippet', 0)} "
                                        f"cards_with_promotional_snippet={stats.get('cards_with_promotional_snippet', 0)} "
                                        f"cards_without_snippet={stats.get('cards_without_snippet', 0)} "
                                        f"cards_with_only_title={stats.get('cards_with_only_title', 0)}",
                                        component="main",
                                    )
                                for event in source_diag.classification_events:
                                    _run_log(f"{source_name}: {event}", component="main")
                                for event in source_diag.rejection_events:
                                    _run_log(f"{source_name}: {event}", component="main")
                                if source_diag.timings_ms:
                                    _run_log(
                                        f"{source_name} timings: "
                                        f"connect={source_diag.timings_ms.get('connect', 0)}ms "
                                        f"select={source_diag.timings_ms.get('select', 0)}ms "
                                        f"search={source_diag.timings_ms.get('search', 0)}ms "
                                        f"fetch={source_diag.timings_ms.get('fetch', 0)}ms "
                                        f"parse={source_diag.timings_ms.get('parse', 0)}ms "
                                        f"checkpoint={source_diag.timings_ms.get('checkpoint', 0)}ms",
                                        component="main",
                                    )
                    if len(source_names) > 1:
                        _run_log(f"Merged: unique={pipeline_result.merged_unique()}", component="main")
                    _run_log(
                        "Analysis: "
                        f"analyzed={pipeline_result.analyzed_total()} "
                        f"strong={pipeline_result.strong_total()} "
                        f"potential={pipeline_result.potential_total()} "
                        f"ignore={pipeline_result.ignore_total()} "
                        f"title_filtered={pipeline_result.title_filtered_total()} "
                        f"errors={pipeline_result.processing_errors_total()}",
                        component="main",
                    )
                    manual_sent = len(manual_report.selected) if manual_report is not None else 0
                    manual_errors = sum(1 for o in manual_report.outcomes if o.outcome == "SEND_FAILED") \
                        if manual_report is not None else 0
                    nz_sent = len(nz_report.selected) if nz_report is not None else 0
                    nz_errors = sum(1 for o in nz_report.outcomes if o.outcome == "SEND_FAILED") \
                        if nz_report is not None else 0
                    _run_log(
                        "Telegram: "
                        f"eligible={pipeline_result.eligible()} "
                        f"already_delivered={pipeline_result.already_delivered()} "
                        f"sent={pipeline_result.sent()} "
                        f"errors={pipeline_result.telegram_errors()} "
                        f"manual_review_sent={manual_sent} manual_review_errors={manual_errors} "
                        f"nz_review_sent={nz_sent} nz_review_errors={nz_errors} "
                        f"total_sent={pipeline_result.sent() + manual_sent + nz_sent}",
                        component="main",
                    )
                    no_work_reason = pipeline_result.no_work_reason()
                    if pipeline_result.analyzed_total() == 0 and no_work_reason:
                        _run_log(f"No vacancies analyzed: {no_work_reason}", component="main")
                    _run_log(
                        f"Timing: collect={collect_ms}ms analyze={analyze_ms}ms "
                        f"telegram={telegram_ms}ms cycle={cycle_ms}ms "
                        f"thread={threading.current_thread().name}",
                        component="main",
                    )
                    if verbose:
                        for outcome in _pipeline_verbose_outcomes(pipeline_result):
                            _run_log(outcome, component="main")
                    try:
                        _maybe_run_target_companies_cycle(
                            settings=settings,
                            analyzer=analyzer,
                            deliveries=deliveries,
                            verbose=verbose,
                        )
                    except Exception as exc:  # noqa: BLE001
                        _run_log(f"Target companies cycle failed: {exc}", component="main")
                except (LLMRequestError, LLMResponseError) as exc:
                    _run_log(f"Pipeline cycle failed: {exc}", component="main")
                except Exception as exc:  # noqa: BLE001
                    _run_log(f"Pipeline cycle failed: {exc}", component="main")
                next_cycle_monotonic = time.monotonic() + interval

            if pipeline_stop_event.wait(timeout=_PIPELINE_STOP_CHECK_SECONDS):
                break

    pipeline_stop_event = threading.Event()
    pipeline_thread = threading.Thread(target=_pipeline_worker_loop, name="pipeline", daemon=True)
    if verbose:
        _run_log(f"Pipeline thread daemon={pipeline_thread.daemon}", component="main")
    pipeline_thread.start()

    main_thread = threading.current_thread()
    previous_thread_name = main_thread.name
    main_thread.name = "callback-poller"
    try:
        while True:
            _poll_callbacks_now(timeout=poll_interval)
    except KeyboardInterrupt:
        _run_log("Shutdown requested (KeyboardInterrupt)", component="main")
    finally:
        main_thread.name = previous_thread_name
        _run_log("Shutdown finally block entered", component="main")
        _run_log("Stopping Telegram poller", component="main")
        _run_log("Poller exiting", component="poller")
        _run_log("Signaling pipeline thread", component="main")
        pipeline_stop_event.set()
        try:
            from app.collectors import imap_helper

            cancelled = imap_helper.cancel_active_helpers()
            if cancelled:
                _run_log(f"Cancelled {cancelled} in-flight IMAP helper(s)", component="main")
        except Exception as exc:  # noqa: BLE001
            _run_log(f"IMAP helper cancel failed: {type(exc).__name__}", component="main")
        try:
            pipeline_thread.join(timeout=_PIPELINE_JOIN_TIMEOUT_SECONDS)
            if pipeline_thread.is_alive():
                _run_log("Pipeline thread still running; leaving it to the daemon exit", component="main")
            else:
                _run_log("Pipeline thread joined", component="main")
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Pipeline join failed: {exc}", component="main")
        _run_log("Signaling prepare worker", component="main")
        try:
            prepare_stop_event.set()
            prepare_wakeup_event.set()
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Failed signaling prepare worker: {exc}", component="main")
        _run_log("Waiting for worker thread", component="main")
        try:
            _run_log("Before worker.join()", component="main")
            prepare_thread.join()
            _run_log("After worker.join()", component="main")
            _run_log("Worker joined", component="main")
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Worker join failed: {exc}", component="main")
        except BaseException as exc:  # noqa: BLE001
            _run_log(f"BaseException during worker join: {type(exc).__name__}: {exc}", component="main")
            raise
        _run_log("Signaling cleanup worker", component="main")
        try:
            cleanup_stop_event.set()
            cleanup_scheduler.wakeup()
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Failed signaling cleanup worker: {exc}", component="main")
        try:
            cleanup_thread.join(timeout=_CLEANUP_JOIN_TIMEOUT_SECONDS)
            if cleanup_thread.is_alive():
                _run_log("Cleanup thread still running; leaving it to the daemon exit", component="main")
            else:
                _run_log("Cleanup worker joined", component="main")
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Cleanup join failed: {exc}", component="main")
        _run_log("Signaling open review sessions", component="main")
        try:
            review_registry = default_review_registry()
            signaled = review_registry.close_all()
            if signaled:
                _run_log(f"Closing {signaled} open review session(s)", component="main")
                closed = review_registry.wait_all_discarded(timeout=_REVIEW_SESSION_CLOSE_TIMEOUT_SECONDS)
                if closed:
                    _run_log("All review sessions closed", component="main")
                else:
                    _run_log(
                        "Some review sessions did not close before shutdown timeout; "
                        "leaving them to the daemon exit",
                        component="main",
                    )
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Review session shutdown failed: {exc}", component="main")
        try:
            close_telegram_client = getattr(telegram_client, "close", None)
            if callable(close_telegram_client):
                close_telegram_client()
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Telegram client close failed: {exc}", component="main")
        _run_log("Releasing singleton lock", component="main")
        try:
            lock.release()
            _run_log("Singleton lock released", component="main")
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Singleton lock release failed: {exc}", component="main")
        _run_log("Poller exited", component="poller")
        _run_log("Job Applier stopped.", component="main")
        _run_log("Process exiting run pipeline", component="main")


@app.command("poll-telegram-actions")
def poll_telegram_actions(
    once: bool = typer.Option(False, "--once"),
    timeout: int = typer.Option(25, "--timeout", min=1, max=60),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    _require_telegram_settings(settings)

    client = _telegram_client_for(settings, TelegramDestination.LINKEDIN)
    storage = TelegramDeliveryStorage()
    offset_raw = storage.get_state("telegram_update_offset")
    offset = int(offset_raw) if offset_raw and offset_raw.isdigit() else None

    try:
        while True:
            try:
                offset, _ = _poll_telegram_actions_once(
                    client=client,
                    storage=storage,
                    configured_chat_id=str(_telegram_destination_chat_id(settings)),
                    allowed_chat_ids=configured_telegram_chat_ids(settings.telegram),
                    offset=offset,
                    timeout=timeout,
                    resumes_dir=settings.resumes_dir,
                    artifacts_dir=settings.prepared_artifacts_dir,
                    timing_logger=None,
                    undo_window_seconds=settings.undo_window_seconds,
                    application_prepare_sync=False,
                )
            except TelegramRequestError as exc:
                typer.secho(f"Ошибка Telegram polling: {exc}", err=True, fg=typer.colors.RED)
                if once:
                    raise typer.Exit(code=1) from exc
                continue
            if once:
                break
    except KeyboardInterrupt:
        typer.echo("Остановка polling по Ctrl+C")


@app.command("telegram-chat-id")
def telegram_chat_id() -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc

    if not settings.telegram.bot_token:
        typer.secho("TELEGRAM__BOT_TOKEN не задан.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2)

    client = TelegramClient(settings.telegram.bot_token, chat_id="0")
    try:
        updates = client.get_updates(offset=None, timeout=1)
    except TelegramRequestError as exc:
        typer.secho(f"Ошибка Telegram: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    seen_chat_ids: set[str] = set()
    rows: list[str] = []
    for update in updates:
        message = update.get("message") or update.get("callback_query", {}).get("message") or {}
        chat = message.get("chat", {}) if isinstance(message, dict) else {}
        if chat.get("type") != "private":
            continue
        chat_id = str(chat.get("id", ""))
        if not chat_id or chat_id in seen_chat_ids:
            continue
        seen_chat_ids.add(chat_id)
        display_name = " ".join(
            [str(chat.get("first_name", "")).strip(), str(chat.get("last_name", "")).strip()]
        ).strip()
        username = str(chat.get("username", "")).strip()
        suffix = f" (@{username})" if username else ""
        rows.append(f"{chat_id} — {display_name or 'Unknown'}{suffix}")

    if not rows:
        typer.echo("Обновления не найдены. Сначала отправьте любое сообщение вашему боту.")
        return
    typer.echo("Найдены чаты:")
    for row in rows:
        typer.echo(row)


@app.command("telegram-debug")
def telegram_debug(
    status: str | None = typer.Option(None, "--status"),
    source: str | None = typer.Option(None, "--source"),
    limit: int = typer.Option(50, "--limit", min=1),
) -> None:
    normalized_status = _normalize_status_or_exit(status)
    storage = TelegramDeliveryStorage()
    try:
        rows = storage.list_deliveries(
            status=normalized_status,
            source=source.strip() if source else None,
            limit=limit,
        )
    except ValueError as exc:
        typer.secho(str(exc), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    if not rows:
        typer.echo("Telegram delivery records not found.")
        return
    _print_delivery_debug_table(rows)


def _application_report_reader(db_path: Path, cache_path: Path | None = None):
    from app.storage.application_reporting import ApplicationReportReader

    try:
        return ApplicationReportReader(db_path, analysis_cache_path=cache_path)
    except (OSError, sqlite3.Error, ValueError) as exc:
        typer.secho(f"Report unavailable ({type(exc).__name__}). Use an existing database; no database was created.",
                    err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc


@app.command("application-history")
def application_history(
    status: str | None = typer.Option(None, "--status", help="Filter current identity status, not historical events."),
    source: str | None = typer.Option(None, "--source"),
    company: str | None = typer.Option(None, "--company"),
    limit: int = typer.Option(50, "--limit", min=1),
    days: int | None = typer.Option(None, "--days", min=1, help="Rolling UTC days, e.g. 1, 7, 30; default all time."),
    all_time: bool = typer.Option(False, "--all-time"),
    date_field: str = typer.Option("activity", "--date-field", help="activity (latest retained milestone), first_seen_at, sent_at, prepared_at, applied_at, skipped_at, outcome_at (recording time)."),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db-path"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    if all_time and days is not None:
        raise typer.BadParameter("Choose --days or --all-time, not both.")
    reader = _application_report_reader(db_path)
    try:
        rows = reader.history(status=status.strip().upper() if status else None,
            source=source.strip() if source else None, company=company.strip() if company else None,
            limit=limit, days=days, date_field=date_field)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if json_output:
        typer.echo(json.dumps({"rows": rows, "date_basis": date_field, "days": days,
                              "notes": reader.notes + ["Current statuses; retained timestamps are not a full event history.",
                              "Period filters omit undated records; selected milestone fields require a valid recorded timestamp.",
                              "Submitted resume and method remain unknown unless explicitly confirmed in a linked attempt."]}, ensure_ascii=False, indent=2))
        return
    typer.echo(f"Current status history; date basis: {date_field}; period: " + (f"last {days} UTC days" if days else "all time"))
    typer.echo("Dates are retained milestones, not current-status change times. Applied is a user mark, not submission verification.")
    for note in reader.notes:
        typer.echo(note)
    if not rows:
        typer.echo("Application history unavailable." if not reader.columns["application_history"] else "No matching history rows for these current-status/date filters."
                   if reader.history_rows else "Application history is empty.")
        return
    _print_application_history_table(rows)
    typer.echo("Recommended resumes are not submitted resumes. Confirmed attempt details appear in --json / application-outcome; unconfirmed values remain unknown.")


@app.command("application-outcome")
def application_outcome(
    source: str = typer.Argument(...), external_id: str = typer.Argument(...),
    outcome: str = typer.Argument("show", help="show, applied, human_response, positive_response, hr_screen, technical_interview, other_interview, rejection, offer, withdrawn, acknowledgement, details, correction"),
    attempt_id: str | None = typer.Option(None, "--attempt"),
    applied_at: str | None = typer.Option(None, "--applied-at", help="Explicit application date with timezone; unknown clears the tracked date."),
    occurred_at: str | None = typer.Option(None, "--at", help="Known occurrence time with timezone; otherwise unknown."),
    scheduled_for: str | None = typer.Option(None, "--scheduled-for"),
    phase: str = typer.Option("reported", "--phase", help="reported, scheduled, completed"),
    resume: str | None = typer.Option(None, "--resume", help="Actual submitted profile ID, or unknown; never inferred."),
    method: str | None = typer.Option(None, "--method", help="manual, prepare_assisted, unknown"),
    note: str | None = typer.Option(None, "--note"),
    viable: str | None = typer.Option(None, "--viable", help="yes, no, unknown; offer route confirmation only."),
    human: bool = typer.Option(False, "--human", help="Explicitly human rejection; automatic acknowledgements never qualify."),
    correct_event: int | None = typer.Option(None, "--correct-event", help="Append a replacement, or use correction to undo an outcome."),
    new_attempt: bool = typer.Option(False, "--new-attempt", help="Only with applied: explicitly confirm another real application."),
    request_id: str | None = typer.Option(None, "--request-id", help="Optional idempotency key for repeated CLI writes."),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db-path"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    from app.storage.application_outcomes import KINDS, project_attempts

    source, external_id = source.strip(), external_id.strip()
    try:
        if outcome == "show":
            reader = _application_report_reader(db_path)
            attempts = [a for a in project_attempts(reader.attempt_rows, reader.outcome_rows)
                        if a["source"] == source and a["external_id"] == external_id and (not attempt_id or a["attempt_id"] == attempt_id)]
        else:
            if outcome not in KINDS | {"applied", "correction"} or (new_attempt and outcome != "applied"):
                raise ValueError("Choose a supported outcome; --new-attempt is only for an explicit Applied confirmation")
            if attempt_id and new_attempt:
                raise ValueError("Choose --attempt or --new-attempt, not both")
            details = {}
            if resume is not None:
                details["resume_profile"] = None if resume == "unknown" else resume
            if method is not None:
                details["method"] = None if method == "unknown" else method
            if note is not None:
                details["note"] = note
            if viable is not None:
                if viable not in {"yes", "no", "unknown"}:
                    raise ValueError("Viability must be yes, no or unknown")
                details["viable_offer"] = {"yes": True, "no": False, "unknown": None}[viable]
            if human:
                if outcome != "rejection":
                    raise ValueError("--human only qualifies an explicitly human rejection")
                details["human"] = True
            if applied_at is not None:
                details["application_date"] = None if applied_at == "unknown" else applied_at
            store = TelegramDeliveryStorage(db_path=db_path).outcome_store()
            attempt = store.read(attempt_id) if attempt_id else store.link(source, external_id,
                applied_at=applied_at if applied_at != "unknown" else None, new=new_attempt, confirmed=outcome == "applied",
                request_key="cli-applied:" + request_id if outcome == "applied" and request_id else None)
            if (attempt["source"], attempt["external_id"]) != (source, external_id):
                raise ValueError("Attempt belongs to another vacancy")
            if attempt_id and outcome == "applied" and attempt["date_basis"] == "not_applied":
                if not attempt["is_current"]:
                    raise ValueError("Only the current preparation attempt can be confirmed Applied")
                attempt = store.link(source, external_id, confirmed=True)
            if outcome != "applied" or details:
                attempt = store.record(attempt["attempt_id"], "details" if outcome == "applied" else outcome,
                    phase=phase, occurred_at=occurred_at, scheduled_for=scheduled_for, details=details,
                    correct_event=correct_event, request_key="cli:" + request_id if request_id else None)
            attempts = [attempt]
    except (ValueError, sqlite3.Error) as exc:
        raise typer.BadParameter(str(exc)) from exc
    if json_output:
        typer.echo(json.dumps({"attempts": attempts, "note": "Legacy applications have no inferred outcomes; unknown dates/details stay unknown."}, ensure_ascii=False, indent=2))
        return
    if not attempts:
        typer.echo("No tracked attempt. Historical outcomes are unknown; record an outcome to explicitly link an existing Applied application.")
    for attempt in attempts:
        typer.echo(f"Attempt {attempt['attempt_id']}: {attempt['stage']} | Applied date {attempt['applied_at'] or 'unknown'} ({attempt['date_basis']})")
        typer.echo(f"Confirmed resume: {attempt['resume_profile'] or 'unknown'}; method: {attempt['method'] or 'unknown'}; viable offer: {attempt['viable_offer']}")
        for event in attempt["events"]:
            typer.echo(f"  #{event['event_id']} {event['kind']} {event['phase']} | occurrence {event['occurred_at'] or 'unknown'} | recorded {event['recorded_at']} | replaces {event['supersedes_id']}")


@app.command("application-stats")
def application_stats(
    days: int | None = typer.Option(None, "--days", min=1, help="Rolling UTC days, e.g. 1, 7, 30; default 30."),
    source: str | None = typer.Option(None, "--source"),
    company: str | None = typer.Option(None, "--company"),
    all_time: bool = typer.Option(False, "--all-time"),
    group_by: str = typer.Option("source", "--group-by", help="source, employer, geography, nz, recommended_resume, market, actual_resume, method."),
    mature_days: int = typer.Option(14, "--mature-days", min=1, help="Separate recent applications from mature attempt cohorts."),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db-path"),
    analysis_cache: Path = typer.Option(DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH, "--analysis-cache"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    from app.storage.application_reporting import GROUPS

    if all_time and days is not None:
        raise typer.BadParameter("Choose --days or --all-time, not both.")
    if group_by not in {*GROUPS, "market", "actual_resume", "method"}:
        raise typer.BadParameter("Unknown grouping; choose " + ", ".join(GROUPS))
    reader = _application_report_reader(db_path, analysis_cache)
    stats = reader.stats(days=None if all_time else (days or 30),
                         source=source.strip() if source else None, company=company.strip() if company else None, mature_days=mature_days)
    if json_output:
        typer.echo(json.dumps(stats, ensure_ascii=False, indent=2))
        return
    def shown(value):
        return "unavailable" if value is None else str(value)
    period = stats["period"]
    typer.echo(f"Period UTC (inclusive): {period['start_inclusive'] or 'all time'} -> {period['end_inclusive']}")
    typer.echo(f"Current history identities (all time): {shown(stats['history_identities_current'])}")
    typer.echo("Current statuses (all time): " + json.dumps(stats["current_statuses_all_time"], sort_keys=True))
    typer.echo("First recorded milestones IN PERIOD (distinct identities, not event totals):")
    for name, count in stats["first_milestones_in_period"].items():
        typer.echo(f"  {name}: {shown(count)}")
    typer.echo("Cumulative retained first milestones (all time): " + json.dumps(stats["cumulative_first_milestones"], sort_keys=True))
    typer.echo(f"Of period Applied marks, still currently APPLIED: {shown(stats['first_applied_marks_still_currently_applied'])}")
    typer.echo(f"Prior Prepared timestamp evidence: {shown(stats['prepared_before_first_applied_evidence'])}; without prior evidence: {shown(stats['applied_marks_without_prior_prepared_evidence'])} (neither proves submission method)")
    typer.echo("Legacy milestones have no Prepare-request totals or complete lifecycle history; submission is not independently verified.")
    typer.echo("Documented milestone cohorts (denominator entered first stage in period; follow-up through report time):")
    for label, key in [("Sent -> Prepared", "sent_prepared"), ("Sent -> Applied mark", "sent_applied"), ("Prepared -> Applied mark", "prepared_applied")]:
        cohort = stats["cohorts"][key]
        ratio = "n/a" if cohort["percent"] is None else f"{cohort['percent']:.1f}%"
        typer.echo(f"  {label}: {ratio} ({shown(cohort['numerator'])}/{shown(cohort['denominator'])})")
    typer.echo("Latest available policy snapshots (all time, partial inventory; NOT period events): " + json.dumps(stats["latest_policy_snapshot"], sort_keys=True))
    typer.echo("History first-recorded analysis decisions (all time, may be stale): " + json.dumps(stats["history_first_decisions_all_time"], sort_keys=True))
    typer.echo(f"Breakdown by {group_by}: history identities now | first Applied marks in period | cached ROUTINE / RETAIN / SKIP / unknown")
    for key, group in stats["breakdowns"].get(group_by, {}).items():
        dispositions = group["delivery_dispositions"]
        policy = "unavailable" if not group["latest_policy_snapshots"] else " / ".join(str(dispositions.get(k, 0)) for k in ("ROUTINE", "RETAIN", "SKIP", "unknown"))
        typer.echo(f"  {key}: {shown(group['history_identities_current'])} | {shown(group['first_milestones_in_period']['applied_mark'])} | {policy}")
    typer.echo("Latest prepared-package profiles (all time snapshot, NOT submitted): " + json.dumps(stats["latest_prepared_package_profiles_all_time"], sort_keys=True))
    typer.echo("Legacy milestones do not establish submitted resume or application method; explicit attempt confirmations are separate below.")
    typer.echo("Timestamp coverage, all filtered history (missing / invalid-or-naive / future):")
    for name, coverage in stats["timestamp_coverage"].items():
        value = " / ".join(str(coverage[k]) for k in ("missing", "invalid_or_no_timezone", "future")) if coverage["column_available"] else "column unavailable"
        typer.echo(f"  {name}: {value}")
    for note in stats["notes"]:
        typer.echo("Note: " + note)
    _print_outcome_stats(stats["attempt_outcomes"], group_by)


def _print_outcome_stats(outcomes, group_by):
    if not outcomes["available"]:
        typer.echo("Outcome tracking unavailable in this database; historical outcomes remain unknown.")
        return
    typer.echo(f"Recorded application-attempt cohorts (mature at {outcomes['mature_days']} days):")
    typer.echo("Observed Prepare stages IN PERIOD (recording time, coverage starts with this feature): " +
               json.dumps(outcomes["preparation_events_in_period"], sort_keys=True))
    typer.echo(f"Completed runs with observed assistance: {outcomes['assistance_completed_runs_in_period']}; preparation-only attempts (not Applied): {outcomes['preparation_only_attempts']}")
    for label in ("all", "mature", "recent"):
        cohort = outcomes[label]
        typer.echo(f"  {label}: {cohort['attempts']} attempts; no recorded human response {cohort['no_recorded_human_response']}; awaiting/unknown {cohort['awaiting_or_no_recorded_response']}")
        typer.echo(f"    observed Prepare assistance: {cohort['recorded_prepare_assistance_attempts']}; user-confirmed Prepare-assisted method: {cohort['user_confirmed_prepare_assisted']} (independent evidence)")
        for name in ("human_response", "positive_response", "hr_screen_completed", "technical_interview_completed", "offer", "viable_offer"):
            metric = cohort["metrics"][name]
            rate = f"{metric['percent']:.1f}%" if metric["percent"] is not None else "n/a"
            typer.echo(f"    recorded {name}: {metric['recorded_attempts']}/{metric['denominator']} ({rate})")
        typer.echo("    Scheduled, not completed: " + ", ".join(
            f"{name}={cohort['metrics'][name + '_scheduled']['recorded_attempts']}" for name in ("hr_screen", "technical_interview", "other_interview")))
    typer.echo("Time to first response (explicitly dated, days): " + json.dumps(outcomes["all"]["time_to_first_response_days"]))
    typer.echo("Time to first recorded response (includes recording lag, days): " + json.dumps(outcomes["all"]["time_to_first_recorded_response_days"]))
    typer.echo(f"Legacy current APPLIED histories without a linked attempt: {outcomes['current_applied_history_without_tracked_attempt']}; undated attempts excluded: {outcomes['undated_attempts_excluded']}")
    for key, cohort in outcomes["breakdowns"].get(group_by, {}).items():
        typer.echo(f"  {group_by} {key}: attempts {cohort['attempts']} (mature {cohort['mature_attempts']}), human {cohort['metrics']['human_response']['recorded_attempts']}, offers {cohort['metrics']['offer']['recorded_attempts']}, viable {cohort['metrics']['viable_offer']['recorded_attempts']}")
    for note in outcomes["notes"]:
        typer.echo("Note: " + note)


@app.command("telegram-reset")
def telegram_reset(
    external_id: str = typer.Argument(...),
    source: str = typer.Option("linkedin-email", "--source"),
    status: str = typer.Option(STATUS_PREPARE_REQUESTED, "--status"),
) -> None:
    normalized_status = _normalize_status_or_exit(status)
    normalized_source = source.strip()
    normalized_external_id = external_id.strip()
    storage = TelegramDeliveryStorage()
    current = storage.get_delivery(normalized_source, normalized_external_id)
    if current is None:
        typer.secho(
            f"Delivery record not found: {normalized_source}:{normalized_external_id}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    try:
        storage.set_status(normalized_source, normalized_external_id, normalized_status)
    except ValueError as exc:
        typer.secho(str(exc), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    except KeyError as exc:
        typer.secho(str(exc), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    typer.echo(f"Updated {normalized_source}:{normalized_external_id}")
    typer.echo(f"{current.status} -> {normalized_status}")


@app.command("telegram-delete-delivery")
def telegram_delete_delivery(
    external_id: str = typer.Argument(...),
    source: str = typer.Option("linkedin-email", "--source"),
    yes: bool = typer.Option(False, "--yes"),
) -> None:
    normalized_source = source.strip()
    normalized_external_id = external_id.strip()
    if not yes:
        confirmed = typer.confirm(f"Delete delivery {normalized_source}:{normalized_external_id}?", default=False)
        if not confirmed:
            typer.echo("Cancelled.")
            raise typer.Exit(code=1)
    storage = TelegramDeliveryStorage()
    deleted = storage.delete_delivery(normalized_source, normalized_external_id)
    if not deleted:
        typer.secho(
            f"Delivery record not found: {normalized_source}:{normalized_external_id}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)
    typer.echo(f"Deleted delivery {normalized_source}:{normalized_external_id}")


@app.command("telegram-cache-resumes")
def telegram_cache_resumes(
    resume: list[str] | None = typer.Option(None, "--resume"),
    force: bool = typer.Option(False, "--force"),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(f"Ошибка конфигурации: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    _require_telegram_settings(settings)

    storage = TelegramDeliveryStorage()
    client = _telegram_client_for(settings, TelegramDestination.LINKEDIN)
    resume_profiles = _load_configured_resume_profiles(settings)
    configured_resume_names = resume_profiles.ids
    cache_service = ResumeCacheService(
        resumes_dir=settings.resumes_dir,
        storage=storage,
        telegram_client=client,
        resume_paths={profile.id: profile.pdf for profile in resume_profiles.profiles},
    )

    allowed_resume_names = configured_resume_names
    selected = list(resume) if resume else list(allowed_resume_names)
    normalized_selected: list[str] = []
    for item in selected:
        normalized_selected.append(
            _normalize_resume_name_or_exit(item, allowed_names=allowed_resume_names)
        )

    cached = 0
    uploaded = 0
    missing = 0
    errors = 0
    for resume_name in normalized_selected:
        try:
            result = cache_service.get_or_upload(
                resume_name=resume_name,
                chat_id=_telegram_destination_chat_id(settings),
                force_upload=force,
            )
        except Exception as exc:  # noqa: BLE001
            errors += 1
            typer.echo(f"{resume_name}: error ({exc})")
            continue

        if result.missing:
            missing += 1
            typer.echo(f"{resume_name}: missing")
        elif result.cache_hit:
            cached += 1
            typer.echo(f"{resume_name}: cached")
        elif result.uploaded:
            uploaded += 1
            typer.echo(f"{resume_name}: uploaded")
        else:
            errors += 1
            typer.echo(f"{resume_name}: error (unknown state)")

    typer.echo(f"Cached: {cached}")
    typer.echo(f"Uploaded: {uploaded}")
    typer.echo(f"Missing: {missing}")
    typer.echo(f"Errors: {errors}")


@app.command("telegram-resume-cache")
def telegram_resume_cache() -> None:
    rows = TelegramDeliveryStorage().list_resume_cache()
    if not rows:
        typer.echo("Telegram resume cache is empty.")
        return
    _print_resume_cache_table(rows)


@app.command("telegram-clear-resume-cache")
def telegram_clear_resume_cache(
    resume_name: str | None = typer.Argument(None),
    all: bool = typer.Option(False, "--all"),
    yes: bool = typer.Option(False, "--yes"),
) -> None:
    if not all and not resume_name:
        typer.secho("Provide RESUME_NAME or --all.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2)
    storage = TelegramDeliveryStorage()
    if all:
        targets = [row.resume_name for row in storage.list_resume_cache()]
        if not yes:
            confirmed = typer.confirm(f"Clear all resume cache records ({len(targets)})?", default=False)
            if not confirmed:
                typer.echo("Cancelled.")
                raise typer.Exit(code=1)
        deleted = 0
        for item in targets:
            if storage.delete_resume_cache(item):
                deleted += 1
        typer.echo(f"Deleted resume cache rows: {deleted}")
        return

    persisted_names = tuple(row.resume_name for row in storage.list_resume_cache())
    normalized_name = _normalize_resume_name_or_exit(
        resume_name or "",
        allowed_names=tuple(dict.fromkeys((*KNOWN_RESUME_NAMES, *persisted_names))),
    )
    if not yes:
        confirmed = typer.confirm(f"Delete resume cache {normalized_name}?", default=False)
        if not confirmed:
            typer.echo("Cancelled.")
            raise typer.Exit(code=1)
    deleted = storage.delete_resume_cache(normalized_name)
    if not deleted:
        typer.secho(f"Resume cache not found: {normalized_name}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.echo(f"Deleted resume cache: {normalized_name}")


def _print_linkedin_results(
    report: LinkedInEmailCollectReport,
    include_ignore: bool,
    dry_run: bool,
) -> None:
    for item in report.processed:
        if dry_run:
            typer.echo(
                "\n".join(
                    [
                        "Режим: DRY-RUN",
                        f"Вакансия: {item.title}",
                        f"Компания: {item.company or 'n/a'}",
                        f"Локация: {item.location or 'n/a'}",
                        f"URL: {item.url}",
                        f"Content completeness: {item.content_completeness}",
                        "",
                    ]
                ).strip()
            )
            continue

        if item.evaluation is None:
            continue
        decision = item.evaluation.decision.value
        if decision == "IGNORE" and not include_ignore:
            continue
        if decision not in {"STRONG_MATCH", "POTENTIAL_MATCH", "IGNORE"}:
            continue

        stack_value = (
            f"{item.evaluation.match_percentage:.1f}%"
            if item.evaluation.match_percentage is not None
            else "n/a"
        )
        typer.echo(
            "\n".join(
                [
                    f"Решение: {decision}",
                    f"Вакансия: {item.title}",
                    f"Компания: {item.company or 'n/a'}",
                    f"Локация: {item.location or 'n/a'}",
                    f"LinkedIn URL: {item.url}",
                    f"Совпадение по стеку: {stack_value}",
                    _format_short_list("Пробелы", item.evaluation.gaps, limit=3),
                    _format_short_list("Нюансы", item.evaluation.nuances, limit=3),
                    f"Рекомендуемое резюме: {item.evaluation.recommended_resume.value}",
                    f"Content completeness: {item.content_completeness}",
                    "",
                ]
            ).strip()
        )


def _print_linkedin_summary(report: LinkedInEmailCollectReport) -> None:
    typer.echo(
        "\n".join(
            [
                f"Найдено писем: {report.emails_found}",
                f"Извлечено вакансий: {report.vacancies_extracted}",
                f"Уникальных вакансий: {report.unique_vacancies}",
                f"Новых вакансий: {report.new_vacancies}",
                f"Уже в seen_jobs: {report.already_seen}",
                f"Проанализировано: {report.analyzed}",
                f"Сильных совпадений: {report.strong_matches}",
                f"Потенциальных совпадений: {report.potential_matches}",
                f"Отфильтровано по заголовку: {report.prefiltered}",
                f"Пропущено: {report.ignored}",
                f"Ошибок: {report.errors}",
            ]
        )
    )


def _print_linkedin_sync_diagnostics(
    diagnostics: LinkedInSyncDiagnostics,
    *,
    verbose: bool,
    parser_trace: bool = False,
) -> None:
    checkpoint_value = diagnostics.checkpoint_after or diagnostics.checkpoint_before or 0
    typer.echo(
        "LinkedIn IMAP sync: "
        f"mode={diagnostics.sync_mode} "
        f"matched={diagnostics.messages_matched} "
        f"fetched={diagnostics.messages_fetched} "
        f"extracted={diagnostics.vacancies_extracted} "
        f"checkpoint={checkpoint_value}"
    )
    if verbose:
        typer.echo(
            "LinkedIn IMAP details: "
            f"checkpoint_before={diagnostics.checkpoint_before or 0} "
            f"checkpoint_after={diagnostics.checkpoint_after or 0} "
            f"highest_uid_seen={diagnostics.highest_uid_seen or 0} "
            f"searched_uids={diagnostics.searched_uids} "
            f"fetch_attempted={diagnostics.fetch_attempted} "
            f"fetch_succeeded={diagnostics.fetch_succeeded} "
            f"decode_succeeded={diagnostics.decode_succeeded} "
            f"rejected_sender={diagnostics.rejected_sender} "
            f"rejected_subject={diagnostics.rejected_subject} "
            f"parse_errors={diagnostics.parse_errors} "
            f"messages_parsed={diagnostics.messages_parsed} "
            f"search_criteria={diagnostics.search_criteria or 'n/a'} "
            f"checkpoint_advanced={diagnostics.checkpoint_advanced} "
            f"uidvalidity_changed={diagnostics.uidvalidity_changed}"
        )
        if diagnostics.classification_counts:
            typer.echo(
                "LinkedIn IMAP classification counts: "
                + " ".join(
                    f"{reason}={count}"
                    for reason, count in sorted(diagnostics.classification_counts.items())
                )
            )
        if diagnostics.extraction_stats:
            stats = diagnostics.extraction_stats
            typer.echo(
                "LinkedIn parser extraction stats: "
                f"cards_found={stats.get('cards_found', 0)} "
                f"cards_with_description={stats.get('cards_with_description', 0)} "
                f"cards_with_real_snippet={stats.get('cards_with_real_snippet', 0)} "
                f"cards_with_promotional_snippet={stats.get('cards_with_promotional_snippet', 0)} "
                f"cards_without_snippet={stats.get('cards_without_snippet', 0)} "
                f"cards_with_only_title={stats.get('cards_with_only_title', 0)}"
            )
        for event in diagnostics.classification_events:
            typer.echo(f"LinkedIn IMAP message: {event}")
        for event in diagnostics.rejection_events:
            typer.echo(f"LinkedIn IMAP message: {event}")
        if parser_trace:
            for event in diagnostics.parser_events:
                typer.echo(f"LinkedIn parser: {event}")
        typer.echo(
            "LinkedIn IMAP timings: "
            f"connect={diagnostics.timings_ms.get('connect', 0)}ms "
            f"select={diagnostics.timings_ms.get('select', 0)}ms "
            f"search={diagnostics.timings_ms.get('search', 0)}ms "
            f"fetch={diagnostics.timings_ms.get('fetch', 0)}ms "
            f"parse={diagnostics.timings_ms.get('parse', 0)}ms "
            f"checkpoint={diagnostics.timings_ms.get('checkpoint', 0)}ms"
        )


def _collect_pipeline_items(
    *,
    collectors: list[Collector],
    safe_error_formatter: Callable[[str, Exception], str],
) -> PipelineResult:
    items: list[PipelineItem] = []
    for collector in collectors:
        _run_log(f"Collect start: source={collector.name}", component="main")
        collect_started = time.monotonic()
        try:
            result = collector.collect()
        except Exception as exc:  # noqa: BLE001
            _run_log(
                f"Collect failed: source={collector.name} error_type={type(exc).__name__} "
                f"elapsed_ms={max(0, int((time.monotonic() - collect_started) * 1000))}",
                component="main",
            )
            items.append(
                PipelineItem(
                    source=collector.name,
                    error=safe_error_formatter(collector.name, exc),
                    error_stage="collect",
                )
            )
            continue

        _run_log(
            f"Collect done: source={collector.name} vacancies={len(result.vacancies)} "
            f"elapsed_ms={max(0, int((time.monotonic() - collect_started) * 1000))}",
            component="main",
        )
        for vacancy in result.vacancies:
            identity = vacancy_identity(vacancy)
            storage_key = _identity_storage_key(identity=identity, vacancy=vacancy)
            items.append(
                PipelineItem(
                    source=result.source or collector.name,
                    vacancy=vacancy,
                    identity=identity,
                    storage_source=storage_key[0] if storage_key else None,
                    storage_external_id=storage_key[1] if storage_key else None,
                    habr_discovery=getattr(collector, "habr_discovery", None),
                )
            )

    seen_keys: set[str] = set()
    for item in items:
        if item.vacancy is None:
            continue
        if item.identity:
            key = item.identity
        else:
            key = f"missing:{item.source}:{len(seen_keys)}"
        if key in seen_keys:
            item.duplicate = True
            continue
        seen_keys.add(key)
    return PipelineResult(items=items)


_TELEGRAM_MIN_MATCH_RANK = {
    "IGNORE": 0,
    "POTENTIAL": 1,
    "POTENTIAL_MATCH": 1,
    "STRONG": 2,
    "STRONG_MATCH": 2,
}


def _meets_telegram_min_match(decision: str, min_match: str = "STRONG") -> bool:
    required = _TELEGRAM_MIN_MATCH_RANK.get(str(min_match).strip().upper(), 2)
    actual = _TELEGRAM_MIN_MATCH_RANK.get(str(decision).strip().upper(), -1)
    return actual >= required


def _analyze_pipeline_items(
    *,
    analyzer: VacancyAnalyzer,
    seen_jobs: SeenJobsStorage,
    pipeline: PipelineResult,
    limit: int,
    skip_seen: bool,
    mark_seen: bool,
    verbose: bool = False,
    telegram_min_match: str = "STRONG",
    domain_policy: DomainPolicy | None = None,
    analysis_lookup: Callable | None = None,
    pending_store: PendingVacancyStorage | None = None,
    hh_language_agnostic: "HHLanguageAgnosticLane | None" = None,
) -> None:
    policy = domain_policy if domain_policy is not None else load_domain_policy()
    if hh_language_agnostic is not None:
        hh_language_agnostic.claimed.clear()
    companies = _priority_companies()
    for item in pipeline.items:
        if item.vacancy is None or item.duplicate:
            continue
        vacancy = item.vacancy
        if item.storage_source is None or item.storage_external_id is None:
            item.invalid_identity = True
            item.preanalysis_outcome = "invalid_identity"
            continue

        try:
            item.already_seen = seen_jobs.is_seen(item.storage_source, item.storage_external_id)
        except Exception as exc:  # noqa: BLE001
            item.error = str(exc)
            item.error_stage = "seen"
            item.preanalysis_outcome = "error"
            continue

        # Evaluation saved before mark_seen: proof that analysis completed even
        # if the process died before history/delivery. Reused without an LLM
        # call; a matching prepare-cache snapshot below still takes precedence.
        item.cached_evaluation = _pending_saved_evaluation(pending_store, vacancy)
        if item.already_seen and skip_seen and item.habr_discovery is None:
            previous = analysis_lookup(item.storage_source, item.storage_external_id) if analysis_lookup else None
            changed_description = False
            try:
                saved = json.loads(previous.get("vacancy_json") or "{}") if previous else {}
                old_hash = saved.get("description_hash")
                current_hash = vacancy_description_hash(vacancy)
                changed_description = (isinstance(old_hash, str) and re.fullmatch(r"[a-f0-9]{64}", old_hash) is not None
                                       and old_hash != current_hash)
                if old_hash == current_hash and previous.get("evaluation_json"):
                    item.cached_evaluation = VacancyEvaluation.model_validate_json(previous["evaluation_json"])
            except (ValueError, TypeError, AttributeError):
                pass
            if item.cached_evaluation is None and not changed_description and not is_mixed_senior_staff(vacancy.title):
                item.preanalysis_outcome = "already_seen"
                continue

        domain_reason = excluded_domain_reason(
            company=vacancy.company or "", source=vacancy.source, text=vacancy.description or "", policy=policy,
        )
        if domain_reason:
            item.title_filtered = True
            item.prefilter_reason = domain_reason
            item.preanalysis_outcome = "prefiltered"
            # Do not mark seen for a policy exclusion: a later policy change
            # can reconsider it without any cache reset or lost history.
            continue

        if vacancy.source == HH_SOURCE:
            # Deterministic HH title gate (Russian seniority, QA/mobile/sales, AI roles).
            hh_gate = hh_title_decision(vacancy.title)
            item.prefilter_reason = hh_gate.reason
            item.prefilter_decision = hh_gate.outcome
            if hh_gate.outcome == "REJECT":
                item.title_filtered = True
                item.preanalysis_outcome = "prefiltered"
                if mark_seen:
                    seen_jobs.mark_seen(item.storage_source, item.storage_external_id)
                continue
            item.preanalysis_outcome = "new"
            continue

        if item.habr_discovery is not None:
            # Habr records already passed the Habr-only prefilter in collect() (JVM, applied AI and
            # generic titles with JVM evidence); the shared title gate would drop its AI track.
            item.preanalysis_outcome = "new"
            continue

        title_gate = evaluate_title(vacancy.title)
        item.prefilter_reason = title_gate.reason
        item.prefilter_normalized_title = title_gate.normalized_title
        item.prefilter_positive_rules = list(title_gate.positive_rules)
        item.prefilter_negative_rules = list(title_gate.negative_rules)
        item.prefilter_decision = title_gate.decision
        if not title_gate.accepted:
            item.title_filtered = True
            item.preanalysis_outcome = "prefiltered"
            if mark_seen:
                seen_jobs.mark_seen(item.storage_source, item.storage_external_id)
            continue

        item.preanalysis_outcome = "new"

    analyzable: list[PipelineItem] = [item for item in pipeline.items if item.preanalysis_outcome == "new"]
    # Identifiable priority markets go first so the bounded limit cannot crowd
    # them out; this is ordering only and never implies eligibility. The sort
    # is stable, so the oldest pending entries stay first within a rank.
    analyzable.sort(key=lambda item: (
        0 if item.vacancy is not None and is_priority_market(
            item.vacancy, company=companies.get((item.vacancy.company or "").casefold())) else 1,
        *_pipeline_employment_priority(item, companies),
    ))
    for item in _select_with_source_floor(analyzable, limit):
        item.considered = True
        vacancy = item.vacancy
        if vacancy is None:
            continue
        analysis_text = vacancy.to_analysis_text()
        if verbose:
            identity = item.identity or f"{vacancy.source}:{vacancy.external_id}"
            item.verbose_events = _build_parsed_vacancy_events(
                identity=identity,
                vacancy=vacancy,
                analysis_text=analysis_text,
            )
        if vacancy.source == HH_SOURCE:
            _route_hh_item(item, vacancy, companies=companies, analyzer=analyzer, pending_store=pending_store,
                           language_agnostic=hh_language_agnostic)
            if item.analysis_result is not None and mark_seen:
                seen_jobs.mark_seen(item.storage_source or vacancy.source, item.storage_external_id or vacancy.external_id)
            continue
        try:
            if item.habr_discovery is not None:
                evaluation, item.habr_policy = item.habr_discovery.analyze(vacancy, analyzer)
                evaluation = evaluation.model_copy(update={
                    "info_items": list(item.habr_policy.notices) + [s for s in evaluation.info_items if "linkedin" not in s.casefold()],
                    "warning_signals": [s for s in evaluation.warning_signals if s.get("code") != "incomplete_description"],
                })
            elif item.cached_evaluation is not None:
                evaluation = item.cached_evaluation
            else:
                evaluation = analyzer.analyze(analysis_text, content_completeness=_analysis_completeness(vacancy))
                if pending_store is not None and vacancy.source in _PENDING_SOURCES:
                    # Durable before mark_seen, so a crash cannot leave a seen
                    # backlog entry without evidence of completed analysis.
                    pending_store.save_evaluation(vacancy.source, vacancy.external_id, evaluation.model_dump_json())
            evaluation = apply_cached_technical_evidence(vacancy, evaluation)
        except Exception as exc:  # noqa: BLE001
            item.error = f"Habr analysis error: {type(exc).__name__}" if item.habr_discovery is not None else str(exc)
            item.error_stage = "analyze"
            logger.error("%s vacancy %s failed: %s", vacancy.source, vacancy.external_id, item.error)
            continue

        item.analysis_result = evaluation
        assessment = item.habr_policy.feasibility if item.habr_policy else assess_application_feasibility(
            vacancy_text=analysis_text, location=vacancy.location,
            visa_sponsorship=evaluation.visa_sponsorship, relocation_support=evaluation.relocation_support,
            remote_type=evaluation.remote_type, work_authorization_requirement=evaluation.work_authorization_requirement,
            location_restrictions=evaluation.location_restrictions)
        recommendation = item.habr_policy.recommendation if item.habr_policy else None
        if is_mixed_senior_staff(vacancy.title):
            try:
                if recommendation is None:
                    recommendation = recommend_application(decision=evaluation.decision, feasibility=assessment,
                        constraints=load_candidate_constraints(),
                        company=companies.get((vacancy.company or "").casefold()), location=vacancy.location,
                        seniority=classify_seniority(vacancy.title))
            except CandidateConstraintsLoadError:
                item.analysis_result = None
                item.error, item.error_stage = "Mixed-title candidate constraints unavailable", "analyze"
                continue
            if recommendation.label != RECOMMENDATION_SKIP:
                recommendation = ApplicationRecommendation(RECOMMENDATION_CHECK_MANUALLY,
                    ["Mixed Senior/Staff title: confirm Senior IC scope and Staff expectations", *recommendation.reasons])
            evaluation = evaluation.model_copy(update={"warning_signals": [
                {"code": "mixed_seniority", "source": "title",
                 "evidence": "Mixed Senior/Staff title: confirm Senior IC scope and Staff expectations"},
                *(s for s in evaluation.warning_signals if s.get("code") != "mixed_seniority")]})
            item.analysis_result = evaluation
        item.recommendation = recommendation
        item.delivery_selection = select_delivery(vacancy, evaluation, assessment,
            company=companies.get((vacancy.company or "").casefold()),
            recommendation=recommendation)
        item.feasibility = assessment
        if mark_seen and item.habr_discovery is None:
            seen_jobs.mark_seen(item.storage_source or vacancy.source, item.storage_external_id or vacancy.external_id)
        item.telegram_eligible = _meets_telegram_min_match(
            evaluation.decision.value,
            telegram_min_match,
        )
        if item.habr_policy is not None and item.habr_policy.recommendation.label == "SKIP":
            item.telegram_eligible = False
        if recommendation is not None and recommendation.label == RECOMMENDATION_SKIP:
            item.telegram_eligible = False
        if item.delivery_selection.disposition != "ROUTINE":
            item.telegram_eligible = False
        if (item.habr_discovery is not None and not item.telegram_eligible
                and item.delivery_selection.disposition == "ROUTINE"
                and (recommendation is None or recommendation.label != RECOMMENDATION_SKIP)
                and item.habr_discovery.review_eligible(vacancy, evaluation.decision.value)
                and item.habr_discovery.review_has_room(vacancy)):
            # Bounded Habr POTENTIAL lane: global threshold and hard eligibility rules unchanged.
            item.telegram_eligible = True
            item.manual_review = True
            item.manual_review_route = HABR_POTENTIAL_REVIEW_ROUTE
            item.manual_review_info = HABR_POTENTIAL_REVIEW_INFO
            item.manual_review_note = habr_potential_review_note(evaluation)
            item.review_quota = item.habr_discovery.review_quota


# Sources whose collectors persist a durable backlog before advancing their checkpoints.
_PENDING_SOURCE = "linkedin-email"
_PENDING_SOURCES = frozenset({_PENDING_SOURCE, HH_SOURCE})


@dataclass
class HHLanguageAgnosticLane:
    """Configured language-agnostic HH saved searches and the lane's own daily quota (ManualReviewQuota)."""
    queries: frozenset[str]
    quota: object
    # Identities routed to the lane in the current cycle (slots are reserved only at the send).
    claimed: set[str] = field(default_factory=set)

    def admit(self, identity: str) -> bool:
        """Claim a slot for this cycle; False when today's sent and claimed cards already fill the limit."""
        taken = set(self.quota.used()) | self.claimed
        if identity not in taken and len(taken) >= self.quota.limit:
            return False
        self.claimed.add(identity)
        return True


def _hh_language_agnostic_lane(settings: Settings, deliveries) -> HHLanguageAgnosticLane | None:
    limit = int(getattr(settings, "hh_language_agnostic_review_daily_limit", 0) or 0)
    if limit <= 0:
        return None
    try:
        queries = load_language_agnostic_searches()
    except (OSError, ValueError):
        _run_log("HH language-agnostic lane: disabled (configuration unreadable)", component="main")
        return None
    if not queries:
        return None
    return HHLanguageAgnosticLane(queries, _hh_language_agnostic_quota(
        deliveries, limit=limit, timezone_name=settings.linkedin_manual_review_timezone))


def _hh_language_agnostic_quota(deliveries, *, limit: int, timezone_name: str,
                                clock: Callable[[], float] = time.time) -> ManualReviewQuota:
    """The lane's own ledger. Carry-overs (first seen before the current NZ day) may use at most half of the
    slots, so a fresh card always finds one; fresh cards may use every slot."""
    return ManualReviewQuota(deliveries, limit=limit, state_key=HH_LANGUAGE_AGNOSTIC_QUOTA_KEY,
                             timezone_name=timezone_name, clock=clock, carryover_limit=max(1, limit // 2))


def _hh_vacancy_from_prepare_cache(row: dict) -> NormalizedVacancy | None:
    """Rebuild a stored HH title-only snapshot; None when it does not reproduce the routed card."""
    try:
        saved = json.loads(row.get("vacancy_json") or "{}")
    except ValueError:
        return None
    if not isinstance(saved, dict) or not row.get("title") or not isinstance(saved.get("description_hash"), str):
        return None
    vacancy = NormalizedVacancy(
        source=HH_SOURCE, external_id=str(row["external_id"]), title=str(row["title"]), company=row.get("company"),
        location=row.get("location"), employment=None, description="", url=str(row.get("url") or saved.get("url") or ""),
        published_at=saved.get("received_at") or row.get("received_at"), snippet=row.get("snippet"),
        alert_query=row.get("alert_query"), raw_text_preview=row.get("visible_text") or saved.get("visible_text"),
        content_completeness=row.get("content_completeness") or saved.get("content_completeness") or "MINIMAL")
    return vacancy if vacancy_description_hash(vacancy) == saved["description_hash"] else None


def _run_hh_language_agnostic_backlog(
    *, settings: Settings, deliveries, telegram_client, chat_id: str, lane: HHLanguageAgnosticLane | None,
    clock: Callable[[], float] = time.time,
) -> dict[str, int]:
    """Offer language-agnostic HH cards kept by an exhausted daily limit again on later days.

    Only stored title-only snapshots first seen within the manual-review lookback window are candidates; each
    is routed again with the current rules (no LLM). Delivered, Applied and Skipped identities are never
    offered again. Fresh cards come first (newest first), then carry-overs within the carry-over cap.
    """
    counts = {"sent": 0, "kept": 0, "failed": 0}
    if lane is None or lane.quota.remaining() <= 0:
        return counts
    quota = lane.quota
    try:
        constraints = load_candidate_constraints()
    except CandidateConstraintsLoadError:
        return counts  # fail closed: hard exclusions cannot be applied
    companies, policy = _priority_companies(), load_domain_policy()
    try:
        resume_profiles = _load_configured_resume_profiles(settings)
    except Exception:  # noqa: BLE001 - the card then carries the default resume recommendation
        resume_profiles = None
    since = clock() - settings.linkedin_manual_review_lookback_days * 86400
    used = set(quota.used())
    candidates: list[tuple[int, float, PipelineItem]] = []
    for external_id in deliveries.list_prepare_cache_ids_since(
            HH_SOURCE, datetime.fromtimestamp(since, tz=timezone.utc).isoformat()):
        identity = f"{HH_SOURCE}:{external_id}"
        if identity in used or deliveries.get_message_ref(source=HH_SOURCE, external_id=external_id, chat_id=chat_id):
            continue
        if deliveries.get_history_status(HH_SOURCE, external_id) in {STATUS_APPLIED, STATUS_SKIPPED}:
            continue
        first_seen_at = deliveries.get_history_first_seen(HH_SOURCE, external_id)
        try:
            first_seen = datetime.fromisoformat((first_seen_at or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if first_seen.tzinfo is None:
            first_seen = first_seen.replace(tzinfo=timezone.utc)
        if first_seen.timestamp() < since:
            continue  # outside the freshness window
        vacancy = _hh_vacancy_from_prepare_cache(deliveries.get_prepare_cache(HH_SOURCE, external_id) or {})
        if vacancy is None or not from_language_agnostic_search(vacancy, lane.queries):
            continue
        result = route_hh_vacancy(
            vacancy, constraints=constraints, company=companies.get((vacancy.company or "").casefold()),
            domain_reason=excluded_domain_reason(company=vacancy.company or "", source=vacancy.source,
                                                 text=vacancy.description or "", policy=policy),
            profiles=resume_profiles.profiles if resume_profiles is not None else None, language_agnostic_search=True)
        if result.lane != "language_agnostic" or result.evaluation is None:
            continue
        item = PipelineItem(
            source=HH_SOURCE, vacancy=vacancy, identity=identity, storage_source=HH_SOURCE,
            storage_external_id=external_id, analysis_result=result.evaluation, feasibility=result.feasibility,
            recommendation=result.recommendation, delivery_selection=result.selection, telegram_eligible=True,
            manual_review=True, manual_review_route=HH_LANGUAGE_AGNOSTIC_ROUTE,
            manual_review_info=HH_LANGUAGE_AGNOSTIC_INFO, manual_review_note=HH_LOCATION_NOTE)
        fresh = quota.local_day_of(first_seen_at) == quota.day()
        candidates.append((0 if fresh else 1, -first_seen.timestamp(), item))
    candidates.sort(key=lambda entry: entry[:2])
    for rank, _, item in candidates:
        fresh = rank == 0
        if quota.remaining() <= 0 or (not fresh and quota.remaining_carryover() <= 0):
            counts["kept"] += 1
            continue
        if not quota.reserve(item.identity, carryover=not fresh):
            counts["kept"] += 1
            continue
        _deliver_pipeline_items(pipeline=PipelineResult(items=[item]), deliveries=deliveries,
                                telegram_client=telegram_client, chat_id=chat_id)
        if item.telegram_delivered:
            counts["sent"] += 1
        else:
            quota.release(item.identity)  # failed or raced with a delivery/user decision: the slot returns
            counts["failed"] += 1
    return counts


def _route_hh_item(item: PipelineItem, vacancy: NormalizedVacancy, *, companies, analyzer,
                   pending_store: PendingVacancyStorage | None,
                   language_agnostic: HHLanguageAgnosticLane | None = None) -> None:
    """Deterministic HH title-only route (no LLM); CHECK_MANUALLY cards bypass no safeguards."""
    try:
        constraints = load_candidate_constraints()
    except CandidateConstraintsLoadError:
        item.error, item.error_stage = "HH candidate constraints unavailable", "analyze"
        return
    policy = load_domain_policy()
    resume_profiles = getattr(analyzer, "_resume_profiles", None)
    result = route_hh_vacancy(
        vacancy, constraints=constraints, company=companies.get((vacancy.company or "").casefold()),
        domain_reason=excluded_domain_reason(company=vacancy.company or "", source=vacancy.source,
                                             text=vacancy.description or "", policy=policy),
        profiles=resume_profiles.profiles if resume_profiles is not None else None,
        language_agnostic_search=(language_agnostic is not None
                                  and from_language_agnostic_search(vacancy, language_agnostic.queries)))
    if result.lane == "language_agnostic":
        identity = f"{item.storage_source or item.source}:{item.storage_external_id or vacancy.external_id}"
        if not language_agnostic.admit(identity):
            # Daily limit reached: kept as an ordinary retained generic title (no other quota is used).
            reason = f"{HH_LANGUAGE_AGNOSTIC_LABEL}; daily limit reached"
            result = dataclass_replace(result, disposition="RETAIN", reason=reason, lane="hh",
                                       selection=DeliverySelection("RETAIN", "UNCLEAR", "UNKNOWN", reason))
    if result.evaluation is None:  # title/domain exclusion reached after a policy change
        item.title_filtered = True
        item.preanalysis_outcome = "prefiltered"
        item.prefilter_reason = result.reason
        return
    if pending_store is not None:
        # Proof of completed handling before mark_seen, as for LinkedIn entries.
        pending_store.save_evaluation(vacancy.source, vacancy.external_id, result.evaluation.model_dump_json())
    item.analysis_result = result.evaluation
    item.feasibility = result.feasibility
    item.recommendation = result.recommendation
    item.delivery_selection = result.selection
    item.telegram_eligible = result.disposition == HH_CHECK_MANUALLY
    if item.telegram_eligible and result.lane == "language_agnostic":
        item.manual_review = True
        item.manual_review_route = HH_LANGUAGE_AGNOSTIC_ROUTE
        item.manual_review_info = HH_LANGUAGE_AGNOSTIC_INFO
        item.manual_review_note = HH_LOCATION_NOTE
        item.review_quota = language_agnostic.quota  # reserved before the send, released on failure
    elif item.telegram_eligible:
        item.manual_review = True
        item.manual_review_route = HH_ROUTE
        item.manual_review_info = HH_INFO
        item.manual_review_note = HH_LOCATION_NOTE


def _pending_saved_evaluation(
    pending_store: PendingVacancyStorage | None, vacancy: NormalizedVacancy,
) -> VacancyEvaluation | None:
    if pending_store is None or vacancy.source not in _PENDING_SOURCES:
        return None
    saved = pending_store.saved_evaluation(vacancy.source, vacancy.external_id)
    if not saved:
        return None
    try:
        return VacancyEvaluation.model_validate_json(saved)
    except ValueError:
        return None


def _select_with_source_floor(ordered: list[PipelineItem], limit: int) -> list[PipelineItem]:
    """Bounded selection where every source with work gets at least one slot.

    The first item of each source (in priority order) is reserved, then the
    remaining slots follow the shared priority order, so a large backlog from
    one source cannot starve another. Selected items keep priority order.
    """
    if limit <= 0:
        return []
    picked: set[int] = set()
    sources: set[str] = set()
    for item in ordered:
        if len(picked) >= limit:
            break
        if item.source not in sources:
            sources.add(item.source)
            picked.add(id(item))
    for item in ordered:
        if len(picked) >= limit:
            break
        picked.add(id(item))
    return [item for item in ordered if id(item) in picked]


def _analysis_completeness(vacancy: NormalizedVacancy) -> str:
    completeness = (vacancy.content_completeness or "FULL").upper().strip()
    return completeness if completeness in {"FULL", "PARTIAL", "MINIMAL"} else "FULL"


def _settle_pending_items(*, pipeline: PipelineResult, pending_store: PendingVacancyStorage | None) -> None:
    """Acknowledge handled backlog entries; keep failed or unprocessed ones.

    Runs after delivery so a failure anywhere in the cycle leaves entries
    queued. Only the backlog source is settled; other sources are untouched.
    """
    if pending_store is None:
        return
    for item in pipeline.items:
        vacancy = item.vacancy
        if vacancy is None or vacancy.source not in _PENDING_SOURCES:
            continue
        if item.error_stage in {"seen", "analyze", "telegram"}:
            pending_store.record_failure(vacancy.source, vacancy.external_id, item.error)
        elif (item.duplicate or item.analysis_result is not None
              or item.preanalysis_outcome in {"already_seen", "prefiltered", "invalid_identity"}):
            pending_store.acknowledge(vacancy.source, vacancy.external_id)
        # Otherwise (beyond the analysis limit): stays queued for a later cycle.


@dataclass
class _ManualReviewOutcome:
    external_id: str
    title: str
    outcome: str  # MANUAL_REVIEW sent, QUOTA_EXHAUSTED, SEND_FAILED, or the ineligibility class
    reason: str
    fresh: bool | None = None  # first discovered on the current quota day (None: not an eligible candidate)
    first_seen_at: str | None = None


@dataclass
class _ManualReviewReport:
    enabled: bool
    day: str = ""
    limit: int = 0
    used_before: int = 0
    carryover_limit: int = 0
    carryover_used_before: int = 0
    outcomes: list[_ManualReviewOutcome] = field(default_factory=list)
    selected: list[str] = field(default_factory=list)
    fresh_selected: list[str] = field(default_factory=list)
    carryover_selected: list[str] = field(default_factory=list)

    def by_id(self) -> dict[str, _ManualReviewOutcome]:
        return {o.external_id: o for o in self.outcomes}

    def counts(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for outcome in self.outcomes:
            result[outcome.outcome] = result.get(outcome.outcome, 0) + 1
        return result


def _linkedin_vacancy_from_prepare_cache(row: dict) -> tuple[NormalizedVacancy | None, str]:
    """Rebuild the analyzed LinkedIn snapshot; refuse when it cannot be exact."""
    try:
        saved = json.loads(row.get("vacancy_json") or "{}")
    except ValueError:
        return None, "insufficient stored data: unreadable vacancy snapshot"
    stored_hash = saved.get("description_hash") if isinstance(saved, dict) else None
    if not isinstance(stored_hash, str) or not row.get("title"):
        return None, "insufficient stored data: no snapshot hash/title"
    vacancy = NormalizedVacancy(
        source=MANUAL_REVIEW_SOURCE, external_id=str(row["external_id"]), title=str(row["title"]),
        company=row.get("company"), location=row.get("location"), employment=None,
        description=" ".join((row.get("snippet") or "").split()), url=str(row.get("url") or saved.get("url") or ""),
        published_at=saved.get("received_at") or row.get("received_at"), snippet=row.get("snippet"),
        email_subject_context=row.get("email_subject_context"), alert_query=row.get("alert_query"),
        snippet_source=row.get("snippet_source"), raw_text_preview=row.get("visible_text"),
        content_completeness=row.get("content_completeness") or saved.get("content_completeness"),
    )
    if vacancy_description_hash(vacancy) != stored_hash:
        return None, "insufficient stored data: snapshot does not reproduce the analyzed description"
    return vacancy, ""


def _run_linkedin_manual_review(
    *,
    settings: Settings,
    deliveries: TelegramDeliveryStorage,
    telegram_client: TelegramClient | None,
    chat_id: str,
    dry_run: bool = False,
    clock: Callable[[], float] = time.time,
    lane: str = "general",
) -> _ManualReviewReport:
    """Send up to the daily quota of CHECK_MANUALLY cards from recent LinkedIn cards.

    lane="general": non-priority RETAIN cards with explicit Java title evidence.
    lane="nz": NZ POTENTIAL cards below the STRONG threshold with credible
    software-engineering title evidence (separate quota and ledger; stack unknown).
    Uses only stored evaluations (no LLM), never re-sends a delivered identity,
    never overrides Applied/Skipped, and leaves every unselected identity in
    the prepare cache for a later bounded reconsideration.
    """
    nz_lane = lane == "nz"
    research_lane = lane == "research"
    if research_lane:
        limit = int(getattr(settings, "linkedin_research_review_daily_limit", 0) or 0)
        carryover_setting, state_key, sent_kind = None, RESEARCH_QUOTA_STATE_KEY, RESEARCH_REVIEW
    elif nz_lane:
        limit = int(getattr(settings, "linkedin_nz_review_daily_limit", 0) or 0)
        carryover_setting, state_key, sent_kind = None, NZ_QUOTA_STATE_KEY, NZ_REVIEW
    else:
        limit = int(getattr(settings, "linkedin_manual_review_daily_limit", 0) or 0)
        carryover_setting = getattr(settings, "linkedin_manual_review_carryover_daily_limit", None)
        state_key, sent_kind = QUOTA_STATE_KEY, MANUAL_REVIEW
    if limit <= 0:
        return _ManualReviewReport(enabled=False)
    quota = ManualReviewQuota(deliveries, limit=limit, timezone_name=settings.linkedin_manual_review_timezone,
                              clock=clock, carryover_limit=carryover_setting, state_key=state_key)
    report = _ManualReviewReport(enabled=True, day=quota.day(), limit=limit, used_before=len(quota.used()),
                                 carryover_limit=quota.carryover_limit,
                                 carryover_used_before=len(quota.used_carryover()))
    try:
        constraints = load_candidate_constraints()
    except CandidateConstraintsLoadError:
        report.enabled = False  # fail closed: hard exclusions cannot be applied
        _run_log(f"{'NZ review' if nz_lane else 'Manual review'}: skipped (candidate constraints unavailable)",
                 component="main")
        return report
    companies = _priority_companies()
    policy = load_domain_policy()
    since = datetime.fromtimestamp(clock() - settings.linkedin_manual_review_lookback_days * 86400, tz=timezone.utc)
    candidates: list[tuple[tuple, float, PipelineItem, str]] = []
    for external_id in deliveries.list_prepare_cache_ids_since(MANUAL_REVIEW_SOURCE, since.isoformat()):
        row = deliveries.get_prepare_cache(MANUAL_REVIEW_SOURCE, external_id) or {}
        title = str(row.get("title") or "")
        if deliveries.get_message_ref(source=MANUAL_REVIEW_SOURCE, external_id=external_id, chat_id=chat_id):
            report.outcomes.append(_ManualReviewOutcome(external_id, title, "ALREADY_DELIVERED", "already delivered"))
            continue
        status = deliveries.get_history_status(MANUAL_REVIEW_SOURCE, external_id)
        if status in {STATUS_APPLIED, STATUS_SKIPPED}:
            report.outcomes.append(_ManualReviewOutcome(external_id, title, "USER_DECISION", f"user marked {status}"))
            continue
        vacancy, problem = _linkedin_vacancy_from_prepare_cache(row)
        if vacancy is None:
            report.outcomes.append(_ManualReviewOutcome(external_id, title, "INSUFFICIENT_DATA", problem))
            continue
        try:
            evaluation = VacancyEvaluation.model_validate_json(row["evaluation_json"])
        except (ValueError, TypeError):
            report.outcomes.append(_ManualReviewOutcome(external_id, title, "INSUFFICIENT_DATA",
                                                        "insufficient stored data: unreadable evaluation"))
            continue
        evaluation = adjust_incomplete_evaluation(apply_cached_technical_evidence(vacancy, evaluation),
                                                  title=vacancy.title, content_completeness=vacancy.content_completeness)
        company = companies.get((vacancy.company or "").casefold())
        feasibility = assess_application_feasibility(
            vacancy_text=vacancy.to_analysis_text(), location=vacancy.location,
            visa_sponsorship=evaluation.visa_sponsorship, relocation_support=evaluation.relocation_support,
            remote_type=evaluation.remote_type, work_authorization_requirement=evaluation.work_authorization_requirement,
            language_requirements=evaluation.language_requirements, location_restrictions=evaluation.location_restrictions)
        selection = select_delivery(vacancy, evaluation, feasibility, company=company)
        recommendation = recommend_application(decision=evaluation.decision, feasibility=feasibility,
            constraints=constraints, company=company, location=vacancy.location,
            seniority=research_seniority(vacancy.title) if research_lane else classify_seniority(vacancy.title))
        assessment = (assess_research_review if research_lane else assess_nz_review if nz_lane
                      else assess_manual_review)(
            vacancy=vacancy, evaluation=evaluation, feasibility=feasibility, selection=selection,
            recommendation=recommendation,
            domain_reason=excluded_domain_reason(company=vacancy.company or "", source=vacancy.source,
                                                 text=vacancy.description or "", policy=policy))
        if not assessment.eligible:
            report.outcomes.append(_ManualReviewOutcome(external_id, title, assessment.outcome, assessment.reason))
            continue
        # First discovery (application_history.first_seen_at, never overwritten)
        # decides fresh versus carry-over. It is not the publication date, which
        # a LinkedIn email does not carry. Without it the card is treated as a
        # carry-over, the conservative choice.
        first_seen_at = deliveries.get_history_first_seen(MANUAL_REVIEW_SOURCE, external_id)
        fresh = first_seen_at is not None and quota.local_day_of(first_seen_at) == report.day
        try:
            recency = datetime.fromisoformat(first_seen_at or row.get("cached_at") or "").timestamp()
        except ValueError:
            recency = 0.0
        identity = f"{MANUAL_REVIEW_SOURCE}:{external_id}"
        item = PipelineItem(
            source=MANUAL_REVIEW_SOURCE, vacancy=vacancy, identity=identity,
            storage_source=MANUAL_REVIEW_SOURCE, storage_external_id=external_id,
            analysis_result=evaluation, feasibility=feasibility, recommendation=recommendation,
            delivery_selection=DeliverySelection(sent_kind, "MATCH", "UNKNOWN",
                                                 ("Research lane: " if research_lane else "NZ priority lane: "
                                                  if nz_lane else "Limited manual review: ") + assessment.reason),
            telegram_eligible=True, manual_review=True, manual_review_note=assessment.remote_note,
        )
        if nz_lane:
            item.manual_review_route, item.manual_review_info = NZ_REVIEW_ROUTE, NZ_REVIEW_INFO
        elif research_lane:
            item.manual_review_route, item.manual_review_info = RESEARCH_REVIEW_ROUTE, RESEARCH_REVIEW_INFO
        candidates.append((assessment.rank, -recency, item, assessment.reason, fresh, first_seen_at))

    # Fresh cards first (they may use every remaining slot), then carry-overs
    # up to the carry-over cap. Unused slots stay unused: only eligible cards
    # are candidates, so nothing irrelevant is sent to fill the quota.
    if research_lane:  # NZ research vacancies first, then fresh before carry-over
        candidates.sort(key=lambda entry: (entry[0][0], 0 if entry[4] else 1, entry[0][1:], entry[1]))
    else:
        candidates.sort(key=lambda entry: (0 if entry[4] else 1, entry[0], entry[1]))
    remaining = quota.remaining()
    carryover_remaining = quota.remaining_carryover()
    for _, _, item, reason, fresh, first_seen_at in candidates:
        external_id = item.storage_external_id or ""

        def outcome(kind: str, text: str) -> _ManualReviewOutcome:
            return _ManualReviewOutcome(external_id, item.title, kind, text, fresh=fresh, first_seen_at=first_seen_at)

        if remaining <= 0:
            report.outcomes.append(outcome("QUOTA_EXHAUSTED",
                f"daily {'research-lane' if research_lane else 'NZ-lane' if nz_lane else 'manual-review'} quota "
                f"{limit} reached for {report.day}; "
                f"kept for later: {reason}"))
            continue
        if not fresh and carryover_remaining <= 0:
            report.outcomes.append(outcome("QUOTA_EXHAUSTED",
                f"carry-over limit {quota.carryover_limit} reached for {report.day} (daily quota not exhausted); "
                f"kept for later: {reason}"))
            continue
        if dry_run:
            remaining -= 1
            carryover_remaining -= 0 if fresh else 1
            report.selected.append(external_id)
            (report.fresh_selected if fresh else report.carryover_selected).append(external_id)
            report.outcomes.append(outcome(sent_kind, "would send: " + reason))
            continue
        identity = item.identity or external_id
        if not quota.reserve(identity, carryover=not fresh):
            remaining, carryover_remaining = quota.remaining(), quota.remaining_carryover()
            report.outcomes.append(outcome("QUOTA_EXHAUSTED",
                                           f"daily manual-review quota {limit} reached for {report.day}"))
            continue
        _deliver_pipeline_items(pipeline=PipelineResult(items=[item]), deliveries=deliveries,
                                telegram_client=telegram_client, chat_id=chat_id)
        if item.telegram_delivered:
            remaining -= 1
            carryover_remaining -= 0 if fresh else 1
            report.selected.append(external_id)
            (report.fresh_selected if fresh else report.carryover_selected).append(external_id)
            report.outcomes.append(outcome(sent_kind, "sent: " + reason))
        else:
            quota.release(identity)  # failed or raced with a delivery/user decision: slot returns
            report.outcomes.append(outcome("SEND_FAILED" if item.error else "NOT_SENT",
                                           item.error or "already delivered or decided"))
    return report


def _final_delivery_decision(item: PipelineItem, manual: _ManualReviewOutcome | None) -> tuple[str, str]:
    """Final delivery decision and reason for one cycle item (not just STRONG/POTENTIAL)."""
    if item.preanalysis_outcome == "prefiltered":
        return "SKIP", f"prefilter/domain exclusion: {item.prefilter_reason or 'not a target role'}"
    if item.error:
        return "ERROR", f"{item.error_stage or 'pipeline'}: {item.error}"
    selection = item.delivery_selection
    if item.analysis_result is None or selection is None:
        return "", ""
    if item.telegram_delivered:
        if selection.disposition == HH_CHECK_MANUALLY:
            return HH_CHECK_MANUALLY, f"sent: {selection.reason}"
        return "ROUTINE", f"sent: {selection.reason}"
    if item.telegram_already_delivered:
        return "ALREADY_DELIVERED", "identity was delivered earlier; not re-sent"
    if manual is not None and manual.outcome in {MANUAL_REVIEW, NZ_REVIEW, RESEARCH_REVIEW, "QUOTA_EXHAUSTED",
                                                 "SEND_FAILED"}:
        return manual.outcome, manual.reason
    if selection.disposition == "ROUTINE":
        return "BELOW_MIN_MATCH", f"routine route but {item.analysis_result.decision.value} is below the delivery threshold"
    if selection.disposition == "SKIP":
        return "SKIP", selection.reason
    if selection.disposition == HH_CHECK_MANUALLY:
        return "NOT_SENT", "CHECK_MANUALLY candidate not sent: user already marked it Applied/Skipped"
    detail = f"; manual review: {manual.reason}" if manual is not None else ""
    return "RETAIN", selection.reason + detail


def _log_delivery_decisions(pipeline: PipelineResult, manual: _ManualReviewReport | None,
                            nz: _ManualReviewReport | None = None,
                            research: _ManualReviewReport | None = None) -> None:
    manual_by_id = manual.by_id() if manual is not None else {}
    for lane_report, kind in ((nz, NZ_REVIEW), (research, RESEARCH_REVIEW)):
        if lane_report is not None:
            # A later lane's outcome explains cards the general lane only marks as ROUTINE/RETAIN.
            manual_by_id.update({k: v for k, v in lane_report.by_id().items()
                                 if v.outcome in {kind, "QUOTA_EXHAUSTED", "SEND_FAILED"}})
    for item in pipeline.items:
        if item.vacancy is None or item.duplicate or item.preanalysis_outcome in {None, "already_seen", "invalid_identity"}:
            continue
        outcome = manual_by_id.get(item.vacancy.external_id) if item.vacancy.source == MANUAL_REVIEW_SOURCE else None
        decision, reason = _final_delivery_decision(item, outcome)
        if decision:
            identity = item.identity or f"{item.vacancy.source}:{item.vacancy.external_id}"
            _run_log(f'DELIVERY {identity} decision={decision} title="{_quote_log_text(item.vacancy.title)}" '
                     f'reason="{_quote_log_text(reason)}"', component="main")
    cycle_ids = {i.vacancy.external_id for i in pipeline.items if i.vacancy is not None}
    for label, report, kind in (("Manual review", manual, MANUAL_REVIEW), ("NZ review", nz, NZ_REVIEW),
                                ("Research review", research, RESEARCH_REVIEW)):
        if report is None or not report.enabled:
            continue
        for outcome in report.outcomes:
            if outcome.outcome == kind and outcome.external_id not in cycle_ids:
                _run_log(f'DELIVERY {MANUAL_REVIEW_SOURCE}:{outcome.external_id} decision={kind} '
                         f'title="{_quote_log_text(outcome.title)}" reason="{_quote_log_text(outcome.reason)}"',
                         component="main")
        counts = " ".join(f"{key.lower()}={value}" for key, value in sorted(report.counts().items()))
        _run_log(f"{label}: day={report.day} quota_used={report.used_before + len(report.selected)}/{report.limit} "
                 f"{counts}".rstrip(), component="main")
        _run_log(_manual_review_schedule_line(report, label=label), component="main")


def _email_message_summary(source_name: str, diag) -> str | None:
    """One line per cycle that fetched email messages, including messages with no job cards."""
    if diag is None or not getattr(diag, "messages_fetched", 0):
        return None
    no_cards = tuple(getattr(diag, "no_card_uids", ()) or ())
    return (f"{source_name}: messages fetched={diag.messages_fetched} parsed={diag.messages_parsed} "
            f"with_cards={max(0, diag.messages_parsed - len(no_cards))} no_cards={len(no_cards)} "
            f"no_card_uids={','.join(no_cards) or '-'} rejected_sender={diag.rejected_sender} "
            f"rejected_subject={diag.rejected_subject} parse_errors={diag.parse_errors} "
            f"extracted={diag.vacancies_extracted} "
            f"checkpoint={diag.checkpoint_before or 0}->{diag.checkpoint_after or 0}")


def _manual_review_schedule_line(manual: _ManualReviewReport, *, now: float | None = None,
                                 label: str = "Manual review") -> str:
    """Fresh/carry-over split, carry-over cap use, quota blocks and retained backlog size/age."""
    blocked = [o for o in manual.outcomes if o.outcome == "QUOTA_EXHAUSTED"]
    oldest_days = "n/a"
    seen = []
    for outcome in blocked:
        try:
            moment = datetime.fromisoformat((outcome.first_seen_at or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        seen.append(moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc))
    if seen:
        current = datetime.fromtimestamp(time.time() if now is None else now, tz=timezone.utc)
        oldest_days = f"{max(0.0, (current - min(seen)).total_seconds() / 86400):.1f}"
    return (f"{label} schedule: fresh_sent={len(manual.fresh_selected)} "
            f"carryover_sent={len(manual.carryover_selected)} "
            f"carryover_used={manual.carryover_used_before + len(manual.carryover_selected)}/{manual.carryover_limit} "
            f"blocked_fresh={sum(1 for o in blocked if o.fresh)} "
            f"blocked_carryover={sum(1 for o in blocked if not o.fresh)} "
            f"backlog={len(blocked)} backlog_oldest_days={oldest_days}")


def _hh_cycle_counts(pipeline: PipelineResult) -> dict[str, int]:
    counts = {"prefiltered": 0, "check_manually": 0, "retain": 0, "skip": 0, "sent": 0,
              "already_delivered": 0, "errors": 0, "deferred": 0}
    for item in pipeline.items:
        if item.vacancy is None or item.vacancy.source != HH_SOURCE or item.duplicate:
            continue
        selection = item.delivery_selection
        if item.error:
            counts["errors"] += 1
        elif item.preanalysis_outcome == "prefiltered":
            counts["prefiltered"] += 1
        elif selection is None:
            if item.preanalysis_outcome == "new":
                counts["deferred"] += 1  # beyond the shared analysis limit: stays pending
            continue
        elif selection.disposition == HH_CHECK_MANUALLY:
            counts["check_manually"] += 1
        elif selection.disposition == "SKIP":
            counts["skip"] += 1
        else:
            counts["retain"] += 1
        counts["sent"] += int(item.telegram_delivered)
        counts["already_delivered"] += int(item.telegram_already_delivered)
    return counts


def _log_hh_cycle(pipeline: PipelineResult, collector: HHEmailCollector,
                  pending_store: PendingVacancyStorage | None) -> None:
    report = collector.last_report
    counts = _hh_cycle_counts(pipeline)
    backlog = pending_store.counts(HH_SOURCE).total if pending_store is not None else 0
    _run_log(
        f"HH email: mode={report.mode or 'n/a'} messages={report.messages_matched} rejected={report.rejected} "
        f"parse_errors={report.parse_errors} extracted={report.extracted} duplicates={report.duplicates} "
        f"new_pending={report.newly_pending} marked_read={report.marked_read} "
        f"mark_read_failed={report.mark_read_failed} prefiltered={counts['prefiltered']} "
        f"check_manually={counts['check_manually']} retain={counts['retain']} skip={counts['skip']} "
        f"sent={counts['sent']} already_delivered={counts['already_delivered']} errors={counts['errors']} "
        f"deferred={counts['deferred']} backlog={backlog}",
        component="main",
    )


def _priority_companies() -> dict[str, TargetCompany]:
    if not DEFAULT_TARGET_COMPANIES_PATH.exists():
        return {}
    return {c.name.casefold(): c for c in load_target_companies_config(DEFAULT_TARGET_COMPANIES_PATH).companies}


def _pipeline_employment_priority(item: PipelineItem, companies: dict[str, TargetCompany]) -> tuple[int, int]:
    if item.vacancy is None:
        return 4, 3
    assessment = None
    if item.habr_policy is not None:
        assessment = item.habr_policy.feasibility
    elif item.analysis_result is not None:
        evaluation = item.analysis_result
        assessment = assess_application_feasibility(
            vacancy_text=item.vacancy.to_analysis_text(), location=item.vacancy.location,
            visa_sponsorship=evaluation.visa_sponsorship, relocation_support=evaluation.relocation_support,
            remote_type=evaluation.remote_type, work_authorization_requirement=evaluation.work_authorization_requirement,
            location_restrictions=evaluation.location_restrictions,
        )
    return employment_priority(item.vacancy, company=companies.get((item.vacancy.company or "").casefold()),
                               feasibility=assessment)


# How often to drain Telegram callbacks while sending a vacancy batch.
# Only used when a caller passes an explicit poll_callbacks hook; `run` now polls
# on its own thread and does not interleave polls into delivery.
_TELEGRAM_POLL_EVERY_N_SENT_CARDS = 4

# How often the pipeline thread checks for shutdown between cycles.
_PIPELINE_STOP_CHECK_SECONDS = 0.2

# How long shutdown waits for an in-flight pipeline cycle before giving up on it.
_PIPELINE_JOIN_TIMEOUT_SECONDS = 60.0

# How long shutdown waits for open browser review sessions (Telegram-triggered
# "Prepare application") to actually close after being signaled.
_REVIEW_SESSION_CLOSE_TIMEOUT_SECONDS = 10.0


def _deliver_pipeline_items(
    *,
    pipeline: PipelineResult,
    deliveries: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
    chat_id: str,
    poll_callbacks: Callable[[], None] | None = None,
    poll_every_n_sent: int = _TELEGRAM_POLL_EVERY_N_SENT_CARDS,
    owned_claims: frozenset[tuple[str, str, str]] = frozenset(),
) -> None:
    sent_since_poll = 0
    companies = _priority_companies()
    for item in sorted(pipeline.items, key=lambda item: _pipeline_employment_priority(item, companies)):
        if item.vacancy is None:
            continue
        if item.title_filtered:
            _upsert_history_item(
                LinkedInProcessedVacancy(
                    external_id=item.vacancy.external_id,
                    title=item.vacancy.title,
                    company=item.vacancy.company,
                    location=item.vacancy.location,
                    url=item.vacancy.url,
                    content_completeness="FULL",
                    evaluation=None,
                    skipped_by_prefilter=True,
                    decision_reason=item.prefilter_reason,
                    source=item.source,
                )
            )
            continue
        if item.analysis_result is None:
            continue

        _upsert_history_item(
            LinkedInProcessedVacancy(
                external_id=item.vacancy.external_id,
                title=item.vacancy.title,
                company=item.vacancy.company,
                location=item.vacancy.location,
                url=item.vacancy.url,
                content_completeness=item.vacancy.content_completeness or "FULL",
                evaluation=item.analysis_result,
                decision_reason=item.analysis_result.decision_reason,
                source=item.source,
                analysis_text=item.vacancy.to_analysis_text(),
                snippet=item.vacancy.snippet,
                alert_query=item.vacancy.alert_query,
                email_subject_context=item.vacancy.email_subject_context,
                received_at=item.vacancy.published_at,
                snippet_source=item.vacancy.snippet_source,
                visible_text=item.vacancy.raw_text_preview,
                vacancy_json=json.dumps(
                    {
                        "external_id": item.vacancy.external_id,
                        "title": item.vacancy.title,
                        "company": item.vacancy.company,
                        "location": item.vacancy.location,
                        "url": item.vacancy.url,
                        "snippet": item.vacancy.snippet,
                        "received_at": item.vacancy.published_at,
                        "content_completeness": item.vacancy.content_completeness,
                        "email_subject_context": item.vacancy.email_subject_context,
                        "alert_query": item.vacancy.alert_query,
                        "snippet_source": item.vacancy.snippet_source,
                        "visible_text": item.vacancy.raw_text_preview,
                        "analysis_text": item.vacancy.to_analysis_text(),
                        "description_hash": vacancy_description_hash(item.vacancy),
                        "delivery_selection": item.delivery_selection.to_record() if item.delivery_selection else None,
                        "application_recommendation": item.recommendation.label if item.recommendation else None,
                        "recommendation_reasons": item.recommendation.reasons if item.recommendation else [],
                        "restriction_evidence": {
                            "geographic_restriction_verified": item.feasibility.geographic_restriction_verified,
                            "work_authorization_verified": item.feasibility.work_authorization_verified,
                            "unverified_restriction_flags": item.feasibility.unverified_restriction_flags,
                        } if item.feasibility else None,
                    },
                    ensure_ascii=False,
                ),
            )
        )

        if not item.telegram_eligible:
            continue
        delivery_source = item.storage_source or item.source
        delivery_external_id = item.storage_external_id or item.vacancy.external_id
        history_status = getattr(deliveries, "get_history_status", None)
        if callable(history_status) and history_status(delivery_source, delivery_external_id) in {"APPLIED", "SKIPPED"}:
            continue  # A changed description never reverses an explicit user decision.
        message_lookup = getattr(deliveries, "get_message_ref", None)
        already_delivered = (message_lookup(source=delivery_source, external_id=delivery_external_id, chat_id=chat_id) is not None
                             if callable(message_lookup) else deliveries.was_sent(delivery_source, delivery_external_id, chat_id))
        if already_delivered:
            item.telegram_already_delivered = True
            continue
        # A bounded review lane reserves its daily slot before the send and releases it on failure,
        # so a crash can only under-use the limit (ordinary cards have no quota).
        quota_identity = f"{delivery_source}:{delivery_external_id}"
        if item.review_quota is not None and not item.review_quota.reserve(quota_identity):
            item.review_deferred = True
            continue
        # Atomic send ownership shared with deliver-stored-vacancy: whoever claims
        # first sends; the other sees a delivery row and skips. A caller that
        # already holds the claim passes it in owned_claims.
        claim = getattr(deliveries, "claim_send", None)
        claimed_here = False
        if callable(claim) and (delivery_source, delivery_external_id, str(chat_id)) not in owned_claims:
            if not claim(source=delivery_source, external_id=delivery_external_id, chat_id=chat_id):
                if item.review_quota is not None:
                    item.review_quota.release(quota_identity)
                item.telegram_already_delivered = True
                continue
            claimed_here = True
        card_result = _resolved_resume_evaluation(item.analysis_result)
        warnings, info_items = card_display_sections(card_result, feasibility=item.feasibility)
        if item.manual_review:
            info_items = [item.manual_review_info, item.manual_review_note, *info_items]
        card = TelegramVacancyCard(
            source=map_source_to_code(item.source),
            external_id=item.vacancy.external_id,
            decision=item.analysis_result.decision.value,
            title=item.vacancy.title,
            company=item.vacancy.company,
            location=item.vacancy.location,
            url=item.vacancy.url,
            match_percentage=item.analysis_result.match_percentage,
            gaps=item.analysis_result.gaps,
            nuances=item.analysis_result.nuances,
            warnings=warnings,
            info_items=info_items,
            recommended_resume=card_result.resume_variant or card_result.recommended_resume.value,
            employment_route=(item.manual_review_route if item.manual_review else
                              "Manual confirmation required" if is_mixed_senior_staff(item.vacancy.title) else
                              item.habr_policy.recommendation.label if item.habr_policy is not None else
                              "Manual confirmation required" if _pipeline_employment_priority(item, companies)[0] == 3
                              else "Support stated in posting; verify personal eligibility"),
            content_completeness=getattr(item.vacancy, "content_completeness", None) or "FULL",
            decision_reason=item.analysis_result.decision_reason,
        )
        try:
            message_ref = telegram_client.send_vacancy_card(card)
        except (TelegramRequestError, ValueError) as exc:
            if claimed_here:
                # Unchanged retry semantics: a failed send is retried by a later cycle.
                deliveries.release_send_claim(source=delivery_source, external_id=delivery_external_id,
                                              chat_id=chat_id)
            if item.review_quota is not None:
                item.review_quota.release(quota_identity)  # a definite failure never consumes the limit
            item.error = str(exc)
            item.error_stage = "telegram"
            logger.error(
                "Telegram send failed for job %s: %s",
                item.vacancy.external_id,
                _format_telegram_error(exc, secrets=[]),
            )
            continue
        deliveries.save_sent(
            source=delivery_source,
            external_id=delivery_external_id,
            chat_id=chat_id,
            message_id=message_ref.message_id,
        )
        deliveries.mark_history_status(
            source=delivery_source,
            external_id=delivery_external_id,
            status="SENT",
            timestamp_field="sent_at",
        )
        item.telegram_delivered = True
        if poll_callbacks is None or poll_every_n_sent <= 0:
            continue
        sent_since_poll += 1
        if sent_since_poll >= poll_every_n_sent:
            poll_callbacks()
            sent_since_poll = 0


def _habr_outcome_line(pipeline: PipelineResult) -> str | None:
    """Per-cycle Habr selection and delivery outcome (counts only; no descriptions or candidate data)."""
    items = [item for item in pipeline.items if item.habr_discovery is not None and item.vacancy is not None]
    if not items:
        return None
    adapter = items[0].habr_discovery
    decisions: dict[str, int] = {}
    for item in items:
        if item.analysis_result is not None:
            key = item.analysis_result.decision.value
            decisions[key] = decisions.get(key, 0) + 1
    counts = {
        "items": len(items),
        "newly_analyzed": adapter.outcome.get("newly_analyzed", 0),
        "cache_hits": adapter.outcome.get("cache_hits", 0),
        "strong": decisions.get("STRONG_MATCH", 0),
        "potential": decisions.get("POTENTIAL_MATCH", 0),
        "rejected": decisions.get("IGNORE", 0),
        "review_selected": sum(item.review_quota is not None for item in items),
        "delivered": sum(item.telegram_delivered for item in items),
        "delivered_review": sum(item.telegram_delivered and item.review_quota is not None for item in items),
        "already_delivered": sum(item.telegram_already_delivered for item in items),
        "deferred_by_limit": adapter.outcome.get("deferred_by_limit", 0) + sum(item.review_deferred for item in items),
        "errors": sum(item.error is not None for item in items),
    }
    return "Habr outcome: " + " ".join(f"{key}={value}" for key, value in counts.items())


def _log_habr_outcome(pipeline: PipelineResult) -> None:
    line = _habr_outcome_line(pipeline)
    if line:
        _run_log(line, component="habr")


def _pipeline_verbose_outcomes(pipeline: PipelineResult) -> list[str]:
    outcomes: list[str] = []
    for item in pipeline.items:
        if item.vacancy is None or item.duplicate:
            continue
        title = item.vacancy.title
        identity = item.identity or "<missing_identity>"
        if item.prefilter_normalized_title is not None:
            outcomes.append(
                f'PREFILTER_CHECK title="{_quote_log_text(title)}" normalized="{_quote_log_text(item.prefilter_normalized_title)}" '
                f"positive_rules={item.prefilter_positive_rules or []} "
                f"negative_rules={item.prefilter_negative_rules or []} "
                f"decision={item.prefilter_decision or 'UNKNOWN'} "
                f'reason="{_quote_log_text(item.prefilter_reason or "")}"'
            )
        if item.preanalysis_outcome == "already_seen":
            outcomes.append(f"ALREADY_SEEN {identity} {title}")
            continue
        if item.preanalysis_outcome == "invalid_identity":
            outcomes.append(f"INVALID_IDENTITY {title}")
            continue
        if item.preanalysis_outcome == "prefiltered":
            reason = _quote_log_text(item.prefilter_reason or "Title does not contain an allowed Java/backend role signal")
            outcomes.append(f'PREFILTERED {identity} title="{_quote_log_text(title)}" reason="{reason}"')
            continue
        if item.preanalysis_outcome == "error":
            outcomes.append(f"ERROR {identity} {item.error or 'preanalysis_error'}")
            continue
        if item.analysis_result is None:
            continue
        if item.verbose_events:
            outcomes.extend(item.verbose_events)
        score = _format_score(item.analysis_result.match_percentage)
        reason = _quote_log_text(item.analysis_result.decision_reason or item.analysis_result.summary)
        if item.analysis_result.decision == Decision.STRONG_MATCH:
            outcomes.append(f'STRONG {identity} title="{_quote_log_text(title)}" score={score} reason="{reason}"')
        elif item.analysis_result.decision == Decision.POTENTIAL_MATCH:
            outcomes.append(f'POTENTIAL {identity} title="{_quote_log_text(title)}" score={score} reason="{reason}"')
        else:
            outcomes.append(f'IGNORE {identity} title="{_quote_log_text(title)}" score={score} reason="{reason}"')
        flags = _decision_input_flags(item.vacancy, item.vacancy.to_analysis_text())
        outcomes.append(
            "DECISION_INPUT_FIELDS "
            f"title={flags['title']} company={flags['company']} location={flags['location']} "
            f"snippet={flags['snippet']} alert_query={flags['alert_query']} url={flags['url']}"
        )
        for warning in item.analysis_result.warning_signals:
            code = _quote_log_text(warning.get("code", "nuance"))
            source = _quote_log_text(warning.get("source", "heuristic"))
            evidence = _quote_log_text(warning.get("evidence", ""))
            if not evidence:
                continue
            outcomes.append(f'WARNING {identity} code={code} source="{source}" evidence="{evidence}"')
            outcomes.append(f'WARNING_SOURCE_TEXT "{_format_observability_value(evidence, max_len=200)}"')

        if item.telegram_already_delivered:
            outcomes.append(f"ALREADY_DELIVERED {identity} {title}")
        elif item.telegram_delivered:
            outcomes.append(f"SENT {identity} {title}")
    return outcomes


def _ordered_sources(sources: list[str]) -> list[str]:
    preferred = ["linkedin-email", "greenhouse"]
    ranked = [source for source in preferred if source in sources]
    ranked.extend(sorted(source for source in sources if source not in preferred))
    return ranked


def _identity_storage_key(*, identity: str | None, vacancy: NormalizedVacancy) -> tuple[str, str] | None:
    if identity is None:
        return None
    if identity.startswith("url:"):
        return ("url", identity[4:])
    if identity.startswith("fp:"):
        return ("fp", identity[3:])
    if ":" not in identity:
        return None
    source, external_id = identity.split(":", 1)
    source = source.strip()
    external_id = external_id.strip()
    if not source or not external_id:
        return None
    return source, external_id


def _collect_from_collectors(
    *,
    collectors: list[VacancyCollector],
    safe_error_formatter,
) -> CollectCycleReport:
    merged: list[NormalizedVacancy] = []
    seen_keys: set[tuple[str, str, str] | str] = set()
    per_source: dict[str, SourceCycleCounters] = {}

    for collector in collectors:
        source = getattr(collector, "SOURCE", collector.__class__.__name__.lower())
        counters = per_source.setdefault(source, SourceCycleCounters(source=source))
        try:
            extracted, items = _collect_source_items(collector)
            if not getattr(collector, "SOURCE", None) and items:
                inferred_source = items[0].source
                if inferred_source != source:
                    per_source.pop(source, None)
                    source = inferred_source
                    counters = per_source.setdefault(source, SourceCycleCounters(source=source))
            counters.extracted = extracted
            counters.unique = len(items)
        except Exception as exc:  # noqa: BLE001
            counters.failed_message = safe_error_formatter(source, exc)
            counters.errors += 1
            logger.error("Collector %s failed: %s", source, counters.failed_message)
            continue

        for item in items:
            key = item.dedupe_key()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            merged.append(item)

    return CollectCycleReport(
        merged=merged,
        merged_unique=len(merged),
        per_source=per_source,
    )


def _collect_source_items(collector: VacancyCollector) -> tuple[int, list[NormalizedVacancy]]:
    if hasattr(collector, "_collect_unique_vacancies"):
        items, _emails, _parse_errors, extracted = collector._collect_unique_vacancies()  # noqa: SLF001
        raw_preview_getter = getattr(collector, "raw_text_preview", None)
        normalized = [
            NormalizedVacancy(
                source=collector.SOURCE,
                external_id=item.external_id,
                title=item.title,
                company=item.company,
                location=item.location,
                employment=None,
                description=item.description_for_normalized() if hasattr(item, "description_for_normalized") else (getattr(item, "snippet", None) or ""),
                url=item.url,
                published_at=item.received_at.isoformat() if item.received_at else None,
                snippet=getattr(item, "snippet", None),
                email_subject_context=getattr(item, "email_subject_context", None),
                alert_query=getattr(item, "alert_query", None),
                snippet_source=getattr(item, "snippet_source", None),
                raw_text_preview=raw_preview_getter(item.external_id) if callable(raw_preview_getter) else None,
                content_completeness=getattr(getattr(item, "content_completeness", None), "value", None)
                or getattr(item, "content_completeness", None),
            )
            for item in items
        ]
        return extracted, normalized
    items = collector.collect()
    return len(items), items


def _analyze_collected_vacancies(
    *,
    analyzer: VacancyAnalyzer,
    seen_jobs: SeenJobsStorage,
    vacancies: list[NormalizedVacancy],
    limit: int,
    skip_seen: bool,
    mark_seen: bool,
) -> tuple[LinkedInEmailCollectReport, dict[str, SourceCycleCounters], AnalysisCycleReport]:
    report = LinkedInEmailCollectReport()
    limited = vacancies[:limit]
    report.unique_vacancies = len(limited)
    report.vacancies_extracted = len(vacancies)
    per_source: dict[str, SourceCycleCounters] = {}
    verbose_outcomes: list[str] = []

    for vacancy in limited:
        source_counters = per_source.setdefault(vacancy.source, SourceCycleCounters(source=vacancy.source))
        is_seen = seen_jobs.is_seen(vacancy.source, vacancy.external_id)
        if is_seen:
            report.already_seen += 1
            source_counters.already_seen += 1
            verbose_outcomes.append(f"ALREADY_SEEN {vacancy.title}")
            if skip_seen:
                continue
        report.new_vacancies += 1
        source_counters.new += 1

        title_gate = evaluate_title(vacancy.title)
        if verbose_outcomes is not None:
            verbose_outcomes.append(
                f'PREFILTER_CHECK title="{_quote_log_text(vacancy.title)}" normalized="{_quote_log_text(title_gate.normalized_title)}" '
                f"positive_rules={title_gate.positive_rules} negative_rules={title_gate.negative_rules} "
                f'decision={title_gate.decision} reason="{_quote_log_text(title_gate.reason)}"'
            )
        if not title_gate.accepted:
            report.prefiltered += 1
            source_counters.prefiltered += 1
            verbose_outcomes.append(
                f'PREFILTERED {vacancy.source}:{vacancy.external_id} title="{_quote_log_text(vacancy.title)}" reason="{_quote_log_text(title_gate.reason)}"'
            )
            report.processed.append(
                LinkedInProcessedVacancy(
                    external_id=vacancy.external_id,
                    title=vacancy.title,
                    company=vacancy.company,
                    location=vacancy.location,
                    url=vacancy.url,
                    content_completeness="FULL",
                    evaluation=None,
                    skipped_by_prefilter=True,
                    decision_reason=title_gate.reason,
                    source=vacancy.source,
                )
            )
            if mark_seen:
                seen_jobs.mark_seen(vacancy.source, vacancy.external_id)
            continue

        analysis_text = vacancy.to_analysis_text()
        verbose_outcomes.extend(
            _build_parsed_vacancy_events(
                identity=f"{vacancy.source}:{vacancy.external_id}",
                vacancy=vacancy,
                analysis_text=analysis_text,
            )
        )
        completeness = (vacancy.content_completeness or "FULL").upper().strip()
        if completeness not in {"FULL", "PARTIAL", "MINIMAL"}:
            completeness = "FULL"
        try:
            evaluation = analyzer.analyze(analysis_text, content_completeness=completeness)
        except Exception as exc:  # noqa: BLE001
            report.errors += 1
            source_counters.errors += 1
            logger.error("%s vacancy %s failed: %s", vacancy.source, vacancy.external_id, exc)
            continue

        if mark_seen:
            seen_jobs.mark_seen(vacancy.source, vacancy.external_id)
        report.analyzed += 1
        source_counters.analyzed += 1
        if evaluation.decision == Decision.STRONG_MATCH:
            report.strong_matches += 1
            source_counters.strong += 1
            verbose_outcomes.append(
                f'STRONG {vacancy.source}:{vacancy.external_id} title="{_quote_log_text(vacancy.title)}" '
                f"score={_format_score(evaluation.match_percentage)} reason=\"{_quote_log_text(evaluation.decision_reason or evaluation.summary)}\""
            )
        elif evaluation.decision == Decision.POTENTIAL_MATCH:
            report.potential_matches += 1
            source_counters.potential += 1
            verbose_outcomes.append(
                f'POTENTIAL {vacancy.source}:{vacancy.external_id} title="{_quote_log_text(vacancy.title)}" '
                f"score={_format_score(evaluation.match_percentage)} reason=\"{_quote_log_text(evaluation.decision_reason or evaluation.summary)}\""
            )
        else:
            report.ignored += 1
            source_counters.ignore += 1
            verbose_outcomes.append(
                f'IGNORE {vacancy.source}:{vacancy.external_id} title="{_quote_log_text(vacancy.title)}" '
                f"score={_format_score(evaluation.match_percentage)} reason=\"{_quote_log_text(evaluation.decision_reason or evaluation.summary)}\""
            )
        flags = _decision_input_flags(vacancy, analysis_text)
        verbose_outcomes.append(
            "DECISION_INPUT_FIELDS "
            f"title={flags['title']} company={flags['company']} location={flags['location']} "
            f"snippet={flags['snippet']} alert_query={flags['alert_query']} url={flags['url']}"
        )
        for warning in evaluation.warning_signals:
            code = _quote_log_text(warning.get("code", "nuance"))
            source = _quote_log_text(warning.get("source", "heuristic"))
            evidence = _quote_log_text(warning.get("evidence", ""))
            if not evidence:
                continue
            verbose_outcomes.append(
                f'WARNING {vacancy.source}:{vacancy.external_id} code={code} source="{source}" evidence="{evidence}"'
            )
            verbose_outcomes.append(f'WARNING_SOURCE_TEXT "{_format_observability_value(evidence, max_len=200)}"')
        report.processed.append(
            LinkedInProcessedVacancy(
                external_id=vacancy.external_id,
                title=vacancy.title,
                company=vacancy.company,
                location=vacancy.location,
                url=vacancy.url,
                content_completeness=completeness,
                evaluation=evaluation,
                decision_reason=evaluation.decision_reason,
                source=vacancy.source,
                analysis_text=analysis_text,
                snippet=vacancy.snippet,
            )
        )

    no_work_reason = _determine_no_work_reason(
        merged_unique=len(limited),
        new=report.new_vacancies,
        already_seen=report.already_seen,
        prefiltered=report.prefiltered,
        analyzed=report.analyzed,
        errors=report.errors,
    )
    return report, per_source, AnalysisCycleReport(
        processed=report.processed,
        analyzed=report.analyzed,
        strong=report.strong_matches,
        potential=report.potential_matches,
        ignore=report.ignored,
        title_filtered=report.prefiltered,
        errors=report.errors,
        no_work_reason=no_work_reason,
        verbose_events=verbose_outcomes,
    )


def _merge_source_counters(
    *,
    collected: dict[str, SourceCycleCounters],
    analyzed: dict[str, SourceCycleCounters],
    known_sources: list[str],
) -> dict[str, SourceCycleCounters]:
    merged: dict[str, SourceCycleCounters] = {}
    for name in known_sources:
        if name in collected or name in analyzed:
            merged[name] = SourceCycleCounters(source=name)

    for source, counters in collected.items():
        target = merged.setdefault(source, SourceCycleCounters(source=source))
        target.extracted = counters.extracted
        target.unique = counters.unique
        target.errors += counters.errors
        target.failed_message = counters.failed_message

    for source, counters in analyzed.items():
        target = merged.setdefault(source, SourceCycleCounters(source=source))
        target.new += counters.new
        target.already_seen += counters.already_seen
        target.prefiltered += counters.prefiltered
        target.analyzed += counters.analyzed
        target.strong += counters.strong
        target.potential += counters.potential
        target.ignore += counters.ignore
        target.errors += counters.errors
    return merged


def _determine_no_work_reason(
    *,
    merged_unique: int,
    new: int,
    already_seen: int,
    prefiltered: int,
    analyzed: int,
    errors: int,
) -> str | None:
    if analyzed > 0:
        return None
    if errors > 0:
        return f"processing errors={errors}."
    if merged_unique == 0:
        return "collector returned no new vacancies."
    if new == 0 and already_seen == merged_unique:
        return "all unique vacancies were already seen."
    if new > 0 and prefiltered == new:
        return "all candidates were removed by title filter."
    return "see cycle counters."


def _runtime_secrets(settings: Settings) -> list[str]:
    return [
        settings.llm_api_key,
        settings.linkedin_email_password,
        settings.telegram.bot_token,
    ]


def _sanitize_text(value: str, *, secrets: list[str]) -> str:
    sanitized = value
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "***")
    return sanitized


def _format_collector_error(*, source: str, exc: Exception, imap_host: str, secrets: list[str]) -> str:
    if source in {"habr", "uzum"}:
        return ("Habr" if source == "habr" else "Uzum") + " collection failed: " + type(exc).__name__
    if source in {"linkedin-email", HH_SOURCE}:
        if isinstance(exc, EmailAuthenticationError):
            return "IMAP authentication failure."
        if isinstance(exc, EmailConnectionError):
            message = str(exc).lower()
            if "select mailbox" in message or "folder" in message:
                return "IMAP mailbox selection failure."
            if "timeout" in message:
                return f"IMAP connection timeout to {imap_host}."
            if "ssl" in message or "connection failed" in message:
                return f"IMAP SSL/network failure to {imap_host}."
            return f"IMAP connection failed to {imap_host}."
    return _sanitize_text(str(exc), secrets=secrets) or "collector failed."


def _format_telegram_error(exc: Exception, *, secrets: list[str]) -> str:
    if isinstance(exc, TelegramRequestError):
        parts: list[str] = []
        if exc.method:
            parts.append(f"method={exc.method}")
        if exc.http_status is not None:
            parts.append(f"HTTP {exc.http_status}")
        if exc.error_code is not None:
            parts.append(f"error_code={exc.error_code}")
        if exc.description:
            safe_description = _sanitize_text(exc.description, secrets=secrets)
            parts.append(f'description="{safe_description}"')
        if parts:
            return "\n  ".join(parts)
    message = _sanitize_text(str(exc), secrets=secrets).lower()
    if "http 409" in message:
        return "HTTP 409 conflict — another getUpdates poller may be running."
    if "http 401" in message:
        return "HTTP 401 unauthorized."
    if "timeout" in message:
        return "timeout."
    http_match = re.search(r"http\s+(\d{3})", message)
    if http_match:
        return f"HTTP {http_match.group(1)}."
    if "request failed" in message:
        return "network failure."
    return _sanitize_text(str(exc), secrets=secrets)


def _is_non_retryable_callback_ack_error(exc: Exception) -> bool:
    if not isinstance(exc, TelegramRequestError):
        return False
    if exc.method != "answerCallbackQuery":
        return False
    if exc.http_status != 400:
        return False
    description = (exc.description or "").casefold()
    phrases = (
        "query is too old",
        "response timeout expired",
        "query id is invalid",
    )
    return any(phrase in description for phrase in phrases)


@app.command("list-imap-folders")
def list_imap_folders() -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(
            f"Отсутствует обязательная конфигурация LLM: {exc}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2) from exc

    email_client = _build_email_client(settings)

    try:
        folders = email_client.list_mailboxes()
    except (EmailConnectionError, EmailAuthenticationError) as exc:
        _ = exc
        typer.secho("Ошибка подключения к IMAP.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    typer.echo("Available IMAP folders:\n")
    for folder in folders:
        typer.echo(folder)


@app.command("preview-linkedin-email")
def preview_linkedin_email(
    limit_emails: int = typer.Option(3, "--limit-emails", min=1),
    limit_vacancies: int = typer.Option(20, "--limit-vacancies", min=1),
    save_html: bool = typer.Option(False, "--save-html"),
) -> None:
    try:
        settings = Settings()
    except ValidationError as exc:
        typer.secho(
            f"Отсутствует обязательная конфигурация LLM: {exc}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2) from exc

    email_client = _build_email_client(settings, mark_as_read=False)

    try:
        messages = email_client.fetch_linkedin_messages()
    except (EmailConnectionError, EmailAuthenticationError) as exc:
        _ = exc
        typer.secho("Ошибка подключения к IMAP.", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    limited_messages = messages[:limit_emails]
    typer.echo("--------------------------------------------------\n")
    typer.echo(f"Found {len(limited_messages)} LinkedIn Job Alert emails\n")

    processed_emails = 0
    vacancies_extracted = 0
    duplicate_job_ids = 0
    parsing_errors = 0
    printed_vacancies = 0
    structured_cards = 0
    fallback_urls = 0
    seen_job_ids: set[str] = set()
    debug_dir = Path("data/debug")

    for email_index, raw_message in enumerate(limited_messages, start=1):
        processed_emails += 1
        typer.echo(f"Email #{email_index}\n")
        typer.echo("Subject:")
        typer.echo(raw_message.subject or "n/a")
        typer.echo("\nFrom:")
        typer.echo(raw_message.from_address or "n/a")
        typer.echo("\nReceived:")
        typer.echo(_format_received(raw_message.received_at))

        if save_html:
            html_content, _ = extract_email_text_parts(raw_message.email_message)
            if html_content.strip():
                _save_debug_html(debug_dir=debug_dir, html_content=html_content)

        try:
            vacancies = parse_linkedin_email(raw_message)
        except Exception as exc:  # noqa: BLE001
            parsing_errors += 1
            typer.echo(f"\nWarning: failed to parse email ({exc})")
            typer.echo("\n--------------------------------------------------\n")
            continue

        vacancies_extracted += len(vacancies)
        typer.echo(f"\nVacancies found: {len(vacancies)}\n")

        for item in vacancies:
            if printed_vacancies >= limit_vacancies:
                break
            if item.external_id in seen_job_ids:
                duplicate_job_ids += 1
                continue
            seen_job_ids.add(item.external_id)
            printed_vacancies += 1
            typer.echo("--------------------------------\n")
            typer.echo(f"{printed_vacancies}.\n")
            typer.echo("Job ID:")
            typer.echo(item.external_id)
            typer.echo("\nTitle:")
            typer.echo(item.title or "n/a")
            typer.echo("\nCompany:")
            typer.echo(item.company or "n/a")
            typer.echo("\nLocation:")
            typer.echo(item.location or "n/a")
            typer.echo("\nURL:")
            typer.echo(item.url or "n/a")
            typer.echo("\nCompleteness:")
            typer.echo(item.content_completeness.value)
            typer.echo("\nParser source:")
            typer.echo(item.parser_source.value)
            typer.echo("")
            if item.parser_source.value == "STRUCTURED_CARD":
                structured_cards += 1
            else:
                fallback_urls += 1

        typer.echo("--------------------------------------------------\n")
        if printed_vacancies >= limit_vacancies:
            break

    typer.echo("Summary\n")
    typer.echo(f"Emails processed: {processed_emails}")
    typer.echo(f"Vacancies extracted: {vacancies_extracted}")
    typer.echo(f"Duplicate job IDs: {duplicate_job_ids}")
    typer.echo(f"Structured cards: {structured_cards}")
    typer.echo(f"Fallback URLs: {fallback_urls}")
    typer.echo(f"Parsing errors: {parsing_errors}")


_REVIEW_NOTICE_MAX_ATTEMPTS = 3
_REVIEW_NOTICE_BACKOFF_SECONDS = 0.05
_REVIEW_NOTICE_MAX_RETRY_AFTER_SECONDS = 2.0

_REVIEW_UNAVAILABLE_TEXT = (
    "Preparation finished, but the review notice could not be delivered. "
    "The browser was closed automatically; manual review is unavailable for this run."
)


def _send_with_bounded_retry(
    action: Callable[[], object],
    *,
    max_attempts: int = _REVIEW_NOTICE_MAX_ATTEMPTS,
    retry_ambiguous_failures: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[object | None, bool]:
    """Call `action`, retrying only failures that are safe to retry.

    Returns `(result, True)` once `action` succeeds, or when an edit comes
    back as "message is not modified" (Telegram already applied it, so
    this counts as success). Returns `(None, False)` once the attempt
    budget is exhausted or the failure is unsafe to retry.

    By default (`retry_ambiguous_failures=False`, meant for a plain
    `sendMessage`) only failures Telegram is known not to have received are
    retried -- an ambiguous one could have actually gone through, and
    resending risks a duplicate message. Pass `retry_ambiguous_failures=True`
    for a call that always targets a known, stable id (an edit): retrying it
    can only reapply the same content, never create a second message, so
    even an ambiguous failure is safe to retry.
    """
    for attempt in range(1, max_attempts + 1):
        try:
            return action(), True
        except TelegramMessageNotModifiedError:
            return None, True
        except TelegramRequestError as exc:
            safe_to_retry = retry_ambiguous_failures or is_definite_non_delivery(exc)
            retry_after = exc.retry_after
            if safe_to_retry and retry_after is not None and retry_after > _REVIEW_NOTICE_MAX_RETRY_AFTER_SECONDS:
                # Telegram is asking us to wait longer than our bounded
                # retry budget allows -- retrying sooner would just be
                # rejected again, so fail closed now instead of burning the
                # attempt budget on retries that can't succeed in time.
                safe_to_retry = False
            retryable = safe_to_retry and attempt < max_attempts
            logger.warning(
                "Telegram review-handoff call failed (attempt %d/%d, retrying=%s): %s",
                attempt,
                max_attempts,
                retryable,
                exc,
            )
            if not retryable:
                return None, False
            delay = _REVIEW_NOTICE_BACKOFF_SECONDS
            if retry_after is not None:
                delay = max(delay, min(retry_after, _REVIEW_NOTICE_MAX_RETRY_AFTER_SECONDS))
            sleep(delay)
    return None, False


def _best_effort_send_text(
    client: TelegramClient, text: str, *, chat_id: str, reply_to_message_id: int | None
) -> None:
    try:
        client.send_text_message(text, chat_id=chat_id, reply_to_message_id=reply_to_message_id)
    except Exception:  # noqa: BLE001
        logger.exception("Best-effort review-unavailable notice failed to send.")


def _best_effort_edit_terminal(
    client: TelegramClient, *, chat_id: str, message_id: int, base_text: str
) -> None:
    text = (
        f"{base_text}\n\nManual review is unavailable: the Done-reviewing button could not be "
        "delivered. The browser was closed automatically."
    )
    try:
        client.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, buttons=[], parse_mode=None)
    except TelegramMessageNotModifiedError:
        pass
    except Exception:  # noqa: BLE001
        logger.exception("Best-effort terminal edit for undeliverable review button failed.")


def _notify_review_ready(
    *,
    client: TelegramClient,
    chat_id: str,
    reply_to_message_id: int | None,
    text: str,
    session_id: str,
    registry: ReviewSessionRegistry,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Deliver the review-completion message and its Done-reviewing button.

    Sends the plain text first to learn its message_id, then edits that
    same message to attach the button. Edits are naturally idempotent --
    retrying one can only reapply the same text/markup, never create a
    second message -- so only the initial send needs to avoid retrying
    ambiguous failures. If delivery can't be confirmed, `mark_done` runs
    here so the browser still closes deterministically instead of waiting
    on a button the user may never see (see app.application.autofill.review_session).

    The whole body is guarded: `AutofillService.run` only wraps its
    `on_ready` call to log-and-continue into the browser handoff, it does
    not call `mark_done` itself. So any exception this function lets
    escape -- not just the Telegram-specific ones handled above, e.g. from
    button building or an unwrapped client error -- would otherwise leave
    that handoff's `wait_for_review()` blocked forever with no one left to
    signal it. `mark_done` here must run before this function returns or
    raises, so the browser closes deterministically either way.
    """
    ref = None
    try:
        ref, sent = _send_with_bounded_retry(
            lambda: client.send_text_message(text, chat_id=chat_id, reply_to_message_id=reply_to_message_id),
            sleep=sleep,
        )
        if not sent or ref is None:
            logger.error(
                "Review-handoff notice could not be delivered for session %s; releasing browser without review.",
                session_id,
            )
            registry.mark_done(session_id)
            _best_effort_send_text(
                client,
                _REVIEW_UNAVAILABLE_TEXT,
                chat_id=chat_id,
                reply_to_message_id=reply_to_message_id,
            )
            return

        _, attached = _send_with_bounded_retry(
            lambda: client.edit_message_text(
                chat_id=ref.chat_id,
                message_id=ref.message_id,
                text=text,
                buttons=build_review_done_buttons(session_id),
                parse_mode=None,
            ),
            retry_ambiguous_failures=True,
            sleep=sleep,
        )
        if attached:
            return

        logger.error(
            "Review-handoff button could not be attached for session %s; releasing browser without review.",
            session_id,
        )
        registry.mark_done(session_id)
        _best_effort_edit_terminal(client, chat_id=ref.chat_id, message_id=ref.message_id, base_text=text)
    except Exception:
        logger.exception(
            "Unexpected error delivering review-handoff notice for session %s; releasing browser without review.",
            session_id,
        )
        registry.mark_done(session_id)
        if ref is not None:
            # The plain completion message already reached the user (we have
            # its id) -- terminal-edit that same message instead of sending a
            # second, separate notice that would leave the first one looking
            # like an ordinary, still-actionable completion.
            _best_effort_edit_terminal(client, chat_id=ref.chat_id, message_id=ref.message_id, base_text=text)
        else:
            _best_effort_send_text(
                client,
                _REVIEW_UNAVAILABLE_TEXT,
                chat_id=chat_id,
                reply_to_message_id=reply_to_message_id,
            )


APPLICATION_PREPARE_DISABLED_TEXT = "Application preparation is disabled in this deployment."


def _log_feature_switches(settings: Settings) -> None:
    if not getattr(settings, "target_companies_enabled", True):
        _run_log(
            "Target companies: discovery disabled (TARGET_COMPANIES_ENABLED=false); "
            "existing Target Companies cards remain actionable",
            component="main",
        )
    if not application_prepare_enabled():
        _run_log(
            "Application prepare: disabled (APPLICATION_PREPARE_ENABLED=false); no browser autofill",
            component="main",
        )


def _dispatch_target_company_application_prepare(
    *,
    source: str,
    external_id: str,
    client: TelegramClient,
    storage: TelegramDeliveryStorage,
    chat_id: str,
    message_id: int,
    answer_once: Callable[[str | None], None],
    prepare_service: object | None,
    analysis_cache: TargetCompanyAnalysisCache | None,
    sync: bool,
    vacancy_url: str | None = None,
    tracking_request_id: str | None = None,
) -> None:
    if not application_prepare_enabled():
        # Enforced here, not only when rendering buttons: Prepare buttons on
        # cards delivered before the switch was turned off must not open a browser.
        answer_once(APPLICATION_PREPARE_DISABLED_TEXT)
        return
    if not source_supports_application_prepare(source):
        answer_once("Preparation is not available for this vacancy.")
        return
    if source.startswith(_TARGET_COMPANY_SMARTRECRUITERS_SOURCE_PREFIX):
        # Revalidate the stored/current card identity before launching a worker.
        # A stale or forged callback must not open another employer/job.
        from app.application.autofill.smartrecruiters_url import supports_prepare_vacancy

        if not vacancy_url or not supports_prepare_vacancy(source, external_id, vacancy_url):
            answer_once("Preparation is not available for this Wise posting URL.")
            return
    answer_once(STARTING_TEXT)
    tracking_id = str(chat_id) + ":" + (tracking_request_id or secrets.token_hex(8))

    def observe(stage, details=None):
        try:
            if storage.get_message_ref(source=source, external_id=external_id, chat_id=chat_id) is not None:
                storage.outcome_store().preparation(source, external_id, stage, run_id=tracking_id, details=details)
        except Exception as exc:
            logger.warning("Prepare tracking unavailable: stage=%s error=%s", stage, type(exc).__name__)

    def observe_result(result):
        from app.application.autofill.models import AutofillStatus

        assisted = bool(result.filled_fields or result.resume_uploaded or result.cover_letter_filled)
        if result.status == AutofillStatus.FAILED:
            observe("preparation_failed", {"failure_reason": str(result.failure_reason) if result.failure_reason else "unknown",
                    "assistance_evidence": assisted, "filled_fields_count": len(result.filled_fields)})
            return
        manual = bool(result.status == AutofillStatus.NEEDS_MANUAL_INTERVENTION or result.unresolved_required_fields
                      or result.unresolved_optional_fields or result.sensitive_fields or result.unsupported_fields
                      or result.resume_attachment_incomplete)
        stage = "preparation_manual_required" if manual and not assisted and result.status == AutofillStatus.NEEDS_MANUAL_INTERVENTION else (
            "autofill_completed_manual" if manual else "autofill_completed_full")
        observe(stage, {"manual_fields_remaining": manual, "assistance_evidence": assisted,
                        "filled_fields_count": len(result.filled_fields), "autofill_status": str(result.status)})

    observe("prepare_requested")
    service = prepare_service
    cache = analysis_cache
    registry = default_review_registry()

    def work() -> None:
        nonlocal service, cache
        notified = {"sent": False}
        session_id = registry.register(source=source, external_id=external_id)

        def send_outcome(text: str, *, buttons: list[list[TelegramInlineButton]] | None = None) -> None:
            if notified["sent"]:
                return
            # Set before attempting delivery, same as on_ready below: once an
            # outcome delivery has been attempted (even if it ultimately
            # fails after bounded retries), a later call here -- e.g. the
            # generic exception handler's fallback FAILED_TEXT -- must not
            # fall through to a second, unbounded send attempt.
            notified["sent"] = True
            _, sent = _send_with_bounded_retry(
                lambda: client.send_text_message(
                    text,
                    chat_id=chat_id,
                    reply_to_message_id=message_id if message_id > 0 else None,
                    buttons=buttons,
                )
            )
            if not sent:
                logger.error(
                    "Target company application prepare outcome could not be delivered for %s:%s",
                    source,
                    external_id,
                )

        def on_ready(result) -> None:
            observe_result(result)
            # The autofill runner is about to block this thread in
            # wait_for_review (registry.wait_for_done) until the user taps
            # "Done reviewing", so the browser is genuinely still open when
            # this message arrives -- unless delivery of that message/button
            # is not confirmed, in which case _notify_review_ready itself
            # calls mark_done so the browser still closes deterministically.
            # Set before attempting delivery so a failed/uncertain outcome
            # here can never fall through to the plain outcome.text send
            # below and misleadingly claim an ordinary completion.
            notified["sent"] = True
            try:
                ready_text = format_application_prepare_completed_text(result)
            except Exception:  # noqa: BLE001
                # Formatting happens before _notify_review_ready's own guard
                # can take effect, so a failure here needs the same
                # mark_done-before-returning contract: AutofillService.run
                # only logs-and-continues past a failed on_ready, it never
                # calls mark_done itself, so skipping this would leave
                # wait_for_review() blocked forever.
                logger.exception(
                    "Failed to format review-ready text for session %s; releasing browser without review.",
                    session_id,
                )
                registry.mark_done(session_id)
                _best_effort_send_text(
                    client,
                    _REVIEW_UNAVAILABLE_TEXT,
                    chat_id=chat_id,
                    reply_to_message_id=message_id if message_id > 0 else None,
                )
                return
            _notify_review_ready(
                client=client,
                chat_id=chat_id,
                reply_to_message_id=message_id if message_id > 0 else None,
                text=ready_text,
                session_id=session_id,
                registry=registry,
            )

        try:
            if cache is None:
                cache = TargetCompanyAnalysisCache(DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH)
                cache.load()
            if service is None:
                from app.application.explicit_prepare_runtime import build_prepare_application_service

                resume_options = {}
                cached_analysis = cache.get_by_identity(source, external_id)
                cached_evaluation = getattr(cached_analysis, "evaluation", None)
                if isinstance(cached_evaluation, VacancyEvaluation):
                    if cached_evaluation.resume_selection_warning:
                        observe("preparation_failed", {"failure_reason": "resume_selection_requires_manual_action"})
                        send_outcome("Resume selection requires manual action. Use Get resume / Other profile; no browser was opened.")
                        return
                    if cached_evaluation.resume_variant:
                        resume_options["resume_variant_override"] = cached_evaluation.resume_variant
                    if cached_evaluation.application_language:
                        resume_options["application_language"] = cached_evaluation.application_language
                service = build_prepare_application_service(
                    storage,
                    on_ready=on_ready,
                    wait_for_review=lambda: registry.wait_for_done(session_id),
                    **resume_options,
                )
            outcome = run_explicit_application_prepare(
                source=source,
                external_id=external_id,
                prepare_service=service,
                recommendation_lookup=cache,
                keep_open=True,
                on_start=lambda: observe("prepare_started"),
            )
            observed = getattr(getattr(outcome, "prepare_result", None), "autofill", None)
            if observed is not None:
                observe_result(observed)
            else:
                observe("preparation_failed", {"failure_reason": "blocked_or_no_autofill_result"})
            if (outcome.prepare_result is not None and outcome.prepare_result.blocked_reason == BLOCKED_SKIP
                    and vacancy_url and message_id > 0):
                edit = getattr(client, "edit_message_reply_markup", None)
                if callable(edit):
                    try:
                        _send_with_bounded_retry(lambda: edit(chat_id=chat_id, message_id=message_id,
                            buttons=build_action_buttons(source, external_id, vacancy_url, allow_prepare=False)))
                    except Exception as exc:  # gate outcome survives a best-effort UI failure
                        logger.warning("Blocked Prepare control update failed: %s", type(exc).__name__)
            send_outcome(outcome.text)
        except Exception as exc:  # noqa: BLE001
            observe("preparation_failed", {"failure_reason": "prepare_exception"})
            logger.exception(
                "Target company application prepare failed for %s:%s: %s",
                source,
                external_id,
                exc,
            )
            try:
                send_outcome(FAILED_TEXT)
            except Exception:  # noqa: BLE001
                pass
        finally:
            # By the time run_explicit_application_prepare has returned, any
            # browser the autofill runner opened is already closed — either
            # it never reached the review handoff (FAILED), or
            # wait_for_done() already unblocked it. This depends on the
            # runner never skipping its browser handoff, even if the ready
            # notification above fails to send (the autofill runner wraps
            # its on_ready call so a failed notification cannot skip the
            # handoff) — otherwise this discard would race ahead of a
            # browser that is still genuinely open. Dropping
            # the entry here is what makes a stale/duplicate "Done reviewing"
            # tap resolve to NOT_FOUND instead of lingering forever.
            registry.discard(session_id)

    if sync:
        work()
        return
    threading.Thread(
        target=work,
        name=f"tc-prepare:{source}:{external_id}",
        daemon=True,
    ).start()


def _handle_review_done_callback(
    *,
    client: TelegramClient,
    callback_id: str,
    callback_data: str,
    chat_id: str,
    message_id: int,
    message_text: str,
) -> None:
    """Handle a 'Done reviewing' tap: close only the named browser session.

    Idempotent and safe for an unknown/already-closed session id — Telegram
    always gets an answered callback query either way. `mark_done` (which
    releases the browser) always runs before the Telegram message edit
    below, so a failed edit can never leave the browser open or affect the
    browser handoff.
    """
    try:
        session_id = parse_review_done_session_id(callback_data)
    except ValueError:
        if callback_id:
            client.answer_callback_query(callback_id, text="Некорректное действие")
        return
    outcome = default_review_registry().mark_done(session_id)
    if callback_id:
        client.answer_callback_query(callback_id, text=format_review_done_response_text(outcome))
    if message_id <= 0:
        return
    try:
        client.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=format_review_done_terminal_text(message_text, outcome),
            buttons=[],
            parse_mode=None,
        )
    except TelegramMessageNotModifiedError:
        pass
    except TelegramRequestError as exc:
        logger.warning(
            "Failed to edit review-done completion message chat=%s message_id=%s error=%s",
            chat_id,
            message_id,
            exc,
        )


def _process_callback_update(
    *,
    update: dict,
    client: TelegramClient,
    storage: TelegramDeliveryStorage,
    configured_chat_id: str,
    allowed_chat_ids: frozenset[str] | None = None,
    resumes_dir: Path | None = None,
    artifacts_dir: Path = Path("data/prepared"),
    resume_cache_service: ResumeCacheService | None = None,
    timing_logger: Callable[[str], None] | None = None,
    undo_window_seconds: int | None = None,
    received_at: float | None = None,
    cleanup_scheduler: "_CleanupScheduler | None" = None,
    application_prepare_service: object | None = None,
    application_prepare_cache: TargetCompanyAnalysisCache | None = None,
    application_prepare_sync: bool = True,
) -> None:
    handler_started_at = time.monotonic()
    database_ms = 0.0
    ui_update_ms = 0.0
    cleanup_queue_ms = 0.0

    def run_db(operation: Callable[[], object]) -> object:
        nonlocal database_ms
        started_at = time.monotonic()
        try:
            return operation()
        finally:
            database_ms += (time.monotonic() - started_at) * 1000

    def run_cleanup(operation: Callable[[], object]) -> object:
        nonlocal cleanup_queue_ms
        started_at = time.monotonic()
        try:
            return operation()
        finally:
            cleanup_queue_ms += (time.monotonic() - started_at) * 1000

    callback = update.get("callback_query")
    if not isinstance(callback, dict):
        return

    callback_id = str(callback.get("id", ""))
    callback_data = str(callback.get("data", ""))
    message = callback.get("message", {})
    if not isinstance(message, dict):
        return
    chat = message.get("chat", {})
    if not isinstance(chat, dict):
        return
    callback_chat_id = str(chat.get("id", ""))
    allowed = allowed_chat_ids if allowed_chat_ids is not None else frozenset({str(configured_chat_id)})
    if callback_chat_id not in allowed:
        if callback_id:
            client.answer_callback_query(callback_id, text="Действие недоступно для этого чата")
        return
    configured_chat_id = callback_chat_id

    if callback_data.startswith("ao:"):
        sender = callback.get("from", {})
        if not isinstance(sender, dict) or str(sender.get("id", "")) not in allowed or not callback_id:
            if callback_id:
                client.answer_callback_query(callback_id, text="Outcome tracking is unavailable for this sender")
            return
        from app.telegram.application_outcomes import handle_outcome_callback

        try:
            handle_outcome_callback(data=callback_data, callback_id=callback_id, chat_id=callback_chat_id,
                message_id=int(message.get("message_id", 0)), storage=storage, client=client)
        except (ValueError, KeyError, sqlite3.Error, TelegramRequestError) as exc:
            client.answer_callback_query(callback_id, text=str(exc) if isinstance(exc, ValueError) else "Outcome update unavailable")
        return

    if callback_data.startswith(REVIEW_DONE_CALLBACK_PREFIX):
        _handle_review_done_callback(
            client=client,
            callback_id=callback_id,
            callback_data=callback_data,
            chat_id=callback_chat_id,
            message_id=int(message.get("message_id", 0)),
            message_text=str(message.get("text", "") or ""),
        )
        return

    try:
        action, source, external_id, action_token = parse_callback_data(callback_data)
    except ValueError:
        if callback_id:
            client.answer_callback_query(callback_id, text="Некорректное действие")
        return

    if action == "outcome":
        sender = callback.get("from", {})
        if not isinstance(sender, dict) or str(sender.get("id", "")) not in allowed or not callback_id:
            if callback_id:
                client.answer_callback_query(callback_id, text="Outcome tracking is unavailable for this sender")
            return
        from app.telegram.application_outcomes import open_outcome_menu

        try:
            open_outcome_menu(source=source, external_id=external_id, chat_id=callback_chat_id,
                message_id=int(message.get("message_id", 0)), storage=storage, client=client)
            client.answer_callback_query(callback_id, text="Application outcomes")
        except (ValueError, KeyError, sqlite3.Error, TelegramRequestError) as exc:
            client.answer_callback_query(callback_id, text=str(exc) if isinstance(exc, ValueError) else "Outcome menu unavailable")
        return

    if action == "cl":
        sender = callback.get("from", {})
        if not isinstance(sender, dict) or str(sender.get("id", "")) not in allowed:
            if callback_id:
                client.answer_callback_query(callback_id, text="Сопроводительное письмо недоступно для этого пользователя")
            return
        _cover_letter_handler(client=client, storage=storage, analysis_cache=application_prepare_cache).handle_callback(
            op=action_token, source=source, external_id=external_id, chat_id=callback_chat_id,
            message_id=int(message.get("message_id", 0)), callback_id=callback_id)
        return

    if action in {"getcv", "cvmenu"}:
        sender = callback.get("from", {})
        if not isinstance(sender, dict) or str(sender.get("id", "")) not in allowed:
            if callback_id:
                client.answer_callback_query(callback_id, text="Получение резюме недоступно для этого пользователя")
            return
        cache = application_prepare_cache
        if cache is None and source.startswith("target_company:"):
            cache = TargetCompanyAnalysisCache(DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH)
            cache.load()  # read only; never refresh or save on retrieval
        handle_resume_retrieval(action=action, token=action_token, source=source, external_id=external_id,
            chat_id=callback_chat_id, message_id=int(message.get("message_id", 0)), callback_id=callback_id,
            client=client, storage=storage, profiles_path=Settings().resume_profiles_path, analysis_cache=cache,
            preferred_language=getattr(Settings(), "candidate_preferred_language", "en") or "en")
        return

    if action == SALARY_ACTION:
        sender = callback.get("from", {})
        if not isinstance(sender, dict) or str(sender.get("id", "")) not in allowed:
            if callback_id:
                client.answer_callback_query(callback_id, text="Оценка зарплаты недоступна для этого пользователя")
            return
        _send_salary_estimate(client=client, storage=storage, source=source, external_id=external_id,
                              chat_id=callback_chat_id, message_id=int(message.get("message_id", 0)),
                              callback_id=callback_id, analysis_cache=application_prepare_cache,
                              op=action_token, user_id=str(sender.get("id", "")))
        return

    if (source in {"habr", "uzum", HH_SOURCE} or source.startswith("target_company:workable:")) and action not in {"applied", "skip", "undo"}:
        if callback_id:
            label = ("Habr" if source == "habr" else "Uzum" if source == "uzum" else "HH" if source == HH_SOURCE
                     else "Datacom")
            client.answer_callback_query(callback_id, text="Для " + label + " доступен только ручной отклик")
        return

    message_id = int(message.get("message_id", 0))
    title, company, url = run_db(  # type: ignore[assignment]
        lambda: _resolve_card_context(
            storage=storage,
            message=message,
            source=source,
            external_id=external_id,
        )
    )

    get_delivery = getattr(storage, "get_delivery", None)
    current = run_db(lambda: get_delivery(source, external_id)) if callable(get_delivery) else None
    current_status = current.status if current is not None else None
    window_seconds = undo_window_seconds
    if window_seconds is None:
        try:
            window_seconds = int(Settings().undo_window_seconds)
        except Exception:  # noqa: BLE001
            window_seconds = 600

    answered = False
    answer_at: float | None = None
    answer_state = "no"
    should_reconcile = False

    if timing_logger is not None:
        timing_logger(f"Callback received {callback_data}")

    def answer_once(text: str | None) -> None:
        nonlocal answered, answer_at, answer_state
        if answered or not callback_id:
            return
        try:
            client.answer_callback_query(callback_id, text=text)
            answered = True
            answer_at = time.monotonic()
            answer_state = "yes"
        except TelegramRequestError as exc:
            if _is_non_retryable_callback_ack_error(exc):
                answered = True
                answer_at = time.monotonic()
                answer_state = "expired"
                if timing_logger is not None:
                    timing_logger(f"Callback acknowledgement expired {source}:{external_id}; update consumed")
                return
            raise

    try:
        should_reconcile = True
        if action == "skip":
            _handle_terminal_action(
                action="SKIPPED",
                new_status=STATUS_SKIPPED,
                current=current,
                current_status=current_status,
                source=source,
                external_id=external_id,
                storage=storage,
                client=client,
                configured_chat_id=configured_chat_id,
                message_id=message_id,
                url=url,
                title=title,
                company=company,
                window_seconds=window_seconds,
                answer_once=answer_once,
                timing_logger=timing_logger,
                already_text="Вакансия уже пропущена",
                success_text="Вакансия пропущена",
                db_timer=run_db,
                cleanup_scheduler=cleanup_scheduler,
                cleanup_timer=run_cleanup,
            )
        elif action == "applied":
            _handle_terminal_action(
                action="APPLIED",
                new_status=STATUS_APPLIED,
                current=current,
                current_status=current_status,
                source=source,
                external_id=external_id,
                storage=storage,
                client=client,
                configured_chat_id=configured_chat_id,
                message_id=message_id,
                url=url,
                title=title,
                company=company,
                window_seconds=window_seconds,
                answer_once=answer_once,
                timing_logger=timing_logger,
                already_text="Отклик уже отмечен",
                success_text="Отклик отмечен как отправленный",
                db_timer=run_db,
                cleanup_scheduler=cleanup_scheduler,
                cleanup_timer=run_cleanup,
            )
        elif action == "undo":
            _handle_undo_action(
                source=source,
                external_id=external_id,
                action_token=action_token or "",
                current=current,
                storage=storage,
                client=client,
                configured_chat_id=configured_chat_id,
                message_id=message_id,
                url=url,
                title=title,
                company=company,
                window_seconds=window_seconds,
                answer_once=answer_once,
                timing_logger=timing_logger,
            )
        elif action == "prepare":
            if current_status in {STATUS_APPLIED, STATUS_SKIPPED}:
                answer_once("Вакансия уже закрыта")
            elif current_status in {STATUS_PREPARE_REQUESTED, STATUS_PREPARING}:
                answer_once("Уже в обработке")
            elif current_status == STATUS_PREPARED:
                answer_once("Отклик уже готов")
            else:
                storage.update_delivery_and_history(
                    source=source,
                    external_id=external_id,
                    chat_id=configured_chat_id,
                    delivery_status=STATUS_PREPARE_REQUESTED,
                    history_status=STATUS_PREPARE_REQUESTED,
                    timestamp_field=None,
                )
                answer_once("Добавлено в очередь на подготовку отклика")
                _enqueue_prepare_priority(
                    storage=storage,
                    source=source,
                    external_id=external_id,
                    enqueue_reason="callback_prepare",
                    timing_logger=timing_logger,
                )
        elif action == APPLICATION_PREPARE_ACTION:
            _dispatch_target_company_application_prepare(
                source=source,
                external_id=external_id,
                client=client,
                storage=storage,
                chat_id=configured_chat_id,
                message_id=message_id,
                answer_once=answer_once,
                prepare_service=application_prepare_service,
                analysis_cache=application_prepare_cache,
                sync=application_prepare_sync,
                vacancy_url=url,
                tracking_request_id=callback_id,
            )
        elif action == "copy":
            get_preparation = getattr(storage, "get_preparation", None)
            prep = get_preparation(source, external_id) if callable(get_preparation) else None
            if prep is None or prep.status != STATUS_PREPARED or not prep.cover_letter:
                answer_once("Отклик еще не готов")
            else:
                existing_cover_id = getattr(prep, "cover_letter_message_id", None)
                if not (isinstance(existing_cover_id, int) and existing_cover_id > 0):
                    sent_ref = client.send_text_message(
                        prep.cover_letter,
                        chat_id=configured_chat_id,
                        reply_to_message_id=message_id if message_id > 0 else None,
                    )
                    set_aux = getattr(storage, "set_preparation_aux_message_id", None)
                    if callable(set_aux):
                        set_aux(
                            source=source,
                            external_id=external_id,
                            cover_letter_message_id=sent_ref.message_id,
                        )
                txt_path = _resolve_cover_letter_artifact_path(
                    prep_path=getattr(prep, "cover_letter_txt_path", None),
                    source=source,
                    external_id=external_id,
                    artifacts_dir=artifacts_dir,
                    filename="cover_letter.txt",
                )
                existing_txt_id = getattr(prep, "cover_letter_txt_message_id", None)
                if txt_path is not None and not (isinstance(existing_txt_id, int) and existing_txt_id > 0):
                    sent_txt = client.send_document(
                        file_path=str(txt_path),
                        caption=_build_cover_letter_caption(kind="TXT", title=title, company=company),
                        content_type="text/plain",
                        chat_id=configured_chat_id,
                        reply_to_message_id=message_id if message_id > 0 else None,
                    )
                    set_aux = getattr(storage, "set_preparation_aux_message_id", None)
                    if callable(set_aux):
                        set_aux(
                            source=source,
                            external_id=external_id,
                            cover_letter_txt_message_id=sent_txt.message_id,
                        )
                pdf_path_raw = getattr(prep, "cover_letter_pdf_path", None)
                existing_pdf_id = getattr(prep, "cover_letter_pdf_message_id", None)
                pdf_path = _resolve_cover_letter_artifact_path(
                    prep_path=pdf_path_raw,
                    source=source,
                    external_id=external_id,
                    artifacts_dir=artifacts_dir,
                    filename="cover_letter.pdf",
                )
                if pdf_path is not None and not (isinstance(existing_pdf_id, int) and existing_pdf_id > 0):
                    sent_doc = client.send_document(
                        file_path=str(pdf_path),
                        caption=_build_cover_letter_caption(kind="PDF", title=title, company=company),
                        content_type="application/pdf",
                        chat_id=configured_chat_id,
                        reply_to_message_id=message_id if message_id > 0 else None,
                    )
                    set_aux = getattr(storage, "set_preparation_aux_message_id", None)
                    if callable(set_aux):
                        set_aux(
                            source=source,
                            external_id=external_id,
                            cover_letter_pdf_message_id=sent_doc.message_id,
                        )
                answer_once("Cover letter sent")
        else:  # action == "resume"
            get_preparation = getattr(storage, "get_preparation", None)
            prep = get_preparation(source, external_id) if callable(get_preparation) else None
            if prep is None or prep.status != STATUS_PREPARED or not prep.resume_name:
                answer_once("Resume PDF not found.")
            else:
                existing_resume_id = getattr(prep, "resume_message_id", None)
                if isinstance(existing_resume_id, int) and existing_resume_id > 0:
                    answer_once("Resume already sent below this vacancy.")
                else:
                    cache = resume_cache_service
                    if cache is None:
                        if resumes_dir is None:
                            answer_once("Resume PDF not found.")
                        else:
                            # No cache service was injected (e.g. the
                            # standalone poll-telegram-actions command) --
                            # load the same configured resume_profiles.yaml
                            # the main pipeline uses, never a resumes_dir-only
                            # resolution that skips configured/validated
                            # variant paths.
                            configured_profiles = _load_configured_resume_profiles(Settings())
                            cache = ResumeCacheService(
                                resumes_dir=resumes_dir,
                                storage=storage,
                                telegram_client=client,
                                resume_paths={
                                    profile.id: profile.pdf for profile in configured_profiles.profiles
                                },
                            )
                    if cache is not None:
                        resume_result = cache.get_or_upload(
                            resume_name=prep.resume_name,
                            chat_id=configured_chat_id,
                            upload_if_missing=False,
                        )
                        if resume_result.missing:
                            answer_once(getattr(resume_result, "warning", None) or "Resume PDF not found.")
                        else:
                            caption = _build_resume_caption(
                                resume_name=prep.resume_name,
                                title=title,
                                company=company,
                            )
                            sent_doc = None
                            if resume_result.telegram_file_id:
                                try:
                                    sent_doc = client.send_document_by_file_id(
                                        chat_id=configured_chat_id,
                                        file_id=resume_result.telegram_file_id,
                                        caption=caption,
                                        reply_to_message_id=message_id if message_id > 0 else None,
                                    )
                                except TelegramRequestError:
                                    sent_doc = None
                            if sent_doc is None:
                                # `resume_result.missing` is already False here,
                                # which means `get_or_upload` just validated this
                                # path as a real, usable PDF -- no separate
                                # is_file()-only recheck.
                                if resume_result.resume_path is None:
                                    answer_once("Resume PDF not found.")
                                else:
                                    resume_path = Path(resume_result.resume_path)
                                    sent_doc = client.send_document(
                                        file_path=str(resume_path),
                                        caption=caption,
                                        chat_id=configured_chat_id,
                                        reply_to_message_id=message_id if message_id > 0 else None,
                                    )
                                    stat = resume_path.stat()
                                    save_cache = getattr(storage, "save_resume_cache", None)
                                    if callable(save_cache):
                                        save_cache(
                                            # `resume_result.resume_name` is the
                                            # canonical variant id the service
                                            # keys its own cache lookups by --
                                            # falls back to the raw requested
                                            # name only for cache-service test
                                            # doubles that omit the attribute.
                                            resume_name=getattr(resume_result, "resume_name", prep.resume_name),
                                            file_path=str(resume_path),
                                            file_mtime_ns=int(stat.st_mtime_ns),
                                            file_size=int(stat.st_size),
                                            telegram_file_id=sent_doc.file_id,
                                            telegram_file_unique_id=sent_doc.file_unique_id,
                                        )
                            if sent_doc is not None:
                                set_aux = getattr(storage, "set_preparation_aux_message_id", None)
                                if callable(set_aux):
                                    set_aux(
                                        source=source,
                                        external_id=external_id,
                                        resume_message_id=sent_doc.message_id,
                                    )
                                answer_once("Resume sent")
    except (ValueError, KeyError, TelegramRequestError, OSError):
        if not answered:
            answer_once("Не удалось обновить статус")
    finally:
        if should_reconcile:
            reconcile_started_at = time.monotonic()
            try:
                _reconcile_vacancy_message(
                    storage=storage,
                    client=client,
                    source=source,
                    external_id=external_id,
                    chat_id=configured_chat_id,
                    message_id=message_id if message_id > 0 else None,
                    title=title,
                    company=company,
                    url=url,
                    undo_window_seconds=window_seconds,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Reconcile after callback failed vacancy=%s:%s error=%s",
                    source,
                    external_id,
                    exc,
                )
            ui_update_ms += (time.monotonic() - reconcile_started_at) * 1000
        if timing_logger is not None:
            finished_at = time.monotonic()
            started_at = received_at if received_at is not None else handler_started_at
            dispatch_delay_ms = int((handler_started_at - started_at) * 1000)
            ack_ms = int((answer_at - handler_started_at) * 1000) if answer_at is not None else -1
            timing_logger(
                f"Callback {action}:{source}:{external_id} "
                f"thread={threading.current_thread().name} "
                f"callback_dispatch_delay_ms={dispatch_delay_ms} "
                f"callback_processing_ms={int((finished_at - handler_started_at) * 1000)} "
                f"database_ms={int(database_ms)} "
                f"ui_update_ms={int(ui_update_ms)} "
                f"cleanup_queue_ms={int(cleanup_queue_ms)} "
                f"ack_ms={ack_ms} "
                f"total_ms={int((finished_at - started_at) * 1000)} "
                f"answered={answer_state}"
            )


def _handle_terminal_action(
    *,
    action: str,
    new_status: str,
    current,
    current_status: str | None,
    source: str,
    external_id: str,
    storage: TelegramDeliveryStorage,
    client: TelegramClient,
    configured_chat_id: str,
    message_id: int,
    url: str | None,
    title: str,
    company: str | None,
    window_seconds: int,
    answer_once: Callable[[str | None], None],
    timing_logger: Callable[[str], None] | None,
    already_text: str,
    success_text: str,
    db_timer: Callable[[Callable[[], object]], object] | None = None,
    cleanup_scheduler: "_CleanupScheduler | None" = None,
    cleanup_timer: Callable[[Callable[[], object]], object] | None = None,
) -> None:
    run_db = db_timer if db_timer is not None else (lambda operation: operation())
    run_cleanup = cleanup_timer if cleanup_timer is not None else (lambda operation: operation())
    logger.info("Callback %s received vacancy=%s:%s", action.lower(), source, external_id)
    if current_status == new_status:
        answer_once(already_text)
        return
    # Reject only when storage can look up deliveries and the vacancy is missing.
    # Legacy/mock storages without get_delivery keep the old Applied/Skip path.
    if current is None and callable(getattr(storage, "get_delivery", None)):
        answer_once("Вакансия не найдена")
        logger.info("Action rejected vacancy=%s:%s reason=unknown_vacancy", source, external_id)
        return

    previous_status = current_status if current_status is not None else STATUS_SENT
    # Ack Telegram early so the client spinner clears before DB/network work.
    answer_once(success_text)
    apply_fn = getattr(storage, "apply_terminal_action", None)
    if callable(apply_fn):
        try:
            action_id = run_db(
                lambda: apply_fn(
                    source=source,
                    external_id=external_id,
                    chat_id=configured_chat_id,
                    new_status=new_status,
                    previous_status=previous_status,
                    action=action,
                )
            )
        except KeyError:
            logger.info("Action rejected vacancy=%s:%s reason=unknown_vacancy", source, external_id)
            return
    else:
        run_db(
            lambda: storage.update_delivery_and_history(
                source=source,
                external_id=external_id,
                chat_id=configured_chat_id,
                delivery_status=new_status,
                history_status=new_status,
                timestamp_field="applied_at" if new_status == STATUS_APPLIED else "skipped_at",
            )
        )
        action_id = None

    logger.info(
        "Action transition vacancy=%s:%s from=%s to=%s action_id=%s",
        source,
        external_id,
        previous_status,
        new_status,
        action_id or "n/a",
    )
    if action_id:
        logger.info(
            "Undo available vacancy=%s:%s expires_in=%ss",
            source,
            external_id,
            window_seconds,
        )
    if cleanup_scheduler is not None:
        queued = run_cleanup(
            lambda: cleanup_scheduler.enqueue(
                source=source,
                external_id=external_id,
                chat_id=configured_chat_id,
            )
        )
        if timing_logger is not None:
            timing_logger(
                f"Cleanup QUEUED {source}:{external_id} "
                f"thread={threading.current_thread().name} "
                f"accepted={'yes' if queued else 'already-tracked'}"
            )
    else:
        # poll-telegram-actions has no worker thread, so cleanup stays inline there.
        _cleanup_aux_messages(
            storage=storage,
            client=client,
            source=source,
            external_id=external_id,
            chat_id=configured_chat_id,
            log=timing_logger,
        )
    _ = message_id, url, title, company


def _handle_undo_action(
    *,
    source: str,
    external_id: str,
    action_token: str,
    current,
    storage: TelegramDeliveryStorage,
    client: TelegramClient,
    configured_chat_id: str,
    message_id: int,
    url: str | None,
    title: str,
    company: str | None,
    window_seconds: int,
    answer_once: Callable[[str | None], None],
    timing_logger: Callable[[str], None] | None,
) -> None:
    logger.info(
        "Callback undo received vacancy=%s:%s action_id=%s",
        source,
        external_id,
        action_token,
    )
    if current is None:
        answer_once("Вакансия не найдена")
        logger.info("Undo rejected vacancy=%s:%s reason=unknown_vacancy", source, external_id)
        return

    previous_status = getattr(current, "previous_status", None)
    last_action_id = getattr(current, "last_action_id", None)
    if not previous_status or not last_action_id:
        answer_once("Action has already been undone.")
        logger.info("Undo rejected vacancy=%s:%s reason=already_undone", source, external_id)
        return

    if last_action_id != action_token:
        answer_once("This action is no longer current.")
        logger.info("Undo rejected vacancy=%s:%s reason=stale_action", source, external_id)
        return

    action_at = _parse_action_timestamp(getattr(current, "last_action_at", None))
    if action_at is None:
        answer_once("Undo period has expired.")
        logger.info("Undo rejected vacancy=%s:%s reason=expired", source, external_id)
        _clear_expired_undo_metadata(
            storage,
            source,
            external_id,
            configured_chat_id,
            expected_action_id=action_token or None,
        )
        return
    age_seconds = (datetime.now(timezone.utc) - action_at).total_seconds()
    if age_seconds > float(window_seconds):
        answer_once("Undo period has expired.")
        logger.info("Undo rejected vacancy=%s:%s reason=expired", source, external_id)
        _clear_expired_undo_metadata(
            storage,
            source,
            external_id,
            configured_chat_id,
            expected_action_id=action_token or None,
        )
        return

    undo_fn = getattr(storage, "undo_terminal_action", None)
    if not callable(undo_fn):
        answer_once("Undo is unavailable.")
        return
    result_code, restored_status = undo_fn(
        source=source,
        external_id=external_id,
        chat_id=configured_chat_id,
        expected_action_id=action_token,
    )
    if result_code == "already_undone":
        answer_once("Action has already been undone.")
        logger.info("Undo rejected vacancy=%s:%s reason=already_undone", source, external_id)
        return
    if result_code == "stale_action":
        answer_once("This action is no longer current.")
        logger.info("Undo rejected vacancy=%s:%s reason=stale_action", source, external_id)
        return
    if result_code == "no_previous_status":
        answer_once("Undo is unavailable.")
        logger.info("Undo rejected vacancy=%s:%s reason=no_previous_status", source, external_id)
        return
    if result_code != "ok" or not restored_status:
        answer_once("Вакансия не найдена")
        logger.info("Undo rejected vacancy=%s:%s reason=%s", source, external_id, result_code)
        return

    logger.info(
        "Undo transition vacancy=%s:%s from=%s to=%s",
        source,
        external_id,
        current.status,
        restored_status,
    )
    answer_once("Action undone")
    _ = message_id, url, title, company, client, timing_logger


def _reconcile_vacancy_message(
    *,
    storage: TelegramDeliveryStorage,
    client: TelegramClient,
    source: str,
    external_id: str,
    chat_id: str,
    message_id: int | None = None,
    title: str | None = None,
    company: str | None = None,
    url: str | None = None,
    undo_window_seconds: int = 600,
    markup_only: bool = False,
) -> None:
    """Rebuild Telegram vacancy UI strictly from current DB state."""
    get_delivery = getattr(storage, "get_delivery", None)
    if not callable(get_delivery):
        return
    delivery = get_delivery(source, external_id)
    if delivery is None:
        return
    resolved_chat_id = str(getattr(delivery, "chat_id", None) or chat_id)
    resolved_message_id = int(message_id) if message_id and int(message_id) > 0 else int(delivery.message_id)
    if resolved_message_id <= 0:
        return

    hist_title, hist_company, hist_url = _resolve_card_context(
        storage=storage,
        message={"text": "", "reply_markup": {}},
        source=source,
        external_id=external_id,
    )
    resolved_title = (title or hist_title or "Vacancy").strip() or "Vacancy"
    resolved_company = company if company is not None else hist_company
    resolved_url = url or hist_url
    if not resolved_url:
        return

    status = str(delivery.status)
    text, buttons = _ui_for_delivery_status(
        storage=storage,
        delivery=delivery,
        status=status,
        source=source,
        external_id=external_id,
        title=resolved_title,
        company=resolved_company,
        url=resolved_url,
        undo_window_seconds=undo_window_seconds,
    )

    try:
        if markup_only and status in {STATUS_APPLIED, STATUS_SKIPPED}:
            client.edit_message_reply_markup(
                chat_id=resolved_chat_id,
                message_id=resolved_message_id,
                buttons=buttons,
            )
        else:
            client.edit_message_text(
                chat_id=resolved_chat_id,
                message_id=resolved_message_id,
                text=text,
                buttons=buttons,
            )
    except TelegramMessageNotModifiedError:
        _ = None
    except TelegramRequestError as exc:
        logger.warning(
            "Reconcile failed vacancy=%s:%s status=%s message_id=%s error=%s",
            source,
            external_id,
            status,
            resolved_message_id,
            exc,
        )


def _ui_for_delivery_status(
    *,
    storage: TelegramDeliveryStorage,
    delivery,
    status: str,
    source: str,
    external_id: str,
    title: str,
    company: str | None,
    url: str,
    undo_window_seconds: int,
) -> tuple[str, list]:
    if status in {STATUS_PREPARE_REQUESTED, STATUS_PREPARING}:
        return build_loading_text(title=title, company=company), build_loading_buttons(url)
    if status == STATUS_PREPARED:
        prep = storage.get_preparation(source, external_id) if hasattr(storage, "get_preparation") else None
        resume_name = getattr(prep, "resume_name", None) or "java"
        return (
            build_ready_text(title=title, company=company, recommended_resume=resume_name),
            build_prepared_application_buttons(source, external_id, url),
        )
    if status == STATUS_PREPARATION_FAILED:
        return (
            format_preparation_failed_html(title=title, company=company),
            build_prepare_failed_buttons(source, external_id, url),
        )
    if status in {STATUS_APPLIED, STATUS_SKIPPED}:
        action_id = None
        if _undo_still_available(delivery, undo_window_seconds):
            action_id = getattr(delivery, "last_action_id", None)
        return (
            format_archived_vacancy_html(applied=(status == STATUS_APPLIED), title=title, company=company),
            build_archived_buttons(
                url,
                source=source,
                external_id=external_id,
                action_id=action_id,
                outcome_available=(status == STATUS_APPLIED),
            ),
        )
    return _rebuild_sent_card(
        storage=storage,
        source=source,
        external_id=external_id,
        title=title,
        company=company,
        url=url,
    )


def _clear_expired_undo_metadata(
    storage: TelegramDeliveryStorage,
    source: str,
    external_id: str,
    chat_id: str,
    *,
    expected_action_id: str | None = None,
) -> None:
    clear_fn = getattr(storage, "clear_undo_metadata", None)
    if callable(clear_fn):
        clear_fn(
            source=source,
            external_id=external_id,
            chat_id=chat_id,
            expected_action_id=expected_action_id,
        )


def _undo_still_available(delivery, window_seconds: int) -> bool:
    action_id = getattr(delivery, "last_action_id", None)
    if not action_id:
        return False
    if getattr(delivery, "status", None) not in {STATUS_APPLIED, STATUS_SKIPPED}:
        return False
    action_at = _parse_action_timestamp(getattr(delivery, "last_action_at", None))
    if action_at is None:
        return False
    return (datetime.now(timezone.utc) - action_at).total_seconds() <= float(window_seconds)


def _rebuild_sent_card(
    *,
    storage: TelegramDeliveryStorage,
    source: str,
    external_id: str,
    title: str,
    company: str | None,
    url: str,
) -> tuple[str, list]:
    cached = None
    get_cache = getattr(storage, "get_prepare_cache", None)
    if callable(get_cache):
        cached = get_cache(source, external_id)
    if cached and cached.get("evaluation_json"):
        try:
            evaluation = _resolved_resume_evaluation(VacancyEvaluation.model_validate_json(str(cached["evaluation_json"])))
            warnings, info_items = card_display_sections(evaluation)
            info_items = wise_application_display_info(source, info_items)
            card = TelegramVacancyCard(
                source=map_source_to_code(source),
                external_id=external_id,
                decision=evaluation.decision.value,
                title=str(cached.get("title") or title),
                company=cached.get("company") if cached.get("company") is not None else company,
                location=cached.get("location"),
                url=str(cached.get("url") or url),
                match_percentage=evaluation.match_percentage,
                gaps=evaluation.gaps,
                nuances=evaluation.nuances,
                warnings=warnings,
                info_items=info_items,
                recommended_resume=evaluation.resume_variant or evaluation.recommended_resume.value,
                content_completeness=str(cached.get("content_completeness") or "PARTIAL"),
                decision_reason=evaluation.decision_reason,
                employment_route="CHECK_MANUALLY" if source in {"habr", "uzum", HH_SOURCE} else None,
            )
            return format_telegram_card_html(card), build_action_buttons(source, external_id, url)
        except Exception:  # noqa: BLE001
            _ = None
    lines = [f"<b>{html.escape(title, quote=True)}</b>"]
    if company:
        lines.append(html.escape(company, quote=True))
    return "\n".join(lines), build_action_buttons(source, external_id, url)


def _parse_action_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _build_resume_caption(*, resume_name: str, title: str, company: str | None) -> str:
    company_part = company or "n/a"
    return f"Resume · {resume_name.replace('-', ' ').title()}\n{title} · {company_part}"


def _build_cover_letter_caption(*, kind: str, title: str, company: str | None) -> str:
    company_part = company or "n/a"
    return f"Cover Letter {kind}\n{title} · {company_part}"


def _resolve_cover_letter_artifact_path(
    *,
    prep_path: str | None,
    source: str,
    external_id: str,
    artifacts_dir: Path,
    filename: str,
) -> Path | None:
    if prep_path:
        candidate = Path(prep_path)
        if candidate.is_file():
            return candidate
    txt_path, pdf_path = resolve_cover_letter_artifact_paths(
        base_dir=artifacts_dir,
        source=source,
        external_id=external_id,
    )
    fallback = txt_path if filename == "cover_letter.txt" else pdf_path
    if fallback.is_file():
        return fallback
    return None


# Artifact messages created by the Prepare workflow, in deletion order.
_CLEANUP_MESSAGE_KINDS: tuple[tuple[str, str], ...] = (
    ("resume", "resume_message_id"),
    ("cover", "cover_letter_message_id"),
    ("txt", "cover_letter_txt_message_id"),
    ("pdf", "cover_letter_pdf_message_id"),
)

# Telegram answers that prove the message can never be deleted again. Retrying
# them would loop forever, so they count as cleanup being done.
_CLEANUP_PERMANENT_MARKERS = (
    "message to delete not found",
    "message can't be deleted",
    "message identifier is not specified",
    "message_id_invalid",
)


def _classify_delete_failure(exc: Exception) -> str:
    if not isinstance(exc, TelegramRequestError):
        return "failure"
    haystack = f"{getattr(exc, 'description', '') or ''} {exc}".lower()
    if any(marker in haystack for marker in _CLEANUP_PERMANENT_MARKERS):
        return "permanent success"
    return "retry"


def _clear_aux_message_id(
    *,
    storage: TelegramDeliveryStorage,
    source: str,
    external_id: str,
    kind: str,
) -> None:
    clear_one = getattr(storage, "clear_preparation_aux_message_id", None)
    if callable(clear_one):
        clear_one(source=source, external_id=external_id, kind=kind)


def _cleanup_aux_messages(
    *,
    storage: TelegramDeliveryStorage,
    client: TelegramClient,
    source: str,
    external_id: str,
    chat_id: str,
    attempt: int = 1,
    log: Callable[[str], None] | None = None,
) -> bool:
    """Delete leftover artifact messages. Returns True when nothing is left to do.

    A message id is cleared only once Telegram confirms the message is gone, so an
    interrupted run simply repeats the delete on the next attempt.
    """
    thread = threading.current_thread().name
    started_at = time.monotonic()
    if log is not None:
        log(f"Cleanup START {source}:{external_id} attempt={attempt} thread={thread}")

    get_preparation = getattr(storage, "get_preparation", None)
    prep = get_preparation(source, external_id) if callable(get_preparation) else None
    if prep is None:
        if log is not None:
            log(
                f"Cleanup FINISH {source}:{external_id} attempt={attempt} thread={thread} "
                f"pending=0 cleanup_execution_ms={int((time.monotonic() - started_at) * 1000)}"
            )
        return True

    pending = 0
    deleted = 0
    for kind, attribute in _CLEANUP_MESSAGE_KINDS:
        message_id = getattr(prep, attribute, None)
        if not isinstance(message_id, int) or message_id <= 0:
            continue
        delete_started_at = time.monotonic()
        try:
            client.delete_message(chat_id=chat_id, message_id=message_id)
            result = "success"
        except Exception as exc:  # noqa: BLE001
            result = _classify_delete_failure(exc)
            if result == "retry":
                logger.warning(
                    "Auxiliary Telegram message cleanup failed for %s:%s kind=%s: %s",
                    source,
                    external_id,
                    kind,
                    exc,
                )
            elif result == "failure":
                logger.exception(
                    "Auxiliary Telegram message cleanup crashed for %s:%s kind=%s",
                    source,
                    external_id,
                    kind,
                )
        delete_ms = int((time.monotonic() - delete_started_at) * 1000)
        if result in {"success", "permanent success"}:
            _clear_aux_message_id(storage=storage, source=source, external_id=external_id, kind=kind)
            deleted += 1
        else:
            pending += 1
        if log is not None:
            log(
                f"Cleanup delete {kind} {source}:{external_id} thread={thread} "
                f"message_id={message_id} attempt={attempt} result={result} "
                f"cleanup_execution_ms={delete_ms}"
            )

    # Legacy storages without per-kind clearing only get the bulk reset, and only
    # when every message was confirmed gone.
    if pending == 0 and deleted > 0 and not callable(getattr(storage, "clear_preparation_aux_message_id", None)):
        clear_all = getattr(storage, "clear_preparation_aux_message_ids", None)
        if callable(clear_all):
            clear_all(source=source, external_id=external_id)

    if log is not None:
        log(
            f"Cleanup FINISH {source}:{external_id} attempt={attempt} thread={thread} "
            f"deleted={deleted} pending={pending} "
            f"cleanup_execution_ms={int((time.monotonic() - started_at) * 1000)}"
        )
    return pending == 0


def _cover_letter_candidate_name() -> str | None:
    """CANDIDATE_NAME, else first and last name from the private local candidate profile; never invented."""
    configured = str(getattr(Settings(), "candidate_name", "") or "").strip()
    if configured:
        return configured
    import yaml

    try:
        from app.application.candidate_profile_loader import DEFAULT_LOCAL_PROFILE_PATH

        data = yaml.safe_load(Path(DEFAULT_LOCAL_PROFILE_PATH).read_text(encoding="utf-8")) or {}
        identity = data.get("identity") if isinstance(data, dict) else None
        if not isinstance(identity, dict):
            return None
        parts = [str(identity.get(key) or "").strip() for key in ("first_name", "last_name")]
        return " ".join(part for part in parts if part) or None
    except (OSError, ValueError, yaml.YAMLError):  # name is optional in exported letters
        return None


def _cover_letter_handler(*, client, storage, analysis_cache=None, run=None, schedule=None) -> CoverLetterHandler:
    kwargs = {"run": run} if run is not None else {}
    if schedule is not None:
        kwargs["schedule"] = schedule
    settings = Settings()
    return CoverLetterHandler(
        client=client, storage=storage, profiles_path=settings.resume_profiles_path,
        load_vacancy=lambda source, external_id: _load_cover_letter_vacancy(
            storage, source, external_id, analysis_cache=analysis_cache),
        generate=_generate_standalone_cover_letter, candidate_name=_cover_letter_candidate_name,
        pdf_font_path=getattr(settings, "cover_letter_pdf_font_path", None), **kwargs)


def _process_text_reply(message: dict, *, client, storage, allowed_chat_ids: frozenset[str],
                        analysis_cache=None) -> None:
    """A reply to our description prompt starts input; follow-up parts of a split paste are appended."""
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    sender = message.get("from") if isinstance(message.get("from"), dict) else {}
    replied = message.get("reply_to_message") if isinstance(message.get("reply_to_message"), dict) else None
    chat_id = str(chat.get("id", ""))
    if chat_id not in allowed_chat_ids or str(sender.get("id", "")) not in allowed_chat_ids:
        return
    text = message.get("text")
    if not isinstance(text, str):
        return
    handler = _cover_letter_handler(client=client, storage=storage, analysis_cache=analysis_cache)
    message_id = int(message.get("message_id", 0))
    user_id = str(sender.get("id", ""))
    salary = _salary_input_handler(client=client, storage=storage, analysis_cache=analysis_cache)
    if replied is not None:
        # A reply belongs only to the input whose prompt it answers; replies to cards are never input.
        reply_to = int(replied.get("message_id", 0))
        if not salary.handle_reply(chat_id=chat_id, reply_to_message_id=reply_to, message_id=message_id, text=text,
                                   user_id=user_id):
            handler.handle_reply(chat_id=chat_id, reply_to_message_id=reply_to, message_id=message_id, text=text,
                                 user_id=user_id)
        return
    # Plain text goes to the most recently prompted open input (Salary or Cover letter), never to both.
    try:
        cover = json.loads(storage.get_state(f"cover_letter_collect:{chat_id}") or "null") or {}
    except ValueError:
        cover = {}
    cover_activity = float(cover.get("updated") or 0) if cover.get("status", "collecting") in {"awaiting", "collecting"} else 0.0
    inputs = [(salary.activity(chat_id), salary), (cover_activity, handler)]
    for _, target in sorted(inputs, key=lambda item: item[0], reverse=True):
        if target.handle_text(chat_id=chat_id, message_id=message_id, text=text, user_id=user_id):
            return


_ANALYSIS_DESCRIPTION = re.compile(r"(?ms)^Description:\n(.*?)(?=^(?:Alert query|Source URL|Content completeness):|\Z)")


def _load_cover_letter_vacancy(storage, source: str, external_id: str, *, analysis_cache=None) -> CoverLetterVacancy | None:
    """Stored vacancy data only: prepare cache, delivery history, Target Company analysis cache. No fetching."""
    record = storage.get_prepare_cache(source, external_id) or {}
    evaluation = None
    if record.get("evaluation_json"):
        try:
            evaluation = VacancyEvaluation.model_validate_json(record["evaluation_json"])
        except ValueError:
            evaluation = None
    if evaluation is None and source.startswith("target_company:"):
        cache = analysis_cache
        if cache is None:
            cache = TargetCompanyAnalysisCache(DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH)
            cache.load()  # read only
        cached = cache.get_by_identity(source, external_id)
        evaluation = cached.evaluation if cached else None
    title, company, location = record.get("title"), record.get("company"), record.get("location")
    if not title:
        title, company, _url = storage.get_history_title_company_url(source, external_id)
    if not title:
        return None
    description = ""
    match = _ANALYSIS_DESCRIPTION.search(str(record.get("analysis_text") or ""))
    if match:
        description = match.group(1).strip()
        if description.startswith("<not available") or description.startswith("Not available"):
            description = ""
    completeness = str(record.get("content_completeness") or "").upper()
    prep = storage.get_preparation(source, external_id)
    recommended = prep.resume_name if prep is not None and prep.resume_name else None
    warning = None
    if not recommended and evaluation is not None:
        # Same resolution as the card: a missing variant (e.g. ai_backend_ru) uses the closest registered
        # profile, so Cover letter needs no manual choice; the letter language is chosen separately.
        resolved = _resolved_resume_evaluation(evaluation)
        recommended = resolved.resume_variant or normalize_resume_variant_id(resolved.recommended_resume.value)
        warning = resolved.resume_selection_warning
    return CoverLetterVacancy(
        source=source, external_id=external_id, title=str(title), company=company, location=location,
        description=description, complete=completeness == "FULL" and bool(description), evaluation=evaluation,
        recommended_profile=recommended, profile_warning=warning)


SALARY_CHANGE_PROMPT = ("Укажите страну и формат работы (например: Germany; Poland, B2B; NZ, contractor, hourly; "
                        "Worldwide remote) или вставьте описание вакансии.")


def _salary_input_handler(*, client, storage, analysis_cache=None, today: date | None = None, schedule=None):
    from app.telegram.salary_input import SalaryInputHandler

    kwargs = {"schedule": schedule} if schedule is not None else {}
    return SalaryInputHandler(client=client, storage=storage, process=lambda source, external_id, chat_id, card_id, text:
                              _process_salary_input(client=client, storage=storage, source=source,
                                                    external_id=external_id, chat_id=chat_id, card_id=card_id,
                                                    text=text, analysis_cache=analysis_cache, today=today), **kwargs)


def _salary_texts(storage, source: str, external_id: str, vacancy, salary_state: dict) -> tuple[str, ...]:
    """Stored descriptions only: the vacancy's own, one pasted for Cover letter, one pasted for Salary."""
    cover = {}
    try:
        cover = json.loads(storage.get_state(f"cover_letter:{source}:{external_id}") or "{}")
    except ValueError:
        pass
    return tuple(t for t in (vacancy.description, (cover or {}).get("description"), salary_state.get("description"))
                 if isinstance(t, str) and t.strip())


def _salary_reply(*, client, storage, vacancy, market, texts: tuple[str, ...], chat_id: str, card_id: int,
                  today: date | None) -> tuple[str, str]:
    """Employer figure or verified benchmark; a sourced range whose gross/net basis is not stated is shown for
    information only (no copyable figure); otherwise an explicit "reliable salary data is unavailable" reply.

    No LLM request and no cached estimate: salary guesses stored by earlier versions
    (``salary_estimate:`` state) are never read or shown.
    """
    from app.salary_estimates import (
        estimate_salary,
        format_recommendation,
        hh_salary_text,
        load_benchmarks,
        market_information,
        recommend_salary,
        unavailable_reason,
    )

    now = today or datetime.now(timezone.utc).date()
    record = storage.get_prepare_cache(vacancy.source, vacancy.external_id) or {}
    stated = (hh_salary_text(record.get("visible_text")), record.get("snippet"))
    estimate = estimate_salary(title=vacancy.title, company=vacancy.company, location=vacancy.location,
                               description="\n\n".join(texts), source=vacancy.source, stated_texts=stated,
                               registry=load_benchmarks(), today=now, salary_market=market)
    recommendation = recommend_salary(estimate, contract=market.contract)
    information = market_information(estimate) if recommendation is None else None
    reason = None if recommendation is not None or information is not None else unavailable_reason(
        estimate, market=market.label, contract=market.contract)
    change = TelegramInlineButton(text="🌍 Изменить рынок", callback_data=_callback_data(
        SALARY_ACTION, map_source_to_code(vacancy.source), vacancy.external_id, action_id="m"))
    client.send_text_message(format_recommendation(recommendation, title=vacancy.title, reason=reason,
                                                   information=information),
                             chat_id=chat_id, reply_to_message_id=card_id or None, parse_mode="HTML",
                             buttons=[[change]])
    return "done", ""


def _salary_employer_reply(*, client, storage, vacancy, chat_id: str, card_id: int, texts: tuple[str, ...],
                           today: date | None) -> bool:
    """Employer-stated compensation is shown even when no market can be resolved (no LLM)."""
    from app.salary_estimates import estimate_salary, format_recommendation, hh_salary_text, load_benchmarks, recommend_salary

    record = storage.get_prepare_cache(vacancy.source, vacancy.external_id) or {}
    estimate = estimate_salary(title=vacancy.title, company=vacancy.company, location=vacancy.location,
                               description="\n\n".join(texts), source=vacancy.source,
                               stated_texts=(hh_salary_text(record.get("visible_text")), record.get("snippet")),
                               registry=load_benchmarks(), today=today or datetime.now(timezone.utc).date())
    recommendation = recommend_salary(estimate)
    if recommendation is None or recommendation.source != "employer":
        return False
    change = TelegramInlineButton(text="🌍 Изменить рынок", callback_data=_callback_data(
        SALARY_ACTION, map_source_to_code(vacancy.source), vacancy.external_id, action_id="m"))
    client.send_text_message(format_recommendation(recommendation, title=vacancy.title), chat_id=chat_id,
                             reply_to_message_id=card_id or None, parse_mode="HTML", buttons=[[change]])
    return True


def _process_salary_input(*, client, storage, source: str, external_id: str, chat_id: str, card_id: int, text: str,
                          analysis_cache=None, today: date | None = None) -> tuple[str, str]:
    """User input for a salary market: a country/format reply or a pasted description."""
    from dataclasses import replace

    from app.salary_market import compensation_terms, parse_market_input
    from app.telegram.salary_input import MAX_INPUT_CHARS, STATE_PREFIX

    vacancy = _load_cover_letter_vacancy(storage, source, external_id, analysis_cache=analysis_cache)
    if vacancy is None:
        return "error", "Данные вакансии недоступны."
    key = f"{STATE_PREFIX}{source}:{external_id}"
    try:
        data = json.loads(storage.get_state(key) or "{}")
    except ValueError:
        data = {}
    market, question, is_description = parse_market_input(text)
    if is_description:
        data["description"] = text[:MAX_INPUT_CHARS]
    if market is not None and not is_description and data.get("description"):
        terms = compensation_terms(data["description"])  # contract/period from a description pasted earlier
        market = replace(market, contract=market.contract or terms["contract"], period=market.period or terms["period"],
                         hours_per_week=market.hours_per_week or terms["hours_per_week"],
                         part_time=market.part_time or terms["part_time"])
    if market is not None:
        data["market"] = market.to_json()  # the user's market for this vacancy (never work authorization)
    storage.set_state(key, json.dumps(data, ensure_ascii=False))
    if market is None:
        return "clarify", question
    return _salary_reply(client=client, storage=storage, vacancy=vacancy, market=market,
                         texts=_salary_texts(storage, source, external_id, vacancy, data), chat_id=chat_id,
                         card_id=card_id, today=today)


def _send_salary_estimate(*, client, storage, source: str, external_id: str, chat_id: str, message_id: int,
                          callback_id: str, analysis_cache=None, today: date | None = None, op: str | None = None,
                          user_id: str | None = None, schedule=None) -> None:
    """Salary button: resolve the market from stored data, else ask for it at once (Cancel only).

    Employer figure, then verified benchmark; otherwise reliable salary data is reported as
    unavailable (no LLM estimate). Advisory only: never affects filtering, routing or delivery.
    """
    from app.salary_estimates import BenchmarkRegistryError
    from app.salary_market import SalaryMarket, resolve_market
    from app.telegram.salary_input import PROMPT_TEXT

    def answer(text: str) -> None:
        if callback_id:
            client.answer_callback_query(callback_id, text=text)

    handler = _salary_input_handler(client=client, storage=storage, analysis_cache=analysis_cache, today=today,
                                    schedule=schedule)
    try:
        if op == "x":
            answer("Ввод отменён" if handler.cancel(chat_id=chat_id, source=source, external_id=external_id)
                   else "Нет незавершённого ввода")
            return
        if storage.get_message_ref(source=source, external_id=external_id, chat_id=chat_id) is None:
            answer("Вакансия не найдена среди доставленных в этот чат.")
            return
        vacancy = _load_cover_letter_vacancy(storage, source, external_id, analysis_cache=analysis_cache)
        if vacancy is None:
            answer("Данные вакансии недоступны.")
            return
        if op == "m":
            handler.open(source=source, external_id=external_id, chat_id=chat_id, card_id=message_id,
                         text=SALARY_CHANGE_PROMPT, user_id=user_id)
            answer("Укажите рынок")
            return
        if handler.recover(chat_id=chat_id, source=source, external_id=external_id):
            answer("Рассчитываю зарплату…")
            return
        data = handler.state(source, external_id)
        if data.get("pending"):  # an earlier input failed: retried without pasting again
            outcome, message = _process_salary_input(client=client, storage=storage, source=source,
                                                     external_id=external_id, chat_id=chat_id, card_id=message_id,
                                                     text=data["pending"], analysis_cache=analysis_cache, today=today)
            if outcome in {"done", "clarify"}:
                latest = handler.state(source, external_id)
                latest.pop("pending", None)
                handler.save_state(source, external_id, latest)
        else:
            resolution = resolve_market(location=vacancy.location, title=vacancy.title, source=source,
                                        descriptions=_salary_texts(storage, source, external_id, vacancy, data),
                                        confirmed=SalaryMarket.from_json(data.get("market")))
            if resolution.market is None:
                if _salary_employer_reply(client=client, storage=storage, vacancy=vacancy, chat_id=chat_id,
                                          card_id=message_id, today=today,
                                          texts=_salary_texts(storage, source, external_id, vacancy, data)):
                    answer("Оценка зарплаты отправлена")  # the employer's own figure needs no market
                    return
                handler.open(source=source, external_id=external_id, chat_id=chat_id, card_id=message_id,
                             text=resolution.question or PROMPT_TEXT, user_id=user_id)
                answer("Укажите страну или вставьте описание")
                return
            outcome, message = _salary_reply(client=client, storage=storage, vacancy=vacancy,
                                             market=resolution.market,
                                             texts=_salary_texts(storage, source, external_id, vacancy, data),
                                             chat_id=chat_id, card_id=message_id, today=today)
        if outcome == "clarify":
            handler.open(source=source, external_id=external_id, chat_id=chat_id, card_id=message_id, text=message,
                         user_id=user_id)
            answer("Нужно уточнение")
        elif outcome == "done":
            answer("Оценка зарплаты отправлена")
        else:
            answer(message[:190] or "Не удалось подготовить оценку зарплаты.")
    except (OSError, BenchmarkRegistryError, ValueError, TypeError, KeyError, TelegramRequestError):
        logger.warning("Salary estimate failed for %s:%s", source, external_id, exc_info=True)
        answer("Не удалось подготовить оценку зарплаты.")


def _generate_standalone_cover_letter(*, vacancy_text: str, analysis: VacancyEvaluation, profile_id: str,
                                      language: str, location: str | None):
    """Explicit user request only: one tailored-letter LLM request (one rewrite on validation failure)."""
    from app.application.cover_letter_generation import generate_cover_letter_text, standalone_profile_text
    from app.candidate_facts import load_candidate_facts
    from app.llm_client import StandaloneLetterContext
    from app.profile_loader import load_candidate_profile_context
    from app.prompt_loader import load_cover_letter_prompt

    settings = Settings()
    profile = load_candidate_profile_context(preferred_language=settings.candidate_preferred_language,
                                             grammatical_gender=settings.candidate_grammatical_gender)
    facts = load_candidate_facts()
    today = datetime.now(timezone.utc).date()
    standalone = facts.letter_context(today) if facts else StandaloneLetterContext()
    return generate_cover_letter_text(
        llm_client=LLMClient(api_url=settings.llm_api_url, api_key=settings.llm_api_key,
                             model=settings.standalone_cover_letter_model),
        candidate_profile=standalone_profile_text(profile.text), vacancy_text=vacancy_text, analysis=analysis,
        recommended_resume=profile_id, preferred_language=profile.preferred_language,
        grammatical_gender=profile.grammatical_gender, location=location, required_language=language,
        standalone=standalone,
        prompt=load_cover_letter_prompt(Path("prompts/create_standalone_cover_letter.md")))


def _resolve_card_context(
    *,
    storage: TelegramDeliveryStorage,
    message: dict,
    source: str,
    external_id: str,
) -> tuple[str, str | None, str | None]:
    title: str | None = None
    company: str | None = None
    url: str | None = None

    get_history = getattr(storage, "get_history_title_company_url", None)
    if callable(get_history):
        title, company, url = get_history(source, external_id)

    get_preparation = getattr(storage, "get_preparation", None)
    prep = get_preparation(source, external_id) if callable(get_preparation) else None
    if prep is not None:
        prep_title = getattr(prep, "vacancy_title", None)
        prep_company = getattr(prep, "vacancy_company", None)
        prep_url = getattr(prep, "vacancy_url", None)
        if not title and prep_title:
            title = prep_title
        if not company and prep_company:
            company = prep_company
        if not url and prep_url:
            url = prep_url

    if not url:
        url = _extract_url_button(message)

    if not title:
        parsed_title, parsed_company = _extract_title_company_from_message(message)
        title = parsed_title or f"Vacancy {external_id}"
        if not company:
            company = parsed_company
    return title, company, url


def _extract_title_company_from_message(message: dict) -> tuple[str | None, str | None]:
    raw_text = message.get("text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None, None
    plain = re.sub(r"<[^>]+>", "", raw_text)
    lines = [line.strip() for line in plain.splitlines() if line.strip()]
    if not lines:
        return None, None
    filtered = [
        line
        for line in lines
        if line
        and not line.startswith(("✅", "❌", "⏳"))
        and "Preparing application" not in line
        and "Application Ready" not in line
    ]
    if not filtered:
        return None, None
    title = filtered[0]
    company = filtered[1] if len(filtered) > 1 else None
    return title, company


def _extract_url_button(message: dict) -> str | None:
    markup = message.get("reply_markup", {})
    if not isinstance(markup, dict):
        return None
    keyboard = markup.get("inline_keyboard", [])
    if not isinstance(keyboard, list):
        return None
    for row in keyboard:
        if not isinstance(row, list):
            continue
        for button in row:
            if not isinstance(button, dict):
                continue
            url = button.get("url")
            if isinstance(url, str):
                try:
                    return validate_linkedin_job_url(url)
                except ValueError:
                    continue
    return None


def _telegram_destination_chat_id(
    settings: Settings,
    destination: TelegramDestination = TelegramDestination.LINKEDIN,
) -> str:
    return resolve_telegram_chat_id(settings.telegram, destination)


def _telegram_client_for(
    settings: Settings,
    destination: TelegramDestination = TelegramDestination.LINKEDIN,
) -> TelegramClient:
    return TelegramClient(
        settings.telegram.bot_token,
        _telegram_destination_chat_id(settings, destination),
    )


def _require_telegram_settings(
    settings: Settings,
    *,
    destination: TelegramDestination = TelegramDestination.LINKEDIN,
) -> str:
    if not str(settings.telegram.bot_token or "").strip():
        typer.secho(
            "Для этой команды требуется TELEGRAM__BOT_TOKEN.",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2)
    try:
        chat_id = resolve_telegram_chat_id(settings.telegram, destination)
    except TelegramDestinationConfigError as exc:
        typer.secho(str(exc), err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2) from exc
    if chat_id:
        return chat_id
    typer.secho(
        "Для этой команды требуются TELEGRAM__BOT_TOKEN и "
        "TELEGRAM__LINKEDIN_CHAT_ID (или legacy TELEGRAM__CHAT_ID).",
        err=True,
        fg=typer.colors.RED,
    )
    raise typer.Exit(code=2)


def _print_prepared_dry_run(prepared: PreparedApplication) -> None:
    typer.echo(f"PREPARED {prepared.title}")
    typer.echo("Resume:")
    typer.echo(
        f"{prepared.recommended_resume} ({'found' if prepared.resume_path else 'PDF not found'})"
    )
    typer.echo(f"Language: {prepared.language}")
    typer.echo("")
    typer.echo("Cover letter:")
    typer.echo(prepared.cover_letter)
    typer.echo("")


def _format_received(received_at) -> str:
    if received_at is None:
        return "n/a"
    converted = received_at.astimezone(timezone.utc)
    return converted.strftime("%Y-%m-%d %H:%M UTC")


def _save_debug_html(debug_dir: Path, html_content: str) -> None:
    debug_dir.mkdir(parents=True, exist_ok=True)
    timestamp = _format_received_filename()
    candidate = debug_dir / f"linkedin_email_{timestamp}.html"
    counter = 1
    while candidate.exists():
        candidate = debug_dir / f"linkedin_email_{timestamp}_{counter}.html"
        counter += 1
    candidate.write_text(html_content, encoding="utf-8")


def _format_received_filename() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")


def _normalize_status_or_exit(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    if normalized not in ALLOWED_STATUSES:
        allowed = ", ".join(sorted(ALLOWED_STATUSES))
        typer.secho(f"Unknown status: {value}. Allowed: {allowed}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=2)
    return normalized


def _print_delivery_debug_table(rows: list[TelegramDeliveryRecord]) -> None:
    headers = ("external_id", "source", "status", "chat_id", "message_id", "sent_at")
    rendered_rows = [
        (
            record.external_id,
            record.source,
            record.status,
            record.chat_id,
            str(record.message_id),
            record.sent_at,
        )
        for record in rows
    ]
    widths = [len(header) for header in headers]
    for row in rendered_rows:
        for idx, value in enumerate(row):
            widths[idx] = max(widths[idx], len(value))
    header_line = "  ".join(header.ljust(widths[idx]) for idx, header in enumerate(headers))
    typer.echo(header_line)
    typer.echo("  ".join("-" * width for width in widths))
    for row in rendered_rows:
        typer.echo("  ".join(value.ljust(widths[idx]) for idx, value in enumerate(row)))


def _sync_application_history(items: list[LinkedInProcessedVacancy]) -> None:
    for item in items:
        _upsert_history_item(item)


def _upsert_history_item(item: LinkedInProcessedVacancy) -> None:
    evaluation = item.evaluation
    storage = TelegramDeliveryStorage()
    storage.upsert_application_history(
        source=item.source,
        external_id=item.external_id,
        title=item.title,
        company=item.company,
        location=item.location,
        url=item.url,
        decision=evaluation.decision.value if evaluation else None,
        decision_reason=(evaluation.decision_reason if evaluation else item.decision_reason),
        recommended_resume=(evaluation.resume_variant or evaluation.recommended_resume.value) if evaluation else None,
    )
    analysis_text = item.analysis_text
    if not analysis_text and item.vacancy_json:
        analysis_text = _analysis_text_from_vacancy_json(item.vacancy_json)
    save_prepare_cache = getattr(storage, "save_prepare_cache", None)
    if analysis_text and callable(save_prepare_cache):
        save_prepare_cache(
            source=item.source,
            external_id=item.external_id,
            evaluation_json=item.evaluation.model_dump_json() if item.evaluation is not None else None,
            analysis_text=analysis_text,
            title=item.title,
            company=item.company,
            location=item.location,
            url=item.url,
            content_completeness=item.content_completeness,
            snippet=item.snippet,
            alert_query=item.alert_query,
            email_subject_context=item.email_subject_context,
            email_message_id=item.email_message_id,
            received_at=item.received_at,
            snippet_source=item.snippet_source,
            parser_source=item.parser_source,
            visible_text=item.visible_text,
            vacancy_json=item.vacancy_json,
        )

def _analysis_text_from_vacancy_json(vacancy_json: str) -> str | None:
    try:
        payload = json.loads(vacancy_json)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(payload, dict):
        return None
    text = payload.get("analysis_text")
    return str(text) if text else None


def _print_application_history_table(rows: list[dict]) -> None:
    headers = ("recorded_date", "current_status", "title", "company", "source", "external_id", "recommended_profile", "outcome", "attempt")
    rendered_rows = [tuple(str(value or "unknown") for value in (
        row["display_date"], row.get("current_status"), row.get("title"), row.get("company"),
        row.get("source"), row.get("external_id"), row.get("recommended_resume"), row.get("outcome"), row.get("attempt_id"))) for row in rows]
    widths = [max([len(header), *(len(row[i]) for row in rendered_rows)]) for i, header in enumerate(headers)]
    typer.echo("  ".join(header.ljust(widths[i]) for i, header in enumerate(headers)))
    for row in rendered_rows:
        typer.echo("  ".join(value.ljust(widths[i]) for i, value in enumerate(row)))


def _normalize_resume_name_or_exit(
    value: str,
    *,
    allowed_names: tuple[str, ...] = KNOWN_RESUME_NAMES,
) -> str:
    normalized = value.strip().lower()
    if normalized not in allowed_names:
        allowed = ", ".join(allowed_names)
        typer.secho(
            f"Unknown resume identifier: {value}. Allowed: {allowed}",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=2)
    return normalized


def _print_resume_cache_table(rows: list[TelegramResumeCacheRecord]) -> None:
    headers = ("resume_name", "file_path", "file_size", "cached_at", "file_id")
    rendered_rows = [
        (
            row.resume_name,
            row.file_path,
            str(row.file_size),
            row.cached_at,
            _preview_file_id(row.telegram_file_id),
        )
        for row in rows
    ]
    widths = [len(header) for header in headers]
    for row in rendered_rows:
        for idx, value in enumerate(row):
            widths[idx] = max(widths[idx], len(value))
    typer.echo("  ".join(header.ljust(widths[idx]) for idx, header in enumerate(headers)))
    typer.echo("  ".join("-" * width for width in widths))
    for row in rendered_rows:
        typer.echo("  ".join(value.ljust(widths[idx]) for idx, value in enumerate(row)))


def _preview_file_id(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) <= 12:
        return cleaned
    return f"{cleaned[:12]}..."


@dataclass(frozen=True)
class PreparationRunResult:
    queue_items: int
    generated_packages: int
    prepared_successfully: int
    telegram_sent: int
    errors_count: int
    pdf_cached: int
    pdf_uploaded: int
    pdf_missing: int
    pdf_errors: int


@dataclass(frozen=True)
class _PrepareOneResult:
    generated_packages: int = 0
    prepared_successfully: int = 0
    telegram_sent: int = 0
    errors_count: int = 0
    pdf_cached: int = 0
    pdf_uploaded: int = 0
    pdf_missing: int = 0
    pdf_errors: int = 0


@dataclass
class PipelineItem:
    source: str
    vacancy: NormalizedVacancy | None = None
    identity: str | None = None
    storage_source: str | None = None
    storage_external_id: str | None = None
    duplicate: bool = False
    considered: bool = False
    preanalysis_outcome: str | None = None
    already_seen: bool = False
    invalid_identity: bool = False
    title_filtered: bool = False
    prefilter_reason: str | None = None
    prefilter_normalized_title: str | None = None
    prefilter_positive_rules: list[str] | None = None
    prefilter_negative_rules: list[str] | None = None
    prefilter_decision: str | None = None
    analysis_result: VacancyEvaluation | None = None
    telegram_eligible: bool = False
    telegram_delivered: bool = False
    telegram_already_delivered: bool = False
    verbose_events: list[str] | None = None
    error: str | None = None
    error_stage: str | None = None
    habr_discovery: HabrDiscovery | None = None
    habr_policy: HabrPolicy | None = None
    delivery_selection: DeliverySelection | None = None
    cached_evaluation: VacancyEvaluation | None = None
    feasibility: ApplicationFeasibility | None = None
    recommendation: ApplicationRecommendation | None = None
    manual_review: bool = False
    manual_review_note: str = ""
    manual_review_route: str = MANUAL_REVIEW_ROUTE
    manual_review_info: str = MANUAL_REVIEW_INFO
    review_quota: object | None = None  # ManualReviewQuota of a bounded review lane (Habr POTENTIAL)
    review_deferred: bool = False

    @property
    def title(self) -> str:
        if self.vacancy is None:
            return ""
        return self.vacancy.title


@dataclass
class PipelineResult:
    items: list[PipelineItem]

    def _source_items(self, source: str) -> list[PipelineItem]:
        return [item for item in self.items if item.source == source]

    def sources(self) -> list[str]:
        return sorted({item.source for item in self.items})

    def extracted(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.vacancy is not None)

    def unique(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.vacancy is not None and not item.duplicate)

    def new(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.preanalysis_outcome == "new")

    def already_seen(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.preanalysis_outcome == "already_seen")

    def reconsidered(self, source: str) -> int:
        """Seen before but routed again from a stored evaluation (no LLM); counted in new() for accounting."""
        return sum(1 for item in self._source_items(source)
                   if item.preanalysis_outcome == "new" and item.already_seen)

    def invalid_identity(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.preanalysis_outcome == "invalid_identity")

    def title_filtered(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.preanalysis_outcome == "prefiltered")

    def errors_before_analysis(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.preanalysis_outcome == "error")

    def analyzed(self, source: str) -> int:
        return sum(1 for item in self._source_items(source) if item.analysis_result is not None)

    def strong(self, source: str) -> int:
        return sum(
            1
            for item in self._source_items(source)
            if item.analysis_result is not None
            and getattr(item.analysis_result, "decision", None) == Decision.STRONG_MATCH
        )

    def potential(self, source: str) -> int:
        return sum(
            1
            for item in self._source_items(source)
            if item.analysis_result is not None
            and getattr(item.analysis_result, "decision", None) == Decision.POTENTIAL_MATCH
        )

    def ignore(self, source: str) -> int:
        return sum(
            1
            for item in self._source_items(source)
            if item.analysis_result is not None
            and getattr(item.analysis_result, "decision", None) == Decision.IGNORE
        )

    def eligible(self) -> int:
        return sum(1 for item in self.items if item.telegram_eligible)

    def sent(self) -> int:
        return sum(1 for item in self.items if item.telegram_delivered)

    def already_delivered(self) -> int:
        return sum(1 for item in self.items if item.telegram_already_delivered)

    def telegram_errors(self) -> int:
        return sum(1 for item in self.items if item.error_stage == "telegram")

    def stage_errors(self, source: str, stage: str) -> int:
        return sum(1 for item in self._source_items(source) if item.error_stage == stage)

    def has_collect_error(self, source: str) -> bool:
        return any(item.error_stage == "collect" for item in self._source_items(source))

    def collect_error_message(self, source: str) -> str | None:
        for item in self._source_items(source):
            if item.error_stage == "collect":
                return item.error
        return None

    def merged_unique(self) -> int:
        return sum(1 for item in self.items if item.vacancy is not None and not item.duplicate)

    def analyzed_total(self) -> int:
        return sum(1 for item in self.items if item.analysis_result is not None)

    def strong_total(self) -> int:
        return sum(
            1
            for item in self.items
            if item.analysis_result is not None
            and getattr(item.analysis_result, "decision", None) == Decision.STRONG_MATCH
        )

    def potential_total(self) -> int:
        return sum(
            1
            for item in self.items
            if item.analysis_result is not None
            and getattr(item.analysis_result, "decision", None) == Decision.POTENTIAL_MATCH
        )

    def ignore_total(self) -> int:
        return sum(
            1
            for item in self.items
            if item.analysis_result is not None
            and getattr(item.analysis_result, "decision", None) == Decision.IGNORE
        )

    def title_filtered_total(self) -> int:
        return sum(1 for item in self.items if item.preanalysis_outcome == "prefiltered")

    def invalid_identity_total(self) -> int:
        return sum(1 for item in self.items if item.preanalysis_outcome == "invalid_identity")

    def processing_errors_total(self) -> int:
        return sum(1 for item in self.items if item.preanalysis_outcome == "error" or item.error_stage == "analyze")

    def no_work_reason(self) -> str | None:
        analyzed = self.analyzed_total()
        if analyzed > 0:
            return None
        errors = self.processing_errors_total()
        merged_unique = self.merged_unique()
        already_seen = sum(1 for item in self.items if item.preanalysis_outcome == "already_seen")
        invalid_identity = self.invalid_identity_total()
        prefiltered = self.title_filtered_total()
        new_count = sum(1 for item in self.items if item.preanalysis_outcome == "new")
        accounted = already_seen + invalid_identity + prefiltered + new_count + sum(
            1 for item in self.items if item.preanalysis_outcome == "error"
        )
        title_filtered = self.title_filtered_total()
        if errors > 0:
            return f"processing errors={errors}."
        if merged_unique == 0:
            return "collector returned no new vacancies."
        if accounted != merged_unique:
            return f"Pipeline accounting error: unique={merged_unique} accounted={accounted} missing={merged_unique - accounted}."
        if already_seen == merged_unique:
            return "all unique vacancies were already seen."
        if invalid_identity > 0 and already_seen + invalid_identity == merged_unique:
            return f"{invalid_identity} vacancies had no usable identity."
        if title_filtered == merged_unique - already_seen - invalid_identity:
            return "all candidates were removed by title filter."
        if new_count == 0:
            return f"new=0 already_seen={already_seen} prefiltered={title_filtered}."
        return "see cycle counters."

    def validate_accounting(self) -> None:
        for source in self.sources():
            unique = self.unique(source)
            already_seen = self.already_seen(source)
            invalid_identity = self.invalid_identity(source)
            prefiltered = self.title_filtered(source)
            new_count = self.new(source)
            errors = self.errors_before_analysis(source)
            assert unique == (already_seen + invalid_identity + prefiltered + new_count + errors), (
                f"Unbalanced accounting for {source}: unique={unique}, "
                f"already_seen={already_seen}, invalid_identity={invalid_identity}, "
                f"prefiltered={prefiltered}, new={new_count}, errors_before_analysis={errors}"
            )


@dataclass(frozen=True)
class RuntimeCollector:
    name: str
    collect_fn: Callable[[], list[NormalizedVacancy]]
    diagnostics_fn: Callable[[], LinkedInSyncDiagnostics] | None = None
    habr_discovery: HabrDiscovery | None = None
    hh_email: HHEmailCollector | None = None

    def collect(self) -> CollectorResult:
        return CollectorResult(source=self.name, vacancies=self.collect_fn())

    def diagnostics(self) -> LinkedInSyncDiagnostics | None:
        if self.diagnostics_fn is None:
            return None
        return self.diagnostics_fn()


@dataclass
class SourceCycleCounters:
    source: str
    extracted: int = 0
    unique: int = 0
    new: int = 0
    already_seen: int = 0
    prefiltered: int = 0
    analyzed: int = 0
    strong: int = 0
    potential: int = 0
    ignore: int = 0
    errors: int = 0
    failed_message: str | None = None


@dataclass
class CollectCycleReport:
    merged: list[NormalizedVacancy]
    merged_unique: int
    per_source: dict[str, SourceCycleCounters]


@dataclass(frozen=True)
class AnalysisCycleReport:
    processed: list[LinkedInProcessedVacancy]
    analyzed: int
    strong: int
    potential: int
    ignore: int
    title_filtered: int
    errors: int
    no_work_reason: str | None
    verbose_events: list[str]


@dataclass(frozen=True)
class TelegramCycleReport:
    eligible: int
    already_delivered: int
    sent: int
    send_errors: int
    verbose_events: list[str]


class _JobApplierLock:
    def __init__(self, lock_path: Path, log_fn: Callable[[str], None] | None = None) -> None:
        self._path = lock_path
        self._fd: int | None = None
        self._log_fn = log_fn

    def _emit(self, message: str) -> None:
        if self._log_fn is not None:
            self._log_fn(message)

    def acquire(self) -> bool:
        self._emit("Acquire requested")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._try_acquire_new_lock():
            return True
        stale_pid = self._read_stored_pid()
        if stale_pid is None or self._pid_is_running(stale_pid):
            self._emit("Acquire blocked by existing running PID")
            return False
        try:
            self._emit(f"Stale lock detected pid={stale_pid}; deleting lock file")
            self._path.unlink(missing_ok=True)
        except OSError:
            self._emit("Acquire failed: stale lock deletion failed")
            return False
        return self._try_acquire_new_lock()

    def release(self) -> None:
        self._emit("Release requested")
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError as exc:
                self._emit(f"Release failed: close fd error: {exc}")
            self._fd = None
        self._emit("Deleting lock file")
        try:
            self._path.unlink(missing_ok=True)
            self._emit("Lock file deleted")
        except OSError as exc:
            self._emit(f"Release failed: {exc}")
        self._emit("Release completed")

    def _try_acquire_new_lock(self) -> bool:
        try:
            self._fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            self._emit("Lock file created")
            os.write(self._fd, str(os.getpid()).encode("utf-8"))
            self._emit("PID written")
            return True
        except FileExistsError:
            return False

    def _read_stored_pid(self) -> int | None:
        try:
            raw = self._path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not raw.isdigit():
            return None
        return int(raw)

    def _pid_is_running(self, pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True


def _run_log(message: str, *, component: str = "main") -> None:
    stamp = _format_log_time()
    typer.echo(f"[{stamp}][{component}] {message}")


def _format_log_time() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def _component_log(component: str) -> Callable[[str], None]:
    return lambda message: _run_log(message, component=component)


def _quote_log_text(value: str) -> str:
    normalized = " ".join(value.strip().split())
    return normalized.replace('"', "'")


def _format_score(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.1f}"


def _format_observability_value(value: str | None, *, max_len: int = 500) -> str:
    if value is None:
        return "<empty>"
    text = value.strip()
    if not text:
        return "<empty>"
    if len(text) <= max_len:
        return text
    return f"{text[:max_len]}\n(first {max_len} characters)"


def _extract_labeled_value(text: str, label: str) -> str | None:
    prefix = f"{label}:"
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.lower().startswith(prefix.lower()):
            continue
        value = line[len(prefix) :].strip()
        return value or None
    return None


def _extract_snippet_value(text: str) -> str | None:
    lines = text.splitlines()
    start: int | None = None
    for idx, raw_line in enumerate(lines):
        if raw_line.strip().lower() == "snippet:":
            start = idx + 1
            break
    if start is None:
        return None
    collected: list[str] = []
    for raw_line in lines[start:]:
        line = raw_line.strip()
        lowered = line.lower()
        if lowered.startswith("alert context:") or lowered.startswith("alert query:") or lowered.startswith("source url:") or lowered.startswith("content completeness:"):
            break
        if line:
            collected.append(raw_line.rstrip())
    if not collected:
        return None
    return "\n".join(collected).strip()


def _decision_input_flags(vacancy: NormalizedVacancy, analysis_text: str) -> dict[str, str]:
    title = vacancy.title
    company = vacancy.company or _extract_labeled_value(analysis_text, "Company")
    location = vacancy.location or _extract_labeled_value(analysis_text, "Location")
    snippet = vacancy.snippet or _extract_snippet_value(analysis_text)
    alert_query = vacancy.alert_query or _extract_labeled_value(analysis_text, "Alert query")
    url = vacancy.url or _extract_labeled_value(analysis_text, "Source URL")
    return {
        "title": "yes" if bool((title or "").strip()) else "no",
        "company": "yes" if bool((company or "").strip()) else "no",
        "location": "yes" if bool((location or "").strip()) else "no",
        "snippet": "yes" if bool((snippet or "").strip()) else "no",
        "alert_query": "yes" if bool((alert_query or "").strip()) else "no",
        "url": "yes" if bool((url or "").strip()) else "no",
    }


def _build_parsed_vacancy_events(*, identity: str, vacancy: NormalizedVacancy, analysis_text: str) -> list[str]:
    title = vacancy.title or _extract_labeled_value(analysis_text, "Title")
    company = vacancy.company or _extract_labeled_value(analysis_text, "Company")
    location = vacancy.location or _extract_labeled_value(analysis_text, "Location")
    snippet = vacancy.snippet or _extract_snippet_value(analysis_text)
    alert_query = vacancy.alert_query or _extract_labeled_value(analysis_text, "Alert query")
    url = vacancy.url or _extract_labeled_value(analysis_text, "Source URL")
    raw_preview = vacancy.raw_text_preview
    snippet_source = vacancy.snippet_source or "missing"
    completeness = _extract_labeled_value(analysis_text, "Content completeness")
    return [
        f"PARSED {identity}",
        "",
        "title:",
        _format_observability_value(title),
        "",
        "company:",
        _format_observability_value(company),
        "",
        "location:",
        _format_observability_value(location),
        "",
        "url:",
        _format_observability_value(url),
        "",
        "snippet:",
        _format_observability_value(snippet),
        "",
        "snippet_source:",
        _format_observability_value(snippet_source),
        "",
        "alert_query:",
        _format_observability_value(alert_query),
        "",
        "content_completeness:",
        _format_observability_value(completeness),
        "",
        "VISIBLE_TEXT_PREVIEW:",
        _format_observability_value(raw_preview),
        "",
        "analysis_text:",
        _format_observability_value(analysis_text, max_len=100000),
    ]


def _recover_and_requeue_abandoned_preparations(
    *,
    settings: Settings,
    storage: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
) -> list[tuple[str, str]]:
    recover_preparing = getattr(storage, "recover_abandoned_preparing", None)
    if not callable(recover_preparing):
        return []
    recovered = recover_preparing(
        worker_alive=False,
        timeout_seconds=settings.preparing_recovery_timeout_seconds,
    )
    for source, external_id in recovered:
        _run_log(f"Recovered abandoned preparation {source}:{external_id}", component="main")
        _reconcile_recovered_preparation_message(
            storage=storage,
            client=telegram_client,
            chat_id=str(_telegram_destination_chat_id(settings)),
            source=source,
            external_id=external_id,
            auto_retry=True,
        )
        _enqueue_prepare_priority(
            storage=storage,
            source=source,
            external_id=external_id,
            enqueue_reason="startup_recovery",
            timing_logger=_component_log("main"),
        )
        _run_log(f"Requeued recovered preparation {source}:{external_id}", component="main")
    return recovered


def _reconcile_recovered_preparation_message(
    *,
    storage: TelegramDeliveryStorage,
    client: TelegramClient,
    chat_id: str,
    source: str,
    external_id: str,
    auto_retry: bool,
) -> None:
    get_message_ref = getattr(storage, "get_message_ref", None)
    if not callable(get_message_ref):
        return
    message_ref = get_message_ref(source=source, external_id=external_id, chat_id=chat_id)
    if message_ref is None:
        return
    title = "Vacancy"
    company: str | None = None
    url: str | None = None
    get_history = getattr(storage, "get_history_title_company_url", None)
    if callable(get_history):
        hist_title, hist_company, hist_url = get_history(source, external_id)
        if hist_title:
            title = hist_title
        company = hist_company
        url = hist_url
    get_preparation = getattr(storage, "get_preparation", None)
    if callable(get_preparation):
        prep = get_preparation(source, external_id)
        if prep is not None:
            prep_title = getattr(prep, "vacancy_title", None)
            prep_company = getattr(prep, "vacancy_company", None)
            prep_url = getattr(prep, "vacancy_url", None)
            if isinstance(prep_title, str) and prep_title.strip():
                title = prep_title.strip()
            if isinstance(prep_company, str) and prep_company.strip():
                company = prep_company.strip()
            if isinstance(prep_url, str) and prep_url.strip():
                url = prep_url.strip()
    buttons = None
    if auto_retry and url:
        try:
            buttons = build_loading_buttons(url)
        except ValueError:
            buttons = None
    elif not auto_retry and url:
        try:
            buttons = build_prepare_failed_buttons(source=source, external_id=external_id, url=url)
        except ValueError:
            buttons = None
    text = format_preparation_interrupted_html(title=title, company=company, auto_retry=auto_retry)
    try:
        client.edit_message_text(
            chat_id=message_ref[0],
            message_id=message_ref[1],
            text=text,
            buttons=buttons,
        )
    except (TelegramRequestError, TelegramMessageNotModifiedError, ValueError) as exc:
        details = _format_telegram_error(exc, secrets=[])
        _run_log(f"Failed to reconcile recovered preparation card {source}:{external_id}: {details}", component="main")


def _enqueue_prepare_priority(
    *,
    storage: TelegramDeliveryStorage,
    source: str,
    external_id: str,
    enqueue_reason: str,
    timing_logger: Callable[[str], None] | None = None,
) -> bool:
    get_state = getattr(storage, "get_state", None)
    set_state = getattr(storage, "set_state", None)
    if not callable(get_state) or not callable(set_state):
        return False
    get_delivery = getattr(storage, "get_delivery", None)
    if callable(get_delivery):
        delivery = get_delivery(source, external_id)
        current_status = delivery.status if delivery is not None else None
        if current_status != STATUS_PREPARE_REQUESTED:
            if timing_logger is not None:
                timing_logger(
                    f"Queue enqueue skipped {source}:{external_id} reason={enqueue_reason} status={current_status or 'missing'}"
                )
            return False
    raw = get_state("prepare_priority_queue")
    items: list[str] = []
    if isinstance(raw, str) and raw.strip():
        items = [entry.strip() for entry in raw.split("\n") if entry.strip()]
    key = f"{source}:{external_id}"
    before_size = len(items)
    if key in items:
        if timing_logger is not None:
            timing_logger(
                f"Queue enqueue duplicate {source}:{external_id} reason={enqueue_reason} size_before={before_size} size_after={before_size}"
            )
        return False
    items.append(key)
    set_state("prepare_priority_queue", "\n".join(items))
    after_size = len(items)
    if timing_logger is not None:
        timing_logger(
            f"Queue enqueued {source}:{external_id} reason={enqueue_reason} size_before={before_size} size_after={after_size}"
        )
    return True


def _drain_prepare_priorities(
    *,
    storage: TelegramDeliveryStorage,
    timing_logger: Callable[[str], None] | None = None,
) -> list[tuple[str, str]]:
    get_state = getattr(storage, "get_state", None)
    set_state = getattr(storage, "set_state", None)
    if not callable(get_state) or not callable(set_state):
        return []
    raw = get_state("prepare_priority_queue")
    if not isinstance(raw, str) or not raw.strip():
        return []
    pairs: list[tuple[str, str]] = []
    for entry in raw.split("\n"):
        value = entry.strip()
        if not value or ":" not in value:
            continue
        source, external_id = value.split(":", 1)
        if source and external_id:
            pairs.append((source, external_id))
    set_state("prepare_priority_queue", "")
    if timing_logger is not None:
        timing_logger(f"Queue drained count={len(pairs)}")
    return pairs


# Fixed retry schedule for a queued cleanup, then the periodic sweep takes over.
_CLEANUP_RETRY_DELAYS_SECONDS: tuple[float, ...] = (5.0, 30.0, 300.0)

# How often the worker rescans the database for cleanups nobody is tracking.
_CLEANUP_SWEEP_INTERVAL_SECONDS = 60.0

# Upper bound on how long the worker sleeps while waiting for the next due job.
_CLEANUP_IDLE_WAIT_SECONDS = 1.0

# How long shutdown waits for an in-flight cleanup before giving up on it.
_CLEANUP_JOIN_TIMEOUT_SECONDS = 15.0


@dataclass(order=True)
class _CleanupJob:
    due_at: float
    sequence: int
    source: str = field(compare=False)
    external_id: str = field(compare=False)
    chat_id: str = field(compare=False)
    attempt: int = field(compare=False, default=1)

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.external_id)


class _CleanupScheduler:
    """Deduplicating due-time queue of pending auxiliary-message cleanups.

    A key stays tracked from the moment it is queued until cleanup succeeds or the
    retry schedule is exhausted, which is what stops the same preparation from
    being worked on twice at the same time.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: list[_CleanupJob] = []
        self._tracked: set[tuple[str, str]] = set()
        self._sequence = 0
        self._wakeup = threading.Event()

    def enqueue(
        self,
        *,
        source: str,
        external_id: str,
        chat_id: str,
        delay_seconds: float = 0.0,
        attempt: int = 1,
    ) -> bool:
        """Queue a cleanup. Returns False when the key is already tracked."""
        key = (source, external_id)
        with self._lock:
            if key in self._tracked:
                return False
            self._tracked.add(key)
            self._sequence += 1
            heapq.heappush(
                self._queue,
                _CleanupJob(
                    due_at=time.monotonic() + max(0.0, delay_seconds),
                    sequence=self._sequence,
                    source=source,
                    external_id=external_id,
                    chat_id=chat_id,
                    attempt=attempt,
                ),
            )
        self._wakeup.set()
        return True

    def take_due(self) -> _CleanupJob | None:
        with self._lock:
            if not self._queue or self._queue[0].due_at > time.monotonic():
                return None
            return heapq.heappop(self._queue)

    def reschedule(self, job: _CleanupJob) -> bool:
        """Re-queue a failed job. Returns False when the schedule is exhausted."""
        delay_index = job.attempt - 1
        if delay_index >= len(_CLEANUP_RETRY_DELAYS_SECONDS):
            self.release(job)
            return False
        with self._lock:
            self._sequence += 1
            heapq.heappush(
                self._queue,
                _CleanupJob(
                    due_at=time.monotonic() + _CLEANUP_RETRY_DELAYS_SECONDS[delay_index],
                    sequence=self._sequence,
                    source=job.source,
                    external_id=job.external_id,
                    chat_id=job.chat_id,
                    attempt=job.attempt + 1,
                ),
            )
        self._wakeup.set()
        return True

    def release(self, job: _CleanupJob) -> None:
        with self._lock:
            self._tracked.discard(job.key)

    def is_tracked(self, source: str, external_id: str) -> bool:
        with self._lock:
            return (source, external_id) in self._tracked

    def wait_for_work(self, timeout: float) -> None:
        self._wakeup.wait(timeout=timeout)
        self._wakeup.clear()

    def wakeup(self) -> None:
        self._wakeup.set()

    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)


def _sweep_pending_aux_cleanups(
    *,
    storage: TelegramDeliveryStorage,
    scheduler: _CleanupScheduler,
    log: Callable[[str], None] | None = None,
) -> int:
    """Re-queue cleanups that survived a restart or ran out of retries."""
    list_pending = getattr(storage, "list_pending_aux_cleanups", None)
    if not callable(list_pending):
        return 0
    try:
        pending = list_pending(limit=50)
    except Exception as exc:  # noqa: BLE001
        if log is not None:
            log(f"Cleanup sweep failed: {exc}")
        return 0
    queued = 0
    for entry in pending:
        try:
            source, external_id, chat_id = entry
        except (TypeError, ValueError):
            continue
        if scheduler.enqueue(source=str(source), external_id=str(external_id), chat_id=str(chat_id)):
            queued += 1
    if queued and log is not None:
        log(f"Cleanup sweep queued={queued} pending_rows={len(pending)}")
    return queued


def _cleanup_worker_loop(
    *,
    telegram_client: TelegramClient,
    scheduler: _CleanupScheduler,
    stop_event: threading.Event,
    storage: TelegramDeliveryStorage | None = None,
    sweep_interval_seconds: float = _CLEANUP_SWEEP_INTERVAL_SECONDS,
    log: Callable[[str], None] | None = None,
) -> None:
    worker_storage = storage if storage is not None else TelegramDeliveryStorage()
    cleanup_log = log if log is not None else _component_log("cleanup")
    cleanup_log(f"Cleanup worker started thread={threading.current_thread().name}")
    next_sweep_at = 0.0
    while not stop_event.is_set():
        try:
            if time.monotonic() >= next_sweep_at:
                _sweep_pending_aux_cleanups(storage=worker_storage, scheduler=scheduler, log=cleanup_log)
                next_sweep_at = time.monotonic() + sweep_interval_seconds
            job = scheduler.take_due()
            if job is None:
                scheduler.wait_for_work(_CLEANUP_IDLE_WAIT_SECONDS)
                continue
            done = _cleanup_aux_messages(
                storage=worker_storage,
                client=telegram_client,
                source=job.source,
                external_id=job.external_id,
                chat_id=job.chat_id,
                attempt=job.attempt,
                log=cleanup_log,
            )
            if done:
                scheduler.release(job)
            elif not scheduler.reschedule(job):
                cleanup_log(
                    f"Cleanup retries exhausted {job.source}:{job.external_id} "
                    f"attempt={job.attempt}; deferred to sweep"
                )
        except Exception as exc:  # noqa: BLE001
            cleanup_log(f"Cleanup worker error: {exc}")
            stop_event.wait(timeout=_CLEANUP_IDLE_WAIT_SECONDS)
    cleanup_log("Cleanup worker stopped")


def _prepare_worker_loop(
    *,
    settings: Settings,
    service: PreparationService,
    telegram_client: TelegramClient,
    stop_event: threading.Event,
    wakeup_event: threading.Event,
    verbose: bool,
) -> None:
    worker_storage = TelegramDeliveryStorage()
    worker_resume_cache = ResumeCacheService(
        resumes_dir=settings.resumes_dir,
        storage=worker_storage,
        telegram_client=telegram_client,
    )
    recovery_interval = max(30, min(60, int(settings.preparing_recovery_timeout_seconds) // 10 or 30))
    next_maintenance_at = 0.0
    if verbose:
        _run_log("Worker thread started", component="worker")
    while not stop_event.is_set():
        try:
            now = time.monotonic()
            if now >= next_maintenance_at:
                _runtime_recover_abandoned_preparations(
                    settings=settings,
                    storage=worker_storage,
                    telegram_client=telegram_client,
                    verbose=verbose,
                )
                _expire_undo_buttons(
                    settings=settings,
                    storage=worker_storage,
                    telegram_client=telegram_client,
                )
                next_maintenance_at = now + recovery_interval
            priority_keys = _drain_prepare_priorities(
                storage=worker_storage,
                timing_logger=_component_log("worker") if verbose else None,
            )
            if priority_keys and verbose:
                for source, external_id in priority_keys:
                    _run_log(f"Prepare priority requested {source}:{external_id}", component="worker")
            result = _prepare_requested_applications(
                settings=settings,
                service=service,
                storage=worker_storage,
                telegram_client=telegram_client,
                limit=20,
                dry_run=False,
                print_dry_run_items=False,
                resume_cache_service=worker_resume_cache,
                timing_logger=_component_log("worker") if verbose else None,
                priority_vacancy_keys=priority_keys,
                stop_requested=stop_event.is_set,
            )
            if result.generated_packages == 0 and result.errors_count == 0:
                wakeup_event.wait(timeout=0.5)
                wakeup_event.clear()
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Prepare worker error: {exc}", component="worker")
            wakeup_event.wait(timeout=0.5)
            wakeup_event.clear()
    if verbose:
        _run_log("Worker shutdown requested", component="worker")
        try:
            pending_count = 0
            count_by_status = getattr(worker_storage, "count_by_status", None)
            if callable(count_by_status):
                pending_count = int(
                    count_by_status(
                        chat_id=_telegram_destination_chat_id(settings) if _telegram_destination_chat_id(settings) else "0",
                        status=STATUS_PREPARE_REQUESTED,
                    )
                )
            else:
                pending = worker_storage.list_by_status(
                    chat_id=_telegram_destination_chat_id(settings) if _telegram_destination_chat_id(settings) else "0",
                    status=STATUS_PREPARE_REQUESTED,
                    limit=1000,
                )
                pending_count = len(pending)
            if pending_count == 0:
                _run_log("Queue drained", component="worker")
            else:
                _run_log(f"Pending preparations preserved count={pending_count}", component="worker")
        except Exception as exc:  # noqa: BLE001
            _run_log(f"Queue drain check failed: {exc}", component="worker")
        _run_log("Worker exiting", component="worker")


def _runtime_recover_abandoned_preparations(
    *,
    settings: Settings,
    storage: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
    verbose: bool,
) -> list[tuple[str, str]]:
    recover_preparing = getattr(storage, "recover_abandoned_preparing", None)
    if not callable(recover_preparing):
        return []
    recovered = recover_preparing(
        worker_alive=True,
        timeout_seconds=settings.preparing_recovery_timeout_seconds,
    )
    for source, external_id in recovered:
        if verbose:
            _run_log(f"Runtime recovered abandoned preparation {source}:{external_id}", component="worker")
        _reconcile_recovered_preparation_message(
            storage=storage,
            client=telegram_client,
            chat_id=str(_telegram_destination_chat_id(settings)),
            source=source,
            external_id=external_id,
            auto_retry=True,
        )
        _enqueue_prepare_priority(
            storage=storage,
            source=source,
            external_id=external_id,
            enqueue_reason="runtime_recovery",
            timing_logger=_component_log("worker") if verbose else None,
        )
    return recovered


def _expire_undo_buttons(
    *,
    settings: Settings,
    storage: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
) -> int:
    list_expired = getattr(storage, "list_expired_undo_deliveries", None)
    if not callable(list_expired):
        return 0
    window_seconds = int(settings.undo_window_seconds)
    expired = list_expired(window_seconds=window_seconds, limit=50)
    cleared = 0
    for delivery in expired:
        expected_action_id = delivery.last_action_id
        if not expected_action_id:
            continue
        try:
            get_delivery = getattr(storage, "get_delivery", None)
            current = get_delivery(delivery.source, delivery.external_id) if callable(get_delivery) else None
            if current is None or current.status not in {STATUS_APPLIED, STATUS_SKIPPED}:
                continue
            if current.last_action_id != expected_action_id:
                logger.info(
                    "Undo expiry skipped vacancy=%s:%s reason=stale_action",
                    delivery.source,
                    delivery.external_id,
                )
                continue
            if _undo_still_available(current, window_seconds):
                continue

            title, company, url = _resolve_card_context(
                storage=storage,
                message={"text": "", "reply_markup": {}},
                source=delivery.source,
                external_id=delivery.external_id,
            )
            if not url or int(delivery.message_id) <= 0:
                logger.warning(
                    "Undo expiry skipped vacancy=%s:%s reason=missing_message_context",
                    delivery.source,
                    delivery.external_id,
                )
                continue

            buttons = build_archived_buttons(
                url,
                source=delivery.source,
                external_id=delivery.external_id,
                action_id=None,
                outcome_available=(delivery.status == STATUS_APPLIED),
            )
            try:
                telegram_client.edit_message_reply_markup(
                    chat_id=str(delivery.chat_id),
                    message_id=int(delivery.message_id),
                    buttons=buttons,
                )
            except TelegramMessageNotModifiedError:
                _ = None
            except TelegramRequestError as exc:
                logger.warning(
                    "Undo expiry telegram edit failed vacancy=%s:%s error=%s",
                    delivery.source,
                    delivery.external_id,
                    exc,
                )
                continue

            clear_fn = getattr(storage, "clear_undo_metadata", None)
            if callable(clear_fn):
                clear_fn(
                    source=delivery.source,
                    external_id=delivery.external_id,
                    chat_id=delivery.chat_id,
                    expected_action_id=expected_action_id,
                )
            cleared += 1
            logger.info(
                "Undo button expired vacancy=%s:%s",
                delivery.source,
                delivery.external_id,
            )
            _ = title, company
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Undo expiry reconcile failed vacancy=%s:%s error=%s",
                delivery.source,
                delivery.external_id,
                exc,
            )
    return cleared


def _poll_telegram_actions_once(
    *,
    client: TelegramClient,
    storage: TelegramDeliveryStorage,
    configured_chat_id: str,
    offset: int | None,
    timeout: int,
    resumes_dir: Path | None = None,
    artifacts_dir: Path = Path("data/prepared"),
    resume_cache_service: ResumeCacheService | None = None,
    timing_logger: Callable[[str], None] | None = None,
    undo_window_seconds: int | None = None,
    cleanup_scheduler: "_CleanupScheduler | None" = None,
    allowed_chat_ids: frozenset[str] | None = None,
    application_prepare_service: object | None = None,
    application_prepare_cache: TargetCompanyAnalysisCache | None = None,
    application_prepare_sync: bool = True,
) -> tuple[int | None, int]:
    updates = client.get_updates(offset=offset, timeout=timeout)
    # Stamped once per batch: measures how long an update waited behind the
    # updates ahead of it in the same getUpdates response.
    received_at = time.monotonic()
    next_offset = offset
    prepare_requests = 0
    for update in updates:
        update_id = int(update.get("update_id", 0))
        try:
            if isinstance(update.get("message"), dict):
                _process_text_reply(update["message"], client=client, storage=storage,
                                    allowed_chat_ids=allowed_chat_ids or frozenset({str(configured_chat_id)}),
                                    analysis_cache=application_prepare_cache)
                continue
            callback = update.get("callback_query", {})
            callback_data = callback.get("data", "") if isinstance(callback, dict) else ""
            if isinstance(callback_data, str):
                try:
                    action, _source, _external_id, _action_id = parse_callback_data(callback_data)
                    if action == "prepare":
                        prepare_requests += 1
                except ValueError:
                    _ = None
            _process_callback_update(
                update=update,
                client=client,
                storage=storage,
                configured_chat_id=configured_chat_id,
                allowed_chat_ids=allowed_chat_ids,
                resumes_dir=resumes_dir,
                artifacts_dir=artifacts_dir,
                resume_cache_service=resume_cache_service,
                timing_logger=timing_logger,
                undo_window_seconds=undo_window_seconds,
                received_at=received_at,
                cleanup_scheduler=cleanup_scheduler,
                application_prepare_service=application_prepare_service,
                application_prepare_cache=application_prepare_cache,
                application_prepare_sync=application_prepare_sync,
            )
        except Exception as exc:  # noqa: BLE001
            if timing_logger is not None:
                safe = _format_telegram_error(exc, secrets=[])
                timing_logger(f"Callback processing failed update_id={update_id}: {safe}")
        finally:
            next_offset = max(next_offset or 0, update_id + 1)
    if updates and next_offset is not None:
        storage.set_state("telegram_update_offset", str(next_offset))
    return next_offset, prepare_requests


def _prepare_requested_applications(
    *,
    settings: Settings,
    service: PreparationService,
    storage: TelegramDeliveryStorage,
    telegram_client: TelegramClient | None,
    limit: int,
    dry_run: bool,
    print_dry_run_items: bool,
    resume_cache_service: ResumeCacheService | None = None,
    timing_logger: Callable[[str], None] | None = None,
    priority_vacancy_keys: list[tuple[str, str]] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> PreparationRunResult:
    queue = storage.list_by_status(
        chat_id=_telegram_destination_chat_id(settings) if _telegram_destination_chat_id(settings) else "0",
        status=STATUS_PREPARE_REQUESTED,
        limit=limit,
    )
    queue_items = len(queue)
    ordered_keys: list[tuple[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    for key in priority_vacancy_keys or []:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        ordered_keys.append(key)
    for key in queue:
        if key in seen_keys:
            continue
        seen_keys.add(key)
        ordered_keys.append(key)
    generated_packages = 0
    prepared_successfully = 0
    telegram_sent = 0
    errors_count = 0
    pdf_cached = 0
    pdf_uploaded = 0
    pdf_missing = 0
    pdf_errors = 0

    _ = resume_cache_service

    for source, external_id in ordered_keys:
        if stop_requested is not None and stop_requested():
            if timing_logger is not None:
                timing_logger("Exiting after current task")
            break
        if timing_logger is not None:
            timing_logger(f"Worker preparing {source}:{external_id}")
        one = _PrepareOneResult()
        try:
            if timing_logger is not None:
                timing_logger(f"Worker enter prepare {source}:{external_id}")
            one = _prepare_one_application(
                source=source,
                external_id=external_id,
                settings=settings,
                service=service,
                storage=storage,
                telegram_client=telegram_client,
                dry_run=dry_run,
                print_dry_run_items=print_dry_run_items,
                timing_logger=timing_logger,
            )
            if timing_logger is not None:
                timing_logger(f"Worker leave prepare {source}:{external_id}")
        except Exception as exc:  # noqa: BLE001
            if timing_logger is not None:
                timing_logger(f"Worker prepare exception {source}:{external_id} {type(exc).__name__}: {exc}")
            raise
        except BaseException as exc:  # noqa: BLE001
            if timing_logger is not None:
                timing_logger(f"Worker prepare base-exception {source}:{external_id} {type(exc).__name__}: {exc}")
            raise
        finally:
            if timing_logger is not None:
                timing_logger(f"Worker prepare finally {source}:{external_id}")
        generated_packages += one.generated_packages
        prepared_successfully += one.prepared_successfully
        telegram_sent += one.telegram_sent
        errors_count += one.errors_count
        pdf_cached += one.pdf_cached
        pdf_uploaded += one.pdf_uploaded
        pdf_missing += one.pdf_missing
        pdf_errors += one.pdf_errors
        if stop_requested is not None and stop_requested():
            if timing_logger is not None:
                timing_logger("Shutdown pending after preparation")
                timing_logger("Exiting after current task")
            break

    return PreparationRunResult(
        queue_items=queue_items,
        generated_packages=generated_packages,
        prepared_successfully=prepared_successfully,
        telegram_sent=telegram_sent,
        errors_count=errors_count,
        pdf_cached=pdf_cached,
        pdf_uploaded=pdf_uploaded,
        pdf_missing=pdf_missing,
        pdf_errors=pdf_errors,
    )


def _prepare_one_application(
    *,
    source: str,
    external_id: str,
    settings: Settings,
    service: PreparationService,
    storage: TelegramDeliveryStorage,
    telegram_client: TelegramClient | None,
    dry_run: bool,
    print_dry_run_items: bool,
    timing_logger: Callable[[str], None] | None,
) -> _PrepareOneResult:
    claimed = False
    try:
        if not dry_run:
            get_delivery = getattr(storage, "get_delivery", None)
            claim = getattr(storage, "claim_for_preparation", None)
            current_status = None
            if callable(get_delivery):
                delivery = get_delivery(source, external_id)
                current_status = delivery.status if delivery is not None else None
            if current_status in {STATUS_PREPARED, STATUS_APPLIED, STATUS_SKIPPED, STATUS_PREPARING}:
                if timing_logger is not None:
                    timing_logger(f"Prepare skipped claim {source}:{external_id} status={current_status}")
                return _PrepareOneResult()
            if callable(claim):
                claimed = bool(
                    claim(
                        source=source,
                        external_id=external_id,
                        chat_id=_telegram_destination_chat_id(settings),
                    )
                )
                if not claimed:
                    refreshed = None
                    if callable(get_delivery):
                        row = get_delivery(source, external_id)
                        refreshed = row.status if row is not None else None
                    if timing_logger is not None:
                        timing_logger(f"Prepare skipped claim {source}:{external_id} status={refreshed or 'unknown'}")
                    return _PrepareOneResult()
                if timing_logger is not None:
                    timing_logger(f"Prepare claimed {source}:{external_id}")

        item_started_at = time.monotonic()
        if timing_logger is not None:
            timing_logger(f"Prepare start {source}:{external_id}")
        generation_started_at = time.monotonic()
        try:
            prepared = service.prepare(source=source, external_id=external_id)
        except (
            ApplicationPreparationError,
            LLMRequestError,
            LLMResponseError,
            CoverLetterValidationError,
            PromptLoadError,
            Exception,
        ) as exc:
            if timing_logger is not None:
                timing_logger(
                    f"Prepare failed {source}:{external_id} +{int((time.monotonic() - generation_started_at) * 1000)}ms"
                )
            if not dry_run:
                _mark_preparation_failed(
                    storage=storage,
                    telegram_client=telegram_client,
                    settings=settings,
                    source=source,
                    external_id=external_id,
                    error_message=str(exc),
                    # The selected resume variant, read off the typed
                    # exception attribute when available (see
                    # `ApplicationPreparationError`) -- never parsed back out
                    # of `error_message`.
                    resume_name=getattr(exc, "resume_variant", None),
                    language=None,
                    cover_letter=None,
                    cover_letter_txt_path=None,
                    cover_letter_pdf_path=None,
                    vacancy_title=None,
                    vacancy_company=None,
                    vacancy_url=None,
                    timing_logger=timing_logger,
                )
            elif print_dry_run_items:
                typer.echo(f"FAILED {source}:{external_id} {exc}")
            return _PrepareOneResult(errors_count=1)

        if timing_logger is not None:
            timing_logger(
                f"Prepare generated {source}:{external_id} +{int((time.monotonic() - generation_started_at) * 1000)}ms"
            )
            breakdown = getattr(prepared, "timing_breakdown", None) or {}
            phases = breakdown.get("phases_ms") or {}
            for phase_name in (
                "resume_generation",
                "application_answers",
                "imap_fetch",
                "analysis",
                "cover_letter",
                "validation",
                "serialization",
            ):
                timing_logger(
                    f"Prepare phase {phase_name} {source}:{external_id} +{int(phases.get(phase_name, 0))}ms"
                )
            if breakdown:
                timing_logger(
                    "Prepare timing breakdown "
                    f"llm_calls={breakdown.get('llm_calls')} model={breakdown.get('model')} "
                    f"analysis_cached={breakdown.get('analysis_cached')} "
                    f"total={breakdown.get('total_ms')}ms"
                )
                for event in breakdown.get("llm_events") or []:
                    timing_logger(
                        f"Prepare LLM {event.get('operation')} +{event.get('elapsed_ms')}ms "
                        f"tokens={event.get('total_tokens')}"
                    )

        generated_packages = 1
        if dry_run:
            missing = 1 if prepared.resume_path is None else 0
            if print_dry_run_items:
                _print_prepared_dry_run(prepared)
            return _PrepareOneResult(generated_packages=generated_packages, pdf_missing=missing)

        message_ref = storage.get_message_ref(
            source=source,
            external_id=external_id,
            chat_id=_telegram_destination_chat_id(settings),
        )
        if message_ref is None:
            _mark_preparation_failed(
                storage=storage,
                telegram_client=telegram_client,
                settings=settings,
                source=source,
                external_id=external_id,
                error_message="Original Telegram card is missing.",
                resume_name=prepared.recommended_resume,
                language=prepared.language,
                cover_letter=prepared.cover_letter,
                cover_letter_txt_path=prepared.cover_letter_txt_path,
                cover_letter_pdf_path=prepared.cover_letter_pdf_path,
                vacancy_title=prepared.title,
                vacancy_company=prepared.company,
                vacancy_url=prepared.url,
                timing_logger=timing_logger,
                update_telegram=False,
            )
            return _PrepareOneResult(generated_packages=generated_packages, errors_count=1)

        try:
            telegram_started_at = time.monotonic()
            telegram_client.edit_message_text(  # type: ignore[union-attr]
                chat_id=message_ref[0],
                message_id=message_ref[1],
                text=build_ready_text(
                    title=prepared.title,
                    company=prepared.company,
                    recommended_resume=prepared.recommended_resume,
                ),
                buttons=build_prepared_application_buttons(
                    source=prepared.source,
                    external_id=prepared.external_id,
                    url=prepared.url,
                ),
            )
            if timing_logger is not None:
                timing_logger(
                    f"Prepare phase telegram_update {source}:{external_id} "
                    f"+{int((time.monotonic() - telegram_started_at) * 1000)}ms"
                )
                timing_logger(
                    f"Prepare editMessageText {source}:{external_id} +{int((time.monotonic() - telegram_started_at) * 1000)}ms"
                )
        except TelegramMessageNotModifiedError:
            if timing_logger is not None:
                timing_logger(f"Prepare phase telegram_update {source}:{external_id} +0ms")
            _ = None
        except (TelegramRequestError, ValueError) as exc:
            _mark_preparation_failed(
                storage=storage,
                telegram_client=telegram_client,
                settings=settings,
                source=source,
                external_id=external_id,
                error_message=str(exc),
                resume_name=prepared.recommended_resume,
                language=prepared.language,
                cover_letter=prepared.cover_letter,
                cover_letter_txt_path=prepared.cover_letter_txt_path,
                cover_letter_pdf_path=prepared.cover_letter_pdf_path,
                vacancy_title=prepared.title,
                vacancy_company=prepared.company,
                vacancy_url=prepared.url,
                timing_logger=timing_logger,
                update_telegram=False,
            )
            return _PrepareOneResult(generated_packages=generated_packages, errors_count=1)

        db_started_at = time.monotonic()
        storage.update_status(
            source=source,
            external_id=external_id,
            chat_id=_telegram_destination_chat_id(settings),
            status=STATUS_PREPARED,
        )
        storage.save_preparation(
            source=source,
            external_id=external_id,
            status=STATUS_PREPARED,
            resume_name=prepared.recommended_resume,
            language=prepared.language,
            error_message=None,
            cover_letter=prepared.cover_letter,
            cover_letter_txt_path=prepared.cover_letter_txt_path,
            cover_letter_pdf_path=prepared.cover_letter_pdf_path,
            vacancy_title=prepared.title,
            vacancy_company=prepared.company,
            vacancy_url=prepared.url,
        )
        storage.mark_history_status(
            source=source,
            external_id=external_id,
            status=STATUS_PREPARED,
            timestamp_field="prepared_at",
        )
        if timing_logger is not None:
            timing_logger(
                f"Prepare phase database {source}:{external_id} "
                f"+{int((time.monotonic() - db_started_at) * 1000)}ms"
            )
            timing_logger(
                f"Prepare done {source}:{external_id} total={int((time.monotonic() - item_started_at) * 1000)}ms"
            )
        return _PrepareOneResult(
            generated_packages=generated_packages,
            prepared_successfully=1,
            telegram_sent=1,
        )
    finally:
        if claimed and not dry_run:
            _ensure_preparation_left_preparing(
                storage=storage,
                telegram_client=telegram_client,
                settings=settings,
                source=source,
                external_id=external_id,
                timing_logger=timing_logger,
            )


def _mark_preparation_failed(
    *,
    storage: TelegramDeliveryStorage,
    telegram_client: TelegramClient | None,
    settings: Settings,
    source: str,
    external_id: str,
    error_message: str,
    resume_name: str | None,
    language: str | None,
    cover_letter: str | None,
    cover_letter_txt_path: str | None,
    cover_letter_pdf_path: str | None,
    vacancy_title: str | None,
    vacancy_company: str | None,
    vacancy_url: str | None,
    timing_logger: Callable[[str], None] | None,
    update_telegram: bool = True,
) -> None:
    db_started_at = time.monotonic()
    storage.update_status(
        source=source,
        external_id=external_id,
        chat_id=_telegram_destination_chat_id(settings),
        status=STATUS_PREPARATION_FAILED,
    )
    storage.save_preparation(
        source=source,
        external_id=external_id,
        status=STATUS_PREPARATION_FAILED,
        resume_name=resume_name,
        language=language,
        error_message=error_message,
        cover_letter=cover_letter,
        cover_letter_txt_path=cover_letter_txt_path,
        cover_letter_pdf_path=cover_letter_pdf_path,
        vacancy_title=vacancy_title,
        vacancy_company=vacancy_company,
        vacancy_url=vacancy_url,
    )
    storage.mark_history_status(
        source=source,
        external_id=external_id,
        status=STATUS_PREPARATION_FAILED,
        timestamp_field=None,
    )
    if timing_logger is not None:
        timing_logger(
            f"Prepare phase database {source}:{external_id} "
            f"+{int((time.monotonic() - db_started_at) * 1000)}ms"
        )
    if not update_telegram or telegram_client is None:
        return
    try:
        _reconcile_vacancy_message(
            storage=storage,
            client=telegram_client,
            source=source,
            external_id=external_id,
            chat_id=str(_telegram_destination_chat_id(settings)),
            undo_window_seconds=int(settings.undo_window_seconds),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Primary vacancy message update failed for preparation error: %s:%s (%s)",
            source,
            external_id,
            exc,
        )


def _ensure_preparation_left_preparing(
    *,
    storage: TelegramDeliveryStorage,
    telegram_client: TelegramClient | None,
    settings: Settings,
    source: str,
    external_id: str,
    timing_logger: Callable[[str], None] | None,
) -> None:
    get_delivery = getattr(storage, "get_delivery", None)
    if not callable(get_delivery):
        return
    delivery = get_delivery(source, external_id)
    if delivery is None or delivery.status != STATUS_PREPARING:
        return
    logger.error(
        "Preparation left in PREPARING; forcing PREPARATION_FAILED vacancy=%s:%s",
        source,
        external_id,
    )
    if timing_logger is not None:
        timing_logger(f"Prepare safety-net failed {source}:{external_id} reason=stuck_preparing")
    _mark_preparation_failed(
        storage=storage,
        telegram_client=telegram_client,
        settings=settings,
        source=source,
        external_id=external_id,
        error_message="Preparation interrupted before completion.",
        resume_name=None,
        language=None,
        cover_letter=None,
        cover_letter_txt_path=None,
        cover_letter_pdf_path=None,
        vacancy_title=None,
        vacancy_company=None,
        vacancy_url=None,
        timing_logger=timing_logger,
    )


def _send_processed_to_telegram(
    *,
    processed: list[LinkedInProcessedVacancy],
    deliveries: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
    chat_id: str,
    verbose: bool,
) -> tuple[int, int]:
    report = _send_processed_to_telegram_detailed(
        processed=processed,
        deliveries=deliveries,
        telegram_client=telegram_client,
        chat_id=chat_id,
        verbose=verbose,
    )
    return report.sent, report.already_delivered


def _send_processed_to_telegram_detailed(
    *,
    processed: list[LinkedInProcessedVacancy],
    deliveries: TelegramDeliveryStorage,
    telegram_client: TelegramClient,
    chat_id: str,
    verbose: bool,
) -> TelegramCycleReport:
    eligible = 0
    sent = 0
    already_sent = 0
    send_errors = 0
    verbose_events: list[str] = []
    for item in processed:
        _upsert_history_item(item)
        if item.evaluation is None:
            continue
        decision = item.evaluation.decision.value
        if not _meets_telegram_min_match(decision):
            continue
        eligible += 1
        already_delivered = deliveries.was_sent(item.source, item.external_id, chat_id)
        if already_delivered:
            already_sent += 1
            if verbose:
                verbose_events.append(f"ALREADY_DELIVERED {item.title}")
            continue
        card_evaluation = _resolved_resume_evaluation(item.evaluation)
        warnings, info_items = card_display_sections(card_evaluation)
        card = TelegramVacancyCard(
            source=map_source_to_code(item.source),
            external_id=item.external_id,
            decision=decision,
            title=item.title,
            company=item.company,
            location=item.location,
            url=item.url,
            match_percentage=item.evaluation.match_percentage,
            gaps=item.evaluation.gaps,
            nuances=item.evaluation.nuances,
            warnings=warnings,
            info_items=info_items,
            recommended_resume=card_evaluation.resume_variant or card_evaluation.recommended_resume.value,
            content_completeness=item.content_completeness,
            decision_reason=item.evaluation.decision_reason,
        )
        try:
            message_ref = telegram_client.send_vacancy_card(card)
            deliveries.save_sent(
                source=item.source,
                external_id=item.external_id,
                chat_id=chat_id,
                message_id=message_ref.message_id,
            )
            deliveries.mark_history_status(
                source=item.source,
                external_id=item.external_id,
                status="SENT",
                timestamp_field="sent_at",
            )
            sent += 1
            if verbose:
                verbose_events.append(f"SENT {item.title}")
        except (TelegramRequestError, ValueError) as exc:
            send_errors += 1
            logger.error(
                "Telegram send failed for job %s: %s",
                item.external_id,
                _format_telegram_error(exc, secrets=[]),
            )
    return TelegramCycleReport(
        eligible=eligible,
        already_delivered=already_sent,
        sent=sent,
        send_errors=send_errors,
        verbose_events=verbose_events,
    )
