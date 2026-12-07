from __future__ import annotations

import re
from dataclasses import dataclass

from app.company_watch.seniority import classify_seniority

from app.title_rules import (
    ABOVE_SENIORITY_MARKERS,
    AI_ONLY_MARKERS,
    RULE_INCOMPATIBLE_EDUCATION,
    RULE_INCOMPATIBLE_NON_ENGINEERING,
    classify_title_match,
    jvm_title_hits,
    log_classification_rule,
    matched_phrase,
    matched_whole_words,
    normalize_title,
)


ACCEPT_KEYWORDS = ("java", "kotlin", "jvm", "backend", "spring")
REJECT_KEYWORDS = (
    "frontend",
    "front-end",
    "react",
    "angular",
    "qa",
    "tester",
    "analyst",
    "support",
    "devops",
    "python",
    "c#",
    ".net",
    "php",
    "mobile",
    "data scientist",
    "ml engineer",
    "teacher",
    "trainer",
    "instructor",
    "ai engineer",
)


@dataclass(frozen=True)
class TitleFilterDecision:
    accepted: bool
    reason: str
    normalized_title: str
    positive_rules: list[str]
    negative_rules: list[str]
    decision: str


def should_accept_title(title: str) -> bool:
    return evaluate_title(title).accepted


def is_mixed_senior_staff(title: str) -> bool:
    """Explicit alternative engineering levels, not the rank 'Senior Staff'."""
    normalized = normalize_title(title)
    return (bool(re.search(r"\b(?:senior\s*(?:/|\bor\b)\s*staff|staff\s*(?:/|\bor\b)\s*senior)\b", normalized))
            and set(matched_whole_words(normalized, ABOVE_SENIORITY_MARKERS)) == {"staff"}
            and classify_seniority(title).label == "STAFF_PLUS"
            and not re.search(r"\b(?:junior|graduate|intern(?:ship)?|entry[ -]?level|associate|teamlead|techlead|"
                              r"engineeringmanager|руководител\w*|начальник\w*|директор\w*|тимлид\w*|стаж[её]р\w*|младш\w*)\b", normalized)
            and bool(re.search(r"\b(?:engineer|developer|backend|разработчик|инженер|бэкенд|бекенд)\b", normalized))
            and bool(jvm_title_hits(normalized) or re.search(r"\bbackend\b|back-end|бэкенд|бекенд", normalized)))


_RESEARCH_EXCLUDED = re.compile(r"\b(?:principal|distinguished|head\s+of|director|manager|intern(?:ship)?|graduate|junior|"
                                r"lecturer|professor|teacher|recruit\w*|sales)\b", re.IGNORECASE)


def _research_title_decision(title: str, normalized: str) -> TitleFilterDecision | None:
    """Research-software titles: Python, Support, Associate, Fellow or Staff never reject them (academic grades
    and research-computing support are normal there); principal/management/intern/junior wording still does."""
    from app.research_roles import research_title

    if not research_title(title):
        return None
    excluded = _RESEARCH_EXCLUDED.search(normalized)
    if excluded:
        return TitleFilterDecision(accepted=False, reason="Research title outside the target level/role",
                                   normalized_title=normalized, positive_rules=["research_software_title"],
                                   negative_rules=[excluded.group(0)], decision="REJECT")
    return TitleFilterDecision(accepted=True, reason="Research/scientific software title",
                               normalized_title=normalized, positive_rules=["research_software_title"],
                               negative_rules=[], decision="PASS")


