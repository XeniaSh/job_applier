"""Vacancy availability from evidence that discovery already fetches (no extra requests, no LLM).

States: OPEN (present in a complete, successful board response), CLOSED (explicitly
closed, or absent from ABSENCES_TO_CLOSE consecutive complete responses), EXPIRED
(an explicit deadline has passed), UNKNOWN (no reliable evidence, including a first
absence: a removal candidate), TEMPORARILY_UNAVAILABLE (the board's last attempt
failed after the last success). Availability is separate from relevance, geography,
application and delivery status and user actions; it never deletes history.

Storage: one ``telegram_state`` entry per board (``availability:<source>``) with only
tracked identities (title-matched, cached or delivered ones), so the size stays small.
Failed, partial or truncated boards are never used: an HTTP 403/429/5xx, a timeout,
bot protection or a board-level 404 changes nothing for the board's vacancies.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone

OPEN, CLOSED, EXPIRED, UNKNOWN, TEMPORARILY_UNAVAILABLE = (
    "OPEN", "CLOSED", "EXPIRED", "UNKNOWN", "TEMPORARILY_UNAVAILABLE")
STATE_PREFIX = "availability:"
ABSENCES_TO_CLOSE = 2  # consecutive complete responses without the vacancy
# A response that drops (almost) every previously open vacancy at once is more likely an empty,
# malformed or redirected board than mass closure: it is not counted as an absence observation.
SUSPICIOUS_DROP_SHARE = 0.8
SUSPICIOUS_MIN_OPEN = 5

_CLOSED_TEXT = re.compile(
    r"\b(?:no longer accepting applications|(?:this |the )?(?:position|role|job|vacancy) (?:has been|is) "
    r"(?:filled|closed)|applications (?:are|have) (?:now )?closed|(?:this )?(?:job|posting) (?:is )?no longer available)\b|"
    r"вакансия (?:закрыта|в архиве)|при[её]м (?:откликов|заявок) (?:закрыт|завершен)", re.IGNORECASE)
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
     "december"], 1)}
_DEADLINE = re.compile(
    r"\b(?:applications?|applying) (?:close|closes|closing|will close|deadline)\b[^.\n]{0,25}?"
    r"(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}(?:st|nd|rd|th)? (?:of )?[a-z]+,? \d{4}|[a-z]+ \d{1,2}(?:st|nd|rd|th)?,? \d{4})|"
    r"\b(?:closing date|application deadline)\s*[:\-]?\s*"
    r"(?P<date2>\d{4}-\d{2}-\d{2}|\d{1,2}(?:st|nd|rd|th)? (?:of )?[a-z]+,? \d{4}|[a-z]+ \d{1,2}(?:st|nd|rd|th)?,? \d{4})",
    re.IGNORECASE)


def _parse_date(text: str) -> date | None:
    text = re.sub(r"(\d)(?:st|nd|rd|th)", r"\1", text.strip().lower()).replace(",", "").replace(" of ", " ")
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    parts = text.split()
    if len(parts) == 3:
        day, month, year = ((parts[0], parts[1], parts[2]) if parts[0].isdigit() else (parts[1], parts[0], parts[2]))
        if month in _MONTHS and day.isdigit() and year.isdigit():
            try:
                return date(int(year), _MONTHS[month], int(day))
            except ValueError:
                return None
    return None


def explicit_state(description: str, today: date) -> tuple[str | None, str]:
    """(CLOSED / EXPIRED / None, reason) from explicit wording in the vacancy text only."""
    text = description or ""
    if _CLOSED_TEXT.search(text):
        return CLOSED, "the posting states it is closed or no longer accepting applications"
    for match in _DEADLINE.finditer(text):
        deadline = _parse_date(match.group("date") or match.group("date2") or "")
        if deadline is not None and deadline < today:
            return EXPIRED, f"application deadline {deadline.isoformat()} has passed"
    return None, ""


@dataclass(frozen=True)
class Availability:
    state: str
    reason: str = ""
    last_seen: str | None = None  # last confirmed presence (UTC ISO)
    last_checked: str | None = None  # last complete, successful board check (UTC ISO)


def _now_iso(now: datetime | None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


class AvailabilityStore:
    def __init__(self, storage) -> None:
        self._storage = storage

    def _load(self, source: str) -> dict:
        raw = self._storage.get_state(f"{STATE_PREFIX}{source}")
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("ids", {})
        return data

    def _save(self, source: str, data: dict) -> None:
        self._storage.set_state(f"{STATE_PREFIX}{source}", json.dumps(data, separators=(",", ":")))

    def observe_board(self, source: str, present: frozenset[str] | set[str], tracked: set[str],
                      now: datetime | None = None) -> dict[str, int]:
        """Record one complete, successful board response for ``tracked`` identities."""
        data = self._load(source)
        stamp = _now_iso(now)
        ids: dict = data["ids"]
        counts = {"open": 0, "absent_once": 0, "closed": 0, "reopened": 0, "suspicious": 0}
        previously_open = {i for i, e in ids.items() if e.get("state") == OPEN}
        vanished = previously_open - set(present)
        if previously_open and (not present or (len(previously_open) >= SUSPICIOUS_MIN_OPEN
                                                and len(vanished) / len(previously_open) >= SUSPICIOUS_DROP_SHARE)):
            data["suspicious_at"] = stamp  # states unchanged; the next normal response decides
            self._save(source, data)
            counts["suspicious"] = 1
            return counts
        for identity in set(tracked) | set(ids):
            entry = ids.get(identity) or {}
            if identity in present:
                if entry.get("state") in {CLOSED} and entry.get("reason", "").startswith("absent"):
                    counts["reopened"] += 1  # same identity listed again: a genuine reopening
                # Explicit closure/deadline wording is re-checked from the description on every run.
                entry.update(state=OPEN, reason="present in the latest complete board response", last_seen=stamp,
                             absent=0, explicit=False)
                counts["open"] += 1
            else:
                if entry.get("explicit"):
                    ids[identity] = entry
                    continue  # explicit closure/expiry stays
                entry["absent"] = int(entry.get("absent") or 0) + 1
                if entry["absent"] >= ABSENCES_TO_CLOSE:
                    entry.update(state=CLOSED, reason=f"absent from {entry['absent']} consecutive complete board responses")
                    counts["closed"] += 1
                else:
                    entry.update(state=UNKNOWN, reason="absent from the latest complete board response (removal candidate)")
                    counts["absent_once"] += 1
            ids[identity] = entry
        data.update(checked_at=stamp, failed_at=None)
        self._save(source, data)
        return counts

    def board_failed(self, source: str, now: datetime | None = None) -> None:
        """A failed or partial board response: vacancies keep their state, the board is marked unavailable."""
        data = self._load(source)
        data["failed_at"] = _now_iso(now)
        self._save(source, data)

    def mark_explicit(self, source: str, identity: str, state: str, reason: str, now: datetime | None = None) -> None:
        data = self._load(source)
        entry = data["ids"].get(identity) or {}
        entry.update(state=state, reason=reason, explicit=True, last_checked=_now_iso(now))
        data["ids"][identity] = entry
        self._save(source, data)

    def get(self, source: str, identity: str) -> Availability:
        data = self._load(source)
        entry = data["ids"].get(str(identity))
        checked, failed = data.get("checked_at"), data.get("failed_at")
        if entry is None:
            if failed and (not checked or failed > checked):
                return Availability(TEMPORARILY_UNAVAILABLE, "the board's latest attempt failed", None, checked)
            return Availability(UNKNOWN, "no availability evidence for this vacancy", None, checked)
        state = entry.get("state", UNKNOWN)
        if state == OPEN and failed and checked and failed > checked:
            return Availability(TEMPORARILY_UNAVAILABLE, "the board's latest attempt failed after the last check",
                                entry.get("last_seen"), checked)
        return Availability(state, entry.get("reason", ""), entry.get("last_seen"), checked)

    def reconsideration_status(self, source: str, identity: str, *, now: datetime | None = None,
                               max_age_hours: float = 24) -> tuple[bool, str]:
        """(eligible, reason): historical reconsideration needs recent positive evidence."""
        current = self.get(source, identity)
        if current.state in {CLOSED, EXPIRED}:
            return False, f"{current.state}: {current.reason}"
        if current.state != OPEN or not current.last_seen:
            return False, f"unverifiable ({current.state}): {current.reason}"
        seen = datetime.fromisoformat(current.last_seen)
        age = ((now or datetime.now(timezone.utc)) - seen).total_seconds() / 3600
        if age > max_age_hours:
            return False, f"unverifiable: last confirmed open {age:.0f} h ago"
        return True, f"OPEN, confirmed {age:.0f} h ago"
