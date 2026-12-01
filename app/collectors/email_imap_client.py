from __future__ import annotations

import imaplib
import html
import logging
import math
import re
import ssl
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Protocol

logger = logging.getLogger(__name__)

DEFAULT_IMAP_SOCKET_TIMEOUT_SECONDS = 30.0
DEFAULT_COLLECTION_TIMEOUT_SECONDS = 75.0

# Which notification family a client accepts. Sender and type checks differ;
# fetch, checkpoint and UIDVALIDITY handling are shared.
MESSAGE_KIND_LINKEDIN = "linkedin"
MESSAGE_KIND_HH = "hh"
MESSAGE_KINDS = frozenset({MESSAGE_KIND_LINKEDIN, MESSAGE_KIND_HH})
_HH_SENDER_DOMAINS = ("hh.ru", "hh.kz")
# Peek fetch never sets \Seen; RFC822 implicitly does on a read-write mailbox.
FETCH_PEEK = "(BODY.PEEK[])"
FETCH_MARKING = "(RFC822)"


class EmailConnectionError(Exception):
    """Raised when IMAP server connection fails."""


class EmailAuthenticationError(Exception):
    """Raised when IMAP authentication fails."""


class EmailMessageError(Exception):
    """Raised when IMAP message parsing fails."""


@dataclass(frozen=True)
class RawEmailMessage:
    uid: str
    message_id: str
    from_address: str
    subject: str
    received_at: datetime | None
    email_message: Message


@dataclass(frozen=True)
class ImapSyncResult:
    mode: str
    checkpoint_before: int | None
    checkpoint_after: int | None
    highest_uid_seen: int | None
    uidvalidity: str | None
    uidvalidity_changed: bool
    searched_uids: int
    fetch_attempted: int
    fetch_succeeded: int
    decode_succeeded: int
    rejected_sender: int
    rejected_subject: int
    messages_matched: int
    messages_fetched: int
    search_criteria: str
    rejection_events: list[str]
    classification_counts: dict[str, int]
    classification_events: list[str]
    timings_ms: dict[str, int]
    messages: list[RawEmailMessage]


@dataclass(frozen=True)
class SubjectClassification:
    accepted: bool
    reason: str
    matched_pattern: str | None
    normalized_subject: str


class IMAPAdapter(Protocol):
    def login(self, username: str, password: str): ...

    def list(self, directory: str = "", pattern: str = "*"): ...

    def select(self, mailbox: str): ...

    def uid(self, command: str, *args): ...

    def close(self): ...

    def logout(self): ...

    def response(self, code: str): ...


