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
from app.company_watch.language_requirements import mandatory_language_requirement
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
# NZ priority lane for POTENTIAL incomplete cards (separate quota and ledger).
NZ_REVIEW = "NZ_REVIEW"
NZ_QUOTA_STATE_KEY = "linkedin_nz_review_quota"
NZ_REVIEW_ROUTE = "CHECK_MANUALLY — NZ priority; stack unknown."
NZ_REVIEW_INFO = (
    "NZ priority lane: the LinkedIn email has no job description, so the technology stack (including Java "
    "compatibility), requirements, sponsorship and work rights are unknown. Open the posting before applying."
)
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
_DEVOPS_ROLE = re.compile(
    r"\b(?:devops|sre|site reliability)(?:\s*/\s*(?:devops|sre|cloud|platform))?\s+"
    r"(?:engineer|developer|ingenieur\w*|entwickler\w*|инженер\w*|specialist)\b",
    re.IGNORECASE,
)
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
    mixed_devops = False
    if _NON_BACKEND.search(normalized):
        # "Software Engineer Java & DevOps" is a Java software-engineering role
        # with extra DevOps duties; "DevOps Engineer (Java)" is a DevOps role.
        # Only DevOps/SRE may be mixed in, and a software role word must remain
        # once every DevOps/SRE role phrase is removed.
        others = {m.group(0).casefold() for m in _NON_BACKEND.finditer(normalized)} - {"devops", "sre"}
        remainder = _DEVOPS_ROLE.sub(" ", normalized)
        if others or not (_ENGINEERING_WORD.search(remainder) or backend_role_hits(remainder)):
            return None
        mixed_devops = True
    if not (backend_role_hits(normalized) or _ENGINEERING_WORD.search(title) or _ALTERNATIVE_STACK.search(title)):
        return None
    if _ALTERNATIVE_STACK.search(title):
        return TitleEvidence(1, "Java is named in the title as an accepted stack (full-stack/alternative)")
    if mixed_devops:
        return TitleEvidence(1, "Java software engineering title with additional DevOps responsibilities")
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


# Recruitment agencies and job aggregators, recognised only by an explicit
# company-name marker. Used for ordering (direct employers first), never to
# exclude a vacancy; an unrecognised intermediary simply ranks as an employer.
_INTERMEDIARY = re.compile(
    r"\b(?:recruit\w*|staffing|headhunt\w*|talent (?:solutions|acquisition|partners)|careers|"
    r"jobgether|free-work|sotalent|hays|randstad|robert half|michael page|page personnel|adecco|"
    r"manpower|harvey nash|anson mccade|fynity|tenth revolution|jefferson frank|nigel frank|"
    r"computer futures|experis|hirexa|jobot)\b",
    re.IGNORECASE,
)


def is_known_intermediary(company: str | None) -> bool:
    """True only when the company name explicitly marks a recruiter or aggregator."""
    return bool(_INTERMEDIARY.search(company or ""))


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
    language = mandatory_language_requirement(vacancy.title, vacancy.description)
    if language is not None:
        return ManualReviewAssessment(False, "SKIP", f"language exclusion: {language.reason}")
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
        1 if is_known_intermediary(vacancy.company) else 0,
    )
    decision = "STRONG" if evaluation.decision == Decision.STRONG_MATCH else "POTENTIAL"
    return ManualReviewAssessment(True, MANUAL_REVIEW, f"{evidence.reason} ({decision}); {remote_note}",
                                  rank=rank, remote_note=remote_note)


# NZ lane title evidence: a credible software role; the stack stays unknown.
_NZ_SOFTWARE = re.compile(
    r"\b(?:software|backend|back[- ]end|apis?|microservices?|integrations?|platform|full[ -]?stack|application)\b",
    re.IGNORECASE)
