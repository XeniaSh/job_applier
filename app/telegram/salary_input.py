"""Salary market input in Telegram: the user names a country/format or pastes a vacancy description.

Opened only when the market cannot be resolved from stored data (or the user asks to
change it). Same safety rules as the cover letter description input, with its own
state keys so the two inputs never consume each other's messages:
- bound to chat, sender and vacancy; a unique session token per prompt;
- plain messages and replies to the prompt are accepted; split pastes are joined
  after a short debounce; replies to other messages are never taken;
- the input is persisted (and read back) before any Telegram message is deleted;
- after a result: accepted input, the prompt and status are deleted, the result stays;
- on failure the saved input is kept and the next Salary press retries it;
- after a restart, the next Salary press (or another part) finishes a stored session.
The caller authorizes the chat and sender.
"""
from __future__ import annotations

import html
import json
import logging
import threading
import time
import uuid
from typing import Callable

from app.telegram.client import SALARY_ACTION, TelegramInlineButton, _callback_data, map_source_to_code

logger = logging.getLogger(__name__)

STATE_PREFIX = "salary_input:"  # per vacancy: {"description", "market", "pending"}
REPLY_PREFIX = "salary_reply:"  # chat:prompt -> source \t external_id \t card
COLLECT_PREFIX = "salary_collect:"  # per chat: the open input session
DEBOUNCE_SECONDS = 2.5
COLLECT_WINDOW_SECONDS = 600
MAX_INPUT_CHARS = 20000
PROMPT_TEXT = "Укажите страну и, при необходимости, формат работы или вставьте описание вакансии."
_LOCK = threading.Lock()


def _timer(delay: float, job: Callable[[], None]) -> None:
    timer = threading.Timer(delay, job)
    timer.daemon = True
    timer.name = "salary-input-debounce"
    timer.start()


