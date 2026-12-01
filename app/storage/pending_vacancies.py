"""Durable backlog of extracted vacancies awaiting pipeline handling.

Email sources advance an irreversible IMAP checkpoint during collection, while
the pipeline analyzes only a bounded number of vacancies per cycle. Vacancies
are enqueued here *before* the checkpoint is saved and removed only after the
pipeline has handled them (analyzed, filtered, already seen or invalid), so a
batch larger than the analysis limit, an analysis failure or a restart never
loses an extracted vacancy.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
import logging
from typing import Callable, Iterable

from app.collectors.vacancy_collector import NormalizedVacancy
from app.storage.seen_jobs import DEFAULT_DB_PATH

RETRY_BASE_SECONDS = 15 * 60
RETRY_MAX_SECONDS = 6 * 60 * 60
_ERROR_MAX_CHARS = 200
_VACANCY_FIELDS = {field.name for field in fields(NormalizedVacancy)}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingCounts:
    total: int
    retrying: int


class PendingVacancyStorage:
    def __init__(self, db_path: Path = DEFAULT_DB_PATH, *, clock: Callable[[], float] = time.time) -> None:
        self._db_path = db_path
        self._clock = clock
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def enqueue_many(self, vacancies: Iterable[NormalizedVacancy]) -> int:
        """Insert or refresh vacancies in one transaction; return newly queued count.

        An existing entry keeps its queue position and retry state; only its
        snapshot is refreshed, so re-extraction never resets or duplicates it.
        A saved evaluation survives only if the analyzer input is unchanged.
        """
        enqueued_at = datetime.now(timezone.utc).isoformat()
        inserted = 0
        with self._connect() as conn:
            for vacancy in vacancies:
                payload = json.dumps(asdict(vacancy), ensure_ascii=False)
                row = conn.execute(
                    "select vacancy_json from pending_vacancies where source = ? and external_id = ?",
                    (vacancy.source, vacancy.external_id),
                ).fetchone()
                if row is not None:
                    previous = _decode(row[0])
                    same_input = previous is not None and previous.to_analysis_text() == vacancy.to_analysis_text()
                    conn.execute(
                        """
                        update pending_vacancies
                        set vacancy_json = ?, evaluation_json = case when ? then evaluation_json else null end
                        where source = ? and external_id = ?
                        """,
                        (payload, int(same_input), vacancy.source, vacancy.external_id),
                    )
                else:
                    conn.execute(
                        """
                        insert into pending_vacancies
                            (source, external_id, vacancy_json, enqueued_at, attempts, next_attempt_at, last_error)
                        values (?, ?, ?, ?, 0, 0, null)
                        """,
                        (vacancy.source, vacancy.external_id, payload, enqueued_at),
                    )
                    inserted += 1
            conn.commit()
        return inserted

    def due(self, source: str) -> list[NormalizedVacancy]:
        """Pending vacancies whose retry time has passed, oldest first."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                select external_id, vacancy_json from pending_vacancies
                where source = ? and next_attempt_at <= ?
                order by rowid
                """,
                (source, self._clock()),
            ).fetchall()
        vacancies = []
        for external_id, payload in rows:
            vacancy = _decode(payload)
            if vacancy is None:
                # Kept for inspection; one bad row must not block the source.
                logger.warning("Pending vacancy %s:%s has an unreadable snapshot; skipped", source, external_id)
                continue
            vacancies.append(vacancy)
        return vacancies

    def save_evaluation(self, source: str, external_id: str, evaluation_json: str) -> None:
        """Durably keep the analyzer result before the vacancy is marked seen."""
        with self._connect() as conn:
            conn.execute(
                "update pending_vacancies set evaluation_json = ? where source = ? and external_id = ?",
                (evaluation_json, source, external_id),
            )
            conn.commit()

    def saved_evaluation(self, source: str, external_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "select evaluation_json from pending_vacancies where source = ? and external_id = ?",
                (source, external_id),
            ).fetchone()
        return row[0] if row and row[0] else None

    def contains(self, source: str, external_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "select 1 from pending_vacancies where source = ? and external_id = ?",
                (source, external_id),
            ).fetchone()
        return row is not None

    def acknowledge(self, source: str, external_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "delete from pending_vacancies where source = ? and external_id = ?",
                (source, external_id),
            )
            conn.commit()

    def record_failure(self, source: str, external_id: str, error: str | None) -> None:
        """Keep the vacancy queued and delay its next attempt with capped backoff."""
        with self._connect() as conn:
            row = conn.execute(
                "select attempts from pending_vacancies where source = ? and external_id = ?",
                (source, external_id),
            ).fetchone()
            if row is None:
                return
            attempts = int(row[0]) + 1
            delay = min(RETRY_BASE_SECONDS * (2 ** (attempts - 1)), RETRY_MAX_SECONDS)
            conn.execute(
                """
                update pending_vacancies set attempts = ?, next_attempt_at = ?, last_error = ?
                where source = ? and external_id = ?
                """,
                (attempts, self._clock() + delay, (error or "unknown error")[:_ERROR_MAX_CHARS], source, external_id),
            )
            conn.commit()

    def counts(self, source: str) -> PendingCounts:
        with self._connect() as conn:
            total, retrying = conn.execute(
                "select count(*), coalesce(sum(attempts > 0), 0) from pending_vacancies where source = ?",
                (source,),
            ).fetchone()
        return PendingCounts(total=int(total), retrying=int(retrying))

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                create table if not exists pending_vacancies (
                    source text not null,
                    external_id text not null,
                    vacancy_json text not null,
                    enqueued_at text not null,
                    attempts integer not null default 0,
                    next_attempt_at real not null default 0,
                    last_error text,
                    evaluation_json text,
                    primary key (source, external_id)
                )
                """
            )
            columns = {row[1] for row in conn.execute("pragma table_info(pending_vacancies)")}
            if "evaluation_json" not in columns:  # table created by the first backlog commit
                conn.execute("alter table pending_vacancies add column evaluation_json text")
            conn.commit()


def _decode(payload: str) -> NormalizedVacancy | None:
    try:
        data = json.loads(payload)
        return NormalizedVacancy(**{k: v for k, v in data.items() if k in _VACANCY_FIELDS})
    except (ValueError, TypeError):
        return None
