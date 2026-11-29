"""Descriptive, matched-attempt outcome cohorts; no historical inference."""
from collections import Counter
from datetime import timedelta
import json
import re
from statistics import median

from app.resume_policy import ResumePolicyInput, decide_resume_variant
from app.storage.application_outcomes import INTERVIEWS, PREPARE_KINDS, project_attempts


def market(location):
    if not location:
        return "unknown"
    markets = []
    if decide_resume_variant(ResumePolicyInput(location=location)).is_nz or re.search(r"\bnew zealand\b", location, re.I):
        markets.append("NZ")
    for label, pattern in [("RU", r"\brussia\b|россия"), ("KZ", r"\bkazakhstan\b|казахстан"),
                           ("UZ", r"\buzbekistan\b|узбекистан"), ("AU", r"\baustralia\b")]:
        if re.search(pattern, location, re.I):
            markets.append(label)
    return "/".join(sorted(markets)) if markets else "unknown/other recorded location"


def outcome_summary(attempts, events, *, start, end, mature_days, source=None, company=None):
    from app.storage.application_reporting import utc_timestamp

    # Corrections become effective when recorded; future-dated appointments do
    # not turn into completed interviews or past responses.
    events = [e for e in events if (t := utc_timestamp(e.get("recorded_at"))) and t <= end]
    projected = project_attempts(attempts, events)
    filtered = [a for a in projected if not a["voided_at"] and (not source or a["source"] == source)
                and (not company or company.casefold() in (a["company"] or "").casefold())]
    cohort = [a for a in filtered if (t := utc_timestamp(a["applied_at"])) and t <= end and (start is None or t >= start)]

    def summarize(rows):
        counters = Counter()
        first_actual, first_recorded = [], []
        for attempt in rows:
            flags = set()
            human_dates, recorded_dates = [], []
            unknown_human_date = False
            outcomes = []
            applied = utc_timestamp(attempt["applied_at"])
            for event in attempt["effective_events"]:
                kind = event["kind"]
                if kind not in {"applied", "linked", "details", "applied_undone"} | PREPARE_KINDS:
                    outcomes.append(event)
                details = json.loads(event["details_json"])
                positive = kind == "positive_response" or kind in INTERVIEWS or kind == "offer"
                human = positive or kind == "human_response" or (kind == "rejection" and details.get("human") is True)
                if human:
                    flags.add("human_response")
                    recorded_dates.append(utc_timestamp(event["recorded_at"]))
                    actual = utc_timestamp(event.get("occurred_at"))
                    if actual is None:
                        unknown_human_date = True
                    else:
                        human_dates.append(actual)
                if positive:
                    flags.add("positive_response")
                if kind in INTERVIEWS:
                    flags.add(kind + "_" + event["phase"])
                if kind in {"offer", "rejection", "withdrawn", "acknowledgement"}:
                    flags.add(kind)
            if attempt["viable_offer"] is True:
                flags.add("viable_offer")
            if "offer" in flags and attempt["viable_offer"] is None:
                flags.add("offer_viability_unknown")
            if not outcomes:
                flags.add("no_outcome_recorded")
            if "human_response" not in flags:
                flags.add("no_recorded_human_response")
                if not flags & {"rejection", "offer", "withdrawn"}:
                    flags.add("awaiting_or_no_recorded_response")
            counters.update(flags)
            if recorded_dates and min(recorded_dates) >= applied:
                first_recorded.append((min(recorded_dates) - applied).total_seconds() / 86400)
            if human_dates and not unknown_human_date and attempt["date_basis"] == "user_supplied" and min(human_dates) >= applied:
                first_actual.append((min(human_dates) - applied).total_seconds() / 86400)
        metrics = {}
        for name in ("human_response", "positive_response", "hr_screen_completed", "technical_interview_completed",
                     "other_interview_completed", "hr_screen_scheduled", "technical_interview_scheduled",
                     "other_interview_scheduled", "hr_screen_reported", "technical_interview_reported",
                     "other_interview_reported", "offer", "viable_offer", "rejection", "withdrawn"):
            metrics[name] = {"recorded_attempts": counters[name], "denominator": len(rows),
                             "percent": counters[name] / len(rows) * 100 if rows else None}
        return {"attempts": len(rows), "date_basis": dict(Counter(a["date_basis"] for a in rows)),
            "recorded_prepare_assistance_attempts": sum(any(
                e["kind"] in {"autofill_completed_manual", "autofill_completed_full", "preparation_failed"}
                and json.loads(e["details_json"]).get("assistance_evidence") is True for e in a["effective_events"]) for a in rows),
            "user_confirmed_prepare_assisted": sum(a["method"] == "prepare_assisted" for a in rows),
            "mature_attempts": sum(utc_timestamp(a["applied_at"]) <= end - timedelta(days=mature_days) for a in rows),
            "metrics": metrics, "no_outcome_recorded": counters["no_outcome_recorded"],
            "no_recorded_human_response": counters["no_recorded_human_response"],
            "awaiting_or_no_recorded_response": counters["awaiting_or_no_recorded_response"],
            "automatic_acknowledgement_only": sum(
                any(e["kind"] == "acknowledgement" for e in a["effective_events"]) and
                not any(e["kind"] not in {"acknowledgement", "details", "applied", "linked"} | PREPARE_KINDS for e in a["effective_events"])
                for a in rows),
            "offer_viability_unknown": counters["offer_viability_unknown"],
            "time_to_first_response_days": {"dated_attempts": len(first_actual), "median": median(first_actual) if first_actual else None},
            "time_to_first_recorded_response_days": {"attempts": len(first_recorded), "median": median(first_recorded) if first_recorded else None}}

    mature = [a for a in cohort if utc_timestamp(a["applied_at"]) <= end - timedelta(days=mature_days)]
    mature_ids = {a["attempt_id"] for a in mature}
    recent = [a for a in cohort if a["attempt_id"] not in mature_ids]
    breakdowns = {}
    for dimension in ("source", "employer", "market", "actual_resume", "method"):
        groups = {}
        for attempt in cohort:
            key = market(attempt["location"]) if dimension == "market" else attempt.get(
                {"employer": "company", "actual_resume": "resume_profile"}.get(dimension, dimension)) or "unknown"
            groups.setdefault(key, []).append(attempt)
        breakdowns[dimension] = {key: summarize(rows) for key, rows in sorted(groups.items())}
    selected_ids = {a["attempt_id"] for a in projected if (not source or a["source"] == source)
                    and (not company or company.casefold() in (a["company"] or "").casefold())}
    preparation_events = [e for e in events if e["attempt_id"] in selected_ids and e["kind"] in PREPARE_KINDS
                          and (start is None or utc_timestamp(e["recorded_at"]) >= start)]
    return {"available": True, "cohort_date": "recorded Applied confirmation, user-supplied date, or explicitly linked legacy first mark",
        "preparation_events_in_period": dict(Counter(e["kind"] for e in preparation_events)),
        "assistance_completed_runs_in_period": sum(e["kind"] in {"autofill_completed_manual", "autofill_completed_full"}
            and json.loads(e["details_json"]).get("assistance_evidence") is True for e in preparation_events),
        "preparation_only_attempts": sum(a["date_basis"] == "not_applied" for a in filtered),
        "mature_days": mature_days, "all": summarize(cohort), "mature": summarize(mature), "recent": summarize(recent),
        "undated_attempts_excluded": sum(a["date_basis"] != "not_applied" and utc_timestamp(a["applied_at"]) is None for a in filtered),
        "voided_attempts_excluded": sum(bool(a["voided_at"]) for a in projected
            if (not source or a["source"] == source)
            and (not company or company.casefold() in (a["company"] or "").casefold())), "breakdowns": breakdowns,
        "notes": ["Rates are recorded-evidence lower bounds on the same application attempts, not confirmed non-response or rejection rates.",
                  "Denominators contain tracked attempts only. Selectively linked legacy applications can bias rates; unlinked history has unknown outcomes.",
                  "Observed Prepare stages cover Target Companies ATS runtime only, separately from legacy preparation-package milestones. Neither confirms submission or actual method.",
                  "Scheduled interviews count as invitations, not completed interviews. Automatic acknowledgements are excluded from human/positive responses.",
                  "True response delay requires user-supplied application/occurrence dates and no undated human outcomes; recording delay is shown separately.",
                  "Descriptive small samples and unrecorded outcomes cannot establish statistically reliable or causal resume effectiveness."]}
