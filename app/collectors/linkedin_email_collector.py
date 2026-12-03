from __future__ import annotations

import logging
import hashlib
import json
import time
from dataclasses import dataclass, field

from app.collectors.email_imap_client import EmailIMAPClient, ImapSyncResult
from app.collectors.linkedin_email_parser import (
    ParserCardDiagnostic,
    ParserExtractionDiagnostics,
    parse_linkedin_email,
    parse_linkedin_email_with_diagnostics,
)
from app.collectors.linkedin_models import LinkedInEmailVacancy
from app.collectors.title_filter import evaluate_title
from app.collectors.vacancy_collector import NormalizedVacancy, VacancyCollector
from app.models import Decision, VacancyEvaluation
from app.storage.imap_checkpoint import ImapCheckpointStorage
from app.storage.pending_vacancies import PendingVacancyStorage
from app.storage.seen_jobs import SeenJobsStorage
from app.vacancy_analyzer import VacancyAnalyzer

logger = logging.getLogger(__name__)


class UidValidityMismatchError(ValueError):
    """The mailbox UIDVALIDITY differs from the one the UID range was observed under."""


@dataclass(frozen=True)
class LinkedInProcessedVacancy:
    external_id: str
    title: str
    company: str | None
    location: str | None
    url: str
    content_completeness: str
    evaluation: VacancyEvaluation | None
    skipped_by_prefilter: bool = False
    decision_reason: str | None = None
    source: str = "linkedin-email"
    analysis_text: str | None = None
    snippet: str | None = None
    alert_query: str | None = None
    email_subject_context: str | None = None
    email_message_id: str | None = None
    received_at: str | None = None
    snippet_source: str | None = None
    parser_source: str | None = None
    visible_text: str | None = None
    vacancy_json: str | None = None


@dataclass
class LinkedInEmailCollectReport:
    emails_found: int = 0
    vacancies_extracted: int = 0
    unique_vacancies: int = 0
    already_seen: int = 0
    already_delivered: int = 0
    new_vacancies: int = 0
    prepared_cards: int = 0
    sent: int = 0
    send_errors: int = 0
    analyzed: int = 0
    strong_matches: int = 0
    potential_matches: int = 0
    ignored: int = 0
    prefiltered: int = 0
    errors: int = 0
    processed: list[LinkedInProcessedVacancy] = field(default_factory=list)


@dataclass(frozen=True)
class LinkedInSyncDiagnostics:
    sync_mode: str
    checkpoint_before: int | None
    checkpoint_after: int | None
    highest_uid_seen: int | None
    searched_uids: int
    fetch_attempted: int
    fetch_succeeded: int
    decode_succeeded: int
    rejected_sender: int
    rejected_subject: int
    parse_errors: int
    classification_counts: dict[str, int]
    messages_matched: int
    messages_fetched: int
    messages_parsed: int
    vacancies_extracted: int
    search_criteria: str
    rejection_events: list[str]
    classification_events: list[str]
    parser_events: list[str]
    extraction_stats: dict[str, int]
    checkpoint_advanced: bool
    uidvalidity_changed: bool
    timings_ms: dict[str, int]
    no_card_uids: tuple[str, ...] = ()  # parsed messages that contained no job cards