_NZ_CORE_BACKEND = re.compile(r"\b(?:backend|back[- ]end|apis?|microservices?|integrations?|platform)\b", re.IGNORECASE)
_NZ_ROLE = re.compile(r"\b(?:engineer|developer|programmer|sde)\b", re.IGNORECASE)
_FULL_STACK = re.compile(r"\bfull[ -]?stack\b", re.IGNORECASE)
_NZ_FRONTEND = re.compile(r"\b(?:front[ -]?end|ui|ux|react|angular|vue)\b", re.IGNORECASE)
_NZ_EXCLUDED_ROLE = re.compile(
    r"\b(?:qa|test|tester|testing|sdet|quality|mobile|ios|android|devops|sre|site reliability|infrastructure|"
    r"network|cloud engineer|security|data engineer|data scientist|analyst|embedded|firmware|hardware|"
    r"salesforce|sap|dynamics|manager|management|head of|support|game|graduate|intern)\b", re.IGNORECASE)
_NZ_INCOMPATIBLE_STACK = re.compile(
    r"(?:\.net\b|\bc#|\bc\+\+|\bpython\b|\bphp\b|\bgolang\b|\bgo developer\b|\bruby\b|\bnode(?:\.?js)?\b|"
    r"\brust\b|\bscala\b|\belixir\b|\bdelphi\b)", re.IGNORECASE)


def nz_title_evidence(title: str) -> TitleEvidence | None:
    """Credible software-engineering evidence for the NZ priority lane, or None.

    Tier 0: backend/API/microservices/integration/platform roles; tier 1: generic
    software engineer/developer and full-stack. Front-end-only, QA, mobile,
    infrastructure, data, management and explicitly incompatible stacks are
    excluded. Java is never inferred: the stack is unknown unless named.
    """
    normalized = normalize_title(title or "")
    if not (_NZ_SOFTWARE.search(normalized) and _NZ_ROLE.search(normalized)):
        return None
    if _NZ_EXCLUDED_ROLE.search(normalized) or _NZ_INCOMPATIBLE_STACK.search(normalized):
        return None
    if _NZ_FRONTEND.search(normalized) and not _FULL_STACK.search(normalized):
        return None
    java = bool(jvm_title_hits(normalized))
    stack = "Java named in the title, compatibility unconfirmed" if java else "stack unknown"
    if _NZ_CORE_BACKEND.search(normalized):
        return TitleEvidence(0, f"NZ backend/API/integration engineering title; {stack}")
    kind = "full-stack" if _FULL_STACK.search(normalized) else "software engineering"
    return TitleEvidence(1, f"NZ {kind} title; {stack}")


def assess_nz_review(*, vacancy, evaluation, feasibility, selection, recommendation,
                     domain_reason: str | None = None) -> ManualReviewAssessment:
    """Whether an incomplete NZ POTENTIAL card may use the separate NZ priority lane.

    STRONG cards keep the ordinary NZ route. Domain, language, technical,
    seniority and confirmed employment exclusions all apply; no sponsorship or
    eligibility is ever claimed.
    """
    from app.company_watch.seniority import classify_seniority
    from app.resume_policy import ResumePolicyInput, decide_resume_variant

    completeness = (vacancy.content_completeness or "FULL").upper().strip()
    if vacancy.source != MANUAL_REVIEW_SOURCE or completeness not in INCOMPLETE:
        return ManualReviewAssessment(False, "NOT_APPLICABLE", "full description available; ordinary policy applies")
    if not decide_resume_variant(ResumePolicyInput(location=vacancy.location)).is_nz:
        return ManualReviewAssessment(False, "NOT_APPLICABLE", "not an NZ location")
    if domain_reason:
        return ManualReviewAssessment(False, "SKIP", f"domain exclusion: {domain_reason}")
    language = mandatory_language_requirement(vacancy.title, vacancy.description)
    if language is not None:
        return ManualReviewAssessment(False, "SKIP", f"language exclusion: {language.reason}")
    if evaluation.decision == Decision.IGNORE or evaluation.technical_blockers:
        blocker = (evaluation.technical_blockers or [evaluation.decision_reason or "technical decision is IGNORE"])[0]
        return ManualReviewAssessment(False, "SKIP", f"technical/core-role exclusion: {blocker}")
    if evaluation.decision != Decision.POTENTIAL_MATCH:
        return ManualReviewAssessment(False, "NOT_APPLICABLE", "STRONG keeps the ordinary NZ route")
    seniority = classify_seniority(vacancy.title)
    if seniority.label in {"INTERN", "JUNIOR", "LEAD_MANAGER"}:
        return ManualReviewAssessment(False, "SKIP", f"seniority exclusion: {seniority.label}")
    if recommendation is not None and recommendation.label == "SKIP":
        return ManualReviewAssessment(False, "SKIP", "recommendation exclusion: "
                                      + ("; ".join(recommendation.reasons) or "recommendation policy"))
    if selection.disposition != "ROUTINE":
        return ManualReviewAssessment(False, "RETAIN", f"not on the NZ priority route: {selection.reason}")
    if evaluation.technical_review_points:
        return ManualReviewAssessment(False, "RETAIN", f"technical review point: {evaluation.technical_review_points[0]}")
    evidence = nz_title_evidence(vacancy.title)
    if evidence is None:
        return ManualReviewAssessment(False, "RETAIN", "no credible software-engineering title evidence for the NZ lane")
    note = f"NZ location ({vacancy.location}); sponsorship and work rights are unconfirmed."
    return ManualReviewAssessment(True, NZ_REVIEW, f"{evidence.reason} (POTENTIAL)",
                                  rank=(evidence.tier, 1 if is_known_intermediary(vacancy.company) else 0),
                                  remote_note=note)


