from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.storage.seen_jobs import DEFAULT_DB_PATH
from app.telegram.models import (
    ApplicationHistoryRecord,
    ApplicationPreparationRecord,
    TelegramDeliveryRecord,
    TelegramResumeCacheRecord,
)

STATUS_SENT = "SENT"
STATUS_SKIPPED = "SKIPPED"
STATUS_PREPARE_REQUESTED = "PREPARE_REQUESTED"
STATUS_PREPARING = "PREPARING"
STATUS_FAILED = "FAILED"
STATUS_PREPARED = "PREPARED"
STATUS_PREPARATION_FAILED = "PREPARATION_FAILED"
STATUS_APPLIED = "APPLIED"
# Unconfirmed send ownership (message_id 0); never counted as a delivery in history.
STATUS_SEND_PENDING = "SEND_PENDING"
SEND_CLAIM_STALE_SECONDS = 600
# Target Companies send ownership (message_id 0), persisted before the Telegram request. Never taken over
# automatically: PENDING left behind means the sender died mid-send (Telegram may have accepted the card);
# UNCERTAIN means the send raised an ambiguous error. Both resolve only through the operator command.
STATUS_TARGET_SEND_PENDING = "TARGET_SEND_PENDING"
STATUS_TARGET_SEND_UNCERTAIN = "TARGET_SEND_UNCERTAIN"
TARGET_SEND_CLAIM_STATUSES = (STATUS_TARGET_SEND_PENDING, STATUS_TARGET_SEND_UNCERTAIN)
ALLOWED_STATUSES = {
    STATUS_SENT,
    STATUS_SKIPPED,
    STATUS_PREPARE_REQUESTED,
    STATUS_PREPARING,
    STATUS_FAILED,
    STATUS_PREPARED,
    STATUS_PREPARATION_FAILED,
    STATUS_APPLIED,
}
HISTORY_STATUS_FOUND = "FOUND"

# Auxiliary Telegram messages created by the Prepare workflow. A non-null column
# means the message still has to be deleted.
_AUX_MESSAGE_COLUMNS = {
    "resume": "resume_message_id",
    "cover": "cover_letter_message_id",
    "txt": "cover_letter_txt_message_id",
    "pdf": "cover_letter_pdf_message_id",
}