class EmailIMAPClient:
    SUBJECT_INDICATORS = (
        "job alert",
        "jobs you may be interested in",
        "new jobs",
        "вакансии",
        "новые вакансии",
    )
    SUBJECT_REJECT_PATTERNS: tuple[tuple[str, str], ...] = (
        ("rejected_security", r"\b(password|security|sign[- ]?in|login|verify|verification|two[- ]factor|2fa|suspicious)\b"),
        ("rejected_social", r"\b(connect(?:ion)? request|invitation|inmail|message from|profile viewed|who viewed|endorsement)\b"),
        ("rejected_marketing", r"\b(newsletter|digest|top voices|events?|webinar|course|learning|premium|ads?|advertis)\b"),
    )
    SUBJECT_ACCEPT_PATTERNS: tuple[tuple[str, str], ...] = (
        ("accepted_posted_alert", r"\bposted in the past\b"),
        ("accepted_posted_on", r"\bposted on\s+\d{1,2}/\d{1,2}/\d{2,4}\b"),
        ("accepted_apply_now", r"\bapply now to\b"),
        ("accepted_salary", r"[$€£]\s?\d+[kKmM]?(?:/\w+)?|up to\s*[$€£]\s?\d+"),
        ("accepted_role_at_company", r"\b(?:senior|staff|principal|lead|junior)?\s*[a-z0-9+/#().,\- ]{2,}\bat\b[a-z0-9&'().,\- ]{2,}"),
    )

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        folder: str,
        search_days: int,
        mark_as_read: bool,
        adapter: IMAPAdapter | None = None,
        socket_timeout_seconds: float = DEFAULT_IMAP_SOCKET_TIMEOUT_SECONDS,
        collection_timeout_seconds: float = DEFAULT_COLLECTION_TIMEOUT_SECONDS,
        message_kind: str = MESSAGE_KIND_LINKEDIN,
    ) -> None:
        if message_kind not in MESSAGE_KINDS:
            raise ValueError(f"message_kind must be one of {sorted(MESSAGE_KINDS)}")
        self._message_kind = message_kind
        for name, value in (
            ("socket_timeout_seconds", socket_timeout_seconds),
            ("collection_timeout_seconds", collection_timeout_seconds),
        ):
            if not math.isfinite(float(value)) or float(value) <= 0:
                raise ValueError(f"{name} must be a positive finite number")
        self._socket_timeout = float(socket_timeout_seconds)
        self._collection_timeout = float(collection_timeout_seconds)
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._folder = folder
        self._search_days = search_days
        self._mark_as_read = mark_as_read
        self._provided_adapter = adapter

    @property
    def folder(self) -> str:
        return self._folder

    @property
    def username(self) -> str:
        return self._username

    def fetch_linkedin_messages(self) -> list[RawEmailMessage]:
        result = self.fetch_linkedin_messages_sync(
            checkpoint_uid=None,
            checkpoint_uidvalidity=None,
            incremental_enabled=False,
            bootstrap_lookback_days=self._search_days,
            bootstrap_message_limit=500,
            batch_size=500,
            rescan=False,
        )
        return result.messages

    def _helper_config(self) -> dict[str, object]:
        return {
            "host": self._host,
            "port": self._port,
            "username": self._username,
            "password": self._password,
            "folder": self._folder,
            "search_days": self._search_days,
            "mark_as_read": self._mark_as_read,
            "socket_timeout_seconds": self._socket_timeout,
            "message_kind": self._message_kind,
        }

    def fetch_linkedin_messages_sync(
        self,
        *,
        checkpoint_uid: int | None,
        checkpoint_uidvalidity: str | None,
        incremental_enabled: bool,
        bootstrap_lookback_days: int,
        bootstrap_message_limit: int,
        batch_size: int,
        rescan: bool,
        uid_range: list[int] | None = None,
        required_uidvalidity: str | None = None,
    ) -> ImapSyncResult:
        kwargs = {
            "checkpoint_uid": checkpoint_uid,
            "checkpoint_uidvalidity": checkpoint_uidvalidity,
            "incremental_enabled": incremental_enabled,
            "bootstrap_lookback_days": bootstrap_lookback_days,
            "bootstrap_message_limit": bootstrap_message_limit,
            "batch_size": batch_size,
            "rescan": rescan,
        }
        if uid_range is not None:
            # Explicit recovery read: only the named UIDs, never a checkpoint move.
            kwargs["uid_range"] = [int(uid_range[0]), int(uid_range[1])]
        if required_uidvalidity is not None:
            kwargs["required_uidvalidity"] = str(required_uidvalidity)
        if self._provided_adapter is not None:
            return self._fetch_sync_direct(**kwargs)
        # Real network path: one supervised short-lived helper under a hard deadline.
        from app.collectors import imap_helper

        return imap_helper.run_supervised(
            operation="sync",
            config=self._helper_config(),
            args=kwargs,
            timeout_seconds=self._collection_timeout,
        )

    def _fetch_sync_direct(
        self,
        *,
        checkpoint_uid: int | None,
        checkpoint_uidvalidity: str | None,
        incremental_enabled: bool,
        bootstrap_lookback_days: int,
        bootstrap_message_limit: int,
        batch_size: int,
        rescan: bool,
        uid_range: list[int] | None = None,
        required_uidvalidity: str | None = None,
    ) -> ImapSyncResult:
        timings_ms: dict[str, int] = {}
        start_connect = time.monotonic()
        client = self._open_authenticated_client()
        timings_ms["connect"] = max(0, int((time.monotonic() - start_connect) * 1000))
        mode = "incremental"
        start_select = time.monotonic()
        network_broken = False
        try:
            status, _ = self._select_mailbox(client)
            if status != "OK":
                raise EmailConnectionError("Cannot select mailbox.")
            timings_ms["select"] = max(0, int((time.monotonic() - start_select) * 1000))

            uidvalidity = self._read_uidvalidity(client)
            uidvalidity_changed = checkpoint_uidvalidity is not None and uidvalidity is not None and checkpoint_uidvalidity != uidvalidity
            if uid_range is not None:
                mode = "uid_range"
            elif rescan:
                mode = "rescan"
            elif not incremental_enabled or checkpoint_uid is None or uidvalidity_changed:
                mode = "bootstrap"

            if mode == "uid_range" and required_uidvalidity is not None and uidvalidity != str(required_uidvalidity):
                # UIDs from another UIDVALIDITY era name different messages:
                # read nothing, flag nothing, report the server value.
                return ImapSyncResult(
                    mode=mode, checkpoint_before=checkpoint_uid, checkpoint_after=checkpoint_uid,
                    highest_uid_seen=checkpoint_uid, uidvalidity=uidvalidity, uidvalidity_changed=uidvalidity_changed,
                    searched_uids=0, fetch_attempted=0, fetch_succeeded=0, decode_succeeded=0, rejected_sender=0,
                    rejected_subject=0, messages_matched=0, messages_fetched=0,
                    search_criteria="UIDVALIDITY mismatch; range not searched", rejection_events=[],
                    classification_counts={}, classification_events=[], timings_ms=timings_ms, messages=[],
                )

            start_search = time.monotonic()
            if mode == "uid_range":
                uids, search_criteria = self._search_uids_in_range(
                    client=client, first_uid=int(uid_range[0]), last_uid=int(uid_range[1]),
                )
            elif mode == "incremental" and checkpoint_uid is not None:
                uids, search_criteria = self._search_uids_newer_than(client=client, last_uid=checkpoint_uid)
            else:
                uids, search_criteria = self._search_uids_since_days(client=client, days=max(1, bootstrap_lookback_days))
                if bootstrap_message_limit > 0:
                    uids = uids[-bootstrap_message_limit:]
            timings_ms["search"] = max(0, int((time.monotonic() - start_search) * 1000))

            if batch_size > 0:
                uids = uids[:batch_size]

            highest_uid_seen = max(uids) if uids else checkpoint_uid
            # A recovery range read reports the checkpoint unchanged.
            checkpoint_after = checkpoint_uid if mode == "uid_range" else highest_uid_seen
            if not uids:
                return ImapSyncResult(
                    mode=mode,
                    checkpoint_before=checkpoint_uid,
                    checkpoint_after=checkpoint_uid,
                    highest_uid_seen=highest_uid_seen,
                    uidvalidity=uidvalidity,
                    uidvalidity_changed=uidvalidity_changed,
                    searched_uids=0,
                    fetch_attempted=0,
                    fetch_succeeded=0,
                    decode_succeeded=0,
                    rejected_sender=0,
                    rejected_subject=0,
                    messages_matched=0,
                    messages_fetched=0,
                    search_criteria=search_criteria,
                    rejection_events=[],
                    classification_counts={},
                    classification_events=[],
                    timings_ms=timings_ms,
                    messages=[],
                )

            start_fetch = time.monotonic()
            messages: list[RawEmailMessage] = []
            searched_uids = len(uids)
            fetch_attempted = 0
            fetch_succeeded = 0
            decode_succeeded = 0
            rejected_sender = 0
            rejected_subject = 0
            rejection_events: list[str] = []
            classification_counts: Counter[str] = Counter()
            classification_events: list[str] = []
            for uid in sorted(uids):
                fetch_attempted += 1
                try:
                    raw_bytes = self._fetch_message_payload_by_uid(
                        client=client,
                        uid=str(uid),
                    )
                    fetch_succeeded += 1
                except EmailMessageError as exc:
                    logger.warning(
                        "Failed to fetch email message UID=%s: %s",
                        uid,
                        exc,
                    )
                    rejection_events.append(f"UID={uid} reason=fetch_failed")
                    continue

                try:
                    raw_message = self._decode_raw_message(
                        uid=str(uid),
                        raw_bytes=raw_bytes,
                    )
                    decode_succeeded += 1
                except EmailMessageError as exc:
                    logger.warning(
                        "Failed to decode email message UID=%s: %s",
                        uid,
                        exc,
                    )
                    rejection_events.append(f"UID={uid} reason=decode_failed")
                    continue

                if self._message_kind == MESSAGE_KIND_HH:
                    # Header-only type check: codes and employer replies are rejected
                    # before their bodies are inspected or parsed.
                    accepted, reason = self._classify_hh_message(raw_message)
                    classification_counts[reason] += 1
                    classification_events.append(f"UID={uid} classification={reason}")
                    if not accepted:
                        if reason == "rejected_sender":
                            rejected_sender += 1
                        else:
                            rejected_subject += 1
                        rejection_events.append(f"UID={uid} reason={reason}")
                        continue
                    messages.append(raw_message)
                    continue  # HH never stores flags, whatever mark_as_read says
                is_sender_ok = self._is_linkedin_sender(raw_message.from_address)
                if not is_sender_ok:
                    rejected_sender += 1
                    rejection_events.append(
                        f"UID={uid} reason=rejected_sender domain={_sender_domain(raw_message.from_address)}"
                    )
                    continue
                classification = self._classify_linkedin_subject(
                    subject=raw_message.subject,
                    has_job_link=self._has_linkedin_job_link(raw_message.email_message),
                )
                classification_counts[classification.reason] += 1
                classification_events.append(f"UID={uid} classification={classification.reason}")
                if not classification.accepted:
                    rejected_subject += 1
                    rejection_events.append(
                        f"UID={uid} reason={classification.reason} domain={_sender_domain(raw_message.from_address)}"
                    )
                    continue

                messages.append(raw_message)

                if self._mark_as_read:
                    client.uid(
                        "store",
                        str(uid),
                        "+FLAGS",
                        "(\\Seen)",
                    )
            timings_ms["fetch"] = max(0, int((time.monotonic() - start_fetch) * 1000))

            return ImapSyncResult(
                mode=mode,
                checkpoint_before=checkpoint_uid,
                checkpoint_after=checkpoint_after,
                highest_uid_seen=highest_uid_seen,
                uidvalidity=uidvalidity,
                uidvalidity_changed=uidvalidity_changed,
                searched_uids=searched_uids,
                fetch_attempted=fetch_attempted,
                fetch_succeeded=fetch_succeeded,
                decode_succeeded=decode_succeeded,
                rejected_sender=rejected_sender,
                rejected_subject=rejected_subject,
                messages_matched=len(messages),
                messages_fetched=searched_uids,
                search_criteria=search_criteria,
                rejection_events=rejection_events,
                classification_counts=dict(classification_counts),
                classification_events=classification_events,
                timings_ms=timings_ms,
                messages=messages,
            )

        except (OSError, imaplib.IMAP4.error) as exc:
            network_broken = True
            raise _normalize_connection_error(exc) from None
        finally:
            self._cleanup_client(client, abort=network_broken)

    def mark_messages_seen(self, uids: list[str], *, expected_uidvalidity: str | None) -> int:
        """Explicitly add \\Seen to the given UIDs (only flags; never copy, move or delete).

        Refuses when the mailbox UIDVALIDITY differs from the one the UIDs were
        read under. Returns the number of UIDs flagged.
        """
        clean = [str(int(uid)) for uid in uids if str(uid).isdigit()]
        if not clean:
            return 0
        args = {"uids": clean, "expected_uidvalidity": expected_uidvalidity}
        if self._provided_adapter is not None:
            return self._mark_seen_direct(**args)
        from app.collectors import imap_helper

        return imap_helper.run_supervised(
            operation="mark_seen",
            config=self._helper_config(),
            args=args,
            timeout_seconds=self._collection_timeout,
        )

    def _mark_seen_direct(self, *, uids: list[str], expected_uidvalidity: str | None) -> int:
        client = self._open_authenticated_client()
        network_broken = False
        try:
            status, _ = client.select(f'"{self._folder}"')
            if status != "OK":
                raise EmailConnectionError("Cannot select mailbox.")
            uidvalidity = self._read_uidvalidity(client)
            if expected_uidvalidity is None or uidvalidity != str(expected_uidvalidity):
                raise EmailMessageError("UIDVALIDITY changed; refusing to flag messages")
            status, _ = client.uid("store", ",".join(uids), "+FLAGS", "(\\Seen)")
            if status != "OK":
                raise EmailMessageError("IMAP STORE \\Seen failed")
            return len(uids)
        except (OSError, imaplib.IMAP4.error) as exc:
            network_broken = True
            raise _normalize_connection_error(exc) from None
        finally:
            # LOGOUT only: CLOSE on a read-write mailbox would expunge \\Deleted mail.
            if network_broken:
                self._cleanup_client(client, abort=True)
            else:
                try:
                    client.logout()
                except (imaplib.IMAP4.error, OSError):
                    pass

    def list_mailboxes(self) -> list[str]:
        if self._provided_adapter is not None:
            return self._list_mailboxes_direct()
        from app.collectors import imap_helper

        return imap_helper.run_supervised(
            operation="list",
            config=self._helper_config(),
            args={},
            timeout_seconds=self._collection_timeout,
        )

    def _list_mailboxes_direct(self) -> list[str]:
        client = self._open_authenticated_client()
        network_broken = False

        try:
            try:
                status, data = client.list()
            except (OSError, imaplib.IMAP4.error) as exc:
                network_broken = True
                if isinstance(exc, OSError) or isinstance(exc, imaplib.IMAP4.abort):
                    raise _normalize_connection_error(exc) from None
                raise EmailConnectionError("Cannot list IMAP mailboxes.") from None

            if status != "OK":
                raise EmailConnectionError("Cannot list IMAP mailboxes.")

            raw_entries = [
                item
                for item in (data or [])
                if isinstance(item, (bytes, bytearray, str))
            ]

            folders = [_parse_mailbox_name(item) for item in raw_entries]

            result = [folder for folder in folders if folder]

            logger.info(
                "Retrieved %d IMAP mailboxes",
                len(result),
            )

            return result

        finally:
            self._cleanup_client(client, abort=network_broken)

    def _fetch_message_payload_by_uid(
        self,
        client: IMAPAdapter,
        uid: str,
    ) -> bytes:
        status, data = client.uid(
            "fetch",
            uid,
            FETCH_MARKING if self._marks_read() else FETCH_PEEK,
        )

        if status != "OK" or not data:
            raise EmailMessageError(f"Cannot fetch message UID={uid}")

        raw_bytes = _extract_message_bytes(data)
        if raw_bytes is None:
            raise EmailMessageError(f"Message UID={uid} has invalid payload")
        return raw_bytes

    def _decode_raw_message(self, *, uid: str, raw_bytes: bytes) -> RawEmailMessage:
        try:
            parsed = message_from_bytes(raw_bytes)
        except Exception as exc:  # noqa: BLE001
            raise EmailMessageError(f"Message UID={uid} parse failed") from exc

        from_address = str(parsed.get("From", ""))
        subject = str(parsed.get("Subject", ""))
        message_id = str(parsed.get("Message-ID", "")).strip()

        received_at: datetime | None = None
        raw_date = parsed.get("Date")

        if raw_date:
            try:
                received_at = parsedate_to_datetime(raw_date)
            except (TypeError, ValueError, OverflowError):
                received_at = None

        return RawEmailMessage(
            uid=uid,
            message_id=message_id or uid,
            from_address=_decode_header_value(from_address),
            subject=_decode_header_value(subject),
            received_at=received_at,
            email_message=parsed,
        )

    def _select_mailbox(self, client: IMAPAdapter):
        """EXAMINE (read-only) unless marking as read was explicitly enabled."""
        mailbox = f'"{self._folder}"'
        if self._marks_read():
            return client.select(mailbox)
        try:
            return client.select(mailbox, readonly=True)
        except TypeError:  # minimal adapters without the imaplib readonly keyword
            return client.select(mailbox)

    def _marks_read(self) -> bool:
        """Explicit opt-in only; HH mail is never marked, whatever the setting says."""
        return self._mark_as_read and self._message_kind != MESSAGE_KIND_HH

    def _sender_criteria(self) -> tuple[str, ...]:
        """Server-side sender restriction, so unrelated mail is never downloaded."""
        if self._message_kind == MESSAGE_KIND_HH:
            return ("OR", "FROM", '"hh.ru"', "FROM", '"hh.kz"')
        return ()

    def _classify_hh_message(self, raw_message: RawEmailMessage) -> tuple[bool, str]:
        return classify_hh_message(raw_message)

    def _is_linkedin_sender(
        self,
        from_address: str,
    ) -> bool:
        sender_domain = _sender_domain(from_address)
        if sender_domain is None:
            return False
        return sender_domain == "linkedin.com" or sender_domain.endswith(".linkedin.com")

    def _classify_linkedin_subject(self, *, subject: str, has_job_link: bool) -> SubjectClassification:
        normalized = _normalize_subject(subject)
        normalized_folded = normalized.casefold()
        for reason, pattern in self.SUBJECT_REJECT_PATTERNS:
            if re.search(pattern, normalized_folded):
                return SubjectClassification(
                    accepted=False,
                    reason=reason,
                    matched_pattern=pattern,
                    normalized_subject=normalized,
                )
        for reason, pattern in self.SUBJECT_ACCEPT_PATTERNS:
            if re.search(pattern, normalized_folded):
                return SubjectClassification(
                    accepted=True,
                    reason=reason,
                    matched_pattern=pattern,
                    normalized_subject=normalized,
                )
        if any(indicator in normalized_folded for indicator in self.SUBJECT_INDICATORS):
            return SubjectClassification(
                accepted=True,
                reason="accepted_job_alert_keyword",
                matched_pattern="subject_indicator",
                normalized_subject=normalized,
            )
        if has_job_link:
            return SubjectClassification(
                accepted=True,
                reason="accepted_job_link_evidence",
                matched_pattern="body_linkedin_jobs_view",
                normalized_subject=normalized,
            )
        return SubjectClassification(
            accepted=False,
            reason="rejected_no_job_evidence",
            matched_pattern=None,
            normalized_subject=normalized,
        )

    def _has_linkedin_job_link(self, message: Message) -> bool:
        for part in message.walk():
            content_type = part.get_content_type()
            if content_type not in {"text/plain", "text/html"}:
                continue
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                text = payload.decode("utf-8", errors="ignore").lower()
                if "linkedin.com/jobs/view" in text:
                    return True
        return False

    def _open_authenticated_client(self) -> IMAPAdapter:
        client = self._provided_adapter

        if client is None:
            try:
                context = ssl.create_default_context()
                client = imaplib.IMAP4_SSL(
                    self._host,
                    self._port,
                    ssl_context=context,
                    timeout=self._socket_timeout,
                )
            except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
                raise _normalize_connection_error(exc) from None

        try:
            client.login(
                self._username,
                self._password,
            )
        except (OSError, imaplib.IMAP4.abort) as exc:
            self._cleanup_client(client, abort=True)
            raise _normalize_connection_error(exc) from None
        except imaplib.IMAP4.error:
            self._cleanup_client(client)
            raise EmailAuthenticationError("IMAP authentication failed.") from None

        logger.info("Connected to IMAP")

        return client

    def _search_uids_newer_than(self, *, client: IMAPAdapter, last_uid: int) -> tuple[list[int], str]:
        start_uid = max(1, int(last_uid) + 1)
        criteria = f"UID {start_uid}:*"
        sender = self._sender_criteria()
        criteria = " ".join([criteria, *sender])
        status, data = client.uid(
            "search",
            "UID",
            f"{start_uid}:*",
            *sender,
        )
        if status != "OK" or not data:
            return [], criteria
        uids = _parse_uid_list(data[0] if data else b"")
        # Some providers respond to UID range search with stale/invalid UIDs.
        # Fallback to ALL+local filtering to preserve incremental semantics.
        if uids and min(uids) <= int(last_uid):
            fallback_status, fallback_data = client.uid("search", *(sender or ("ALL",)))
            if fallback_status != "OK" or not fallback_data:
                return [], criteria
            all_uids = _parse_uid_list(fallback_data[0] if fallback_data else b"")
            filtered = [uid for uid in all_uids if uid > int(last_uid)]
            return filtered, f"{criteria} (fallback=ALL-filter)"
        return uids, criteria

    def _search_uids_in_range(self, *, client: IMAPAdapter, first_uid: int, last_uid: int) -> tuple[list[int], str]:
        sender = self._sender_criteria()
        criteria = " ".join([f"UID {first_uid}:{last_uid}", *sender])
        status, data = client.uid("search", "UID", f"{first_uid}:{last_uid}", *sender)
        if status != "OK" or not data:
            return [], criteria
        # Providers may return the nearest existing UID for an empty range;
        # filter locally so nothing outside the requested range is read.
        uids = [uid for uid in _parse_uid_list(data[0] if data else b"") if first_uid <= uid <= last_uid]
        return uids, criteria

    def _search_uids_since_days(self, *, client: IMAPAdapter, days: int) -> tuple[list[int], str]:
        since_date = (
            datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
        ).strftime("%d-%b-%Y")
        sender = self._sender_criteria()
        criteria = " ".join([f'SINCE "{since_date}"', *sender])
        status, data = client.uid(
            "search",
            "SINCE",
            since_date,
            *sender,
        )
        if status != "OK" or not data:
            return [], criteria
        return _parse_uid_list(data[0] if data else b""), criteria

    def _read_uidvalidity(self, client: IMAPAdapter) -> str | None:
        response_method = getattr(client, "response", None)
        if not callable(response_method):
            return None
        try:
            _code, values = response_method("UIDVALIDITY")
        except Exception:  # noqa: BLE001
            return None
        if not values:
            return None
        first = values[0]
        if isinstance(first, bytes):
            return first.decode("utf-8", errors="ignore").strip() or None
        if isinstance(first, str):
            return first.strip() or None
        return None

    @staticmethod
    def _cleanup_client(client: IMAPAdapter, *, abort: bool = False) -> None:
        if not abort:
            try:
                client.close()
            except (imaplib.IMAP4.error, OSError):
                pass

            try:
                client.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
            return

        # Broken connection: skip protocol cleanup (each step could burn a full
        # socket timeout) and just drop the socket locally.
        shutdown = getattr(client, "shutdown", None)
        if callable(shutdown):
            try:
                shutdown()
            except (imaplib.IMAP4.error, OSError):
                pass


