"""Small, explicit application-attempt and human-entered outcome records."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sqlite3

from app.resume_policy import RESUME_VARIANT_IDS

KINDS = {"human_response", "positive_response", "hr_screen", "technical_interview",
         "other_interview", "rejection", "offer", "withdrawn", "acknowledgement", "details"}
INTERVIEWS = {"hr_screen", "technical_interview", "other_interview"}
METHODS = {"manual", "prepare_assisted"}
PREPARE_KINDS = {"prepare_requested", "prepare_started", "autofill_completed_manual", "autofill_completed_full",
                 "preparation_manual_required", "preparation_failed"}


def ensure_outcome_schema(conn):
    conn.execute("""create table if not exists application_attempts (
        attempt_id text primary key, source text not null, external_id text not null,
        applied_at text, date_basis text not null, recorded_at text not null,
        company text, location text, recommended_resume text,
        applied_action_id text, is_current integer not null default 1, voided_at text)""")
    conn.execute("""create unique index if not exists application_attempt_current
        on application_attempts(source, external_id) where is_current = 1""")
    conn.execute("""create table if not exists application_outcomes (
        event_id integer primary key autoincrement, attempt_id text not null references application_attempts(attempt_id),
        kind text not null, phase text not null, recorded_at text not null, occurred_at text,
        scheduled_for text, details_json text not null, supersedes_id integer,
        request_key text unique)""")
    conn.execute("create index if not exists application_outcomes_attempt on application_outcomes(attempt_id, event_id)")


def _date(value, *, future=False):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or (not future and parsed > datetime.now(timezone.utc)):
            raise ValueError
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError):
        raise ValueError("Use an ISO timestamp with timezone; occurrence dates cannot be future") from None


def ensure_attempt(conn, source, external_id, *, now, action_id=None, applied_at=None, new=False, draft=False):
    conn.row_factory = sqlite3.Row
    current = conn.execute("select * from application_attempts where source=? and external_id=? and is_current=1",
                           (source, external_id)).fetchone()
    if current is not None and not new:
        if current["date_basis"] == "not_applied" and (action_id or applied_at):
            stamp = _date(applied_at) if applied_at else now
            basis = "user_supplied" if applied_at else "confirmation_time"
            conn.execute("update application_attempts set applied_at=?,date_basis=?,applied_action_id=? where attempt_id=?",
                         (stamp, basis, action_id, current["attempt_id"]))
            conn.execute("""insert into application_outcomes(attempt_id,kind,phase,recorded_at,occurred_at,details_json,request_key)
                values(?,'applied','reported',?,?,'{}',?)""", (current["attempt_id"], now, stamp, "applied:" + current["attempt_id"]))
            return dict(conn.execute("select * from application_attempts where attempt_id=?", (current["attempt_id"],)).fetchone())
        return dict(current)
    history = conn.execute("select * from application_history where source=? and external_id=?",
                           (source, external_id)).fetchone()
    history = dict(history) if history is not None else None
    if history is None and not draft:
        raise ValueError("Vacancy has no application history")
    if not draft and action_id is None and applied_at is None and history.get("current_status") != "APPLIED":
        raise ValueError("Confirm Applied first, or supply --applied-at explicitly")
    stamp = None if draft else _date(applied_at) if applied_at else now if action_id else history.get("applied_at")
    if stamp:
        try:
            stamp = _date(stamp)
        except ValueError:
            stamp = None
    basis = "not_applied" if draft else "user_supplied" if applied_at else "confirmation_time" if action_id else "legacy_first_mark" if stamp else "unknown"
    if current is not None:
        conn.execute("update application_attempts set is_current=0 where attempt_id=?", (current["attempt_id"],))
    identity = secrets.token_hex(8)
    conn.execute("""insert into application_attempts
        (attempt_id, source, external_id, applied_at, date_basis, recorded_at, company, location,
         recommended_resume, applied_action_id) values (?,?,?,?,?,?,?,?,?,?)""",
        (identity, source, external_id, stamp, basis, now, history.get("company") if history else None,
         history.get("location") if history else None, history.get("recommended_resume") if history else None, action_id))
    if not draft:
        conn.execute("""insert into application_outcomes(attempt_id,kind,phase,recorded_at,occurred_at,details_json,request_key)
            values(?,?,?,?,?,?,?)""", (identity, "applied" if action_id or applied_at else "linked", "reported", now,
            stamp if action_id or applied_at else None, "{}", "applied:" + identity))
    return dict(conn.execute("select * from application_attempts where attempt_id=?", (identity,)).fetchone())


def link_legacy_applied_mark(conn, source, external_id, now, *, expected_action_id=None):
    """Associate an observed, uniquely identified legacy mark; never infer one."""
    from app.storage.telegram_delivery import ALLOWED_STATUSES

    conn.row_factory = sqlite3.Row
    history = conn.execute("select current_status, applied_at from application_history where source=? and external_id=?",
                           (source, external_id)).fetchone()
    marks = conn.execute("""select chat_id, last_action, last_action_id, last_action_at, previous_status
        from telegram_deliveries where source=? and external_id=? and status='APPLIED'""", (source, external_id)).fetchall()
    if not history or history["current_status"] != "APPLIED" or len(marks) != 1:
        return
    mark = marks[0]
    token = mark["last_action_id"]
    if (not token or str(mark["last_action"]).upper() != "APPLIED"
            or mark["previous_status"] not in ALLOWED_STATUSES or mark["previous_status"] == "APPLIED"
            or (expected_action_id is not None and token != expected_action_id)):
        return
    try:
        stamp = _date(history["applied_at"])
        if stamp is None or stamp != _date(mark["last_action_at"]):
            return
    except ValueError:
        return
    # An independently confirmed application has its own token/date basis or
    # explicit application-date event. Never borrow its identity for an Undo.
    candidates = conn.execute("""select * from application_attempts a where source=? and external_id=?
        and date_basis='legacy_first_mark' and applied_action_id is null and voided_at is null
        and exists(select 1 from application_outcomes e where e.attempt_id=a.attempt_id and e.kind='linked')
        and not exists(select 1 from application_outcomes e where e.attempt_id=a.attempt_id
            and e.kind='applied')""",
        (source, external_id)).fetchall()
    if len(candidates) != 1:
        return
    attempt = candidates[0]
    if any("application_date" in json.loads(row[0]) for row in conn.execute(
            "select details_json from application_outcomes where attempt_id=?", (attempt["attempt_id"],))):
        return
    try:
        if _date(attempt["applied_at"]) != stamp:
            return
    except ValueError:
        return
    if conn.execute("""select 1 from application_attempts where source=? and external_id=? and applied_action_id=?""",
                    (source, external_id, token)).fetchone():
        return
    conn.execute("update application_attempts set applied_action_id=? where attempt_id=?", (token, attempt["attempt_id"]))
    evidence = {"legacy_applied_mark": {"chat_id": mark["chat_id"], "action_id": token, "marked_at": mark["last_action_at"]}}
    conn.execute("""insert into application_outcomes(attempt_id,kind,phase,recorded_at,details_json,request_key)
        values(?,'linked','reported',?,?,?)""", (attempt["attempt_id"], now, json.dumps(evidence),
        "legacy-mark:" + attempt["attempt_id"] + ":" + token))


def undo_applied_attempt(conn, source, external_id, action_id, now):
    rows = conn.execute("""select attempt_id from application_attempts where source=? and external_id=?
        and applied_action_id=? and voided_at is null""", (source, external_id, action_id)).fetchall()
    if len(rows) == 1:
        row = rows[0]
        conn.execute("update application_attempts set voided_at=?,is_current=0 where attempt_id=?", (now, row[0]))
        conn.execute("""insert into application_outcomes(attempt_id,kind,phase,recorded_at,details_json,request_key)
            values(?,'applied_undone','reported',?,'{}',?)""", (row[0], now, "undo:" + row[0] + ":" + action_id))


def project_attempts(attempts, events):
    grouped = {}
    for event in events:
        grouped.setdefault(event["attempt_id"], []).append(event)
    result = []
    for attempt in attempts:
        timeline = sorted(grouped.get(attempt["attempt_id"], []), key=lambda e: e["event_id"])
        active = {}
        for event in timeline:
            if event.get("supersedes_id") is not None:
                active.pop(event["supersedes_id"], None)
            if event["kind"] != "correction":
                active[event["event_id"]] = event
        profile = method = note = viable = None
        applied_at, date_basis = attempt.get("applied_at"), attempt["date_basis"]
        stage = None
        offer = False
        for event in active.values():
            detail = json.loads(event["details_json"])
            if "resume_profile" in detail:
                profile = detail["resume_profile"]
            if "method" in detail:
                method = detail["method"]
            if "note" in detail:
                note = detail["note"]
            if "application_date" in detail:
                applied_at = detail["application_date"]
                date_basis = "user_supplied" if applied_at else "unknown"
            if event["kind"] == "offer":
                offer, viable = True, detail.get("viable_offer")
            elif offer and "viable_offer" in detail:
                viable = detail["viable_offer"]
            if event["kind"] in KINDS - {"details"}:
                stage = event["kind"] + (":" + event["phase"] if event["kind"] in INTERVIEWS else "")
        if stage is None:
            stage = "not_applied" if date_basis == "not_applied" else "applied" if date_basis != "unknown" else "linked; application date unknown"
        result.append({**attempt, "applied_at": applied_at, "date_basis": date_basis,
            "events": timeline, "effective_events": list(active.values()),
            "revision": timeline[-1]["event_id"] if timeline else 0, "resume_profile": profile,
            "method": method, "note": note, "viable_offer": viable if offer else None,
            "stage": "applied_undone" if attempt["voided_at"] else stage})
    return result


class ApplicationOutcomeStore:
    def __init__(self, db_path):
        self.path = Path(db_path)

    def _connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def read(self, attempt_id):
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            attempts = [dict(r) for r in conn.execute("select * from application_attempts where attempt_id=?", (attempt_id,))]
            events = [dict(r) for r in conn.execute("select * from application_outcomes where attempt_id=? order by event_id", (attempt_id,))]
        if not attempts:
            raise ValueError("Application attempt not found")
        return project_attempts(attempts, events)[0]

    def link(self, source, external_id, *, applied_at=None, new=False, confirmed=False, request_key=None):
        with closing(self._connect()) as conn, conn:
            conn.execute("begin immediate")
            duplicate = conn.execute("""select a.* from application_outcomes e join application_attempts a using(attempt_id)
                where e.request_key=?""", (request_key,)).fetchone() if request_key else None
            if duplicate:
                if (duplicate["source"], duplicate["external_id"]) != (source, external_id):
                    raise ValueError("Request ID already identifies a different application")
                row = dict(duplicate)
            else:
                row = ensure_attempt(conn, source, external_id, now=datetime.now(timezone.utc).isoformat(),
                                     applied_at=applied_at, new=new, action_id=secrets.token_hex(8) if confirmed else None)
                if request_key:
                    conn.execute("update application_outcomes set request_key=? where attempt_id=? and request_key=?",
                                 (request_key, row["attempt_id"], "applied:" + row["attempt_id"]))
            if not confirmed and applied_at is None and not new:
                link_legacy_applied_mark(conn, source, external_id, datetime.now(timezone.utc).isoformat())
        return self.read(row["attempt_id"])

    def preparation(self, source, external_id, kind, *, run_id, details=None):
        if kind not in PREPARE_KINDS:
            raise ValueError("Unknown preparation stage")
        now = datetime.now(timezone.utc).isoformat()
        key = f"prep:{source}:{external_id}:{run_id}:" + ("completion" if kind.startswith("autofill_completed") else kind)
        with closing(self._connect()) as conn, conn:
            conn.execute("begin immediate")
            if conn.execute("select 1 from application_outcomes where request_key=?", (key,)).fetchone():
                return
            attempt = ensure_attempt(conn, source, external_id, now=now, draft=True)
            conn.execute("""insert into application_outcomes
                (attempt_id,kind,phase,recorded_at,occurred_at,details_json,request_key) values(?,?,'reported',?,?,?,?)""",
                (attempt["attempt_id"], kind, now, now, json.dumps(details or {}), key))

    def record(self, attempt_id, kind, *, phase="reported", occurred_at=None, scheduled_for=None,
               details=None, correct_event=None, request_key=None, expected_revision=None):
        if kind not in KINDS | {"correction"}:
            raise ValueError("Unknown outcome")
        if phase not in {"reported", "scheduled", "completed"} or (kind not in INTERVIEWS and phase != "reported"):
            raise ValueError("Only interviews have scheduled/completed phases")
        occurred_at, scheduled_for = _date(occurred_at), _date(scheduled_for, future=True)
        if scheduled_for and (kind not in INTERVIEWS or phase != "scheduled"):
            raise ValueError("A scheduled date requires a scheduled interview")
        details = dict(details or {})
        if set(details) - {"resume_profile", "method", "note", "viable_offer", "human", "application_date"}:
            raise ValueError("Unsupported confirmation field")
        if details.get("resume_profile") is not None and details["resume_profile"] not in RESUME_VARIANT_IDS:
            raise ValueError("Unknown submitted resume ID")
        if details.get("method") is not None and details["method"] not in METHODS:
            raise ValueError("Method must be manual, prepare_assisted or unknown")
        if details.get("note") is not None and (not isinstance(details["note"], str) or len(details["note"]) > 500):
            raise ValueError("Note must be at most 500 characters")
        for key in ("viable_offer", "human"):
            if key in details and details[key] is not None and not isinstance(details[key], bool):
                raise ValueError("Confirmation must be yes, no or unknown")
        if "application_date" in details:
            details["application_date"] = _date(details["application_date"])
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as conn, conn:
            conn.execute("begin immediate")
            attempt = conn.execute("select * from application_attempts where attempt_id=?", (attempt_id,)).fetchone()
            if attempt is None or attempt["voided_at"]:
                raise ValueError("Application attempt is missing or Applied was undone")
            duplicate = conn.execute("select * from application_outcomes where request_key=?", (request_key,)).fetchone() if request_key else None
            if duplicate:
                if (duplicate["attempt_id"], duplicate["kind"], duplicate["phase"], duplicate["occurred_at"], duplicate["scheduled_for"], json.loads(duplicate["details_json"]), duplicate["supersedes_id"]) != (
                    attempt_id, kind, phase, occurred_at, scheduled_for, details, correct_event):
                    raise ValueError("Request ID already identifies a different update")
                return self.read(attempt_id)
            events = [dict(r) for r in conn.execute("select * from application_outcomes where attempt_id=? order by event_id", (attempt_id,))]
            current = project_attempts([dict(attempt)], events)[0]
            if current["date_basis"] == "not_applied" and "application_date" not in details:
                raise ValueError("Confirm Applied before recording an application outcome")
            if expected_revision is not None and expected_revision != current["revision"]:
                raise ValueError("Menu changed; reopen Outcome before updating")
            application_date = details.get("application_date", current["applied_at"])
            if occurred_at and application_date and occurred_at < application_date:
                raise ValueError("Outcome cannot precede the recorded application date")
            if "application_date" in details and application_date and any(
                e["occurred_at"] and e["kind"] in KINDS and e["occurred_at"] < application_date
                for e in current["effective_events"] if e["event_id"] != correct_event):
                raise ValueError("Application date would follow an existing dated outcome; correct that outcome first")
            if correct_event is not None:
                targets = [e for e in current["effective_events"] if e["event_id"] == correct_event and e["kind"] in KINDS]
                if not targets:
                    raise ValueError("Correction target is stale or belongs to another attempt")
            elif kind == "correction":
                raise ValueError("Correction requires an event ID")
            if "viable_offer" in details and kind != "offer" and not any(e["kind"] == "offer" for e in current["effective_events"]):
                raise ValueError("Record an offer before confirming its employment route")
            conn.execute("""insert into application_outcomes
                (attempt_id,kind,phase,recorded_at,occurred_at,scheduled_for,details_json,supersedes_id,request_key)
                values(?,?,?,?,?,?,?,?,?)""", (attempt_id, kind, phase, now, occurred_at, scheduled_for,
                json.dumps(details, ensure_ascii=False), correct_event, request_key))
        return self.read(attempt_id)