class TelegramDeliveryStorage:
    def outcome_store(self):
        from app.storage.application_outcomes import ApplicationOutcomeStore

        return ApplicationOutcomeStore(self._db_path)

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def was_sent(self, source: str, external_id: str, chat_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                select 1 from telegram_deliveries
                where source = ? and external_id = ? and chat_id = ? and status = ?
                """,
                (source, external_id, str(chat_id), STATUS_SENT),
            ).fetchone()
        return row is not None

    def save_sent(
        self,
        *,
        source: str,
        external_id: str,
        chat_id: str,
        message_id: int,
    ) -> None:
        self._save(
            source=source,
            external_id=external_id,
            chat_id=chat_id,
            message_id=message_id,
            status=STATUS_SENT,
        )

    def update_status(self, *, source: str, external_id: str, chat_id: str, status: str) -> None:
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"Unknown status: {status}")
        with self._connect() as conn:
            conn.execute(
                """
                update telegram_deliveries
                set status = ?
                where source = ? and external_id = ? and chat_id = ?
                """,
                (status, source, external_id, str(chat_id)),
            )
            conn.commit()

    def list_deliveries(
        self,
        *,
        status: str | None = None,
        source: str | None = None,
        limit: int = 50,
    ) -> list[TelegramDeliveryRecord]:
        safe_limit = int(limit)
        if safe_limit < 1:
            safe_limit = 1
        clauses: list[str] = []
        params: list[object] = []
        if status is not None:
            if status not in ALLOWED_STATUSES:
                raise ValueError(f"Unknown status: {status}")
            clauses.append("status = ?")
            params.append(status)
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        where_sql = f" where {' and '.join(clauses)}" if clauses else ""
        sql = (
            "select source, external_id, chat_id, message_id, sent_at, status, "
            "previous_status, last_action, last_action_id, last_action_at "
            f"from telegram_deliveries{where_sql} "
            "order by sent_at desc, external_id desc "
            "limit ?"
        )
        params.append(safe_limit)
        with self._connect() as conn:
            self._ensure_delivery_columns(conn)
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_delivery(row) for row in rows]

    def get_delivery(self, source: str, external_id: str) -> TelegramDeliveryRecord | None:
        with self._connect() as conn:
            self._ensure_delivery_columns(conn)
            row = conn.execute(
                """
                select source, external_id, chat_id, message_id, sent_at, status,
                       previous_status, last_action, last_action_id, last_action_at
                from telegram_deliveries
                where source = ? and external_id = ?
                order by sent_at desc
                limit 1
                """,
                (source, external_id),
            ).fetchone()
        if row is None:
            return None
        return _row_to_delivery(row)

    def set_status(self, source: str, external_id: str, status: str) -> None:
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"Unknown status: {status}")
        with self._connect() as conn:
            cursor = conn.execute(
                """
                update telegram_deliveries
                set status = ?
                where source = ? and external_id = ?
                """,
                (status, source, external_id),
            )
            conn.commit()
        if cursor.rowcount == 0:
            raise KeyError(f"Delivery not found: {source}:{external_id}")

    # ---- standalone cover letters: the exact validated text, one row per generated version

    def _ensure_cover_letters_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            create table if not exists standalone_cover_letters (
                id integer primary key autoincrement,
                source text not null,
                external_id text not null,
                title text,
                company text,
                profile_id text,
                language text not null,
                cover_letter text not null,
                created_at text not null
            )
            """
        )

    def save_standalone_cover_letter(self, *, source: str, external_id: str, title: str | None, company: str | None,
                                     profile_id: str | None, language: str, cover_letter: str) -> int:
        """Persist one generated letter version (text only; documents are rendered on demand)."""
        with self._connect() as conn:
            self._ensure_cover_letters_table(conn)
            cursor = conn.execute(
                "insert into standalone_cover_letters (source, external_id, title, company, profile_id, language, "
                "cover_letter, created_at) values (?, ?, ?, ?, ?, ?, ?, ?)",
                (source, external_id, title, company, profile_id, language, cover_letter,
                 datetime.now(timezone.utc).isoformat()))
            conn.commit()
            return int(cursor.lastrowid)

    def get_standalone_cover_letter(self, letter_id: int) -> dict | None:
        with self._connect() as conn:
            self._ensure_cover_letters_table(conn)
            conn.row_factory = sqlite3.Row
            row = conn.execute("select * from standalone_cover_letters where id = ?", (int(letter_id),)).fetchone()
        return dict(row) if row is not None else None

    def claim_send(self, *, source: str, external_id: str, chat_id: str, status: str = STATUS_SEND_PENDING,
                   stale_after_seconds: int = SEND_CLAIM_STALE_SECONDS) -> bool:
        """Atomically take ownership of one (identity, chat) send; False if another owner or a delivery exists.

        A placeholder row (message_id 0) makes every other sender see the
        identity as delivered. Only a SEND_PENDING claim older than
        stale_after_seconds (its sender died mid-send) may be taken over;
        recovery claims and uncertain outcomes never are.
        """
        now = datetime.now(timezone.utc)
        conn = sqlite3.connect(self._db_path, timeout=10, isolation_level=None)
        try:
            conn.execute("begin immediate")
            row = conn.execute(
                "select message_id, status, sent_at from telegram_deliveries "
                "where source = ? and external_id = ? and chat_id = ?",
                (source, external_id, str(chat_id))).fetchone()
            if row is not None:
                started = _parse_iso_datetime(row[2])
                stale = (row[0] == 0 and row[1] == STATUS_SEND_PENDING and started is not None
                         and (now - started).total_seconds() >= stale_after_seconds)
                if not stale:
                    conn.execute("rollback")
                    return False
            conn.execute(
                "insert or replace into telegram_deliveries (source, external_id, chat_id, message_id, sent_at, status) "
                "values (?, ?, ?, 0, ?, ?)", (source, external_id, str(chat_id), now.isoformat(), status))
            conn.execute("commit")
            return True
        finally:
            conn.close()

    def release_send_claim(self, *, source: str, external_id: str, chat_id: str, status: str = STATUS_SEND_PENDING) -> None:
        """Remove our own unconfirmed claim (never a confirmed delivery)."""
        with self._connect() as conn:
            conn.execute("delete from telegram_deliveries where source = ? and external_id = ? and chat_id = ? "
                         "and message_id = 0 and status = ?", (source, external_id, str(chat_id), status))
            conn.commit()

    def get_send_claim(self, *, source: str, external_id: str, chat_id: str) -> str | None:
        """Status of an unconfirmed send placeholder (message_id 0), or None."""
        with self._connect() as conn:
            row = conn.execute("select status from telegram_deliveries where source = ? and external_id = ? "
                               "and chat_id = ? and message_id = 0", (source, external_id, str(chat_id))).fetchone()
        return row[0] if row else None

    def mark_send_claim_uncertain(self, *, source: str, external_id: str, chat_id: str) -> None:
        with self._connect() as conn:
            conn.execute("update telegram_deliveries set status = ? where source = ? and external_id = ? "
                         "and chat_id = ? and message_id = 0 and status = ?",
                         (STATUS_TARGET_SEND_UNCERTAIN, source, external_id, str(chat_id), STATUS_TARGET_SEND_PENDING))
            conn.commit()

    def list_target_send_claims(self) -> list[tuple[str, str, str, str, str]]:
        """(source, external_id, chat_id, status, claimed_at) of unresolved Target Companies send claims."""
        marks = ",".join("?" * len(TARGET_SEND_CLAIM_STATUSES))
        with self._connect() as conn:
            return [tuple(row) for row in conn.execute(
                f"select source, external_id, chat_id, status, sent_at from telegram_deliveries "
                f"where message_id = 0 and status in ({marks}) order by sent_at", TARGET_SEND_CLAIM_STATUSES)]

    def resolve_target_send_claim(self, *, source: str, external_id: str, chat_id: str, delivered: bool,
                                  message_id: int = 0) -> bool:
        """Operator decision after checking Telegram. Delivered: record SENT (history too); not delivered:
        remove the placeholder so a later ordinary cycle may deliver it. False if no such claim exists."""
        marks = ",".join("?" * len(TARGET_SEND_CLAIM_STATUSES))
        with self._connect() as conn:
            where = (f"where source = ? and external_id = ? and chat_id = ? and message_id = 0 "
                     f"and status in ({marks})")
            params = (source, external_id, str(chat_id), *TARGET_SEND_CLAIM_STATUSES)
            if delivered:
                cursor = conn.execute(f"update telegram_deliveries set status = ?, message_id = ? {where}",
                                      (STATUS_SENT, int(message_id), *params))
            else:
                cursor = conn.execute(f"delete from telegram_deliveries {where}", params)
            conn.commit()
        if cursor.rowcount and delivered:
            self.mark_history_status(source=source, external_id=external_id, status="SENT", timestamp_field="sent_at")
        return cursor.rowcount > 0

    def delete_delivery(self, source: str, external_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                delete from telegram_deliveries
                where source = ? and external_id = ?
                """,
                (source, external_id),
            )
            conn.commit()
        return cursor.rowcount > 0

    def list_by_status(self, *, chat_id: str, status: str, limit: int) -> list[tuple[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                select source, external_id
                from telegram_deliveries
                where chat_id = ? and status = ?
                order by sent_at asc
                limit ?
                """,
                (str(chat_id), status, int(limit)),
            ).fetchall()
        return [(str(source), str(external_id)) for source, external_id in rows]

    def count_by_status(self, *, chat_id: str, status: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                select count(*)
                from telegram_deliveries
                where chat_id = ? and status = ?
                """,
                (str(chat_id), status),
            ).fetchone()
        return int(row[0]) if row is not None else 0

    def claim_for_preparation(self, *, source: str, external_id: str, chat_id: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                update telegram_deliveries
                set status = ?
                where source = ? and external_id = ? and chat_id = ? and status = ?
                """,
                (
                    STATUS_PREPARING,
                    source,
                    external_id,
                    str(chat_id),
                    STATUS_PREPARE_REQUESTED,
                ),
            )
            if cursor.rowcount > 0:
                conn.execute(
                    """
                    insert into application_preparations (
                        source, external_id, prepared_at, resume_name, language, status, error_message, cover_letter,
                        cover_letter_txt_path, cover_letter_pdf_path,
                        vacancy_title, vacancy_company, vacancy_url,
                        resume_message_id, cover_letter_message_id, cover_letter_txt_message_id, cover_letter_pdf_message_id
                    )
                    values (?, ?, ?, null, null, ?, null, null, null, null, null, null, null, null, null, null, null)
                    on conflict(source, external_id) do update set
                        prepared_at = excluded.prepared_at,
                        status = excluded.status,
                        error_message = null
                    """,
                    (
                        source,
                        external_id,
                        now,
                        STATUS_PREPARING,
                    ),
                )
            conn.commit()
        return cursor.rowcount > 0

    def recover_abandoned_preparing(
        self,
        *,
        worker_alive: bool,
        timeout_seconds: int,
    ) -> list[tuple[str, str]]:
        safe_timeout = max(1, int(timeout_seconds))
        now = datetime.now(timezone.utc)
        recovered: list[tuple[str, str]] = []
        with self._connect() as conn:
            rows = conn.execute(
                """
                select d.source, d.external_id, d.chat_id, coalesce(p.prepared_at, d.sent_at) as marker_ts
                from telegram_deliveries d
                left join application_preparations p
                    on p.source = d.source and p.external_id = d.external_id
                where d.status = ?
                """,
                (STATUS_PREPARING,),
            ).fetchall()
            for source, external_id, chat_id, marker_ts in rows:
                should_recover = not worker_alive
                if worker_alive:
                    parsed = _parse_iso_datetime(marker_ts)
                    if parsed is None:
                        should_recover = True
                    else:
                        should_recover = (now - parsed) >= timedelta(seconds=safe_timeout)
                if not should_recover:
                    continue
                cursor = conn.execute(
                    """
                    update telegram_deliveries
                    set status = ?
                    where source = ? and external_id = ? and chat_id = ? and status = ?
                    """,
                    (
                        STATUS_PREPARE_REQUESTED,
                        str(source),
                        str(external_id),
                        str(chat_id),
                        STATUS_PREPARING,
                    ),
                )
                if cursor.rowcount == 0:
                    continue
                conn.execute(
                    """
                    update application_preparations
                    set status = ?
                    where source = ? and external_id = ? and status = ?
                    """,
                    (
                        STATUS_PREPARE_REQUESTED,
                        str(source),
                        str(external_id),
                        STATUS_PREPARING,
                    ),
                )
                conn.execute(
                    """
                    insert into application_history (
                        source, external_id, first_seen_at, current_status
                    )
                    values (?, ?, ?, ?)
                    on conflict(source, external_id) do update set
                        current_status = excluded.current_status
                    """,
                    (
                        str(source),
                        str(external_id),
                        now.isoformat(),
                        STATUS_PREPARE_REQUESTED,
                    ),
                )
                recovered.append((str(source), str(external_id)))
            conn.commit()
        return recovered

    def list_expired_undo_deliveries(
        self,
        *,
        window_seconds: int,
        limit: int = 50,
    ) -> list[TelegramDeliveryRecord]:
        """Return APPLIED/SKIPPED rows whose undo window has elapsed but metadata remains."""
        safe_timeout = max(1, int(window_seconds))
        safe_limit = max(1, int(limit))
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=safe_timeout)
        with self._connect() as conn:
            self._ensure_delivery_columns(conn)
            rows = conn.execute(
                """
                select source, external_id, chat_id, message_id, sent_at, status,
                       previous_status, last_action, last_action_id, last_action_at
                from telegram_deliveries
                where status in (?, ?)
                  and last_action_id is not null
                  and last_action_at is not null
                order by last_action_at asc
                limit ?
                """,
                (STATUS_APPLIED, STATUS_SKIPPED, safe_limit * 5),
            ).fetchall()
        expired: list[TelegramDeliveryRecord] = []
        for row in rows:
            delivery = _row_to_delivery(row)
            action_at = _parse_iso_datetime(delivery.last_action_at)
            if action_at is None or action_at > cutoff:
                continue
            expired.append(delivery)
            if len(expired) >= safe_limit:
                break
        return expired

    def clear_undo_metadata(
        self,
        *,
        source: str,
        external_id: str,
        chat_id: str,
        expected_action_id: str | None = None,
    ) -> bool:
        with self._connect() as conn:
            self._ensure_delivery_columns(conn)
            if expected_action_id:
                cursor = conn.execute(
                    """
                    update telegram_deliveries
                    set previous_status = null,
                        last_action = null,
                        last_action_id = null,
                        last_action_at = null
                    where source = ? and external_id = ? and chat_id = ?
                      and status in (?, ?)
                      and last_action_id = ?
                    """,
                    (
                        source,
                        external_id,
                        str(chat_id),
                        STATUS_APPLIED,
                        STATUS_SKIPPED,
                        expected_action_id,
                    ),
                )
            else:
                cursor = conn.execute(
                    """
                    update telegram_deliveries
                    set previous_status = null,
                        last_action = null,
                        last_action_id = null,
                        last_action_at = null
                    where source = ? and external_id = ? and chat_id = ?
                      and status in (?, ?)
                      and last_action_id is not null
                    """,
                    (source, external_id, str(chat_id), STATUS_APPLIED, STATUS_SKIPPED),
                )
            conn.commit()
        return cursor.rowcount > 0

    def upsert_application_history(
        self,
        *,
        source: str,
        external_id: str,
        title: str | None,
        company: str | None,
        location: str | None,
        url: str | None,
        decision: str | None,
        decision_reason: str | None,
        recommended_resume: str | None,
    ) -> None:
        first_seen_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                insert into application_history (
                    source, external_id, title, company, location, url, decision, decision_reason, recommended_resume, first_seen_at, current_status
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                on conflict(source, external_id) do update set
                    title = coalesce(application_history.title, excluded.title),
                    company = coalesce(application_history.company, excluded.company),
                    location = coalesce(application_history.location, excluded.location),
                    url = coalesce(application_history.url, excluded.url),
                    decision = coalesce(application_history.decision, excluded.decision),
                    decision_reason = coalesce(application_history.decision_reason, excluded.decision_reason),
                    recommended_resume = coalesce(application_history.recommended_resume, excluded.recommended_resume)
                """,
                (
                    source,
                    external_id,
                    title,
                    company,
                    location,
                    url,
                    decision,
                    decision_reason,
                    recommended_resume,
                    first_seen_at,
                    HISTORY_STATUS_FOUND,
                ),
            )
            conn.commit()

    def mark_history_status(
        self,
        *,
        source: str,
        external_id: str,
        status: str,
        timestamp_field: str | None = None,
    ) -> None:
        timestamp_fields = {
            "sent_at",
            "prepared_at",
            "applied_at",
            "skipped_at",
        }
        if timestamp_field is not None and timestamp_field not in timestamp_fields:
            raise ValueError(f"Unsupported history timestamp field: {timestamp_field}")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                insert into application_history (
                    source, external_id, first_seen_at, current_status
                )
                values (?, ?, ?, ?)
                on conflict(source, external_id) do nothing
                """,
                (source, external_id, now, status),
            )
            if timestamp_field is None:
                conn.execute(
                    """
                    update application_history
                    set current_status = ?
                    where source = ? and external_id = ?
                    """,
                    (status, source, external_id),
                )
            else:
                conn.execute(
                    f"""
                    update application_history
                    set current_status = ?, {timestamp_field} = coalesce({timestamp_field}, ?)
                    where source = ? and external_id = ?
                    """,
                    (status, now, source, external_id),
                )
            conn.commit()

    def update_delivery_and_history(
        self,
        *,
        source: str,
        external_id: str,
        chat_id: str,
        delivery_status: str,
        history_status: str,
        timestamp_field: str | None = None,
    ) -> None:
        if delivery_status not in ALLOWED_STATUSES:
            raise ValueError(f"Unknown status: {delivery_status}")
        timestamp_fields = {"sent_at", "prepared_at", "applied_at", "skipped_at"}
        if timestamp_field is not None and timestamp_field not in timestamp_fields:
            raise ValueError(f"Unsupported history timestamp field: {timestamp_field}")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            self._ensure_delivery_columns(conn)
            cursor = conn.execute(
                """
                update telegram_deliveries
                set status = ?
                where source = ? and external_id = ? and chat_id = ?
                """,
                (delivery_status, source, external_id, str(chat_id)),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Delivery not found: {source}:{external_id}:{chat_id}")
            conn.execute(
                """
                insert into application_history (
                    source, external_id, first_seen_at, current_status
                )
                values (?, ?, ?, ?)
                on conflict(source, external_id) do nothing
                """,
                (source, external_id, now, history_status),
            )
            if timestamp_field is None:
                conn.execute(
                    """
                    update application_history
                    set current_status = ?
                    where source = ? and external_id = ?
                    """,
                    (history_status, source, external_id),
                )
            else:
                conn.execute(
                    f"""
                    update application_history
                    set current_status = ?, {timestamp_field} = coalesce({timestamp_field}, ?)
                    where source = ? and external_id = ?
                    """,
                    (history_status, now, source, external_id),
                )
            conn.commit()

    def apply_terminal_action(
        self,
        *,
        source: str,
        external_id: str,
        chat_id: str,
        new_status: str,
        previous_status: str,
        action: str,
        action_id: str | None = None,
    ) -> str:
        """Mark vacancy APPLIED/SKIPPED and store undo metadata. Returns action_id."""
        if new_status not in {STATUS_APPLIED, STATUS_SKIPPED}:
            raise ValueError(f"Unsupported terminal status: {new_status}")
        if previous_status not in ALLOWED_STATUSES:
            raise ValueError(f"Unknown previous status: {previous_status}")
        token = (action_id or secrets.token_hex(4)).strip()
        now = datetime.now(timezone.utc).isoformat()
        timestamp_field = "applied_at" if new_status == STATUS_APPLIED else "skipped_at"
        with self._connect() as conn:
            self._ensure_delivery_columns(conn)
            # The CLI guards repeated taps too, but concurrent callbacks can
            # read SENT before either writes. Keep the Applied token/attempt
            # stable so its existing Undo still reverses that same mark.
            conn.execute("begin immediate")
            existing = conn.execute("""select status, last_action_id from telegram_deliveries
                where source=? and external_id=? and chat_id=?""", (source, external_id, str(chat_id))).fetchone()
            if new_status == STATUS_APPLIED and existing and existing[0] == STATUS_APPLIED:
                return existing[1] or token
            cursor = conn.execute(
                """
                update telegram_deliveries
                set status = ?,
                    previous_status = ?,
                    last_action = ?,
                    last_action_id = ?,
                    last_action_at = ?
                where source = ? and external_id = ? and chat_id = ?
                """,
                (
                    new_status,
                    previous_status,
                    action,
                    token,
                    now,
                    source,
                    external_id,
                    str(chat_id),
                ),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Delivery not found: {source}:{external_id}:{chat_id}")
            conn.execute(
                """
                insert into application_history (
                    source, external_id, first_seen_at, current_status
                )
                values (?, ?, ?, ?)
                on conflict(source, external_id) do nothing
                """,
                (source, external_id, now, new_status),
            )
            conn.execute(
                f"""
                update application_history
                set current_status = ?, {timestamp_field} = coalesce({timestamp_field}, ?)
                where source = ? and external_id = ?
                """,
                (new_status, now, source, external_id),
            )
            if new_status == STATUS_APPLIED:
                from app.storage.application_outcomes import ensure_attempt

                ensure_attempt(conn, source, external_id, now=now, action_id=token)
            conn.commit()
        return token

    def undo_terminal_action(
        self,
        *,
        source: str,
        external_id: str,
        chat_id: str,
        expected_action_id: str,
    ) -> tuple[str, str | None]:
        """
        Restore previous_status if action_id matches.

        Returns (result_code, restored_status).
        result_code: ok | already_undone | stale_action | no_previous_status | not_found
        """
        with self._connect() as conn:
            self._ensure_delivery_columns(conn)
            row = conn.execute(
                """
                select status, previous_status, last_action_id, last_action_at
                from telegram_deliveries
                where source = ? and external_id = ? and chat_id = ?
                """,
                (source, external_id, str(chat_id)),
            ).fetchone()
            if row is None:
                return "not_found", None
            current_status = str(row[0])
            previous_status = str(row[1]) if row[1] is not None else None
            last_action_id = str(row[2]) if row[2] is not None else None
            if previous_status is None or last_action_id is None:
                return "already_undone", None
            if last_action_id != expected_action_id:
                return "stale_action", None
            if previous_status not in ALLOWED_STATUSES:
                return "no_previous_status", None
            if current_status == STATUS_APPLIED:
                from app.storage.application_outcomes import link_legacy_applied_mark

                link_legacy_applied_mark(conn, source, external_id, datetime.now(timezone.utc).isoformat(),
                                         expected_action_id=expected_action_id)
            conn.execute(
                """
                update telegram_deliveries
                set status = ?,
                    previous_status = null,
                    last_action = null,
                    last_action_id = null,
                    last_action_at = null
                where source = ? and external_id = ? and chat_id = ?
                """,
                (previous_status, source, external_id, str(chat_id)),
            )
            conn.execute(
                """
                update application_history
                set current_status = ?
                where source = ? and external_id = ?
                """,
                (previous_status, source, external_id),
            )
            if current_status == STATUS_APPLIED:
                from app.storage.application_outcomes import undo_applied_attempt

                undo_applied_attempt(conn, source, external_id, expected_action_id,
                                     datetime.now(timezone.utc).isoformat())
            conn.commit()
        _ = current_status
        return "ok", previous_status

    def get_history_first_seen(self, source: str, external_id: str) -> str | None:
        """First-discovery time (UTC ISO). application_history.first_seen_at is never overwritten."""
        with self._connect() as conn:
            row = conn.execute(
                "select first_seen_at from application_history where source = ? and external_id = ?",
                (source, external_id),
            ).fetchone()
        return str(row[0]) if row is not None and row[0] else None

    def get_history_status(self, source: str, external_id: str) -> str | None:
        """Return application_history.current_status for this vacancy identity."""
        with self._connect() as conn:
            row = conn.execute(
                """
                select current_status from application_history
                where source = ? and external_id = ?
                """,
                (source, external_id),
            ).fetchone()
        if row is None:
            return None
        return str(row[0])

    def list_application_history(
        self,
        *,
        status: str | None = None,
        source: str | None = None,
        company: str | None = None,
        limit: int = 50,
    ) -> list[ApplicationHistoryRecord]:
        from app.storage.application_reporting import ApplicationReportReader

        rows = ApplicationReportReader(self._db_path).history(
            status=status, source=source, company=company, limit=max(1, int(limit)))
        fields = ApplicationHistoryRecord.__dataclass_fields__
        return [ApplicationHistoryRecord(**{field: row.get(field) for field in fields}) for row in rows]

    def get_application_stats(self, *, days: int | None = 30, source: str | None = None) -> dict:
        from app.storage.application_reporting import ApplicationReportReader

        report = ApplicationReportReader(self._db_path).stats(days=days, source=source)
        milestones = report["first_milestones_in_period"]
        # Preserve count keys for callers; their definitions are explicitly
        # first recorded milestones. Prepare-request event totals are unknown.
        return {**report, "found": milestones["history_recorded"], "sent": milestones["sent"],
                "prepared": milestones["prepared"], "applied": milestones["applied_mark"],
                "skipped": milestones["skipped_mark"], "prepare_requested": None,
                "top_companies": sorted([(key, group["first_milestones_in_period"]["history_recorded"])
                    for key, group in report["breakdowns"]["employer"].items()
                    if key != "unknown" and group["first_milestones_in_period"]["history_recorded"]],
                    key=lambda item: (-item[1], item[0]))[:5] if milestones["history_recorded"] is not None else None,
                "top_resumes": sorted([(key, group["first_milestones_in_period"]["history_recorded"])
                    for key, group in report["breakdowns"]["recommended_resume"].items()
                    if key != "unknown" and group["first_milestones_in_period"]["history_recorded"]],
                    key=lambda item: (-item[1], item[0]))[:5] if milestones["history_recorded"] is not None else None}

    def get_resume_cache(self, resume_name: str) -> TelegramResumeCacheRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                select resume_name, file_path, file_mtime_ns, file_size, telegram_file_id, telegram_file_unique_id, cached_at
                from telegram_resume_cache
                where resume_name = ?
                """,
                (resume_name,),
            ).fetchone()
        if row is None:
            return None
        return TelegramResumeCacheRecord(
            resume_name=str(row[0]),
            file_path=str(row[1]),
            file_mtime_ns=int(row[2]),
            file_size=int(row[3]),
            telegram_file_id=str(row[4]),
            telegram_file_unique_id=str(row[5]) if row[5] is not None else None,
            cached_at=str(row[6]),
        )

    def save_resume_cache(
        self,
        *,
        resume_name: str,
        file_path: str,
        file_mtime_ns: int,
        file_size: int,
        telegram_file_id: str,
        telegram_file_unique_id: str | None,
    ) -> None:
        cached_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                insert into telegram_resume_cache (
                    resume_name, file_path, file_mtime_ns, file_size, telegram_file_id, telegram_file_unique_id, cached_at
                )
                values (?, ?, ?, ?, ?, ?, ?)
                on conflict(resume_name) do update set
                    file_path = excluded.file_path,
                    file_mtime_ns = excluded.file_mtime_ns,
                    file_size = excluded.file_size,
                    telegram_file_id = excluded.telegram_file_id,
                    telegram_file_unique_id = excluded.telegram_file_unique_id,
                    cached_at = excluded.cached_at
                """,
                (
                    resume_name,
                    file_path,
                    int(file_mtime_ns),
                    int(file_size),
                    telegram_file_id,
                    telegram_file_unique_id,
                    cached_at,
                ),
            )
            conn.commit()

    def delete_resume_cache(self, resume_name: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "delete from telegram_resume_cache where resume_name = ?",
                (resume_name,),
            )
            conn.commit()
        return cursor.rowcount > 0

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
    ) -> None:
        cached_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            self._ensure_prepare_cache_columns(conn)
            conn.execute(
                """
                insert into vacancy_prepare_cache (
                    source, external_id, evaluation_json, analysis_text,
                    title, company, location, url, content_completeness, snippet,
                    alert_query, email_subject_context, email_message_id, received_at,
                    snippet_source, parser_source, visible_text, vacancy_json, cached_at
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                on conflict(source, external_id) do update set
                    evaluation_json = case
                        when excluded.evaluation_json is not null and length(excluded.evaluation_json) > 0
                        then excluded.evaluation_json
                        else vacancy_prepare_cache.evaluation_json
                    end,
                    analysis_text = excluded.analysis_text,
                    title = excluded.title,
                    company = excluded.company,
                    location = excluded.location,
                    url = excluded.url,
                    content_completeness = excluded.content_completeness,
                    snippet = excluded.snippet,
                    alert_query = excluded.alert_query,
                    email_subject_context = excluded.email_subject_context,
                    email_message_id = excluded.email_message_id,
                    received_at = excluded.received_at,
                    snippet_source = excluded.snippet_source,
                    parser_source = excluded.parser_source,
                    visible_text = excluded.visible_text,
                    vacancy_json = case
                        when excluded.vacancy_json is not null and length(excluded.vacancy_json) > 0
                        then excluded.vacancy_json
                        else vacancy_prepare_cache.vacancy_json
                    end,
                    cached_at = excluded.cached_at
                """,
                (
                    source,
                    external_id,
                    evaluation_json or "",
                    analysis_text,
                    title,
                    company,
                    location,
                    url,
                    content_completeness,
                    snippet,
                    alert_query,
                    email_subject_context,
                    email_message_id,
                    received_at,
                    snippet_source,
                    parser_source,
                    visible_text,
                    vacancy_json,
                    cached_at,
                ),
            )
            conn.commit()

    def list_prepare_cache_ids_since(self, source: str, since_iso: str) -> list[str]:
        """Identities analyzed or refreshed since `since_iso` (UTC ISO), newest first."""
        with self._connect() as conn:
            self._ensure_prepare_cache_columns(conn)
            rows = conn.execute(
                """
                select external_id from vacancy_prepare_cache
                where source = ? and cached_at >= ? and evaluation_json is not null
                order by cached_at desc
                """,
                (source, since_iso),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def get_prepare_cache(self, source: str, external_id: str) -> dict | None:
        with self._connect() as conn:
            self._ensure_prepare_cache_columns(conn)
            row = conn.execute(
                """
                select
                    source, external_id, evaluation_json, analysis_text,
                    title, company, location, url, content_completeness, snippet, cached_at,
                    alert_query, email_subject_context, email_message_id, received_at,
                    snippet_source, parser_source, visible_text, vacancy_json
                from vacancy_prepare_cache
                where source = ? and external_id = ?
                """,
                (source, external_id),
            ).fetchone()
        if row is None:
            return None
        evaluation_json = row[2]
        return {
            "source": str(row[0]),
            "external_id": str(row[1]),
            "evaluation_json": str(evaluation_json) if evaluation_json not in (None, "") else None,
            "analysis_text": str(row[3]),
            "title": str(row[4]) if row[4] is not None else None,
            "company": str(row[5]) if row[5] is not None else None,
            "location": str(row[6]) if row[6] is not None else None,
            "url": str(row[7]) if row[7] is not None else None,
            "content_completeness": str(row[8]) if row[8] is not None else None,
            "snippet": str(row[9]) if row[9] is not None else None,
            "cached_at": str(row[10]),
            "alert_query": str(row[11]) if row[11] is not None else None,
            "email_subject_context": str(row[12]) if row[12] is not None else None,
            "email_message_id": str(row[13]) if row[13] is not None else None,
            "received_at": str(row[14]) if row[14] is not None else None,
            "snippet_source": str(row[15]) if row[15] is not None else None,
            "parser_source": str(row[16]) if row[16] is not None else None,
            "visible_text": str(row[17]) if row[17] is not None else None,
            "vacancy_json": str(row[18]) if row[18] is not None else None,
        }

    def list_resume_cache(self) -> list[TelegramResumeCacheRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                select resume_name, file_path, file_mtime_ns, file_size, telegram_file_id, telegram_file_unique_id, cached_at
                from telegram_resume_cache
                order by resume_name asc
                """
            ).fetchall()
        return [
            TelegramResumeCacheRecord(
                resume_name=str(row[0]),
                file_path=str(row[1]),
                file_mtime_ns=int(row[2]),
                file_size=int(row[3]),
                telegram_file_id=str(row[4]),
                telegram_file_unique_id=str(row[5]) if row[5] is not None else None,
                cached_at=str(row[6]),
            )
            for row in rows
        ]

    def save_preparation(
        self,
        *,
        source: str,
        external_id: str,
        status: str,
        resume_name: str | None,
        language: str | None,
        error_message: str | None,
        cover_letter: str | None = None,
        cover_letter_txt_path: str | None = None,
        cover_letter_pdf_path: str | None = None,
        vacancy_title: str | None = None,
        vacancy_company: str | None = None,
        vacancy_url: str | None = None,
        resume_message_id: int | None = None,
        cover_letter_message_id: int | None = None,
        cover_letter_txt_message_id: int | None = None,
        cover_letter_pdf_message_id: int | None = None,
    ) -> None:
        prepared_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                insert into application_preparations (
                    source, external_id, prepared_at, resume_name, language, status, error_message, cover_letter,
                    cover_letter_txt_path, cover_letter_pdf_path,
                    vacancy_title, vacancy_company, vacancy_url,
                    resume_message_id, cover_letter_message_id, cover_letter_txt_message_id, cover_letter_pdf_message_id
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                on conflict(source, external_id) do update set
                    prepared_at = excluded.prepared_at,
                    resume_name = excluded.resume_name,
                    language = excluded.language,
                    status = excluded.status,
                    error_message = excluded.error_message,
                    cover_letter = excluded.cover_letter,
                    cover_letter_txt_path = excluded.cover_letter_txt_path,
                    cover_letter_pdf_path = excluded.cover_letter_pdf_path,
                    vacancy_title = excluded.vacancy_title,
                    vacancy_company = excluded.vacancy_company,
                    vacancy_url = excluded.vacancy_url,
                    resume_message_id = coalesce(excluded.resume_message_id, application_preparations.resume_message_id),
                    cover_letter_message_id = coalesce(excluded.cover_letter_message_id, application_preparations.cover_letter_message_id),
                    cover_letter_txt_message_id = coalesce(excluded.cover_letter_txt_message_id, application_preparations.cover_letter_txt_message_id),
                    cover_letter_pdf_message_id = coalesce(excluded.cover_letter_pdf_message_id, application_preparations.cover_letter_pdf_message_id)
                """,
                (
                    source,
                    external_id,
                    prepared_at,
                    resume_name,
                    language,
                    status,
                    error_message,
                    cover_letter,
                    cover_letter_txt_path,
                    cover_letter_pdf_path,
                    vacancy_title,
                    vacancy_company,
                    vacancy_url,
                    int(resume_message_id) if resume_message_id is not None else None,
                    int(cover_letter_message_id) if cover_letter_message_id is not None else None,
                    int(cover_letter_txt_message_id) if cover_letter_txt_message_id is not None else None,
                    int(cover_letter_pdf_message_id) if cover_letter_pdf_message_id is not None else None,
                ),
            )
            conn.commit()

    def get_preparation(self, source: str, external_id: str) -> ApplicationPreparationRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                select source, external_id, prepared_at, resume_name, language, status, error_message, cover_letter,
                       cover_letter_txt_path, cover_letter_pdf_path,
                       vacancy_title, vacancy_company, vacancy_url,
                       resume_message_id, cover_letter_message_id, cover_letter_txt_message_id, cover_letter_pdf_message_id
                from application_preparations
                where source = ? and external_id = ?
                """,
                (source, external_id),
            ).fetchone()
        if row is None:
            return None
        return ApplicationPreparationRecord(
            source=str(row[0]),
            external_id=str(row[1]),
            prepared_at=str(row[2]) if row[2] is not None else None,
            resume_name=str(row[3]) if row[3] is not None else None,
            language=str(row[4]) if row[4] is not None else None,
            status=str(row[5]),
            error_message=str(row[6]) if row[6] is not None else None,
            cover_letter=str(row[7]) if row[7] is not None else None,
            cover_letter_txt_path=str(row[8]) if row[8] is not None else None,
            cover_letter_pdf_path=str(row[9]) if row[9] is not None else None,
            vacancy_title=str(row[10]) if row[10] is not None else None,
            vacancy_company=str(row[11]) if row[11] is not None else None,
            vacancy_url=str(row[12]) if row[12] is not None else None,
            resume_message_id=int(row[13]) if row[13] is not None else None,
            cover_letter_message_id=int(row[14]) if row[14] is not None else None,
            cover_letter_txt_message_id=int(row[15]) if row[15] is not None else None,
            cover_letter_pdf_message_id=int(row[16]) if row[16] is not None else None,
        )

    def set_preparation_aux_message_id(
        self,
        *,
        source: str,
        external_id: str,
        resume_message_id: int | None = None,
        cover_letter_message_id: int | None = None,
        cover_letter_txt_message_id: int | None = None,
        cover_letter_pdf_message_id: int | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                update application_preparations
                set
                    resume_message_id = coalesce(?, resume_message_id),
                    cover_letter_message_id = coalesce(?, cover_letter_message_id),
                    cover_letter_txt_message_id = coalesce(?, cover_letter_txt_message_id),
                    cover_letter_pdf_message_id = coalesce(?, cover_letter_pdf_message_id)
                where source = ? and external_id = ?
                """,
                (
                    int(resume_message_id) if resume_message_id is not None else None,
                    int(cover_letter_message_id) if cover_letter_message_id is not None else None,
                    int(cover_letter_txt_message_id) if cover_letter_txt_message_id is not None else None,
                    int(cover_letter_pdf_message_id) if cover_letter_pdf_message_id is not None else None,
                    source,
                    external_id,
                ),
            )
            conn.commit()

    def clear_preparation_aux_message_id(self, *, source: str, external_id: str, kind: str) -> None:
        column = _AUX_MESSAGE_COLUMNS.get(kind)
        if column is None:
            raise ValueError(f"Unknown auxiliary message kind: {kind}")
        with self._connect() as conn:
            conn.execute(
                f"""
                update application_preparations
                set {column} = null
                where source = ? and external_id = ?
                """,
                (source, external_id),
            )
            conn.commit()

    def list_pending_aux_cleanups(self, *, limit: int = 50) -> list[tuple[str, str, str]]:
        """Terminal deliveries whose preparation still holds undeleted message ids."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                select d.source, d.external_id, d.chat_id
                from application_preparations p
                join telegram_deliveries d
                    on d.source = p.source and d.external_id = p.external_id
                where d.status in (?, ?)
                  and (
                        p.resume_message_id is not null
                     or p.cover_letter_message_id is not null
                     or p.cover_letter_txt_message_id is not null
                     or p.cover_letter_pdf_message_id is not null
                  )
                order by d.source, d.external_id
                limit ?
                """,
                (STATUS_APPLIED, STATUS_SKIPPED, int(limit)),
            ).fetchall()
        return [(str(row[0]), str(row[1]), str(row[2])) for row in rows]

    def clear_preparation_aux_message_ids(self, *, source: str, external_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                update application_preparations
                set resume_message_id = null,
                    cover_letter_message_id = null,
                    cover_letter_txt_message_id = null,
                    cover_letter_pdf_message_id = null
                where source = ? and external_id = ?
                """,
                (source, external_id),
            )
            conn.commit()

    def get_history_title_company_url(self, source: str, external_id: str) -> tuple[str | None, str | None, str | None]:
        with self._connect() as conn:
            row = conn.execute(
                """
                select title, company, url
                from application_history
                where source = ? and external_id = ?
                limit 1
                """,
                (source, external_id),
            ).fetchone()
        if row is None:
            return None, None, None
        return (
            str(row[0]) if row[0] is not None else None,
            str(row[1]) if row[1] is not None else None,
            str(row[2]) if row[2] is not None else None,
        )

    def get_message_ref(self, *, source: str, external_id: str, chat_id: str) -> tuple[str, int] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                select chat_id, message_id
                from telegram_deliveries
                where source = ? and external_id = ? and chat_id = ?
                """,
                (source, external_id, str(chat_id)),
            ).fetchone()
        if row is None:
            return None
        return str(row[0]), int(row[1])

    def get_state(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("select value from telegram_state where key = ?", (key,)).fetchone()
        if row is None:
            return None
        return str(row[0])

    def set_state(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                insert into telegram_state (key, value) values (?, ?)
                on conflict(key) do update set value = excluded.value
                """,
                (key, value),
            )
            conn.commit()

    def _save(
        self,
        *,
        source: str,
        external_id: str,
        chat_id: str,
        message_id: int,
        status: str,
    ) -> None:
        sent_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                insert or replace into telegram_deliveries (
                    source, external_id, chat_id, message_id, sent_at, status
                )
                values (?, ?, ?, ?, ?, ?)
                """,
                (source, external_id, str(chat_id), int(message_id), sent_at, status),
            )
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                create table if not exists telegram_deliveries (
                    source text not null,
                    external_id text not null,
                    chat_id text not null,
                    message_id integer not null,
                    sent_at text not null,
                    status text not null,
                    previous_status text,
                    last_action text,
                    last_action_id text,
                    last_action_at text,
                    primary key (source, external_id, chat_id)
                )
                """
            )
            self._ensure_delivery_columns(conn)
            conn.execute(
                """
                create table if not exists telegram_state (
                    key text primary key,
                    value text not null
                )
                """
            )
            conn.execute(
                """
                create table if not exists application_preparations (
                    source text not null,
                    external_id text not null,
                    prepared_at text,
                    resume_name text,
                    language text,
                    status text not null,
                    error_message text,
                    cover_letter text,
                    cover_letter_txt_path text,
                    cover_letter_pdf_path text,
                    vacancy_title text,
                    vacancy_company text,
                    vacancy_url text,
                    resume_message_id integer,
                    cover_letter_message_id integer,
                    cover_letter_txt_message_id integer,
                    cover_letter_pdf_message_id integer,
                    primary key (source, external_id)
                )
                """
            )
            self._ensure_preparation_columns(conn)
            conn.execute(
                """
                create table if not exists telegram_resume_cache (
                    resume_name text primary key,
                    file_path text not null,
                    file_mtime_ns integer not null,
                    file_size integer not null,
                    telegram_file_id text not null,
                    telegram_file_unique_id text,
                    cached_at text not null
                )
                """
            )
            conn.execute(
                """
                create table if not exists application_history (
                    source text not null,
                    external_id text not null,
                    title text,
                    company text,
                    location text,
                    url text,
                    decision text,
                    decision_reason text,
                    recommended_resume text,
                    first_seen_at text not null,
                    sent_at text,
                    prepared_at text,
                    applied_at text,
                    skipped_at text,
                    current_status text not null,
                    primary key (source, external_id)
                )
                """
            )
            self._ensure_history_columns(conn)
            conn.execute(
                """
                create table if not exists vacancy_prepare_cache (
                    source text not null,
                    external_id text not null,
                    evaluation_json text,
                    analysis_text text not null,
                    title text,
                    company text,
                    location text,
                    url text,
                    content_completeness text,
                    snippet text,
                    alert_query text,
                    email_subject_context text,
                    email_message_id text,
                    received_at text,
                    snippet_source text,
                    parser_source text,
                    visible_text text,
                    vacancy_json text,
                    cached_at text not null,
                    primary key (source, external_id)
                )
                """
            )
            self._ensure_prepare_cache_columns(conn)
            from app.storage.application_outcomes import ensure_outcome_schema

            ensure_outcome_schema(conn)
            conn.commit()

    def _ensure_delivery_columns(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("pragma table_info(telegram_deliveries)").fetchall()
        if not rows:
            return
        existing = {str(row[1]) for row in rows}
        extra_columns = {
            "previous_status": "text",
            "last_action": "text",
            "last_action_id": "text",
            "last_action_at": "text",
        }
        for name, type_name in extra_columns.items():
            if name in existing:
                continue
            conn.execute(f"alter table telegram_deliveries add column {name} {type_name}")

    def _ensure_preparation_columns(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("pragma table_info(application_preparations)").fetchall()
        existing = {str(row[1]) for row in rows}
        extra_columns = {
            "cover_letter": "text",
            "cover_letter_txt_path": "text",
            "cover_letter_pdf_path": "text",
            "vacancy_title": "text",
            "vacancy_company": "text",
            "vacancy_url": "text",
            "resume_message_id": "integer",
            "cover_letter_message_id": "integer",
            "cover_letter_txt_message_id": "integer",
            "cover_letter_pdf_message_id": "integer",
        }
        for name, type_name in extra_columns.items():
            if name in existing:
                continue
            conn.execute(f"alter table application_preparations add column {name} {type_name}")

    def _ensure_history_columns(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("pragma table_info(application_history)").fetchall()
        existing = {str(row[1]) for row in rows}
        if "decision_reason" not in existing:
            conn.execute("alter table application_history add column decision_reason text")

    def _ensure_prepare_cache_columns(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("pragma table_info(vacancy_prepare_cache)").fetchall()
        if not rows:
            return
        existing = {str(row[1]) for row in rows}
        extra_columns = {
            "alert_query": "text",
            "email_subject_context": "text",
            "email_message_id": "text",
            "received_at": "text",
            "snippet_source": "text",
            "parser_source": "text",
            "visible_text": "text",
            "vacancy_json": "text",
        }
        for name, type_name in extra_columns.items():
            if name in existing:
                continue
            conn.execute(f"alter table vacancy_prepare_cache add column {name} {type_name}")


def _row_to_delivery(row: sqlite3.Row | tuple) -> TelegramDeliveryRecord:
    return TelegramDeliveryRecord(
        source=str(row[0]),
        external_id=str(row[1]),
        chat_id=str(row[2]),
        message_id=int(row[3]),
        sent_at=str(row[4]),
        status=str(row[5]),
        previous_status=str(row[6]) if len(row) > 6 and row[6] is not None else None,
        last_action=str(row[7]) if len(row) > 7 and row[7] is not None else None,
        last_action_id=str(row[8]) if len(row) > 8 and row[8] is not None else None,
        last_action_at=str(row[9]) if len(row) > 9 and row[9] is not None else None,
    )


def _parse_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