class LinkedInEmailCollector(VacancyCollector):
    SOURCE = "linkedin-email"

    def __init__(
        self,
        email_client: EmailIMAPClient,
        analyzer: VacancyAnalyzer,
        seen_jobs: SeenJobsStorage,
        checkpoint_storage: ImapCheckpointStorage | None = None,
        incremental_enabled: bool = True,
        bootstrap_message_limit: int = 500,
        bootstrap_lookback_days: int = 7,
        batch_size: int = 200,
        pending_store: PendingVacancyStorage | None = None,
    ) -> None:
        self._email_client = email_client
        self._pending_store = pending_store
        self._last_uidvalidity: str | None = None
        self._analyzer = analyzer
        self._seen_jobs = seen_jobs
        self._checkpoint_storage = checkpoint_storage
        self._incremental_enabled = incremental_enabled
        self._bootstrap_message_limit = max(1, int(bootstrap_message_limit))
        self._bootstrap_lookback_days = max(1, int(bootstrap_lookback_days))
        self._batch_size = max(1, int(batch_size))
        self._last_sync_diagnostics = LinkedInSyncDiagnostics(
            sync_mode="bootstrap",
            checkpoint_before=None,
            checkpoint_after=None,
            highest_uid_seen=None,
            searched_uids=0,
            fetch_attempted=0,
            fetch_succeeded=0,
            decode_succeeded=0,
            rejected_sender=0,
            rejected_subject=0,
            parse_errors=0,
            classification_counts={},
            messages_matched=0,
            messages_fetched=0,
            messages_parsed=0,
            vacancies_extracted=0,
            search_criteria="",
            rejection_events=[],
            classification_events=[],
            parser_events=[],
            extraction_stats={},
            checkpoint_advanced=False,
            uidvalidity_changed=False,
            timings_ms={},
        )
        self._last_visible_preview_by_external_id: dict[str, str] = {}

    def collect_and_analyze(
        self,
        *,
        limit: int = 20,
        dry_run: bool = False,
        skip_seen: bool = True,
        analyze_in_dry_run: bool = False,
        mark_seen: bool = True,
        rescan: bool = False,
    ) -> LinkedInEmailCollectReport:
        report = LinkedInEmailCollectReport()
        unique_vacancies, emails_found, parse_errors, extracted = self._collect_unique_vacancies(rescan=rescan)
        report.emails_found = emails_found
        report.errors += parse_errors
        report.vacancies_extracted = extracted
        limited_vacancies = unique_vacancies[:limit]
        report.unique_vacancies = len(limited_vacancies)
        report.new_vacancies = 0

        for vacancy in limited_vacancies:
            is_seen = self._seen_jobs.is_seen(self.SOURCE, vacancy.external_id)
            if is_seen:
                report.already_seen += 1
                if skip_seen:
                    continue
            report.new_vacancies += 1

            title_gate = evaluate_title(vacancy.title)
            vacancy_snapshot = _vacancy_snapshot_fields(vacancy)
            if not title_gate.accepted:
                report.prefiltered += 1
                report.processed.append(
                    LinkedInProcessedVacancy(
                        external_id=vacancy.external_id,
                        title=vacancy.title,
                        company=vacancy.company,
                        location=vacancy.location,
                        url=vacancy.url,
                        content_completeness=vacancy.content_completeness.value,
                        evaluation=None,
                        skipped_by_prefilter=True,
                        decision_reason=title_gate.reason,
                        **vacancy_snapshot,
                    )
                )
                if mark_seen and not dry_run:
                    self._seen_jobs.mark_seen(self.SOURCE, vacancy.external_id)
                continue

            if dry_run and not analyze_in_dry_run:
                report.processed.append(
                    LinkedInProcessedVacancy(
                        external_id=vacancy.external_id,
                        title=vacancy.title,
                        company=vacancy.company,
                        location=vacancy.location,
                        url=vacancy.url,
                        content_completeness=vacancy.content_completeness.value,
                        evaluation=None,
                        decision_reason=None,
                        **vacancy_snapshot,
                    )
                )
                continue

            try:
                evaluation = self._analyzer.analyze(
                    vacancy.to_analysis_text(),
                    content_completeness=vacancy.content_completeness.value,
                )
            except Exception as exc:  # noqa: BLE001
                report.errors += 1
                logger.error("LinkedIn vacancy %s failed: %s", vacancy.external_id, exc)
                continue

            if mark_seen and not dry_run:
                self._seen_jobs.mark_seen(self.SOURCE, vacancy.external_id)
            report.analyzed += 1
            if evaluation.decision == Decision.STRONG_MATCH:
                report.strong_matches += 1
            elif evaluation.decision == Decision.POTENTIAL_MATCH:
                report.potential_matches += 1
            else:
                report.ignored += 1
            report.processed.append(
                LinkedInProcessedVacancy(
                    external_id=vacancy.external_id,
                    title=vacancy.title,
                    company=vacancy.company,
                    location=vacancy.location,
                    url=vacancy.url,
                    content_completeness=vacancy.content_completeness.value,
                    evaluation=evaluation,
                    decision_reason=evaluation.decision_reason,
                    **vacancy_snapshot,
                )
            )

        return report

    def collect(self) -> list[NormalizedVacancy]:
        unique_vacancies, _, _, _ = self._collect_unique_vacancies()
        if self._pending_store is not None:
            # Fresh vacancies were persisted before the checkpoint moved; the
            # pipeline receives the whole due backlog (oldest first) and
            # acknowledges each entry only after handling it.
            return self._pending_store.due(self.SOURCE)
        return [self._normalize(vacancy) for vacancy in unique_vacancies]

    def recover_uid_range(
        self, first_uid: int, last_uid: int, *, expected_uidvalidity: str, dry_run: bool = False,
    ) -> dict[str, int | str]:
        """Queue still-unseen vacancies from an explicit UID range.

        UIDs identify messages only within one UIDVALIDITY, so the value
        recorded when the range was observed is mandatory; on a mismatch no
        message is read and nothing is queued. Never changes the IMAP
        checkpoint, never analyzes and never delivers: the regular run
        processes queued vacancies under its normal limit.
        """
        if self._pending_store is None:
            raise ValueError("Recovery requires the pending vacancy store")
        first, last = int(first_uid), int(last_uid)
        if first < 1 or last < first:
            raise ValueError("UID range must satisfy 1 <= first_uid <= last_uid")
        expected = str(expected_uidvalidity or "").strip()
        if not expected:
            raise ValueError("Recovery requires the UIDVALIDITY recorded for the original range")
        unique_vacancies, emails_found, parse_errors, extracted = self._collect_unique_vacancies(
            uid_range=(first, last), enqueue=False, required_uidvalidity=expected,
        )
        if self._last_uidvalidity != expected:
            raise UidValidityMismatchError(
                f"UIDVALIDITY mismatch: mailbox={self._last_uidvalidity or 'unknown'} expected={expected}; "
                "the UID range no longer identifies the original emails, nothing was read or queued"
            )
        unseen = [v for v in unique_vacancies if not self._seen_jobs.is_seen(self.SOURCE, v.external_id)]
        already_pending = sum(1 for v in unseen if self._pending_store.contains(self.SOURCE, v.external_id))
        enqueued = 0 if dry_run else self._pending_store.enqueue_many(self._normalize(v) for v in unseen)
        return {
            "uidvalidity": expected,
            "emails": emails_found,
            "parse_errors": parse_errors,
            "extracted": extracted,
            "unique": len(unique_vacancies),
            "already_seen": len(unique_vacancies) - len(unseen),
            "already_pending": already_pending,
            "enqueued": enqueued,
        }

    def _normalize(self, vacancy: LinkedInEmailVacancy) -> NormalizedVacancy:
        return NormalizedVacancy(
            source=self.SOURCE,
            external_id=vacancy.external_id,
            title=vacancy.title,
            company=vacancy.company,
            location=vacancy.location,
            employment=None,
            description=vacancy.description_for_normalized(),
            url=vacancy.url,
            published_at=vacancy.received_at.isoformat() if vacancy.received_at else None,
            snippet=vacancy.snippet,
            email_subject_context=vacancy.email_subject_context,
            alert_query=vacancy.alert_query,
            snippet_source=vacancy.snippet_source,
            raw_text_preview=self._last_visible_preview_by_external_id.get(vacancy.external_id),
            content_completeness=vacancy.content_completeness.value,
        )

    def reset_checkpoint(self) -> bool:
        if self._checkpoint_storage is None:
            return False
        return self._checkpoint_storage.reset(
            source=self.SOURCE,
            account_key=self._account_key(),
            folder=self._email_client.folder,
        )

    def last_sync_diagnostics(self) -> LinkedInSyncDiagnostics:
        return self._last_sync_diagnostics

    def raw_text_preview(self, external_id: str) -> str | None:
        return self._last_visible_preview_by_external_id.get(str(external_id))

    def _collect_unique_vacancies(
        self, *, rescan: bool = False, uid_range: tuple[int, int] | None = None, enqueue: bool = True,
        required_uidvalidity: str | None = None,
    ) -> tuple[list[LinkedInEmailVacancy], int, int, int]:
        self._last_visible_preview_by_external_id = {}
        checkpoint_before = None
        checkpoint_uidvalidity = None
        checkpoint = None
        folder = self._email_client.folder if self._checkpoint_storage is not None else ""
        if self._checkpoint_storage is not None:
            checkpoint = self._checkpoint_storage.get(
                source=self.SOURCE,
                account_key=self._account_key(),
                folder=folder,
            )
            if checkpoint is not None:
                checkpoint_before = checkpoint.last_uid
                checkpoint_uidvalidity = checkpoint.uidvalidity

        sync_result: ImapSyncResult
        if self._checkpoint_storage is None:
            raw_messages = self._email_client.fetch_linkedin_messages()
            sync_result = ImapSyncResult(
                mode="bootstrap",
                checkpoint_before=checkpoint_before,
                checkpoint_after=checkpoint_before,
                highest_uid_seen=checkpoint_before,
                uidvalidity=checkpoint_uidvalidity,
                uidvalidity_changed=False,
                searched_uids=len(raw_messages),
                fetch_attempted=len(raw_messages),
                fetch_succeeded=len(raw_messages),
                decode_succeeded=len(raw_messages),
                rejected_sender=0,
                rejected_subject=0,
                classification_counts={},
                messages_matched=len(raw_messages),
                messages_fetched=len(raw_messages),
                search_criteria=f'SINCE "{self._bootstrap_lookback_days}d-legacy"',
                rejection_events=[],
                classification_events=[],
                timings_ms={},
                messages=raw_messages,
            )
        else:
            sync_kwargs = {}
            if uid_range is not None:
                sync_kwargs["uid_range"] = [int(uid_range[0]), int(uid_range[1])]
            if required_uidvalidity is not None:
                sync_kwargs["required_uidvalidity"] = required_uidvalidity
            sync_result = self._email_client.fetch_linkedin_messages_sync(
                checkpoint_uid=checkpoint_before,
                checkpoint_uidvalidity=checkpoint_uidvalidity,
                incremental_enabled=self._incremental_enabled,
                bootstrap_lookback_days=self._bootstrap_lookback_days,
                bootstrap_message_limit=self._bootstrap_message_limit,
                batch_size=self._batch_size,
                rescan=rescan,
                **sync_kwargs,
            )
            raw_messages = sync_result.messages
            self._last_uidvalidity = sync_result.uidvalidity
            if sync_result.uidvalidity_changed:
                logger.warning("LinkedIn IMAP UIDVALIDITY changed for folder %s; running bootstrap sync.", folder)

        unique_vacancies: dict[str, LinkedInEmailVacancy] = {}
        parse_errors = 0
        extracted = 0
        parsed_messages = 0
        parser_events: list[str] = []
        no_card_uids: list[str] = []
        stats_agg = {
            "cards_found": 0,
            "cards_with_description": 0,
            "cards_with_real_snippet": 0,
            "cards_with_promotional_snippet": 0,
            "cards_without_snippet": 0,
            "cards_with_only_title": 0,
        }
        parse_start = time.monotonic()
        for raw_message in raw_messages:
            try:
                vacancies = parse_linkedin_email(raw_message)
            except Exception as exc:  # noqa: BLE001
                parse_errors += 1
                logger.error("LinkedIn email parse failed: %s", exc)
                continue
            diagnostics = _fallback_parser_diagnostics(
                vacancies=vacancies,
                email_subject_context=raw_message.subject,
            )
            try:
                _, richer_diagnostics = parse_linkedin_email_with_diagnostics(raw_message)
                diagnostics = richer_diagnostics
            except Exception:  # noqa: BLE001
                pass

            _accumulate_parser_stats(stats_agg, diagnostics)
            parser_events.extend(_render_parser_events(diagnostics))
            parsed_messages += 1
            extracted += len(vacancies)
            if not vacancies:
                no_card_uids.append(str(raw_message.uid))
            for vacancy in vacancies:
                if vacancy.external_id not in self._last_visible_preview_by_external_id:
                    self._last_visible_preview_by_external_id[vacancy.external_id] = _preview_for_external_id(
                        diagnostics=diagnostics,
                        external_id=vacancy.external_id,
                    )
                if vacancy.external_id not in unique_vacancies:
                    unique_vacancies[vacancy.external_id] = vacancy
        parse_ms = max(0, int((time.monotonic() - parse_start) * 1000))

        if self._pending_store is not None and enqueue and unique_vacancies:
            # Must precede the checkpoint save: if persisting fails, the
            # exception leaves the checkpoint unchanged and the same messages
            # are fetched again next cycle.
            self._pending_store.enqueue_many(self._normalize(v) for v in unique_vacancies.values())

        checkpoint_advanced = False
        checkpoint_start = time.monotonic()
        if (
            self._checkpoint_storage is not None
            and not rescan
            and uid_range is None
            and sync_result.checkpoint_after is not None
            and (
                checkpoint_before is None
                or int(sync_result.checkpoint_after) > int(checkpoint_before)
                or sync_result.uidvalidity_changed
            )
        ):
            self._checkpoint_storage.save(
                source=self.SOURCE,
                account_key=self._account_key(),
                folder=folder,
                last_uid=int(sync_result.checkpoint_after),
                uidvalidity=sync_result.uidvalidity,
            )
            checkpoint_advanced = True
        checkpoint_ms = max(0, int((time.monotonic() - checkpoint_start) * 1000))
        timings = dict(sync_result.timings_ms)
        timings["parse"] = parse_ms
        timings["checkpoint"] = checkpoint_ms

        self._last_sync_diagnostics = LinkedInSyncDiagnostics(
            sync_mode=sync_result.mode,
            checkpoint_before=sync_result.checkpoint_before,
            checkpoint_after=sync_result.checkpoint_after,
            highest_uid_seen=sync_result.highest_uid_seen,
            searched_uids=sync_result.searched_uids,
            fetch_attempted=sync_result.fetch_attempted,
            fetch_succeeded=sync_result.fetch_succeeded,
            decode_succeeded=sync_result.decode_succeeded,
            rejected_sender=sync_result.rejected_sender,
            rejected_subject=sync_result.rejected_subject,
            parse_errors=parse_errors,
            classification_counts=sync_result.classification_counts,
            messages_matched=sync_result.messages_matched,
            messages_fetched=sync_result.messages_fetched,
            messages_parsed=parsed_messages,
            vacancies_extracted=extracted,
            search_criteria=sync_result.search_criteria,
            rejection_events=sync_result.rejection_events,
            classification_events=sync_result.classification_events,
            parser_events=parser_events,
            extraction_stats=stats_agg,
            checkpoint_advanced=checkpoint_advanced,
            uidvalidity_changed=sync_result.uidvalidity_changed,
            timings_ms=timings,
            no_card_uids=tuple(no_card_uids),
        )
        return list(unique_vacancies.values()), len(raw_messages), parse_errors, extracted

    def _account_key(self) -> str:
        username = self._email_client.username.strip().lower()
        digest = hashlib.sha256(username.encode("utf-8")).hexdigest()
        return f"sha256:{digest}"


