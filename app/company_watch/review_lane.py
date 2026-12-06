"""Target Companies manual-review lane for strong matches whose sponsorship is not stated.

A bounded, separately counted route for vacancies that would otherwise stay RETAIN only
because sponsorship or relocation eligibility is uncertain. Never a general exception:
STRONG technical match only, approved employment countries only (from the vacancy's
location, never the employer's headquarters), no technical blocker or review point, no
work-rights or restricted-scope requirement, no explicit sponsorship refusal, no domain
exclusion, recent positive availability, never delivered/applied/skipped, and analysed
after the lane was activated (historical cache replay is excluded). Cards state that
sponsorship and employment eligibility are not confirmed. Deterministic; no LLM calls.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from app.models import Decision

ACTIVATION_KEY = "tc_review_lane_activated_at"
QUOTA_KEY = "tc_review_quota"
REVIEW_NOTE = "Strong technical match. Visa sponsorship and employment eligibility are not confirmed."
REVIEW_ROUTE = "Manual review: sponsorship and employment eligibility unconfirmed"

_EU = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU",
       "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE"}
_EEA_ONLY = {"IS", "LI", "NO"}
APPROVED_COUNTRIES = frozenset(_EU | _EEA_ONLY | {"AU", "GB", "CA", "CH", "SG", "US"})

# Countries in the approved list that the salary-market table does not recognise.
_EXTRA_COUNTRIES = {
    "BE": r"belgium|brussels|antwerp|ghent", "BG": r"bulgaria|sofia\b", "HR": r"croatia|zagreb",
    "DK": r"denmark|copenhagen|aarhus", "GR": r"greece|athens|thessaloniki", "HU": r"hungary|budapest",
    "LU": r"luxembourg", "MT": r"\bmalta\b|valletta", "RO": r"romania|bucharest|cluj", "SK": r"slovakia|bratislava",
    "SI": r"slovenia|ljubljana", "IS": r"iceland|reykjavik", "LI": r"liechtenstein", "NO": r"norway|oslo\b",
    "US": r"menlo park|mountain view|palo alto|san jose|los angeles|denver|atlanta|miami|washington, d\.?c",
}
# US state abbreviations only in their usual "City, ST" form (case-sensitive; "IL" is not used: Israel).
_US_STATE = re.compile(r",\s*(?:CA|NY|WA|TX|MA|CO|GA|NC|OR|VA|NJ|PA|AZ|UT|MN|FL)\b")


def employment_countries(location: str | None) -> set[str]:
    """Country codes named by the vacancy's own location (headquarters are never used)."""
    from app.salary_market import _find_markets

    text = location or ""
    codes = {code for kind, code in _find_markets(text) if kind == "country"}
    codes |= {code for code, pattern in _EXTRA_COUNTRIES.items() if re.search(pattern, text, re.IGNORECASE)}
    if _US_STATE.search(text):
        codes.add("US")
    return codes


@dataclass(frozen=True)
class ReviewAssessment:
    eligible: bool
    reason: str
    rank: tuple = ()


def _timestamp(value: str | None) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def assess_review_lane(*, vacancy, evaluation, feasibility, selection, recommendation, domain_reason: str | None,
                       history_status: str | None, delivered: bool, availability: tuple[bool, str],
                       analyzed_at: str | None, activated_at: str | None,
                       historical_authorized: bool = False) -> ReviewAssessment:
    """Whether a RETAIN vacancy may use the review lane, with the deciding reason.

    ``historical_authorized`` is passed only by the explicit, operator-authorized reconsideration
    command for named vacancies; it skips the activation-time check alone (never the boundary itself).
    """
    if not vacancy.source.startswith("target_company:"):
        return ReviewAssessment(False, "not a Target Companies vacancy")
    if delivered or history_status in {"APPLIED", "SKIPPED"}:
        return ReviewAssessment(False, "already delivered, applied or skipped")
    if selection is None or selection.disposition != "RETAIN" or not selection.reason.startswith("Non-priority location;"):
        return ReviewAssessment(False, "not held back only for unknown sponsorship")
    if evaluation is None or evaluation.decision != Decision.STRONG_MATCH:
        return ReviewAssessment(False, "not a strong technical match")
    if evaluation.technical_blockers or evaluation.technical_review_points:
        return ReviewAssessment(False, "technical blocker or review point")
    if recommendation is not None and recommendation.label == "SKIP":
        return ReviewAssessment(False, "recommendation exclusion: " + "; ".join(recommendation.reasons))
    if (feasibility.visa_sponsorship == "no" or feasibility.work_authorization_verified
            or feasibility.geographic_restriction_verified):
        return ReviewAssessment(False, "explicit sponsorship refusal or employment restriction")
    if domain_reason:
        return ReviewAssessment(False, f"domain exclusion: {domain_reason}")
    countries = employment_countries(vacancy.location)
    if not countries:
        return ReviewAssessment(False, "employment country not determined from the location")
    if not countries <= APPROVED_COUNTRIES:
        return ReviewAssessment(False, f"employment country outside the approved list: {', '.join(sorted(countries))}")
    available, why = availability
    if not available:
        return ReviewAssessment(False, f"availability: {why}")
    if not historical_authorized and (not activated_at or not analyzed_at or analyzed_at < activated_at):
        return ReviewAssessment(False, "analysed before the lane was activated (historical; use reconsideration)")
    rank = (-_timestamp(vacancy.published_at), -(evaluation.match_percentage or 0.0))
    return ReviewAssessment(True, f"strong match in {', '.join(sorted(countries))}; sponsorship not stated", rank)
