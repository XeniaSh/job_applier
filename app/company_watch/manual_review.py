"""Bounded manual-review delivery for incomplete LinkedIn email cards.

A LinkedIn alert card usually carries only title, company and location, so the
existing selection policy keeps non-priority vacancies as RETAIN: employment
eligibility cannot be established without the description. This module lets a
small, configurable number of the most relevant RETAIN cards per day reach the
user as clearly labelled CHECK_MANUALLY cards. It never changes ROUTINE, RETAIN
or SKIP decisions and never treats unknown sponsorship as eligibility.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import time
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

from app.company_watch.feasibility import is_advertised_remote_location
from app.models import Decision
from app.title_rules import (
    RULE_JAVA_ANDROID_DOWNGRADE,
    RULE_JAVA_QA_DOWNGRADE,
    backend_role_hits,
    classify_title_match,
    domain_mismatch_title_hits,
    genuine_backend_title_hits,
    jvm_title_hits,
    normalize_title,
)

MANUAL_REVIEW = "MANUAL_REVIEW"
MANUAL_REVIEW_SOURCE = "linkedin-email"
MANUAL_REVIEW_ROUTE = "CHECK_MANUALLY — description and employment conditions are unavailable"
MANUAL_REVIEW_INFO = (
    "Limited manual review: the LinkedIn email has no job description, so sponsorship, "
    "relocation and work rights are unknown. Open the posting before applying."
)
QUOTA_STATE_KEY = "linkedin_manual_review_quota"
INCOMPLETE = frozenset({"PARTIAL", "MINIMAL"})

# Decision reasons that only describe information missing from the email card.
# For an incomplete card they are not evidence that Java is absent.
_ABSENCE_REASONS = (
    "no java/kotlin/jvm requirement is explicitly present",
    "lacks enough explicit stack evidence",
    "does not specify the technology stack",
)
_ENGINEERING_WORD = re.compile(
    r"\b(?:engineer|developer|programmer|entwickler\w*|utvikler\w*|utvecklare|ontwikkelaar|"
    r"programista|разработчик\w*|architect)\b|entwickler|utvikler", re.IGNORECASE)
_AI_ROLE = re.compile(r"\b(?:ai|ml|llm|genai|machine learning|artificial intelligence)\b", re.IGNORECASE)
_ALTERNATIVE_STACK = re.compile(r"\bor java\b|\bjava or\b|full[ -]?stack|fullstack", re.IGNORECASE)
_NON_BACKEND = re.compile(
    r"\b(?:front[ -]?end|mobile|ios|android|qa|tester|test automation|sdet|devops|sre|"
    r"data engineer|data scientist)\b", re.IGNORECASE)
_LOCAL_LANGUAGE_TITLE = re.compile(r"entwickler|utvikler|utvecklare|ontwikkelaar|programista|\(m/w/d\)", re.IGNORECASE)


@dataclass(frozen=True)
class TitleEvidence:
    tier: int  # 0 explicit Java/Kotlin backend or Java-based AI; 1 Java as an accepted alternative / full-stack
    reason: str


def title_jvm_evidence(title: str) -> TitleEvidence | None:
    """Explicit Java/Kotlin/JVM engineering evidence in the title, or None."""
    normalized = normalize_title(title or "")
    if not jvm_title_hits(normalized):
        return None
    classification = classify_title_match(title)
    if classification.match_strength == Decision.IGNORE or classification.rule in {
            RULE_JAVA_QA_DOWNGRADE, RULE_JAVA_ANDROID_DOWNGRADE}:
        return None
    if domain_mismatch_title_hits(normalized) and not genuine_backend_title_hits(normalized):
        return None
    if _NON_BACKEND.search(normalized):
        return None
    if not (backend_role_hits(normalized) or _ENGINEERING_WORD.search(title) or _ALTERNATIVE_STACK.search(title)):
        return None
    if _ALTERNATIVE_STACK.search(title):
        return TitleEvidence(1, "Java is named in the title as an accepted stack (full-stack/alternative)")
    if _AI_ROLE.search(normalized):
        return TitleEvidence(0, "Java-based AI engineering role in the title")
    return TitleEvidence(0, "Explicit Java/Kotlin backend engineering title")


def adjust_incomplete_evaluation(evaluation, *, title: str, content_completeness: str | None):
    """An IGNORE caused only by the missing description is not a stack mismatch.

    Applies only to incomplete cards with explicit Java in the title and no
    technical blocker; the result is POTENTIAL, never STRONG. Other decisions
    are returned unchanged.
    """
    completeness = (content_completeness or "").upper().strip()
    reason = (evaluation.decision_reason or "").casefold()
    if (completeness in INCOMPLETE and evaluation.decision == Decision.IGNORE and not evaluation.technical_blockers
            and any(marker in reason for marker in _ABSENCE_REASONS) and title_jvm_evidence(title) is not None):
        return evaluation.model_copy(update={
            "decision": Decision.POTENTIAL_MATCH,
            "decision_reason": "Java is named in the title; the LinkedIn email has no description to confirm the stack.",
        })
    return evaluation


@dataclass(frozen=True)
class ManualReviewAssessment:
    eligible: bool
    outcome: str  # MANUAL_REVIEW candidate, or why it is not one
    reason: str
    rank: tuple = ()
    remote_note: str = ""


def assess_manual_review(*, vacancy, evaluation, feasibility, selection, recommendation,
                         domain_reason: str | None = None) -> ManualReviewAssessment:
    """Whether an analyzed vacancy may use the bounded manual-review path."""
    completeness = (vacancy.content_completeness or "FULL").upper().strip()
    if vacancy.source != MANUAL_REVIEW_SOURCE or completeness not in INCOMPLETE:
        return ManualReviewAssessment(False, "NOT_APPLICABLE", "full description available; ordinary policy applies")
    if domain_reason:
        return ManualReviewAssessment(False, "SKIP", f"domain exclusion: {domain_reason}")
    if selection.disposition == "ROUTINE":
        return ManualReviewAssessment(False, "ROUTINE", "ordinary delivery route; does not use manual-review quota")
    if evaluation.decision == Decision.IGNORE or evaluation.technical_blockers:
        blocker = (evaluation.technical_blockers or [evaluation.decision_reason or "technical decision is IGNORE"])[0]
        return ManualReviewAssessment(False, "SKIP", f"technical/core-role exclusion: {blocker}")
    if recommendation is not None and recommendation.label == "SKIP":
        reasons = "; ".join(recommendation.reasons) or "recommendation policy exclusion"
        kind = ("confirmed employment incompatibility" if "sponsorship" in reasons
                else "seniority/language exclusion")
        return ManualReviewAssessment(False, "SKIP", f"{kind}: {reasons}")
    if selection.employment_evidence == "RESTRICTED" or feasibility.visa_sponsorship == "no":
        return ManualReviewAssessment(False, "RETAIN", f"confirmed employment incompatibility: {selection.reason}")
    if evaluation.technical_review_points:
        return ManualReviewAssessment(False, "RETAIN", f"technical review point: {evaluation.technical_review_points[0]}")
    evidence = title_jvm_evidence(vacancy.title)
    if evidence is None:
        return ManualReviewAssessment(False, "RETAIN", "no explicit Java/Kotlin/JVM engineering evidence in the title")
    remote = is_advertised_remote_location(vacancy.location)
    # Eligible cards have no evidenced restriction (RESTRICTED is excluded
    # above), so an advertised "Germany (Remote)" is not "Germany only".
    remote_note = (f"Advertised as remote ({vacancy.location}); permitted countries and worldwide remote "
                   "eligibility are unconfirmed." if remote
                   else "Office/hybrid or unspecified arrangement; relocation support is unknown.")
    rank = (
        evidence.tier,
        0 if remote else 1,
        1 if _LOCAL_LANGUAGE_TITLE.search(vacancy.title or "") else 0,
        0 if evaluation.decision == Decision.STRONG_MATCH else 1,
    )
    decision = "STRONG" if evaluation.decision == Decision.STRONG_MATCH else "POTENTIAL"
    return ManualReviewAssessment(True, MANUAL_REVIEW, f"{evidence.reason} ({decision}); {remote_note}",
                                  rank=rank, remote_note=remote_note)


class StateStore(Protocol):
    def get_state(self, key: str) -> str | None: ...
    def set_state(self, key: str, value: str) -> None: ...


class ManualReviewQuota:
    """Per-calendar-day ledger of manual-review identities in existing key/value state.

    A slot is reserved before the send and released if the send fails, so a
    crash can only under-use the quota, never exceed it. Identities are
    deduplicated, and the ledger resets when the configured local day changes.
    """

    def __init__(self, store: StateStore, *, limit: int, timezone_name: str,
                 clock: Callable[[], float] = time.time) -> None:
        self._store = store
        self.limit = max(0, int(limit))
        self._zone = ZoneInfo(timezone_name)
        self._clock = clock

    def day(self) -> str:
        return datetime.fromtimestamp(self._clock(), tz=timezone.utc).astimezone(self._zone).date().isoformat()

    def used(self) -> list[str]:
        raw = self._store.get_state(QUOTA_STATE_KEY)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict) or data.get("day") != self.day():
            return []
        return [str(i) for i in data.get("identities", []) if isinstance(i, str)]

    def remaining(self) -> int:
        return max(0, self.limit - len(self.used()))

    def reserve(self, identity: str) -> bool:
        used = self.used()
        if identity in used:
            return True
        if len(used) >= self.limit:
            return False
        self._save(used + [identity])
        return True

    def release(self, identity: str) -> None:
        used = self.used()
        if identity in used:
            self._save([i for i in used if i != identity])

    def _save(self, identities: list[str]) -> None:
        self._store.set_state(QUOTA_STATE_KEY, json.dumps({"day": self.day(), "identities": identities}))