def _accumulate_parser_stats(stats: dict[str, int], diagnostics: ParserExtractionDiagnostics) -> None:
    stats["cards_found"] += diagnostics.cards_found
    stats["cards_with_description"] += diagnostics.cards_with_description
    stats["cards_with_real_snippet"] += diagnostics.cards_with_real_snippet
    stats["cards_with_promotional_snippet"] += diagnostics.cards_with_promotional_snippet
    stats["cards_without_snippet"] += diagnostics.cards_without_snippet
    stats["cards_with_only_title"] += diagnostics.cards_with_only_title


def _preview_for_external_id(*, diagnostics: ParserExtractionDiagnostics, external_id: str) -> str:
    for card in diagnostics.card_diagnostics:
        if card.external_id == str(external_id):
            return card.visible_text_preview
    return ""


def _render_parser_events(diagnostics: ParserExtractionDiagnostics) -> list[str]:
    events: list[str] = []
    for card in diagnostics.card_diagnostics:
        title = card.title or "<empty>"
        company = card.company or "<empty>"
        alert_context = card.email_subject_context or "<empty>"
        alert_query = card.alert_query or "<empty>"
        events.extend(
            [
                f"CARD card_index={card.card_index} title={title} company={company} alert_context={alert_context}",
                f"alert_query={alert_query}",
                f"CARD_BEGIN {card.card_begin if card.card_begin is not None else 'n/a'}",
                f"CARD_END {card.card_end if card.card_end is not None else 'n/a'}",
                f"TEXT_LENGTH {card.text_length}",
                f"VISIBLE_TEXT_LENGTH {card.visible_text_length}",
                f"VISIBLE_TEXT_PREVIEW {_safe_preview(card.visible_text_preview)}",
                f"snippet_source={card.snippet_source}",
            ]
        )
        if card.promotional_snippet_detected:
            events.append("PROMOTIONAL_SNIPPET_DETECTED")
    return events


