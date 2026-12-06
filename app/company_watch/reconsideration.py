"""Targeted reconsideration of previously rejected or held-back Target Companies vacancies.

Deterministic classification only (no requests, no LLM, no writes). Groups:

A  suitable after deterministic matching or routing corrections, no new LLM request;
B  promising, but a fresh requirement extraction (one paid analysis) is needed;
C  genuine mismatch or still excluded by current policy;
D  not currently listed, or without recent positive availability evidence;
E  delivered, applied to, skipped, or a confirmed repost of such a vacancy.

The analysis cache keeps the evaluation (decision, score, gaps, blockers) but not the
extracted requirement list, so a stored score cannot be recomputed exactly. What can be
recomputed from the current description, with the current skills profile and verified
experience, is the language/specialisation scope (``replay``: the same replay used for
legacy cache entries). A stored IGNORE whose only cause was a language blocker that the
replay no longer finds is corrected deterministically from its stored score, which
already counted that language as missing (a lower bound). Every other stale technical
decision needs a fresh analysis.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.models import Decision

A, B, C, D, E = "A", "B", "C", "D", "E"
GROUP_LABELS = {A: "deterministic correction, no LLM", B: "needs one fresh analysis", C: "mismatch or excluded",
                D: "closed, stale or unverifiable", E: "delivered, applied, skipped or repost"}
RULES = ("language-blocker", "skill-gap", "stack", "geography")
STATE_PREFIX = "reconsideration:"
POTENTIAL_SCORE, STRONG_SCORE = 65.0, 85.0  # compare_requirements thresholds (unchanged)

# Roles whose actual requirements stay incompatible even when one parsed skill was wrong.
SPECIALIST_ROLE = re.compile(
    r"\b(?:machine learning|ml|model training|research (?:scientist|engineer)|data scientist|"
    r"data (?:infrastructure|warehous\w*|platform|engineer\w*|governance|pipelines?)|analytics (?:infrastructure|engineer\w*)|"
    r"lakehouse|ingestion|trading|quant\w*|security platform|threat|vulnerability|detection)\b", re.IGNORECASE)
LANGUAGE_BLOCKER = "Mandatory implementation language"
# Clearly non-backend or non-JVM-core roles: one corrected gap never makes these promising.
NON_BACKEND_ROLE = re.compile(
    r"\b(?:front.?end|ui platform|ios|android|mobile|early career|intern\w*|new grad|graduate|security|sre|"
    r"site reliability|embedded|firmware|c\+\+|golang|ruby|rails|\.net|c#|compilers?)\b", re.IGNORECASE)
FRONTEND_GAP = re.compile(r"\b(?:react|vue|angular|svelte|frontend|front-end|ui development)\b", re.IGNORECASE)
OPTIONAL_WEIGHT = 0.3  # requirement_matcher.OPTIONAL_WEIGHT_MULTIPLIER
_JVM = re.compile(r"\b(?:java|kotlin|jvm|spring|scala)\b", re.IGNORECASE)
AI_ROLE = re.compile(r"\b(?:ai|llms?|genai|generative|agent\w*|automation)\b", re.IGNORECASE)
_STACK_REASON = re.compile(r"no java|jvm requirement|primary stack|core role|core-role|not a backend|stack mismatch",
                           re.IGNORECASE)


@dataclass
class Assessment:
    group: str
    reason: str
    rules: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    outcome: str = ""  # ROUTINE or REVIEW_LANE for group A
    evaluation: object | None = None  # the corrected evaluation for group A

    @property
    def needs_llm(self) -> bool:
        return self.group == B


def _language_blockers(blockers) -> list[str]:
    return [b for b in blockers if b.startswith(LANGUAGE_BLOCKER)]


def affected_rules(*, stored, replay, description: str, stored_disposition: str | None, current_selection,
                   experience_covered: list[str] = ()) -> list[str]:
    """Which corrected rules could change this stored decision (empty: nothing relevant changed).

    ``experience_covered``: stored gaps that verified candidate experience now covers.
    """
    rules = []
    if _language_blockers(stored.technical_blockers) and not _language_blockers(replay.technical_blockers):
        rules.append("language-blocker")
    if set(g.lower() for g in stored.gaps) - set(g.lower() for g in replay.gaps) or experience_covered:
        rules.append("skill-gap")
    if (stored.decision == Decision.IGNORE and _STACK_REASON.search(stored.decision_reason or "")
            and len(_JVM.findall(description or "")) >= 2):
        rules.append("stack")
    reason = getattr(current_selection, "reason", "") or ""
    if ((stored_disposition and current_selection is not None and stored_disposition != current_selection.disposition)
            or "manual-review candidate" in reason):
        rules.append("geography")
    return rules


def pre_checks(*, title: str, protected: bool, repost_of: str | None, availability: tuple[bool, str],
               domain_reason: str | None) -> Assessment | None:
    """E, D and the policy part of C that never depend on the technical decision."""
    if protected:
        return Assessment(E, "already delivered, applied to or skipped")
    if repost_of:
        return Assessment(E, f"repost of delivered/applied/skipped {repost_of}")
    ok, why = availability
    if not ok:
        return Assessment(D, f"availability: {why}")
    if domain_reason:
        return Assessment(C, f"domain exclusion: {domain_reason}")
    if SPECIALIST_ROLE.search(title or ""):
        return Assessment(C, "specialist role (ML, data infrastructure/warehousing, trading or security)")
    return None


def corrected_score(stored, resolved: dict[str, tuple[str, float]]) -> float | None:
    """Exact re-score of a stored v2 evaluation for resolved language blockers, without the LLM.

    ``resolved``: language -> (mode, weight); mode "yes" (now verified: full weight matched),
    "partial" (limited/proof of concept: half weight) or "optional" (no longer mandatory: the
    weight moves to the optional multiplier and stays unmatched). None when the stored score
    components are missing (legacy entries).
    """
    matched, total = stored.matched_score, stored.total_possible_score
    if matched is None or not total:
        return None
    for mode, weight in resolved.values():
        if mode == "yes":
            matched += weight
        elif mode == "partial":
            matched += weight * 0.5
        else:
            total -= weight * (1 - OPTIONAL_WEIGHT)
    return round(max(0.0, min(100.0, matched / total * 100)), 1) if total > 0 else None


def remaining_language_gaps(stored, replay, language_hits, resolved) -> list[str]:
    """Stored gaps that are still mandatory implementation languages the candidate lacks."""
    return [g for g in replay.gaps if language_hits(g) and not set(language_hits(g)) <= set(resolved)]


def technical_verdict(*, stored, replay, rules: list[str], title: str = "", score: float | None = None,
                      remaining_language_gaps: list[str] = ()) -> Assessment:
    """Group A (with the corrected evaluation), B or C from the stored decision and the deterministic replay."""
    if replay.technical_blockers:
        return Assessment(C, replay.technical_blockers[0], rules)
    if not rules:
        return Assessment(C, f"no corrected rule affects the stored decision ({stored.decision.value})", rules)
    changes = [f"rule: {rule}" for rule in rules]
    if stored.decision != Decision.IGNORE:
        if stored.technical_blockers:
            return Assessment(B, "stored blockers need a fresh requirement extraction", rules, changes)
        return Assessment(A, "routing correction; stored technical decision kept", rules, changes, evaluation=stored)
    if NON_BACKEND_ROLE.search(title or ""):
        return Assessment(C, "core-role mismatch (non-backend or non-JVM core role)", rules)
    frontend = [g for g in replay.gaps if FRONTEND_GAP.search(g)]
    if frontend:
        return Assessment(C, f"mandatory frontend skills remain: {', '.join(frontend[:3])}", rules)
    if remaining_language_gaps:
        return Assessment(C, f"mandatory language gap remains: {', '.join(remaining_language_gaps[:3])}", rules)
    score = score if score is not None else stored.match_percentage
    only_language = (stored.technical_blockers and stored.technical_blockers == _language_blockers(stored.technical_blockers)
                     and "language-blocker" in rules)
    jvm = bool(_JVM.search(" ".join([*stored.matched_points, stored.summary or ""])))
    if only_language and score is not None and score >= POTENTIAL_SCORE:
        # The analyzer's rule: STRONG needs positive JVM evidence; otherwise at most POTENTIAL.
        decision = Decision.STRONG_MATCH if score >= STRONG_SCORE and jvm else Decision.POTENTIAL_MATCH
        if decision == Decision.STRONG_MATCH and any(g.lower() == "spring boot" for g in replay.gaps):
            decision = Decision.POTENTIAL_MATCH  # the analyzer's Spring Boot cap
        corrected = stored.model_copy(update={
            "decision": decision, "technical_blockers": [], "technical_review_points": list(replay.technical_review_points),
            "gaps": list(replay.gaps),
            "match_percentage": score,
            "decision_reason": f"Reconsidered without new analysis: the language blocker no longer applies "
                               f"(re-scored {score:.0f}%)."})
        changes.append(f"IGNORE -> {decision.value}: the only cause was a language blocker "
                       f"(stored {stored.match_percentage or 0:.0f}% -> re-scored {score:.0f}%)")
        return Assessment(A, "deterministic language-blocker correction", rules, changes, evaluation=corrected)
    if only_language and score is not None and "skill-gap" not in rules:
        return Assessment(C, f"re-scored {score:.0f}% without the blocker; below the matching threshold", rules)
    evidence = " ".join([*stored.matched_points, stored.summary or "", title or ""])
    if not _JVM.search(evidence) and not AI_ROLE.search(evidence) and "stack" not in rules:
        return Assessment(C, "corrected gap only; no JVM or applied-AI evidence in the stored match", rules)
    return Assessment(B, "stale technical IGNORE; the requirement extraction must be redone", rules, changes)


def route(assessment: Assessment, current_item, *, lane_ready: bool) -> Assessment:
    """Final outcome for group A from the routing recomputed with the corrected evaluation."""
    evaluation, selection, recommendation = (current_item.evaluation, current_item.delivery_selection,
                                             current_item.recommendation)
    feasibility = current_item.feasibility
    if evaluation is None or evaluation.decision == Decision.IGNORE:
        return Assessment(C, "technical decision remains IGNORE", assessment.rules)
    if feasibility is not None and (feasibility.visa_sponsorship == "no" or feasibility.work_authorization_verified
                                    or feasibility.geographic_restriction_verified):
        return Assessment(C, f"geography: {getattr(selection, 'reason', '')}", assessment.rules)
    if recommendation is not None and recommendation.label == "SKIP":
        return Assessment(C, "recommendation: " + "; ".join(recommendation.reasons), assessment.rules)
    if selection is None or selection.disposition == "ROUTINE":
        assessment.outcome = "ROUTINE"
    elif lane_ready and evaluation.decision == Decision.STRONG_MATCH and not evaluation.technical_review_points:
        assessment.outcome = "REVIEW_LANE"
    else:
        return Assessment(C, f"retained by current routing: {selection.reason}", assessment.rules)
    assessment.evaluation = evaluation
    return assessment