def _normalize_connection_error(exc: BaseException) -> EmailConnectionError:
    """Map low-level network failures to a safe error without server text."""
    text = str(exc).lower()
    if isinstance(exc, TimeoutError) or "timed out" in text:
        return EmailConnectionError("IMAP connection timeout.")
    if isinstance(exc, ssl.SSLError):
        return EmailConnectionError("IMAP SSL failure.")
    return EmailConnectionError("IMAP connection failed.")


def _parse_mailbox_name(
    raw_entry: bytes | bytearray | str,
) -> str:
    if isinstance(raw_entry, (bytes, bytearray)):
        text = raw_entry.decode(
            "utf-8",
            errors="ignore",
        )
    else:
        text = raw_entry

    text = text.strip()
    if not text:
        return ""

    quoted_match = re.search(
        r' "((?:[^"\\]|\\.)*)"\s*$',
        text,
    )

    if quoted_match:
        mailbox_name = quoted_match.group(1).replace(
            r"\"",
            '"',
        )
        return _decode_modified_utf7(mailbox_name)

    tail = text.rsplit(
        " ",
        maxsplit=1,
    )[-1]

    if tail.startswith('"') and tail.endswith('"'):
        tail = tail[1:-1]

    return _decode_modified_utf7(tail)


def _decode_modified_utf7(value: str) -> str:
    result: list[str] = []
    index = 0

    while index < len(value):
        character = value[index]

        if character != "&":
            result.append(character)
            index += 1
            continue

        end = value.find("-", index)
        if end == -1:
            result.append(value[index:])
            break

        token = value[index + 1 : end]

        if not token:
            result.append("&")
        else:
            try:
                utf7_bytes = ("+" + token.replace(",", "/") + "-").encode("ascii")

                result.append(utf7_bytes.decode("utf-7"))
            except (UnicodeDecodeError, UnicodeEncodeError):
                result.append(f"&{token}-")

        index = end + 1

    return "".join(result)


