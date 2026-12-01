"""HH saved-search email collector: read-only IMAP, own checkpoint, durable backlog.

Every extracted vacancy is written to the pending backlog in one transaction
before the HH checkpoint advances; ``collect()`` then returns the due backlog,
so the regular pipeline processes it under the shared analysis limit and
acknowledges each entry only after handling it.

Identity is ``hh-email:<site>-<id>`` (``ru-…`` / ``kz-…``). hh.ru and hh.kz are
not assumed to share one vacancy-ID namespace: a cross-site pair is merged only
inside one batch when the ID, title and employer all match.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field

from app.collectors.email_imap_client import EmailIMAPClient, ImapSyncResult
from app.collectors.hh_email_parser import HHEmailVacancy, parse_hh_email
from app.collectors.vacancy_collector import NormalizedVacancy
from app.storage.imap_checkpoint import ImapCheckpointStorage
from app.storage.pending_vacancies import PendingVacancyStorage

logger = logging.getLogger(__name__)

HH_EMAIL_SOURCE = "hh-email"
_SITE_PREFIX = {"hh.ru": "ru", "hh.kz": "kz"}


@dataclass
class HHEmailCollectReport:
    mode: str = ""
    folder: str = ""
    uidvalidity: str | None = None
    checkpoint_before: int | None = None
    checkpoint_after: int | None = None
    checkpoint_advanced: bool = False
    searched: int = 0
    messages_matched: int = 0
    rejected: int = 0
    parse_errors: int = 0
    extracted: int = 0
    duplicates: int = 0
    cross_site_merged: int = 0
    unique: int = 0
    newly_pending: int = 0
    marked_read: int = 0
    mark_read_failed: int = 0
    classification_counts: dict[str, int] = field(default_factory=dict)
    vacancies: list[NormalizedVacancy] = field(default_factory=list)


def hh_external_id(site: str, vacancy_id: str) -> str:
    return f"{_SITE_PREFIX.get(site, site.replace('.', ''))}-{vacancy_id}"


def _same_card(a: HHEmailVacancy, b: HHEmailVacancy) -> bool:
    def norm(value: str | None) -> str:
        return " ".join((value or "").casefold().split())
    return a.vacancy_id == b.vacancy_id and norm(a.title) == norm(b.title) and norm(a.employer) == norm(b.employer)


def normalize_hh_vacancy(vacancy: HHEmailVacancy, saved_searches: list[dict]) -> NormalizedVacancy:
    location = vacancy.city
    if vacancy.metro:
        location = ", ".join([vacancy.city or "", "м. " + ", ".join(vacancy.metro)]).strip(", ")
    salary = None
    if vacancy.salary is not None:
        salary = {"text": vacancy.salary.text, "min": vacancy.salary.minimum, "max": vacancy.salary.maximum,
                  "currency": vacancy.salary.currency, "currency_code": vacancy.salary.currency_code,
                  "period": vacancy.salary.period}
    metadata = {
        "kind": "hh_email",
        "site": vacancy.site,
        "vacancy_id": vacancy.vacancy_id,
        "city": vacancy.city,
        "metro": list(vacancy.metro),
        "salary": salary,
        "saved_searches": saved_searches,
        # The email time is when HH notified, never the vacancy publication date.
        "notified_at": vacancy.notified_at.isoformat() if vacancy.notified_at else None,
        "publication_date": None,
        "remote_status": "unknown",
        "experience": "unknown",
    }
    queries = list(dict.fromkeys(s["query"] for s in saved_searches if s.get("query")))
    return NormalizedVacancy(
        source=HH_EMAIL_SOURCE,
        external_id=hh_external_id(vacancy.site, vacancy.vacancy_id),
        title=vacancy.title,
        company=vacancy.employer,
        location=location,
        employment=None,
        description="",
        url=vacancy.url,
        published_at=None,
        snippet=vacancy.salary.text if vacancy.salary else None,
        alert_query=" | ".join(queries) or None,
        snippet_source="hh_email_salary" if vacancy.salary else "missing",
        raw_text_preview=json.dumps(metadata, ensure_ascii=False, sort_keys=True),
        content_completeness="MINIMAL",
    )


class HHEmailCollector:
    SOURCE = HH_EMAIL_SOURCE

    def __init__(
        self,
        email_client: EmailIMAPClient,
        checkpoint_storage: ImapCheckpointStorage,
        pending_store: PendingVacancyStorage,
        *,
        bootstrap_lookback_days: int = 2,
        bootstrap_message_limit: int = 50,
        batch_size: int = 100,
        mark_as_read: bool = False,
    ) -> None:
        self._email_client = email_client
        self._checkpoints = checkpoint_storage
        self._pending = pending_store
        self._bootstrap_lookback_days = max(1, int(bootstrap_lookback_days))
        self._bootstrap_message_limit = max(1, int(bootstrap_message_limit))
        self._batch_size = max(1, int(batch_size))
        self._mark_as_read = bool(mark_as_read)
        self.last_report = HHEmailCollectReport()

    def collect(self) -> list[NormalizedVacancy]:
        self.last_report = self._run(persist=True)
        return self._pending.due(self.SOURCE)

    def preview(self) -> HHEmailCollectReport:
        """Read and parse only: no backlog write, no checkpoint change, no flags (read-only mailbox)."""
        return self._run(persist=False)

    def _run(self, *, persist: bool) -> HHEmailCollectReport:
        folder = self._email_client.folder
        checkpoint = self._checkpoints.get(source=self.SOURCE, account_key=self._account_key(), folder=folder)
        before = checkpoint.last_uid if checkpoint else None
        sync: ImapSyncResult = self._email_client.fetch_linkedin_messages_sync(
            checkpoint_uid=before,
            checkpoint_uidvalidity=checkpoint.uidvalidity if checkpoint else None,
            incremental_enabled=True,
            bootstrap_lookback_days=self._bootstrap_lookback_days,
            bootstrap_message_limit=self._bootstrap_message_limit,
            batch_size=self._batch_size,
            rescan=False,
        )
        report = HHEmailCollectReport(
            mode=sync.mode, folder=folder, uidvalidity=sync.uidvalidity, checkpoint_before=before,
            checkpoint_after=sync.checkpoint_after, searched=sync.searched_uids,
            messages_matched=sync.messages_matched, rejected=sync.rejected_sender + sync.rejected_subject,
            classification_counts=dict(sync.classification_counts),
        )
        if sync.uidvalidity_changed:
            logger.warning("HH IMAP UIDVALIDITY changed for folder %s; running bounded bootstrap.", folder)

        cards: dict[str, HHEmailVacancy] = {}
        searches: dict[str, list[dict]] = {}
        processed_uids: list[str] = []  # fully parsed saved-search alerts only
        for raw in sync.messages:
            try:
                parsed = parse_hh_email(raw)
            except Exception as exc:  # noqa: BLE001 - one bad email never blocks the source
                report.parse_errors += 1
                logger.error("HH email parse failed: %s", type(exc).__name__)
                continue
            if parsed.vacancies and not parsed.skipped_blocks:
                processed_uids.append(str(raw.uid))
            for vacancy in parsed.vacancies:
                report.extracted += 1
                key = hh_external_id(vacancy.site, vacancy.vacancy_id)
                twin_site = "hh.kz" if vacancy.site == "hh.ru" else "hh.ru"
                twin = hh_external_id(twin_site, vacancy.vacancy_id)
                if key not in cards and twin in cards and _same_card(cards[twin], vacancy):
                    key = twin
                    report.cross_site_merged += 1
                search = {"id": vacancy.saved_search_id, "query": vacancy.saved_search_query, "site": vacancy.site}
                if key in cards:
                    report.duplicates += 1
                else:
                    cards[key] = vacancy
                    searches[key] = []
                if search not in searches[key]:
                    searches[key].append(search)

        report.unique = len(cards)
        report.vacancies = [normalize_hh_vacancy(cards[key], searches[key]) for key in cards]
        if persist:
            if report.vacancies:
                # Durable before the checkpoint moves: if this write fails, the
                # same messages are read again next cycle.
                report.newly_pending = self._pending.enqueue_many(report.vacancies)
            if sync.checkpoint_after is not None and (
                    before is None or int(sync.checkpoint_after) > int(before) or sync.uidvalidity_changed):
                self._checkpoints.save(source=self.SOURCE, account_key=self._account_key(), folder=folder,
                                       last_uid=int(sync.checkpoint_after), uidvalidity=sync.uidvalidity)
                report.checkpoint_advanced = True
            if self._mark_as_read and processed_uids:
                self._mark_processed(processed_uids, sync.uidvalidity, report)
        return report

    def _mark_processed(self, uids: list[str], uidvalidity: str | None, report: HHEmailCollectReport) -> None:
        """Best effort, after the backlog write: a flag failure loses nothing and re-sends nothing."""
        try:
            report.marked_read = int(self._email_client.mark_messages_seen(uids, expected_uidvalidity=uidvalidity))
        except Exception as exc:  # noqa: BLE001 - vacancies are already durable; mail just stays unread
            report.mark_read_failed = len(uids)
            logger.warning("HH mark-as-read failed for %d message(s): %s; vacancies are safely queued, "
                           "messages stay unread", len(uids), type(exc).__name__)

    def _account_key(self) -> str:
        digest = hashlib.sha256(self._email_client.username.strip().lower().encode("utf-8")).hexdigest()
        return f"sha256:{digest}"
