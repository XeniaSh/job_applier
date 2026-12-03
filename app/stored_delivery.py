"""One-shot delivery of a single stored vacancy (deliver-stored-vacancy).

Deliberately small: no replay framework. It rebuilds one vacancy from its
stored prepare-cache snapshot and evaluation, re-applies the current
deterministic safeguards, and sends it through the normal Telegram delivery and
history path. It never calls an LLM, never fetches mail, never calls
getUpdates, and never touches checkpoints, discovery caches or quota records.

Concurrency: before sending, a placeholder delivery row (message_id 0, status
RECOVERY_PENDING) is claimed in one IMMEDIATE transaction, so the running
service sees the identity as delivered and cannot send it at the same time.
The normal path then replaces the row with the real message id. A definite
send failure removes the claim; an ambiguous one (timeout, network error,
unreadable response) keeps it as RECOVERY_UNCERTAIN and is never retried
automatically.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.analysis_cache import vacancy_description_hash
from app.models import Decision, VacancyEvaluation

SUPPORTED_SOURCES = ("hh-email", "habr", "linkedin-email")
OVERRIDE_POTENTIAL = "potential"  # deliver POTENTIAL despite the STRONG threshold
OVERRIDE_LEAD = "lead"  # accept a Lead/Tech Lead title for this vacancy only
STATUS_PENDING = "RECOVERY_PENDING"
STATUS_UNCERTAIN = "RECOVERY_UNCERTAIN"
RECOVERY_ROUTE = "CHECK_MANUALLY — user-approved recovery"
_EXCLUDED_ALWAYS = {"INTERN", "JUNIOR"}


@dataclass
class StoredVacancy:
    source: str
    external_id: str
    vacancy: NormalizedVacancy
    evaluation: VacancyEvaluation
    first_seen_at: str | None
    history_status: str | None
    delivered_chats: list[str]
    stored_date: str | None  # date line kept in the snapshot (see publication_note)
    verification: str = ""


@dataclass
class RecoveryAssessment:
    eligible: bool
    reasons: list[str] = field(default_factory=list)  # why it is (not) deliverable
    overrides_used: list[str] = field(default_factory=list)
    route: str = RECOVERY_ROUTE
    info: list[str] = field(default_factory=list)
    evaluation: VacancyEvaluation | None = None
    hh_route: object | None = None


class StoredVacancyError(Exception):
    """The vacancy cannot be reconstructed or the request is not allowed."""


def _readonly(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _parse_analysis_text(text: str) -> dict:
    """Fields of NormalizedVacancy.to_analysis_text(), the stored source of truth."""
    fields: dict[str, str] = {}
    description: list[str] = []
    in_description = False
    for line in (text or "").splitlines():
        if in_description:
            if line.startswith(("Alert query: ", "Source URL: ", "Content completeness: ")):
                in_description = False
            else:
                description.append(line)
                continue
        if line == "Description:":
            in_description = True
            continue
        key, sep, value = line.partition(": ")
        if sep:
            fields[key] = value
    body = "\n".join(description).strip()
    fields["Description"] = "" if body == "<not available in LinkedIn email>" else body
    return fields


def load_stored_vacancy(db_path: Path, source: str, external_id: str) -> StoredVacancy:
    """Strictly read-only reconstruction; refuses when the snapshot does not reproduce its hash."""
    if source not in SUPPORTED_SOURCES:
        raise StoredVacancyError(f"unsupported source {source!r}; supported: {', '.join(SUPPORTED_SOURCES)}")
    with _readonly(db_path) as conn:
        row = conn.execute(
            "select title, company, location, url, content_completeness, snippet, analysis_text, evaluation_json, "
            "vacancy_json, visible_text, alert_query, email_subject_context from vacancy_prepare_cache "
            "where source = ? and external_id = ?", (source, external_id)).fetchone()
        if row is None:
            raise StoredVacancyError(f"no stored snapshot for {source}:{external_id}")
        history = conn.execute("select current_status, first_seen_at from application_history "
                               "where source = ? and external_id = ?", (source, external_id)).fetchone()
        chats = [str(r[0]) for r in conn.execute(
            "select chat_id from telegram_deliveries where source = ? and external_id = ?", (source, external_id))]
    (title, company, location, url, completeness, snippet, analysis_text, evaluation_json,
     vacancy_json, visible_text, alert_query, subject) = row
    try:
        snapshot = json.loads(vacancy_json or "{}")
        evaluation = VacancyEvaluation.model_validate_json(evaluation_json)
    except (ValueError, TypeError) as exc:
        raise StoredVacancyError(f"unreadable stored snapshot or evaluation: {type(exc).__name__}") from exc
    parsed = _parse_analysis_text(analysis_text)
    vacancy = NormalizedVacancy(
        source=source, external_id=external_id, title=title or parsed.get("Title", ""),
        company=company or parsed.get("Company"), location=location or parsed.get("Location"),
        employment=parsed.get("Employment"), description=parsed["Description"],
        url=url or parsed.get("Source URL", ""), published_at=parsed.get("Published at"), snippet=snippet,
        email_subject_context=subject, alert_query=alert_query or parsed.get("Alert query"),
        raw_text_preview=visible_text,
        content_completeness=completeness or parsed.get("Content completeness"))
    stored_hash = snapshot.get("description_hash")
    verification = "description hash reproduced"
    if "description_hash" not in snapshot:
        # Legacy snapshots (before description hashes) are accepted only when they
        # carry no description and their own fields agree with the stored columns
        # and the analysed text; anything else is refused.
        fields = ("title", "company", "location", "url")
        own = {f: (snapshot.get(f) or "") for f in fields}
        columns = {"title": title or "", "company": company or "", "location": location or "", "url": url or ""}
        analysed = {"title": parsed.get("Title", ""), "company": parsed.get("Company", ""),
                    "location": parsed.get("Location", ""), "url": parsed.get("Source URL", "")}
        if vacancy.description or not (own == columns == analysed) or not all(own.values()):
            raise StoredVacancyError("legacy snapshot without a description hash does not match its stored "
                                     "fields; refusing")
        verification = "legacy snapshot without hash; title/company/location/URL fields agree"
    elif not isinstance(stored_hash, str) or vacancy_description_hash(vacancy) != stored_hash:
        raise StoredVacancyError("stored snapshot does not reproduce the analyzed description; refusing")
    return StoredVacancy(source=source, external_id=external_id, vacancy=vacancy, evaluation=evaluation,
                         first_seen_at=history[1] if history else None,
                         history_status=history[0] if history else None, delivered_chats=chats,
                         stored_date=parsed.get("Published at"), verification=verification)


def publication_note(stored: StoredVacancy) -> str:
    if stored.source == "habr" and stored.stored_date:
        return f"publication date (Habr RSS): {stored.stored_date[:10]}"
    if stored.source == "linkedin-email" and stored.stored_date:
        return f"publication date unknown (LinkedIn alert email received {stored.stored_date[:10]})"
    return "publication date unknown"


def habr_expired(state_dir: Path, external_id: str) -> bool | None:
    """Stored Habr detail state: True closed/expired, False seen open, None unknown. Read-only."""
    path = state_dir / "details.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries = data.get("entries", data) if isinstance(data, dict) else {}
    for key, value in entries.items() if isinstance(entries, dict) else []:
        if external_id in str(key) and isinstance(value, dict) and "expired" in value:
            return bool(value["expired"])
    return None


def assess_stored_vacancy(stored: StoredVacancy, *, chat_id: str, overrides: set[str], constraints, policy,
                          closed: bool | None = None, companies: dict | None = None) -> RecoveryAssessment:
    """Current deterministic safeguards; only the named overrides can relax the STRONG or Lead rule."""
    from app.company_watch.application_recommendation import recommend_application
    from app.company_watch.domain_policy import excluded_domain_reason
    from app.company_watch.feasibility import assess_application_feasibility
    from app.company_watch.hh_route import HH_CHECK_MANUALLY, hh_seniority, route_hh_vacancy
    from app.company_watch.language_requirements import mandatory_language_requirement
    from app.company_watch.manual_review import nz_title_evidence
    from app.company_watch.selection_policy import apply_cached_technical_evidence, select_delivery
    from app.company_watch.seniority import classify_seniority
    from app.title_rules import jvm_title_hits, normalize_title

    vacancy, result = stored.vacancy, RecoveryAssessment(eligible=False)
    if str(chat_id) in stored.delivered_chats:
        result.reasons.append("already delivered (or a recovery send is pending/uncertain)")
    if stored.history_status in {"APPLIED", "SKIPPED"}:
        result.reasons.append(f"user marked {stored.history_status}")
    if closed:
        result.reasons.append("stored source state reports the vacancy closed or expired")
    domain = excluded_domain_reason(company=vacancy.company or "", source=vacancy.source,
                                    text=vacancy.description or "", policy=policy)
    if domain:
        result.reasons.append(f"domain exclusion: {domain}")
    language = mandatory_language_requirement(vacancy.title, vacancy.description)
    if language is not None:
        result.reasons.append(f"language exclusion: {language.reason}")
    if result.reasons:
        return result

    company = (companies or {}).get((vacancy.company or "").casefold())
    if vacancy.source == "hh-email":
        route = route_hh_vacancy(vacancy, constraints=constraints, company=company, domain_reason=None)
        if route.disposition != HH_CHECK_MANUALLY:
            result.reasons.append(f"current HH route is {route.disposition}: {route.reason}")
            return result
        result.eligible, result.evaluation, result.hh_route = True, route.evaluation, route
        result.reasons.append(route.reason)
        return result

    evaluation = apply_cached_technical_evidence(vacancy, stored.evaluation)
    if evaluation.decision == Decision.IGNORE or evaluation.technical_blockers:
        result.reasons.append("technical/core-role exclusion: "
                              + (evaluation.technical_blockers or [evaluation.decision_reason or "IGNORE"])[0])
        return result
    seniority = (hh_seniority if vacancy.source == "habr" else classify_seniority)(vacancy.title)
    if seniority.label in _EXCLUDED_ALWAYS:
        result.reasons.append(f"seniority exclusion: {seniority.label}")
        return result
    lead = seniority.label == "LEAD_MANAGER"
    if lead and OVERRIDE_LEAD not in overrides:
        result.reasons.append("seniority exclusion: lead/manager role (no vacancy-specific lead override)")
        return result
    feasibility = assess_application_feasibility(
        vacancy_text=vacancy.to_analysis_text(), location=vacancy.location,
        visa_sponsorship=evaluation.visa_sponsorship, relocation_support=evaluation.relocation_support,
        remote_type=evaluation.remote_type, work_authorization_requirement=evaluation.work_authorization_requirement,
        language_requirements=evaluation.language_requirements, location_restrictions=evaluation.location_restrictions)
    recommendation = recommend_application(decision=evaluation.decision, feasibility=feasibility,
                                           constraints=constraints, company=company, location=vacancy.location,
                                           seniority=None if lead else seniority)
    selection = select_delivery(vacancy, evaluation, feasibility, company=company, recommendation=recommendation)
    if selection.disposition != "ROUTINE":
        result.reasons.append(f"current route is {selection.disposition}: {selection.reason}")
        return result
    if vacancy.source == "linkedin-email":
        normalized = normalize_title(vacancy.title)
        if not (jvm_title_hits(normalized) or nz_title_evidence(vacancy.title)):
            result.reasons.append("no Java or credible software-engineering title evidence")
            return result
    if evaluation.decision != Decision.STRONG_MATCH:
        if OVERRIDE_POTENTIAL not in overrides:
            result.reasons.append(f"{evaluation.decision.value} is below the STRONG delivery threshold "
                                  "(no vacancy-specific override)")
            return result
        result.overrides_used.append("POTENTIAL below the STRONG threshold")
    if lead:
        result.overrides_used.append("Lead/Tech Lead title accepted for this vacancy only")
    result.eligible, result.evaluation = True, evaluation
    result.reasons.append(selection.reason)
    if result.overrides_used:
        result.route = f"{RECOVERY_ROUTE} ({'; '.join(result.overrides_used)})"
    result.info = [
        f"Recovered from stored data: {publication_note(stored)}; current availability is unknown. "
        "Open the posting before applying.",
        "Sponsorship, relocation and work rights are unconfirmed.",
    ]
    return result


def claim_delivery(db_path: Path, source: str, external_id: str, chat_id: str) -> bool:
    """Atomically reserve the identity for this chat; False if delivered, claimed or decided by the user."""
    conn = sqlite3.connect(db_path, timeout=10, isolation_level=None)
    try:
        conn.execute("begin immediate")
        taken = conn.execute("select 1 from telegram_deliveries where source = ? and external_id = ? and chat_id = ?",
                             (source, external_id, str(chat_id))).fetchone()
        status = conn.execute("select current_status from application_history where source = ? and external_id = ?",
                              (source, external_id)).fetchone()
        if taken or (status and status[0] in {"APPLIED", "SKIPPED"}):
            conn.execute("rollback")
            return False
        from datetime import datetime, timezone
        conn.execute("insert into telegram_deliveries (source, external_id, chat_id, message_id, sent_at, status) "
                     "values (?, ?, ?, 0, ?, ?)",
                     (source, external_id, str(chat_id), datetime.now(timezone.utc).isoformat(), STATUS_PENDING))
        conn.execute("commit")
        return True
    finally:
        conn.close()


def _claim_rows(db_path: Path, source: str, external_id: str, chat_id: str, sql: str, params: tuple) -> None:
    with sqlite3.connect(db_path, timeout=10) as conn:
        conn.execute(sql + " where source = ? and external_id = ? and chat_id = ? and message_id = 0 and status = ?",
                     (*params, source, external_id, str(chat_id), STATUS_PENDING))
        conn.commit()


def release_claim(db_path: Path, source: str, external_id: str, chat_id: str) -> None:
    _claim_rows(db_path, source, external_id, chat_id, "delete from telegram_deliveries", ())


def mark_claim_uncertain(db_path: Path, source: str, external_id: str, chat_id: str) -> None:
    _claim_rows(db_path, source, external_id, chat_id, "update telegram_deliveries set status = ?", (STATUS_UNCERTAIN,))


def is_ambiguous_send_error(exc: BaseException | None) -> bool:
    """True when Telegram may have delivered the message despite the error (never retried automatically)."""
    from app.telegram.client import _CONNECTION_FAILED_DESCRIPTION, TelegramRequestError

    if not isinstance(exc, TelegramRequestError):
        return exc is not None and not isinstance(exc, ValueError)
    if exc.description == _CONNECTION_FAILED_DESCRIPTION:
        return False  # the request never left this host
    if exc.error_code is not None or (exc.http_status is not None and exc.http_status >= 400):
        return False  # Telegram answered with an explicit error: nothing was sent
    return True  # timeout, network failure or an unreadable response
