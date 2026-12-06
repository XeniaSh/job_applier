from __future__ import annotations

import base64
import re
import httpx
import threading
from pathlib import Path
from app.application.autofill.smartrecruiters_url import supports_prepare_source, supports_prepare_vacancy
from app.config import application_prepare_enabled, smartrecruiters_prepare_enabled

from app.telegram.formatter import (
    format_application_ready_card_html,
    format_prepared_application_html,
    format_preparing_application_html,
    format_telegram_card_html,
)
from app.telegram.models import TelegramDocumentRef, TelegramInlineButton, TelegramMessageRef, TelegramVacancyCard


_DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0)


class TelegramRequestError(Exception):
    """Raised when Telegram API request fails."""

    def __init__(
        self,
        message: str,
        *,
        method: str | None = None,
        http_status: int | None = None,
        error_code: int | None = None,
        description: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.method = method
        self.http_status = http_status
        self.error_code = error_code
        self.description = description
        self.retry_after = retry_after


class TelegramMessageNotModifiedError(TelegramRequestError):
    """Raised when Telegram edit has no changes."""


_CONNECTION_FAILED_DESCRIPTION = "connection failed before request was sent"


def is_definite_non_delivery(exc: TelegramRequestError) -> bool:
    """True when `exc` proves the request never reached/was rejected by Telegram.

    Safe to retry without risking a duplicate: an explicit 429 (Telegram
    rejected the call outright, nothing was processed) or a connection
    failure that happened before any request bytes were written (the
    server never saw it). Anything else -- including read/write timeouts,
    where the request may have already reached Telegram and only the
    response was lost -- is ambiguous and must not be retried blindly.
    """
    if exc.error_code == 429 or exc.http_status == 429:
        return True
    return exc.description == _CONNECTION_FAILED_DESCRIPTION


def _extract_retry_after(data: dict) -> float | None:
    """Read Telegram's requested backoff (seconds) from a 429 response body.

    Telegram reports this as `parameters.retry_after` on rate-limit errors;
    absent or malformed on every other error shape.
    """
    parameters = data.get("parameters")
    if not isinstance(parameters, dict):
        return None
    retry_after_raw = parameters.get("retry_after")
    if isinstance(retry_after_raw, bool) or not isinstance(retry_after_raw, (int, float)):
        return None
    return float(retry_after_raw)


class TelegramClient:
    def __init__(self, bot_token: str, chat_id: str) -> None:
        self._bot_token = bot_token
        self._chat_id = str(chat_id)
        self._base_url = f"https://api.telegram.org/bot{bot_token}"
        self._client: httpx.Client | None = None
        self._client_lock = threading.Lock()

    def _http_client(self) -> httpx.Client:
        """Return the shared connection pool, created on first use."""
        with self._client_lock:
            if self._client is None:
                self._client = httpx.Client(timeout=_DEFAULT_TIMEOUT)
            return self._client

    def close(self) -> None:
        with self._client_lock:
            client = self._client
            self._client = None
        if client is None:
            return
        close = getattr(client, "close", None)
        if callable(close):
            close()

    def send_vacancy_card(self, card: TelegramVacancyCard) -> TelegramMessageRef:
        text = format_telegram_card_html(card)
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {
                "inline_keyboard": _serialize_buttons(
                    build_action_buttons(source=card.source, external_id=card.external_id, url=card.url)
                )
            },
        }
        data = self._post_json("sendMessage", payload=payload, read_timeout=15.0)
        result = data.get("result", {})
        return TelegramMessageRef(
            chat_id=str(result.get("chat", {}).get("id", self._chat_id)),
            message_id=int(result.get("message_id", 0)),
        )

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        payload = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        self._post_json("answerCallbackQuery", payload=payload, read_timeout=15.0)

    def edit_message_reply_markup(
        self,
        chat_id: str,
        message_id: int,
        buttons: list[list[TelegramInlineButton]],
    ) -> None:
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": {"inline_keyboard": _serialize_buttons(buttons)},
        }
        self._post_json("editMessageReplyMarkup", payload=payload, read_timeout=15.0)

    def edit_message_text(
        self,
        *,
        chat_id: str,
        message_id: int,
        text: str,
        buttons: list[list[TelegramInlineButton]] | None = None,
        parse_mode: str | None = "HTML",
    ) -> None:
        payload: dict[str, object] = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "text": text,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if buttons is not None:
            payload["reply_markup"] = {"inline_keyboard": _serialize_buttons(buttons)}
        self._post_json("editMessageText", payload=payload, read_timeout=15.0)

    def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        payload: dict[str, int] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        data = self._post_json("getUpdates", payload=payload, read_timeout=35.0)
        updates = data.get("result")
        if isinstance(updates, list):
            return [item for item in updates if isinstance(item, dict)]
        return []

    def send_text_message(
        self,
        text: str,
        *,
        chat_id: str | None = None,
        reply_to_message_id: int | None = None,
        buttons: list[list[TelegramInlineButton]] | None = None,
        parse_mode: str | None = None,
        force_reply: bool = False,
    ) -> TelegramMessageRef:
        payload: dict[str, object] = {"chat_id": str(chat_id or self._chat_id), "text": text}
        if reply_to_message_id is not None and reply_to_message_id > 0:
            payload["reply_to_message_id"] = int(reply_to_message_id)
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        if buttons is not None:
            payload["reply_markup"] = {"inline_keyboard": _serialize_buttons(buttons)}
        elif force_reply:
            payload["reply_markup"] = {"force_reply": True, "selective": True}
        data = self._post_json("sendMessage", payload=payload, read_timeout=15.0)
        result = data.get("result", {})
        return TelegramMessageRef(
            chat_id=str(result.get("chat", {}).get("id", chat_id or self._chat_id)),
            message_id=int(result.get("message_id", 0)),
        )

    def send_prepared_application(
        self,
        *,
        source: str,
        external_id: str,
        title: str,
        company: str | None,
        language: str,
        recommended_resume: str,
        cover_letter: str,
        warnings: list[str],
        url: str,
    ) -> TelegramMessageRef:
        text = format_prepared_application_html(
            title=title,
            company=company,
            language=language,
            recommended_resume=recommended_resume,
            cover_letter=cover_letter,
            warnings=warnings,
        )
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {
                "inline_keyboard": _serialize_buttons(
                    build_prepared_application_buttons(source=source, external_id=external_id, url=url)
                )
            },
        }
        data = self._post_json("sendMessage", payload=payload, read_timeout=15.0)
        result = data.get("result", {})
        return TelegramMessageRef(
            chat_id=str(result.get("chat", {}).get("id", self._chat_id)),
            message_id=int(result.get("message_id", 0)),
        )

    def send_document(
        self,
        *,
        file_path: str,
        caption: str,
        content_type: str = "application/pdf",
        chat_id: str | None = None,
        reply_to_message_id: int | None = None,
    ) -> TelegramDocumentRef:
        timeout = httpx.Timeout(connect=5.0, read=15.0, write=20.0, pool=5.0)
        url = f"{self._base_url}/sendDocument"
        try:
            with open(file_path, "rb") as handle:
                data: dict[str, object] = {"chat_id": str(chat_id or self._chat_id), "caption": caption}
                if reply_to_message_id is not None and reply_to_message_id > 0:
                    data["reply_to_message_id"] = int(reply_to_message_id)
                response = self._http_client().post(
                    url,
                    data=data,
                    files={"document": (Path(file_path).name, handle, content_type)},
                    timeout=timeout,
                )
        except OSError as exc:
            raise TelegramRequestError(
                "Telegram API request failed.",
                method="sendDocument",
                description="file read failed",
            ) from exc
        except httpx.TimeoutException as exc:
            raise TelegramRequestError(
                "Telegram API request failed.",
                method="sendDocument",
                description="timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise TelegramRequestError(
                "Telegram API request failed.",
                method="sendDocument",
                description="network failure",
            ) from exc

        data = self._parse_response_json(response=response, endpoint="sendDocument")
        self._raise_for_telegram_error(endpoint="sendDocument", response=response, data=data)
        return self._extract_document_ref(data=data)

    def send_document_by_file_id(
        self,
        *,
        chat_id: str,
        file_id: str,
        caption: str | None = None,
        reply_to_message_id: int | None = None,
    ) -> TelegramDocumentRef:
        payload: dict[str, object] = {"chat_id": str(chat_id), "document": file_id}
        if caption:
            payload["caption"] = caption
        if reply_to_message_id is not None and reply_to_message_id > 0:
            payload["reply_to_message_id"] = int(reply_to_message_id)
        data = self._post_json("sendDocument", payload=payload, read_timeout=15.0)
        return self._extract_document_ref(data=data)

    def delete_message(self, *, chat_id: str, message_id: int) -> None:
        payload = {"chat_id": str(chat_id), "message_id": int(message_id)}
        self._post_json("deleteMessage", payload=payload, read_timeout=15.0)

    def _post_json(self, endpoint: str, payload: dict, read_timeout: float) -> dict:
        timeout = httpx.Timeout(connect=5.0, read=read_timeout, write=10.0, pool=5.0)
        url = f"{self._base_url}/{endpoint}"
        try:
            response = self._http_client().post(url, json=payload, timeout=timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # The connection itself never came up, so the request body was
            # never transmitted: Telegram cannot have processed it.
            raise TelegramRequestError(
                "Telegram API request failed.",
                method=endpoint,
                description=_CONNECTION_FAILED_DESCRIPTION,
            ) from exc
        except httpx.TimeoutException as exc:
            raise TelegramRequestError(
                "Telegram API request failed.",
                method=endpoint,
                description="timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise TelegramRequestError(
                "Telegram API request failed.",
                method=endpoint,
                description="network failure",
            ) from exc

        data = self._parse_response_json(response=response, endpoint=endpoint)
        self._raise_for_telegram_error(endpoint=endpoint, response=response, data=data)
        return data

    def _parse_response_json(self, *, response: httpx.Response, endpoint: str) -> dict:
        try:
            payload = response.json()
        except ValueError as exc:
            raise TelegramRequestError(
                "Telegram API request failed.",
                method=endpoint,
                http_status=response.status_code,
                description="invalid JSON response",
            ) from exc
        if not isinstance(payload, dict):
            raise TelegramRequestError(
                "Telegram API request failed.",
                method=endpoint,
                http_status=response.status_code,
                description="invalid JSON payload",
            )
        return payload

    def _raise_for_telegram_error(self, *, endpoint: str, response: httpx.Response, data: dict) -> None:
        if response.status_code < 400 and bool(data.get("ok", False)):
            return
        description_raw = data.get("description")
        description = str(description_raw) if description_raw is not None else ""
        error_code_raw = data.get("error_code")
        error_code = int(error_code_raw) if isinstance(error_code_raw, int) else None
        retry_after = _extract_retry_after(data)
        lowered = description.lower()
        if "message is not modified" in lowered:
            raise TelegramMessageNotModifiedError(
                "Telegram message is not modified.",
                method=endpoint,
                http_status=response.status_code,
                error_code=error_code,
                description=description or "message is not modified",
            )
        raise TelegramRequestError(
            "Telegram API request failed.",
            method=endpoint,
            http_status=response.status_code,
            error_code=error_code,
            description=description or "unknown Telegram API error",
            retry_after=retry_after,
        )

    def _extract_document_ref(self, *, data: dict) -> TelegramDocumentRef:
        result = data.get("result", {})
        document = result.get("document", {}) if isinstance(result, dict) else {}
        file_id = document.get("file_id") if isinstance(document, dict) else None
        file_unique_id = document.get("file_unique_id") if isinstance(document, dict) else None
        if not isinstance(file_id, str) or not file_id.strip():
            raise TelegramRequestError("Telegram sendDocument response missing file_id.")
        return TelegramDocumentRef(
            chat_id=str(result.get("chat", {}).get("id", self._chat_id)),
            message_id=int(result.get("message_id", 0)),
            file_id=file_id,
            file_unique_id=str(file_unique_id) if isinstance(file_unique_id, str) else None,
        )


def build_action_buttons(source: str, external_id: str, url: str, *, allow_prepare: bool = True) -> list[list[TelegramInlineButton]]:
    validated_url = validate_vacancy_url(url)
    compact_source = map_source_to_code(source)
    skip_data = _callback_data("skip", compact_source, external_id)
    applied_data = _callback_data("applied", compact_source, external_id)
    rows: list[list[TelegramInlineButton]] = []
    if allow_prepare and source_supports_application_prepare(source) and (
        not _canonical_source(source).startswith(_TARGET_COMPANY_SMARTRECRUITERS_SOURCE_PREFIX)
        or supports_prepare_vacancy(_canonical_source(source), external_id, validated_url)
    ):
        prepare_data = _callback_data(APPLICATION_PREPARE_ACTION, compact_source, external_id)
        rows.append(
            [TelegramInlineButton(text=APPLICATION_PREPARE_BUTTON_TEXT, callback_data=prepare_data)]
        )
    elif allow_prepare and source_supports_prepare(source):
        prepare_data = _callback_data("prepare", compact_source, external_id)
        rows.append([TelegramInlineButton(text="🛠 Prepare", callback_data=prepare_data)])
    rows.append([TelegramInlineButton(text="✅ Applied", callback_data=applied_data)])
    rows.append([TelegramInlineButton(text="⏭ Skip", callback_data=skip_data)])
    rows.extend(standalone_action_rows(source, external_id))
    rows.append([TelegramInlineButton(text="🔗 Open vacancy", url=validated_url)])
    return rows


COVER_LETTER_ACTION = "cl"
COVER_LETTER_BUTTON_TEXT = "✉️ Cover letter"
# Optional fourth callback field: generate, language, ask for a pasted
# description, profile menu page, or a chosen profile token.
# f<id>/d<id>: export that stored letter version as PDF/DOCX.
_COVER_LETTER_OP = re.compile(r"(?:go|ru|en|ask|x|m[0-9]{1,4}|p[a-f0-9]{8}|[fd][0-9]{1,9})")


SALARY_ACTION = "sal"
SALARY_BUTTON_TEXT = "💰 Salary"


def standalone_action_rows(source: str, external_id: str) -> list[list[TelegramInlineButton]]:
    """Standalone actions independent of ATS Prepare: resume retrieval, cover letter and salary estimate."""
    code = map_source_to_code(source)
    return [[TelegramInlineButton(text="📎 Get resume", callback_data=_callback_data("getcv", code, external_id)),
             TelegramInlineButton(text="Other profile", callback_data=_callback_data("cvmenu", code, external_id))],
            [TelegramInlineButton(text=COVER_LETTER_BUTTON_TEXT,
                                  callback_data=_callback_data(COVER_LETTER_ACTION, code, external_id)),
             TelegramInlineButton(text=SALARY_BUTTON_TEXT, callback_data=_callback_data(SALARY_ACTION, code,
                                                                                         external_id))]]


def build_prepared_application_buttons(source: str, external_id: str, url: str) -> list[list[TelegramInlineButton]]:
    validated_url = validate_vacancy_url(url)
    compact_source = map_source_to_code(source)
    copy_data = _callback_data("copy", compact_source, external_id)
    resume_data = _callback_data("resume", compact_source, external_id)
    applied_data = _callback_data("applied", compact_source, external_id)
    skip_data = _callback_data("skip", compact_source, external_id)
    return [
        [TelegramInlineButton(text="📋 Cover Letter", callback_data=copy_data)],
        [TelegramInlineButton(text="📎 Resume PDF", callback_data=resume_data)],
        [TelegramInlineButton(text="🔗 Open vacancy", url=validated_url)],
        [TelegramInlineButton(text="✅ Applied", callback_data=applied_data)],
        [TelegramInlineButton(text="⏭ Skip", callback_data=skip_data)],
        *standalone_action_rows(source, external_id),
    ]


def build_loading_buttons(url: str) -> list[list[TelegramInlineButton]]:
    validated_url = validate_vacancy_url(url)
    return [[TelegramInlineButton(text="🔗 Open vacancy", url=validated_url)]]


def build_archived_buttons(
    url: str,
    *,
    source: str | None = None,
    external_id: str | None = None,
    action_id: str | None = None,
    outcome_available: bool = False,
) -> list[list[TelegramInlineButton]]:
    validated_url = validate_vacancy_url(url)
    rows: list[list[TelegramInlineButton]] = []
    if source and external_id and action_id:
        compact_source = map_source_to_code(source)
        undo_data = _callback_data("undo", compact_source, external_id, action_id=action_id)
        rows.append([TelegramInlineButton(text="↩️ Undo", callback_data=undo_data)])
    if outcome_available and source and external_id:
        rows.append([TelegramInlineButton(text="📈 Outcome", callback_data=_callback_data("outcome", map_source_to_code(source), external_id))])
    rows.append([TelegramInlineButton(text="🔗 Open vacancy", url=validated_url)])
    return rows


def build_prepare_failed_buttons(source: str, external_id: str, url: str) -> list[list[TelegramInlineButton]]:
    validated_url = validate_vacancy_url(url)
    compact_source = map_source_to_code(source)
    prepare_data = _callback_data("prepare", compact_source, external_id)
    skip_data = _callback_data("skip", compact_source, external_id)
    return [
        [TelegramInlineButton(text="Retry preparation", callback_data=prepare_data)],
        [TelegramInlineButton(text="⏭ Skip", callback_data=skip_data)],
        [TelegramInlineButton(text="Open vacancy", url=validated_url)],
    ]

def build_loading_text(*, title: str, company: str | None) -> str:
    return format_preparing_application_html(title=title, company=company)


def build_ready_text(*, title: str, company: str | None, recommended_resume: str) -> str:
    return format_application_ready_card_html(
        title=title,
        company=company,
        recommended_resume=recommended_resume,
    )


_TARGET_COMPANY_GREENHOUSE_SOURCE_PREFIX = "target_company:greenhouse:"
_TARGET_COMPANY_GREENHOUSE_CODE_PREFIX = "tcg."
_TARGET_COMPANY_LEVER_SOURCE_PREFIX = "target_company:lever:"
_TARGET_COMPANY_LEVER_CODE_PREFIX = "tcl."
_TARGET_COMPANY_ASHBY_SOURCE_PREFIX = "target_company:ashby:"
_TARGET_COMPANY_ASHBY_CODE_PREFIX = "tca."
_TARGET_COMPANY_SMARTRECRUITERS_SOURCE_PREFIX = "target_company:smartrecruiters:"
_TARGET_COMPANY_SMARTRECRUITERS_CODE_PREFIX = "tcs."
_TARGET_COMPANY_ATS_PREFIXES = (
    (_TARGET_COMPANY_GREENHOUSE_SOURCE_PREFIX, _TARGET_COMPANY_GREENHOUSE_CODE_PREFIX),
    (_TARGET_COMPANY_LEVER_SOURCE_PREFIX, _TARGET_COMPANY_LEVER_CODE_PREFIX),
    (_TARGET_COMPANY_ASHBY_SOURCE_PREFIX, _TARGET_COMPANY_ASHBY_CODE_PREFIX),
    (_TARGET_COMPANY_SMARTRECRUITERS_SOURCE_PREFIX, _TARGET_COMPANY_SMARTRECRUITERS_CODE_PREFIX),
    ("target_company:workable:", "tcw."),
)
_PREPARE_SUPPORTED_SOURCES = frozenset({"linkedin-email"})
APPLICATION_PREPARE_ACTION = "prepapp"
APPLICATION_PREPARE_BUTTON_TEXT = "Prepare application"

REVIEW_DONE_ACTION = "revdone"
REVIEW_DONE_BUTTON_TEXT = "✅ Done reviewing"
REVIEW_DONE_CALLBACK_PREFIX = f"{REVIEW_DONE_ACTION}:"


def build_review_done_buttons(session_id: str) -> list[list[TelegramInlineButton]]:
    """Button attached to a Telegram-triggered prepare's completion message.

    Unlike `build_action_buttons`, this callback carries an opaque review
    session id rather than a vacancy source + external_id: a browser review
    handoff is identified by the specific AutofillService run that opened it,
    not by the vacancy (the same vacancy could in principle be prepared more
    than once with independent open browsers).
    """
    return [
        [TelegramInlineButton(text=REVIEW_DONE_BUTTON_TEXT, callback_data=review_done_callback_data(session_id))]
    ]


def review_done_callback_data(session_id: str) -> str:
    value = f"{REVIEW_DONE_CALLBACK_PREFIX}{session_id}"
    if len(value.encode("utf-8")) > 64:
        raise ValueError("callback_data exceeds Telegram limit.")
    return value


def parse_review_done_session_id(value: str) -> str:
    if not value.startswith(REVIEW_DONE_CALLBACK_PREFIX):
        raise ValueError("Not a review-done callback.")
    session_id = value[len(REVIEW_DONE_CALLBACK_PREFIX) :].strip()
    if not session_id:
        raise ValueError("Missing review session id.")
    return session_id


def source_supports_prepare(source: str) -> bool:
    """Return whether LinkedIn cover-letter Prepare is offered for this source."""
    canonical = _canonical_source(source)
    return canonical in _PREPARE_SUPPORTED_SOURCES


def source_supports_application_prepare(source: str) -> bool:
    """Return whether explicit Target Company application prepare is offered."""
    canonical = _canonical_source(source)
    supported = (
        canonical.startswith(_TARGET_COMPANY_GREENHOUSE_SOURCE_PREFIX)
        or canonical.startswith(_TARGET_COMPANY_LEVER_SOURCE_PREFIX)
        or canonical.startswith(_TARGET_COMPANY_ASHBY_SOURCE_PREFIX)
        or (supports_prepare_source(canonical) and smartrecruiters_prepare_enabled())
    )
    # The global switch overrides every provider switch; read only for ATS sources.
    return supported and application_prepare_enabled()


def _canonical_source(source: str) -> str:
    normalized = str(source or "").strip()
    if not normalized:
        return ""
    try:
        return map_code_to_source(normalized)
    except ValueError:
        try:
            return map_code_to_source(map_source_to_code(normalized))
        except ValueError:
            return ""


def map_source_to_code(source: str) -> str:
    mapping = {"linkedin-email": "li", "li": "li", "greenhouse": "gh", "gh": "gh", "habr": "hb", "hb": "hb", "uzum": "uz", "uz": "uz",
               "hh-email": "he", "he": "he"}
    mapped = mapping.get(source)
    if mapped is not None:
        return mapped
    for source_prefix, code_prefix in _TARGET_COMPANY_ATS_PREFIXES:
        board = _target_company_board(source, prefix=source_prefix)
        if board is not None:
            return f"{code_prefix}{board}"
        board = _target_company_board(source, prefix=code_prefix)
        if board is not None:
            return source
    raise ValueError(f"Unknown source: {source}")


def map_code_to_source(code: str) -> str:
    reverse = {
        "uz": "uzum",
        "uzum": "uzum",
        "he": "hh-email",
        "hh-email": "hh-email",
        "hb": "habr",
        "habr": "habr",
        "li": "linkedin-email",
        "linkedin-email": "linkedin-email",
        "gh": "greenhouse",
        "greenhouse": "greenhouse",
    }
    mapped = reverse.get(code)
    if mapped is not None:
        return mapped
    for source_prefix, code_prefix in _TARGET_COMPANY_ATS_PREFIXES:
        board = _target_company_board(code, prefix=code_prefix)
        if board is not None:
            return f"{source_prefix}{board}"
        board = _target_company_board(code, prefix=source_prefix)
        if board is not None:
            return code
    raise ValueError(f"Unknown source code: {code}")


def _target_company_board(value: str, *, prefix: str) -> str | None:
    if not value.startswith(prefix):
        return None
    board = value[len(prefix) :]
    if not board or ":" in board:
        return None
    return board


def parse_callback_data(value: str) -> tuple[str, str, str, str | None]:
    """
    Parse callback payload.

    Formats:
    - action:source:external_id
    - undo:source:external_id:action_id

    `external_id` may be the raw id (legacy/short callbacks) or, when the raw
    id would have made the payload exceed Telegram's 64-byte callback_data
    limit, a `_COMPACT_UUID_PREFIX`-marked compact encoding produced by
    `_compact_external_id` -- decoded back here to the exact original UUID.
    """
    parts = value.split(":")
    if len(parts) == 3:
        action, source_code, external_id = parts
        action_id = None
    elif len(parts) == 4 and parts[0] in {"undo", "getcv", "cvmenu", COVER_LETTER_ACTION, SALARY_ACTION}:
        action, source_code, external_id, action_id = parts
    else:
        raise ValueError("Malformed callback data.")
    if action not in {"skip", "prepare", "applied", "copy", "resume", "undo", "getcv", "cvmenu", "outcome",
                      COVER_LETTER_ACTION, APPLICATION_PREPARE_ACTION, SALARY_ACTION}:
        raise ValueError("Unsupported callback action.")
    if not external_id.strip():
        raise ValueError("Invalid external id in callback data.")
    if external_id.startswith(_COMPACT_UUID_PREFIX):
        external_id = _expand_compact_external_id(external_id)
    if action == "undo" and (not action_id or not action_id.strip()):
        raise ValueError("Invalid undo action id.")
    if action == "getcv" and action_id is not None and not re.fullmatch(r"[a-f0-9]{8}", action_id):
        raise ValueError("Invalid profile token.")
    if action == "cvmenu" and action_id is not None and not re.fullmatch(r"[0-9]{1,4}", action_id):
        raise ValueError("Invalid menu page.")
    if action == COVER_LETTER_ACTION and action_id is not None and not _COVER_LETTER_OP.fullmatch(action_id):
        raise ValueError("Invalid cover letter step.")
    if action == SALARY_ACTION and action_id is not None and action_id not in {"x", "m"}:
        raise ValueError("Invalid salary step.")  # x: cancel input, m: change market
    source = map_code_to_source(source_code)
    return action, source, external_id, action_id


_CANONICAL_UUID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_COMPACT_UUID_PREFIX = "~"


def _compact_external_id(external_id: str) -> str | None:
    """Reversibly compact a canonical lowercase UUID external id.

    Returns `None` when `external_id` is not a canonical UUID: callers must
    treat that as "cannot be compacted" rather than silently truncating.
    """
    if not _CANONICAL_UUID_PATTERN.match(external_id):
        return None
    raw = bytes.fromhex(external_id.replace("-", ""))
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{_COMPACT_UUID_PREFIX}{encoded}"


def _expand_compact_external_id(value: str) -> str:
    body = value[len(_COMPACT_UUID_PREFIX) :]
    padded = body + "=" * (-len(body) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded)
    except ValueError as exc:
        raise ValueError("Invalid compact external id in callback data.") from exc
    if len(raw) != 16:
        raise ValueError("Invalid compact external id in callback data.")
    hex_value = raw.hex()
    return (
        f"{hex_value[0:8]}-{hex_value[8:12]}-{hex_value[12:16]}-"
        f"{hex_value[16:20]}-{hex_value[20:32]}"
    )


def validate_linkedin_job_url(url: str) -> str:
    return validate_vacancy_url(url)


def validate_vacancy_url(url: str) -> str:
    normalized = url.strip()
    if normalized.startswith("https://") or normalized.startswith("http://"):
        return normalized
    raise ValueError("Only HTTP(S) vacancy URLs are allowed.")


def _callback_data(
    action: str,
    source_code: str,
    external_id: str,
    *,
    action_id: str | None = None,
) -> str:
    value = _render_callback_data(action, source_code, external_id, action_id=action_id)
    if len(value.encode("utf-8")) <= 64:
        return value
    compact_external_id = _compact_external_id(external_id)
    if compact_external_id is not None:
        compact_value = _render_callback_data(action, source_code, compact_external_id, action_id=action_id)
        if len(compact_value.encode("utf-8")) <= 64:
            return compact_value
    raise ValueError("callback_data exceeds Telegram limit.")


def _render_callback_data(
    action: str,
    source_code: str,
    external_id: str,
    *,
    action_id: str | None = None,
) -> str:
    if action_id:
        return f"{action}:{source_code}:{external_id}:{action_id}"
    return f"{action}:{source_code}:{external_id}"


def _serialize_buttons(buttons: list[list[TelegramInlineButton]]) -> list[list[dict[str, str]]]:
    result: list[list[dict[str, str]]] = []
    for row in buttons:
        serialized_row: list[dict[str, str]] = []
        for button in row:
            item = {"text": button.text}
            if button.url:
                item["url"] = button.url
            if button.callback_data:
                item["callback_data"] = button.callback_data
            serialized_row.append(item)
        result.append(serialized_row)
    return result