def _decode_header_value(value: str) -> str:
    if not value:
        return ""
    try:
        decoded = str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001
        decoded = value
    return " ".join(decoded.replace("\r", " ").replace("\n", " ").split())


def _parse_uid_list(raw_data: object) -> list[int]:
    if isinstance(raw_data, bytes):
        text = raw_data.decode("utf-8", errors="ignore")
    elif isinstance(raw_data, str):
        text = raw_data
    else:
        return []
    result: list[int] = []
    for chunk in text.split():
        if chunk.isdigit():
            result.append(int(chunk))
    return result


def _normalize_subject(subject: str) -> str:
    value = html.unescape(subject or "")
    value = (
        value.replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _extract_message_bytes(fetch_data: object) -> bytes | None:
    candidates: list[bytes] = []
    stack: list[object] = [fetch_data]
    while stack:
        item = stack.pop()
        if item is None:
            continue
        if isinstance(item, (list, tuple)):
            stack.extend(reversed(item))
            continue
        if isinstance(item, bytes):
            value = item.strip()
            if not value or value in {b")", b"("}:
                continue
            candidates.append(item)
    for candidate in sorted(candidates, key=len, reverse=True):
        if b":" not in candidate[:200]:
            continue
        try:
            parsed = message_from_bytes(candidate)
        except Exception:  # noqa: BLE001
            continue
        if parsed.keys():
            return candidate
    return None


def _sender_domain(from_address: str) -> str | None:
    pattern = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
    for match in pattern.finditer(from_address):
        domain = match.group(1).strip().lower().rstrip(".")
        if domain:
            return domain
    return None


def classify_hh_message(raw_message: RawEmailMessage) -> tuple[bool, str]:
    """Accept only HH saved-search notifications.

    Sender and the autosearch unsubscribe header are checked first, so
    confirmation codes and employer replies are rejected without reading their body.
    """
    domain = _sender_domain(raw_message.from_address) or ""
    if not any(domain == site or domain.endswith("." + site) for site in _HH_SENDER_DOMAINS):
        return False, "rejected_sender"
    list_unsubscribe = _decode_header_value(str(raw_message.email_message.get("List-Unsubscribe", "")))
    if "autosearch-unsubscribe" not in list_unsubscribe.lower():
        return False, "rejected_hh_not_saved_search"
    for part in raw_message.email_message.walk():
        if part.get_content_type() != "text/html":
            continue
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes) and re.search(
                rb"https?://(?:www\.)?hh\.(?:ru|kz)/vacancy/\d+", payload, re.IGNORECASE):
            return True, "accepted_hh_saved_search"
    return False, "rejected_hh_no_vacancy_link"