RESEARCH_REVIEW = "RESEARCH_REVIEW"
RESEARCH_QUOTA_STATE_KEY = "linkedin_research_review_quota"
RESEARCH_REVIEW_ROUTE = "CHECK_MANUALLY — research software direction; sponsorship and qualifications unconfirmed."
RESEARCH_REVIEW_INFO = ("Research software lane (separate daily quota). A university or research institute does not "
                        "establish visa sponsorship; check eligibility and qualification requirements.")


def assess_research_review(*, vacancy, evaluation, feasibility, selection, recommendation,
                           domain_reason: str | None = None) -> ManualReviewAssessment:
    """Whether an analysed, undelivered LinkedIn research-software card may use the research lane.

    Runs after the ordinary route, the general manual-review lane and the NZ lane (see docs): it only ever
    sees identities none of them delivered. Domain, language, technical, qualification (review points),
    seniority (academic grades excluded) and confirmed employment exclusions apply; nothing is claimed.
    """
    from app.research_roles import classify_research_role, research_seniority
    from app.resume_policy import ResumePolicyInput, decide_resume_variant

    if vacancy.source != MANUAL_REVIEW_SOURCE:
        return ManualReviewAssessment(False, "NOT_APPLICABLE", "not a LinkedIn card")
    complete = (vacancy.content_completeness or "FULL").upper().strip() == "FULL"
    role = classify_research_role(vacancy.title, vacancy.description if complete else "")
    if not role.is_research:
        return ManualReviewAssessment(False, "NOT_APPLICABLE", role.reason)
    if domain_reason:
        return ManualReviewAssessment(False, "SKIP", f"domain exclusion: {domain_reason}")
    language = mandatory_language_requirement(vacancy.title, vacancy.description)
    if language is not None:
        return ManualReviewAssessment(False, "SKIP", f"language exclusion: {language.reason}")
    if evaluation.decision == Decision.IGNORE or evaluation.technical_blockers:
        blocker = (evaluation.technical_blockers or [evaluation.decision_reason or "technical decision is IGNORE"])[0]
        return ManualReviewAssessment(False, "SKIP", f"technical exclusion: {blocker}")
    if evaluation.technical_review_points:
        return ManualReviewAssessment(False, "RETAIN", f"held: {evaluation.technical_review_points[0]}")
    seniority = research_seniority(vacancy.title)
    if seniority.label in {"INTERN", "JUNIOR", "LEAD_MANAGER"}:
        return ManualReviewAssessment(False, "SKIP", f"seniority exclusion: {seniority.label}")
    if recommendation is not None and recommendation.label == "SKIP":
        return ManualReviewAssessment(False, "SKIP", "recommendation exclusion: "
                                      + ("; ".join(recommendation.reasons) or "recommendation policy"))
    if selection.employment_evidence == "RESTRICTED" or feasibility.visa_sponsorship == "no":
        return ManualReviewAssessment(False, "RETAIN", f"confirmed employment incompatibility: {selection.reason}")
    nz = decide_resume_variant(ResumePolicyInput(location=vacancy.location)).is_nz
    strong = evaluation.decision == Decision.STRONG_MATCH
    note = (f"{'NZ location' if nz else 'Location'} ({vacancy.location or 'unknown'}); sponsorship and work rights "
            "are unconfirmed." + ("" if role.kind != "uncertain" else " Research relevance is unconfirmed (title only)."))
    rank = (0 if nz else 1, 0 if strong else 1, {"title": 0, "description": 1}.get(role.kind, 2),
            1 if is_known_intermediary(vacancy.company) else 0)
    return ManualReviewAssessment(True, RESEARCH_REVIEW, f"{role.reason} ({'STRONG' if strong else 'POTENTIAL'})",
                                  rank=rank, remote_note=note)