class SalaryInputHandler:
    def __init__(self, *, client, storage, process: Callable[[str, str, str, int, str], tuple[str, str]],
                 clock: Callable[[], float] | None = None,
                 schedule: Callable[[float, Callable[[], None]], None] = _timer):
        """``process(source, external_id, chat_id, card_id, text) -> (outcome, message)``.

        outcome: "done" (result sent), "clarify" (message is one short question) or "error".
        """
        self._client, self._storage, self._process = client, storage, process
        self._clock = clock or time.time
        self._schedule = schedule

    # ------------------------------------------------------------- state

    def state(self, source: str, external_id: str) -> dict:
        raw = self._storage.get_state(f"{STATE_PREFIX}{source}:{external_id}")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def save_state(self, source: str, external_id: str, data: dict) -> None:
        self._storage.set_state(f"{STATE_PREFIX}{source}:{external_id}", json.dumps(data, ensure_ascii=False))

    def session(self, chat_id: str) -> dict | None:
        raw = self._storage.get_state(f"{COLLECT_PREFIX}{chat_id}")
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            return None
        return data if isinstance(data, dict) and data.get("source") else None

    def _save_session(self, chat_id: str, data: dict | None) -> None:
        self._storage.set_state(f"{COLLECT_PREFIX}{chat_id}", json.dumps(data, ensure_ascii=False) if data else "")

    def activity(self, chat_id: str) -> float:
        """Time of the latest prompt or accepted part of an open session (0 when none is open)."""
        current = self.session(chat_id)
        if not current or current.get("status") not in {"awaiting", "collecting"}:
            return 0.0
        updated = float(current.get("updated") or 0)
        return updated if self._clock() - updated <= COLLECT_WINDOW_SECONDS else 0.0

    # ------------------------------------------------------------- prompt / cancel

    def _cancel_button(self, source: str, external_id: str) -> TelegramInlineButton:
        return TelegramInlineButton(text="✖️ Отмена", callback_data=_callback_data(
            SALARY_ACTION, map_source_to_code(source), external_id, action_id="x"))

    def open(self, *, source: str, external_id: str, chat_id: str, card_id: int, text: str = PROMPT_TEXT,
             user_id: str | None = None) -> None:
        """Send one prompt (Cancel only) and accept the next text at once."""
        ref = self._client.send_text_message(html.escape(text), chat_id=chat_id, reply_to_message_id=card_id or None,
                                             buttons=[[self._cancel_button(source, external_id)]])
        prompt_id = int(getattr(ref, "message_id", 0) or 0)
        if prompt_id:
            self._storage.set_state(f"{REPLY_PREFIX}{chat_id}:{prompt_id}", f"{source}\t{external_id}\t{int(card_id or 0)}")
        with _LOCK:
            self._save_session(chat_id, {
                "source": source, "external_id": external_id, "user_id": user_id, "session": uuid.uuid4().hex,
                "parts": [], "updated": self._clock(), "seq": 0, "status": "awaiting", "prompt_id": prompt_id,
                "status_id": prompt_id, "card_id": int(card_id or 0)})

    def cancel(self, *, chat_id: str, source: str, external_id: str) -> bool:
        with _LOCK:
            current = self.session(chat_id)
            if not current or (current.get("source"), current.get("external_id")) != (source, external_id) or \
                    current.get("status") not in {"awaiting", "collecting"}:
                return False
            self._save_session(chat_id, None)  # accepted messages are kept: nothing was processed
        if current.get("status_id"):
            self._edit(chat_id, int(current["status_id"]), "Ввод для оценки зарплаты отменён.")
        return True

    # ------------------------------------------------------------- input

    def handle_reply(self, *, chat_id: str, reply_to_message_id: int, message_id: int, text: str,
                     user_id: str | None = None) -> bool:
        target = self._storage.get_state(f"{REPLY_PREFIX}{chat_id}:{reply_to_message_id}")
        if not target or "\t" not in target:
            return False
        source, external_id, *rest = target.split("\t")
        with _LOCK:
            current = self.session(chat_id)
            same = current and (current.get("source"), current.get("external_id")) == (source, external_id)
            if not same or current.get("status") not in {"awaiting", "collecting"}:
                # The session was lost (restart) or replaced: a reply to this prompt reopens it for this vacancy.
                card = int(rest[0]) if rest and rest[0].isdigit() else 0
                self._save_session(chat_id, {
                    "source": source, "external_id": external_id, "user_id": user_id, "session": uuid.uuid4().hex,
                    "parts": [], "updated": self._clock(), "seq": 0, "status": "awaiting",
                    "prompt_id": reply_to_message_id, "status_id": reply_to_message_id, "card_id": card})
        return self.handle_text(chat_id=chat_id, message_id=message_id, text=text, user_id=user_id)

    def handle_text(self, *, chat_id: str, message_id: int, text: str, user_id: str | None = None) -> bool:
        part = (text or "").strip()
        if not part:
            return False
        with _LOCK:
            current = self.session(chat_id)
            if not current or current.get("status") not in {"awaiting", "collecting"}:
                return False
            if user_id and current.get("user_id") and str(current["user_id"]) != str(user_id):
                return False
            if self._clock() - float(current.get("updated") or 0) > COLLECT_WINDOW_SECONDS:
                return False
            current["status"] = "collecting"
            current["user_id"] = current.get("user_id") or user_id
            current["parts"].append({"id": message_id, "text": part})
            current["updated"] = self._clock()
            current["seq"] = int(current.get("seq") or 0) + 1
            self._save_session(chat_id, current)
            seq, token = current["seq"], current["session"]
        self._schedule(DEBOUNCE_SECONDS, lambda: self.finish(chat_id, seq, session=token))
        return True

    def recover(self, *, chat_id: str, source: str, external_id: str) -> bool:
        """After a restart (timer lost), finish a stored collection for this vacancy."""
        current = self.session(chat_id)
        if (current and current.get("status") == "collecting" and current.get("parts")
                and (current.get("source"), current.get("external_id")) == (source, external_id)
                and self._clock() - float(current.get("updated") or 0) >= DEBOUNCE_SECONDS):
            self.finish(chat_id, int(current.get("seq") or 0), force=True)
            return True
        return False

    def finish(self, chat_id: str, seq: int, *, session: str | None = None, force: bool = False) -> str | None:
        with _LOCK:
            current = self.session(chat_id)
            if not current or current.get("status") != "collecting":
                return None
            if not force and (int(current.get("seq") or 0) != seq or current.get("session") != session):
                return None
            source, external_id = current["source"], current["external_id"]
            text = "\n".join(p.get("text", "") for p in current["parts"]).strip()[:MAX_INPUT_CHARS]
            try:
                data = self.state(source, external_id)
                data["pending"] = text
                self.save_state(source, external_id, data)
                if self.state(source, external_id).get("pending") != text:
                    raise OSError("salary input not persisted")
            except Exception:  # noqa: BLE001 - never delete messages that were not safely stored
                logger.warning("Salary input for %s:%s not stored; messages kept", source, external_id)
                if current.get("status_id"):
                    self._edit(chat_id, int(current["status_id"]), "Не удалось сохранить ввод. Сообщения не удалены.")
                return "error"
            current["status"] = "processing"
            self._save_session(chat_id, current)
        for part in current["parts"]:
            if int(part.get("id") or 0):
                self._delete(chat_id, int(part["id"]))
        if current.get("status_id"):
            self._edit(chat_id, int(current["status_id"]), "Ввод сохранён. Рассчитываю зарплату…")
        try:
            outcome, message = self._process(source, external_id, chat_id, int(current.get("card_id") or 0), text)
        except Exception:  # noqa: BLE001
            logger.warning("Salary input processing failed for %s:%s", source, external_id, exc_info=True)
            outcome, message = "error", ""
        status_id = int(current.get("status_id") or 0)
        if outcome in {"done", "clarify"}:
            data = self.state(source, external_id)
            data.pop("pending", None)
            self.save_state(source, external_id, data)
        if outcome == "done":
            with _LOCK:
                self._save_session(chat_id, None)
            for message_id in dict.fromkeys(i for i in (current.get("prompt_id"), status_id) if i):
                self._delete(chat_id, int(message_id))
        elif outcome == "clarify":
            with _LOCK:
                current.update({"status": "awaiting", "parts": [], "updated": self._clock(),
                                "session": uuid.uuid4().hex})
                self._save_session(chat_id, current)
            if status_id:
                self._edit(chat_id, status_id, message, buttons=[[self._cancel_button(source, external_id)]])
        else:
            with _LOCK:
                self._save_session(chat_id, None)
            if status_id:
                self._edit(chat_id, status_id, message or "Не удалось рассчитать зарплату. Введённые данные сохранены: "
                           "нажмите «💰 Salary» ещё раз, чтобы повторить.")
        return outcome

    # ------------------------------------------------------------- telegram helpers

    def _edit(self, chat_id: str, message_id: int, text: str, buttons=None) -> None:
        try:
            self._client.edit_message_text(chat_id=chat_id, message_id=message_id, text=html.escape(text),
                                           buttons=buttons or [])
        except Exception:  # noqa: BLE001 - status is cosmetic
            logger.info("Salary status message %s not updated", message_id)

    def _delete(self, chat_id: str, message_id: int) -> None:
        try:
            self._client.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception as exc:  # noqa: BLE001 - one attempt, never content in logs
            logger.warning("Salary input message %s not deleted: %s", message_id, type(exc).__name__)
