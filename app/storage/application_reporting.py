"""Read-only reports of recorded evidence, never reconstructed submissions."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from app.resume_policy import RESUME_VARIANT_IDS, ResumePolicyInput, decide_resume_variant, normalize_resume_variant_id

MILESTONES = {"history_recorded": "first_seen_at", "sent": "sent_at", "prepared": "prepared_at",
              "applied_mark": "applied_at", "skipped_mark": "skipped_at"}
GROUPS = ("source", "employer", "geography", "nz", "recommended_resume")


def utc_timestamp(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def _object(value) -> dict:
    try:
        obj = json.loads(value)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, TypeError):
        return {}


def _profile(value) -> str:
    if not isinstance(value, str):
        return "unknown"
    return normalize_resume_variant_id(value) or value.strip() or "unknown"


def _label(value) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else "unknown"


def _selection(row) -> dict:
    selection = row.get("delivery_selection")
    return selection if isinstance(selection, dict) else {}


def _group(row, dimension):
    if dimension == "nz":
        location = row.get("location")
        decision = decide_resume_variant(ResumePolicyInput(location=location if isinstance(location, str) else None))
        return "NZ" if decision.is_nz else "unknown/mixed" if decision.location_warning else "other named location"
    if dimension == "recommended_resume":
        return _profile(row.get("recommended_resume"))
    key = {"employer": "company", "geography": "location"}.get(dimension, dimension)
    return _label(row.get(key))


class ApplicationReportReader:
    def __init__(self, db_path: Path, *, analysis_cache_path: Path | None = None):
        self.path = Path(db_path)
        self.notes = []
        self.columns = {}
        # No storage constructor, schema migration or DB creation.
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("pragma query_only=ON")
            conn.execute("begin")
            self.history_rows = self._read(conn, "application_history", [
                "source", "external_id", "title", "company", "location", "url", "decision",
                "decision_reason", "recommended_resume", "first_seen_at", "sent_at", "prepared_at",
                "applied_at", "skipped_at", "current_status"])
            self.preparations = self._read(conn, "application_preparations", [
                "source", "external_id", "prepared_at", "resume_name", "status"])
            cached = self._read(conn, "vacancy_prepare_cache", [
                "source", "external_id", "company", "location", "evaluation_json", "vacancy_json"])
            self.attempt_rows = self._read(conn, "application_attempts", [
                "attempt_id", "source", "external_id", "applied_at", "date_basis", "recorded_at", "company",
                "location", "recommended_resume", "applied_action_id", "is_current", "voided_at"])
            self.outcome_rows = self._read(conn, "application_outcomes", [
                "event_id", "attempt_id", "kind", "phase", "recorded_at", "occurred_at", "scheduled_for",
                "details_json", "supersedes_id", "request_key"])
        if not self.columns["application_history"]:
            self.notes.append("Application history table unavailable; historical metrics are unknown.")
        elif missing := set(MILESTONES.values()) - self.columns["application_history"]:
            self.notes.append("Retained timestamp columns unavailable: " + ", ".join(sorted(missing)))
        snapshots = {}
        for row in cached:
            policy = _object(row.get("vacancy_json"))
            evaluation = _object(row.get("evaluation_json"))
            snapshots[(row.get("source"), row.get("external_id"))] = {
                **row, "application_recommendation": policy.get("application_recommendation"),
                "delivery_selection": policy.get("delivery_selection"),
                "snapshot_origin": "sqlite_delivered_card",
                "recommended_resume": evaluation.get("resume_variant") or evaluation.get("recommended_resume"),
            }
        if analysis_cache_path is not None:
            try:
                payload = json.loads(Path(analysis_cache_path).read_text(encoding="utf-8"))
                entries = payload if isinstance(payload, list) else payload.get("entries") if isinstance(payload, dict) else None
                if isinstance(entries, dict):
                    entries = list(entries.values())
                if not isinstance(entries, list):
                    raise ValueError("Invalid analysis cache")
                for entry in entries:
                    if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k]
                                                             for k in ("source", "external_id")):
                        raise ValueError("Invalid analysis cache entry")
                for entry in entries:
                    evaluation = entry.get("evaluation") if isinstance(entry.get("evaluation"), dict) else {}
                    snapshots[(entry["source"], entry["external_id"])] = {
                        **entry, "recommended_resume": evaluation.get("resume_variant") or evaluation.get("recommended_resume"),
                        "snapshot_origin": "target_analysis_cache",
                    }
            except (OSError, ValueError, TypeError, AttributeError):
                self.notes.append("Target analysis cache unavailable/invalid; policy snapshot coverage is partial.")
        self.snapshots = list(snapshots.values())

    def _read(self, conn, table, fields):
        columns = {row[1] for row in conn.execute(f"pragma table_info({table})")}
        self.columns[table] = columns
        available = [field for field in fields if field in columns]
        return [dict(row) for row in conn.execute(f"select {', '.join(available)} from {table}")] if available else []

    @staticmethod
    def _filtered(rows, source=None, company=None):
        return [r for r in rows if (not source or r.get("source") == source)
                and (not company or company.casefold() in _label(r.get("company")).casefold())]

    def history(self, *, days=None, source=None, company=None, status=None, limit=50,
                date_field="activity", now=None):
        if days is not None and days < 1:
            raise ValueError("Days must be positive or all time")
        if date_field not in {"activity", "outcome_at", *MILESTONES.values()}:
            raise ValueError("Unknown date field")
        if date_field not in {"activity", "outcome_at"} and date_field not in self.columns["application_history"]:
            raise ValueError("Selected milestone column unavailable in this database")
        end = now or datetime.now(timezone.utc)
        start = end - timedelta(days=days) if days is not None else None
        result = []
        from app.storage.application_outcomes import project_attempts

        attempts = project_attempts(self.attempt_rows, self.outcome_rows)
        for row in self._filtered(self.history_rows, source, company):
            if status and row.get("current_status") != status:
                continue
            dates = [t for field in MILESTONES.values() if (t := utc_timestamp(row.get(field))) and t <= end]
            linked = [a for a in attempts if a["source"] == row.get("source") and a["external_id"] == row.get("external_id")]
            outcome_dates = [t for a in linked for e in a["events"]
                             if e["kind"] not in {"applied", "linked"} and (t := utc_timestamp(e["recorded_at"])) and t <= end]
            date = (max(outcome_dates, default=None) if date_field == "outcome_at" else
                    max(dates, default=None) if date_field == "activity" else utc_timestamp(row.get(date_field)))
            if date_field != "activity" and date is None:
                continue
            if date is not None and date > end:
                continue
            if start is not None and (date is None or date < start):
                continue
            valid = [a for a in linked if not a["voided_at"]]
            current = next((a for a in valid if a["is_current"]), None)
            result.append({**row, "display_date": date.isoformat() if date else "unknown", "attempts": linked,
                           "outcome": current["stage"] if current else "unknown", "attempt_id": current["attempt_id"] if current else None,
                           "date_basis": date_field, "submitted_resume": valid[0]["resume_profile"] if len(valid) == 1 else None,
                           "application_method": valid[0]["method"] if len(valid) == 1 else None})
        return sorted(result, key=lambda r: (r["display_date"] != "unknown", r["display_date"], _label(r.get("external_id"))), reverse=True)[:limit]

    def stats(self, *, days=30, source=None, company=None, now=None, mature_days=14):
        if days is not None and days < 1:
            raise ValueError("Days must be positive or all time")
        if mature_days < 1:
            raise ValueError("Maturity days must be positive")
        end = now or datetime.now(timezone.utc)
        start = end - timedelta(days=days) if days is not None else None
        rows = self._filtered(self.history_rows, source, company)

        def in_period(value):
            date = utc_timestamp(value)
            return date is not None and date <= end and (start is None or date >= start)

        def counts(selected, period=True):
            return {name: (sum(in_period(r.get(field)) if period else
                          bool((t := utc_timestamp(r.get(field))) and t <= end) for r in selected)
                          if field in self.columns["application_history"] else None)
                    for name, field in MILESTONES.items()}

        milestones = counts(rows)
        cohorts = {}
        for name, before, after in [("sent_prepared", "sent_at", "prepared_at"),
                                    ("sent_applied", "sent_at", "applied_at"),
                                    ("prepared_applied", "prepared_at", "applied_at")]:
            if before not in self.columns["application_history"] or after not in self.columns["application_history"]:
                cohorts[name] = {"numerator": None, "denominator": None, "percent": None}
                continue
            cohort = [r for r in rows if in_period(r.get(before))]
            numerator = sum(bool((a := utc_timestamp(r.get(after))) and
                                 utc_timestamp(r[before]) <= a <= end) for r in cohort)
            cohorts[name] = {"numerator": numerator, "denominator": len(cohort),
                             "percent": numerator / len(cohort) * 100 if cohort else None}
        snapshots = self._filtered(self.snapshots, source, company)
        dispositions = Counter(_label(_selection(r).get("disposition")) for r in snapshots)
        recommendations = Counter(_label(r.get("application_recommendation")) for r in snapshots)
        breakdowns = {}
        for dimension in GROUPS:
            grouped, policies = {}, {}
            for row in rows:
                grouped.setdefault(_group(row, dimension), []).append(row)
            for row in snapshots:
                policies.setdefault(_group(row, dimension), []).append(row)
            keys = set(grouped) | set(policies)
            if dimension == "recommended_resume":
                keys.update(RESUME_VARIANT_IDS)
            breakdowns[dimension] = {}
            for key in sorted(keys):
                group = grouped.get(key, [])
                policy = policies.get(key, [])
                breakdowns[dimension][key] = {
                    "history_identities_current": len(group) if self.columns["application_history"] else None,
                    "first_milestones_in_period": counts(group),
                    "latest_policy_snapshots": len(policy),
                    "delivery_dispositions": dict(Counter(_label(_selection(r).get("disposition")) for r in policy)),
                }
        applications = [r for r in rows if in_period(r.get("applied_at"))]
        prepared_before = sum(bool((p := utc_timestamp(r.get("prepared_at"))) and
                                   p <= utc_timestamp(r["applied_at"])) for r in applications)
        coverage = {field: {"column_available": field in self.columns["application_history"],
                            "missing": sum(r.get(field) in (None, "") for r in rows),
                            "invalid_or_no_timezone": sum(r.get(field) not in (None, "") and utc_timestamp(r.get(field)) is None for r in rows),
                            "future": sum(bool((t := utc_timestamp(r.get(field))) and t > end) for r in rows)}
                    for field in MILESTONES.values()}
        identities = {(r.get("source"), r.get("external_id")) for r in rows}
        prepared_profiles = Counter(_profile(r.get("resume_name")) for r in self.preparations
                                    if r.get("status") == "PREPARED" and (not source or r.get("source") == source)
                                    and (not company or (r.get("source"), r.get("external_id")) in identities))
        from app.storage.outcome_reporting import outcome_summary

        outcomes = outcome_summary(self.attempt_rows, self.outcome_rows, start=start, end=end,
                                  mature_days=mature_days, source=source, company=company) if self.columns["application_attempts"] and self.columns["application_outcomes"] else {"available": False}
        linked = {(a["source"], a["external_id"]) for a in self.attempt_rows if not a["voided_at"] and a["date_basis"] != "not_applied"}
        outcomes["current_applied_history_without_tracked_attempt"] = sum(
            r.get("current_status") == "APPLIED" and (r.get("source"), r.get("external_id")) not in linked for r in rows)
        return {
            "attempt_outcomes": outcomes,
            "period": {"start_inclusive": start.isoformat() if start else None, "end_inclusive": end.isoformat(), "days": days},
            "history_identities_current": len(rows) if self.columns["application_history"] else None,
            "current_statuses_all_time": dict(Counter(_label(r.get("current_status")) for r in rows))
                if "current_status" in self.columns["application_history"] else None,
            "first_milestones_in_period": milestones,
            "cumulative_first_milestones": counts(rows, period=False),
            "first_applied_marks_still_currently_applied": sum(r.get("current_status") == "APPLIED" for r in applications)
                if {"applied_at", "current_status"} <= self.columns["application_history"] else None,
            "prepared_before_first_applied_evidence": prepared_before
                if {"applied_at", "prepared_at"} <= self.columns["application_history"] else None,
            "applied_marks_without_prior_prepared_evidence": len(applications) - prepared_before
                if "applied_at" in self.columns["application_history"] else None,
            "lifecycle_event_totals": None, "prepare_requested_events": None, "confirmed_submissions": None,
            "manual_vs_prepare_assisted_submissions": None, "actually_submitted_resumes": None,
            "cohorts": cohorts,
            "history_first_decisions_all_time": dict(Counter(_label(r.get("decision")) for r in rows))
                if "decision" in self.columns["application_history"] else None,
            "latest_policy_snapshot": {"identities": len(snapshots), "delivery_dispositions": dict(dispositions) if snapshots else None,
                                       "provenance": dict(Counter(r["snapshot_origin"] for r in snapshots)),
                                       "application_recommendations": dict(recommendations) if snapshots else None},
            "latest_prepared_package_profiles_all_time": dict(prepared_profiles)
                if {"status", "resume_name"} <= self.columns["application_preparations"] else None,
            "breakdowns": breakdowns, "timestamp_coverage": coverage,
            "notes": [*self.notes, "History is not the raw discovery inventory; timestamps are first retained milestones, not an event log.",
                      "Applied marks are user reports, not verified submissions; Undo does not erase their timestamps.",
                      "Cohorts use the same identities, ordered milestones through report time; ratios are documented lower bounds, not verified submission conversions.",
                      "Latest policy/package snapshots are not period events; cache and SQLite snapshots are not atomic together.",
                      "On overlapping identities, the Target Companies cache takes precedence over delivered-card policy snapshots.",
                      "Registry IDs include optional profiles without local PDFs; recommendation counts do not establish file availability.",
                      "Missing Prepared evidence does not prove manual application; ATS Prepare and legacy coverage are incomplete.",
                      "Recommended/prepared/downloaded profiles do not identify the resume actually submitted. Get resume is not Prepared or Applied."]}