class StateStore(Protocol):
    def get_state(self, key: str) -> str | None: ...
    def set_state(self, key: str, value: str) -> None: ...


class ManualReviewQuota:
    """Per-calendar-day ledger of manual-review identities in existing key/value state.

    A slot is reserved before the send and released if the send fails, so a
    crash can only under-use the quota, never exceed it. Identities are
    deduplicated, and the ledger resets when the configured local day changes.
    Carry-over identities (first discovered before the current local day) are
    tracked separately so a carry-over cap can be enforced. A ledger written
    before carry-over tracking existed has no ``carryover`` key: all of its
    identities then count as carry-over, so the cap can never be exceeded.
    """

    def __init__(self, store: StateStore, *, limit: int, timezone_name: str,
                 clock: Callable[[], float] = time.time, carryover_limit: int | None = None,
                 state_key: str = QUOTA_STATE_KEY) -> None:
        self._store = store
        self._state_key = state_key
        self.limit = max(0, int(limit))
        self.carryover_limit = self.limit if carryover_limit is None else max(0, min(self.limit, int(carryover_limit)))
        self._zone = ZoneInfo(timezone_name)
        self._clock = clock

    def day(self) -> str:
        return datetime.fromtimestamp(self._clock(), tz=timezone.utc).astimezone(self._zone).date().isoformat()

    def local_day_of(self, iso_timestamp: str | None) -> str | None:
        """Local quota day of a UTC ISO timestamp, or None when it is missing or unreadable."""
        if not iso_timestamp:
            return None
        try:
            moment = datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00"))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(self._zone).date().isoformat()

    def _ledger(self) -> tuple[list[str], list[str]]:
        raw = self._store.get_state(self._state_key)
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict) or data.get("day") != self.day():
            return [], []
        identities = [str(i) for i in data.get("identities", []) if isinstance(i, str)]
        if "carryover" not in data:
            return identities, list(identities)
        carryover = [str(i) for i in data.get("carryover", []) if isinstance(i, str) and i in identities]
        return identities, carryover

    def used(self) -> list[str]:
        return self._ledger()[0]

    def used_carryover(self) -> list[str]:
        return self._ledger()[1]

    def remaining(self) -> int:
        return max(0, self.limit - len(self.used()))

    def remaining_carryover(self) -> int:
        return max(0, min(self.remaining(), self.carryover_limit - len(self.used_carryover())))

    def reserve(self, identity: str, *, carryover: bool = False) -> bool:
        used, carried = self._ledger()
        if identity in used:
            return True
        if len(used) >= self.limit:
            return False
        if carryover and len(carried) >= self.carryover_limit:
            return False
        self._save(used + [identity], carried + [identity] if carryover else carried)
        return True

    def release(self, identity: str) -> None:
        used, carried = self._ledger()
        if identity in used:
            self._save([i for i in used if i != identity], [i for i in carried if i != identity])

    def _save(self, identities: list[str], carryover: list[str]) -> None:
        self._store.set_state(self._state_key, json.dumps(
            {"day": self.day(), "identities": identities, "carryover": carryover}))