def evaluate_title(title: str) -> TitleFilterDecision:
    normalized = normalize_title(title)
    research = _research_title_decision(title, normalized)
    if research is not None:
        return research
    seniority_hits = matched_whole_words(normalized, ABOVE_SENIORITY_MARKERS)
    if seniority_hits and not is_mixed_senior_staff(title):
        return TitleFilterDecision(
            accepted=False,
            reason="Above target seniority",
            normalized_title=normalized,
            positive_rules=[],
            negative_rules=seniority_hits,
            decision="REJECT",
        )

    # Shared hard-negative IGNORE roles (education / recruiter / writer) — skip LLM entirely.
    classified = classify_title_match(title)
    if classified.rule in {RULE_INCOMPATIBLE_EDUCATION, RULE_INCOMPATIBLE_NON_ENGINEERING}:
        log_classification_rule(title=title, classification=classified)
        return TitleFilterDecision(
            accepted=False,
            reason=(
                "Education/teaching role"
                if classified.rule == RULE_INCOMPATIBLE_EDUCATION
                else "Non-engineering role"
            ),
            normalized_title=normalized,
            positive_rules=[],
            negative_rules=list(classified.negative_hits),
            decision="REJECT",
        )

    positive_rules = jvm_title_hits(normalized)
    if positive_rules:
        return TitleFilterDecision(
            accepted=True,
            reason="Explicit Java/JVM signal in title",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=[],
            decision="PASS",
        )

    ai_hits = matched_phrase(normalized, AI_ONLY_MARKERS)
    if not ai_hits and (" ai " in f" {normalized} " or normalized.startswith("ai ") or "ai/" in normalized):
        ai_hits = ["ai"]
    if ai_hits and not any(
        re.search(rf"\b{re.escape(token)}\b", normalized)
        for token in ("backend", "back-end", "java", "kotlin", "spring", "jvm")
    ):
        return TitleFilterDecision(
            accepted=False,
            reason="AI-only role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=ai_hits,
            decision="REJECT",
        )

    negative_rules: list[str] = []
    if any(keyword in normalized for keyword in ("python", "node", "node.js", "golang", "go ", ".net", "dotnet", "php", "ruby")):
        negative_rules.extend([k for k in ("python", "node", "node.js", "golang", ".net", "dotnet", "php", "ruby") if k in normalized])
        return TitleFilterDecision(
            accepted=False,
            reason="Title targets a non-Java specialization",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    if any(keyword in normalized for keyword in ("frontend", "front-end", "react", "angular")):
        negative_rules.extend([k for k in ("frontend", "front-end", "react", "angular") if k in normalized])
        return TitleFilterDecision(
            accepted=False,
            reason="Frontend role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    if any(keyword in normalized for keyword in ("qa", "tester", "test automation")):
        negative_rules.extend([k for k in ("qa", "tester", "test automation") if k in normalized])
        return TitleFilterDecision(
            accepted=False,
            reason="QA/test role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    if any(keyword in normalized for keyword in ("mobile", "ios", "android")):
        negative_rules.extend([k for k in ("mobile", "ios", "android") if k in normalized])
        return TitleFilterDecision(
            accepted=False,
            reason="Mobile role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    if any(keyword in normalized for keyword in ("data scientist", "machine learning", "ml engineer", "ml ", " ai ", "ai/")):
        negative_rules.extend([k for k in ("data scientist", "machine learning", "ml engineer") if k in normalized])
        return TitleFilterDecision(
            accepted=False,
            reason="Data/ML role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    if any(keyword in normalized for keyword in ("devops", "sre", "site reliability")):
        negative_rules.extend([k for k in ("devops", "sre", "site reliability") if k in normalized])
        return TitleFilterDecision(
            accepted=False,
            reason="DevOps/SRE role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    if "support" in normalized:
        negative_rules.append("support")
        return TitleFilterDecision(
            accepted=False,
            reason="Support role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    if "embedded" in normalized:
        negative_rules.append("embedded")
        return TitleFilterDecision(
            accepted=False,
            reason="Embedded role",
            normalized_title=normalized,
            positive_rules=positive_rules,
            negative_rules=negative_rules,
            decision="REJECT",
        )
    return TitleFilterDecision(
        accepted=True,
        reason="No incompatible title signal",
        normalized_title=normalized,
        positive_rules=positive_rules,
        negative_rules=negative_rules,
        decision="PASS",
    )