def _safe_preview(value: str) -> str:
    text = " ".join((value or "").strip().split())
    if not text:
        return "<empty>"
    if len(text) <= 500:
        return text
    return text[:500]


def _fallback_parser_diagnostics(
    *,
    vacancies: list[LinkedInEmailVacancy],
    email_subject_context: str | None,
) -> ParserExtractionDiagnostics:
    cards: list[ParserCardDiagnostic] = []
    for idx, vacancy in enumerate(vacancies, start=1):
        cards.append(
            ParserCardDiagnostic(
                card_index=idx,
                external_id=vacancy.external_id,
                title=vacancy.title,
                company=vacancy.company,
                email_subject_context=email_subject_context,
                alert_query=vacancy.alert_query,
                snippet_source=vacancy.snippet_source if vacancy.snippet_source else ("missing" if not (vacancy.snippet or "").strip() else "body"),
                promotional_snippet_detected=False,
                card_begin=None,
                card_end=None,
                text_length=0,
                visible_text_length=0,
                visible_text_preview=(vacancy.snippet or "").strip()[:500],
            )
        )
    return ParserExtractionDiagnostics(
        cards_found=len(cards),
        cards_with_description=0,
        cards_with_real_snippet=sum(1 for card in cards if card.snippet_source != "missing"),
        cards_with_promotional_snippet=0,
        cards_without_snippet=sum(1 for card in cards if card.snippet_source == "missing"),
        cards_with_only_title=0,
        card_diagnostics=cards,
    )


def _vacancy_snapshot_fields(vacancy: LinkedInEmailVacancy) -> dict:
    payload = vacancy.to_cache_payload()
    return {
        "analysis_text": payload["analysis_text"],
        "snippet": vacancy.snippet,
        "alert_query": vacancy.alert_query,
        "email_subject_context": vacancy.email_subject_context,
        "email_message_id": vacancy.email_message_id,
        "received_at": payload["received_at"],
        "snippet_source": vacancy.snippet_source,
        "parser_source": vacancy.parser_source.value,
        "visible_text": vacancy.visible_text,
        "vacancy_json": json.dumps(payload, ensure_ascii=False),
    }
