"""Deterministic title-only policy for HH saved-search email cards (no LLM).

An HH notification gives only title, employer, city and sometimes salary. This
module decides, from the title alone, whether a card is a relevant engineering
role for a CHECK_MANUALLY delivery, a generic title to RETAIN, or an explicit
incompatibility to reject. It never invents match percentages, skill gaps,
requirements, remote status or employment eligibility.

HH is an approved source-level priority lane (like Habr): that is an ordering
and routing decision only, not evidence of work rights or remote eligibility.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from app.company_watch.seniority import (
    SENIORITY_INTERN,
    SENIORITY_JUNIOR,
    SENIORITY_LEAD_MANAGER,
    SENIORITY_SENIOR,
    SeniorityClassification,
    classify_seniority,
)
from app.models import Decision, RecommendedCoverTemplate, RecommendedResume, VacancyEvaluation
from app.resume_policy import ResumePolicyInput, decide_resume_variant
from app.title_rules import jvm_title_hits, normalize_title

HH_SOURCE = "hh-email"
HH_CHECK_MANUALLY = "CHECK_MANUALLY"
HH_ROUTE = "CHECK_MANUALLY — HH notification only; description and employment conditions are unavailable"
HH_INFO = (
    "HH saved-search notification: the email has no job description, so requirements, remote status, "
    "experience level and employment eligibility are unconfirmed. Open the posting before applying."
)
# Capped lane for generic engineering titles from explicitly configured language-agnostic saved searches.
HH_LANGUAGE_AGNOSTIC_LABEL = "Language-agnostic search match; actual stack unknown"
HH_LANGUAGE_AGNOSTIC_ROUTE = f"CHECK_MANUALLY — {HH_LANGUAGE_AGNOSTIC_LABEL}"
HH_LANGUAGE_AGNOSTIC_INFO = (
    "HH language-agnostic saved search (separate daily limit): the title names no stack and the email has no "
    "description; the search match is provenance only, not a verified requirement. Open the posting before applying."
)
HH_LANGUAGE_AGNOSTIC_QUOTA_KEY = "hh_language_agnostic_review_quota"
DEFAULT_LANGUAGE_AGNOSTIC_SEARCHES_PATH = "config/hh_language_agnostic_searches.yaml"
HH_LOCATION_NOTE = (
    "The advertised city is not a confirmed work-rights restriction; remote work and cross-border "
    "employment are unknown."
)

# Clearly incompatible functions (checked before any stack evidence).
_NON_ENGINEERING = re.compile(
    r"\b(?:sales|менеджер\w*\s+по\s+продажам|продаж\w*|account manager|product (?:owner|manager)|продакт\w*|"
    r"project manager|проджект\w*|business analyst|system analyst|бизнес[- ]аналитик\w*|системн\w+ аналитик\w*|"
    r"analyst|аналитик\w*|recruiter|рекрутер\w*|marketing|маркетолог\w*|designer|дизайнер\w*|"
    r"copywriter|scrum master)",
    re.IGNORECASE,
)
_QA = re.compile(
    r"\b(?:qa|aqa|sdet|tester|test automation|automation qa|тестировщик\w*|"
    r"автоматизаци\w* тестировани\w*|тестировани\w*)\b",
    re.IGNORECASE,
)
_MOBILE = re.compile(r"\b(?:android|ios|mobile|мобильн\w*|swift|flutter|react native)\b", re.IGNORECASE)
# Explicit core technologies incompatible with a JVM profile (only when no JVM evidence).
_INCOMPATIBLE_STACK = re.compile(
    r"(?:\bphp\b|\bpython\b|\.net\b|\bc#|\bc\+\+|\bgolang\b|\bgo developer\b|\bnode(?:\.js|js)?\b|\bruby\b|"
    r"\b1[сc]\b|битрикс\w*|bitrix|\bfrontend\b|\bfront-end\b|фронтенд\w*|\bdata scientist\b|\bdata engineer\b|"
    r"\bdevops\b|\bsre\b|\bdelphi\b|\brust\b|\bunity\b|\bunreal\b)",
    re.IGNORECASE,
)
_ENGINEERING = re.compile(
    r"(?:\bdeveloper\b|\bengineer\b|\bprogrammer\b|\barchitect\b|разработчик\w*|программист\w*|инженер\w*|"
    r"архитектор\w*)",
    re.IGNORECASE,
)
_FULLSTACK = re.compile(r"full[ -]?stack|фулстек|фуллстек", re.IGNORECASE)
_ARCHITECT = re.compile(r"\barchitect\b|архитектор\w*", re.IGNORECASE)
_DESKTOP = re.compile(r"des[kк]top|десктоп\w*|\bswing\b|javafx", re.IGNORECASE)
# Explicitly named AI engineering roles (secondary direction), even without Java in the title.
# A hyphen may be spaced or typographic ("AI - разработчик", "AI–engineer").
_SEP = r"(?:\s*[-‐‑‒–—]\s*|\s+)"
_AI_ENGINEERING = re.compile(
    rf"(?:\b(?:applied\s+)?(?:ai|llm|genai){_SEP}(?:engineer|developer)\b|\bllm engineer\b|"
    rf"\b(?:ai|ии|llm){_SEP}(?:инженер\w*|разработчик\w*)|разработчик\w* ии{_SEP}решений|"
    r"\bmachine learning engineer\b)",
    re.IGNORECASE,
)
# A title made only of JVM stack terms ("Java Spring (Финтех)", "Kotlin / Spring
# Boot"): two or more stack terms are explicit technical role evidence even
# without an engineer/developer word. Parenthesised domain and seniority words
# are ignored; any other word (teacher, mentor, support, ...) disqualifies it.
_STACK_ONLY_TERMS = re.compile(
    r"\b(?:java|kotlin|jvm|spring(?:\s+boot)?|hibernate|kafka|microservices?|микросервис\w*|"
    r"senior|middle\+?|ведущ\w*|старш\w*|сеньор\w*|мидл\w*)\b|\+",
    re.IGNORECASE,
)
_STACK_ONLY_FILLER = re.compile(r"\([^)]*\)|[\s,/&|+\-–—]+")
_BACKEND_WORD = re.compile(r"\bbackend\b|\bback-end\b|бэкенд\w*|бекенд\w*", re.IGNORECASE)

# Russian seniority words. "Ведущий" (leading) and "Старший" (senior) are IC
# levels, not Tech Lead; leadership needs an explicit leadership noun.
_RU_INTERN = re.compile(r"стаж[её]р\w*|стажировк\w*|\btrainee\b", re.IGNORECASE)
_RU_JUNIOR = re.compile(r"младш\w*|начинающ\w*", re.IGNORECASE)
_RU_LEAD = re.compile(
    r"руководител\w*|начальник\w*|директор\w*|тимлид\w*|техлид\w*|team\s*lead|tech\s*lead|"
    r"head of|engineering manager|\bcto\b",
    re.IGNORECASE,
)
_RU_SENIOR = re.compile(r"ведущ\w*|старш\w*", re.IGNORECASE)


def hh_seniority(title: str) -> SeniorityClassification:
    """Seniority with Russian-title handling; 'Ведущий разработчик' is a senior IC, not a lead."""
    text = title or ""
    if _RU_INTERN.search(text):
        return SeniorityClassification(SENIORITY_INTERN, ["title contains intern/trainee (стажёр)"])
    if _RU_LEAD.search(text):
        return SeniorityClassification(SENIORITY_LEAD_MANAGER, ["title names an explicit leadership/management role"])
    if _RU_JUNIOR.search(text):
        return SeniorityClassification(SENIORITY_JUNIOR, ["title contains junior (младший)"])
    english = classify_seniority(_RU_SENIOR.sub(" ", text))
    if english.label in {SENIORITY_INTERN, SENIORITY_JUNIOR, SENIORITY_LEAD_MANAGER, SENIORITY_SENIOR}:
        return english
    if _RU_SENIOR.search(text):
        return SeniorityClassification(SENIORITY_SENIOR, [
            "Russian 'Ведущий'/'Старший' is a senior individual-contributor level, not Tech Lead"])
    return english


@dataclass(frozen=True)
class HHTitleDecision:
    outcome: str  # REJECT, CANDIDATE or RETAIN
    category: str
    reason: str
    tier: int = 9


def hh_title_decision(title: str) -> HHTitleDecision:
    """Deterministic title gate for HH cards; the saved-search query is never used as evidence."""
    normalized = normalize_title(title or "")
    if _QA.search(normalized):
        return HHTitleDecision("REJECT", "qa", "QA/test-automation role, not backend engineering")
    if _NON_ENGINEERING.search(normalized):
        return HHTitleDecision("REJECT", "non_engineering", "sales/product/analysis role, not engineering")
    if _MOBILE.search(normalized):
        return HHTitleDecision("REJECT", "mobile", "mobile-only engineering role")
    seniority = hh_seniority(title or "")
    if seniority.label in {SENIORITY_INTERN, SENIORITY_JUNIOR}:
        return HHTitleDecision("REJECT", "seniority", f"excluded seniority: {seniority.reasons[0]}")
    if seniority.label == SENIORITY_LEAD_MANAGER:
        return HHTitleDecision("REJECT", "seniority", f"management/lead role: {seniority.reasons[0]}")
    jvm = jvm_title_hits(normalized)
    if jvm and (_ENGINEERING.search(normalized) or _BACKEND_WORD.search(normalized)):
        labels = {"java": "Java", "kotlin": "Kotlin", "jvm": "JVM", "spring": "Spring", "spring boot": "Spring Boot"}
        stack = "/".join(dict.fromkeys(labels.get(hit, hit) for hit in jvm))
        if _DESKTOP.search(normalized):
            # Secondary direction: kept for history, never delivered via the HH lane.
            return HHTitleDecision("RETAIN", "jvm_desktop",
                                   f"Java desktop engineering title ({stack}); secondary, not a backend role", 3)
        if _FULLSTACK.search(normalized):
            return HHTitleDecision("CANDIDATE", "jvm_fullstack",
                                   f"Full-stack title naming {stack} as the backend stack", 1)
        if _ARCHITECT.search(normalized):
            return HHTitleDecision("CANDIDATE", "jvm_architect",
                                   f"Architecture title naming {stack}; confirm hands-on scope", 1)
        return HHTitleDecision("CANDIDATE", "jvm_backend", f"Explicit {stack} engineering title", 0)
    if len(jvm) >= 2 and not _STACK_ONLY_FILLER.sub("", _STACK_ONLY_TERMS.sub(" ", normalized)):
        labels = {"java": "Java", "kotlin": "Kotlin", "jvm": "JVM", "spring": "Spring", "spring boot": "Spring Boot"}
        stack = "/".join(dict.fromkeys(labels.get(hit, hit) for hit in jvm))
        return HHTitleDecision("CANDIDATE", "jvm_stack_title",
                               f"Title names the JVM stack ({stack}) without a role word; role scope unconfirmed", 1)
    incompatible = _INCOMPATIBLE_STACK.search(normalized)
    if incompatible:
        return HHTitleDecision("REJECT", "incompatible_stack",
                               f"title names an incompatible core technology/specialization ({incompatible.group(0).strip()})")
    if _AI_ENGINEERING.search(normalized):
        return HHTitleDecision("CANDIDATE", "ai_engineering",
                               "Explicitly named AI/LLM engineering role (secondary direction); stack unconfirmed", 2)
    if _ENGINEERING.search(normalized) or _BACKEND_WORD.search(normalized):
        return HHTitleDecision("RETAIN", "generic_engineering",
                               "engineering title without Java/Kotlin/JVM or named AI engineering evidence")
    return HHTitleDecision("RETAIN", "generic", "title has no engineering or stack evidence")


def hh_metadata(vacancy) -> dict:
    """Sanitized notification metadata kept in the vacancy snapshot (never tracking tokens)."""
    try:
        data = json.loads(vacancy.raw_text_preview or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) and data.get("kind") == "hh_email" else {}


def normalize_search_query(query: str | None) -> str:
    """Comparable saved-search query: case, whitespace and quote style ignored."""
    text = (query or "").replace("«", '"').replace("»", '"').replace("“", '"').replace("”", '"').replace("„", '"')
    return " ".join(text.casefold().split())


def load_language_agnostic_searches(path=DEFAULT_LANGUAGE_AGNOSTIC_SEARCHES_PATH) -> frozenset[str]:
    """Configured language-agnostic saved searches (empty when absent): normalized query texts, and saved-search
    IDs as ``id:<id>``."""
    from pathlib import Path

    import yaml

    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return frozenset()
    except yaml.YAMLError as exc:
        raise ValueError("invalid HH language-agnostic saved-search configuration") from exc
    if (not isinstance(data, dict) or data.get("schema_version") != 1
            or not isinstance(data.get("queries") or [], list) or not isinstance(data.get("search_ids") or [], list)):
        raise ValueError("invalid HH language-agnostic saved-search configuration")
    queries = {normalize_search_query(q) for q in data.get("queries") or [] if isinstance(q, str) and q.strip()}
    ids = {f"id:{str(i).strip()}" for i in data.get("search_ids") or [] if str(i).strip()}
    return frozenset(queries | ids)


def from_language_agnostic_search(vacancy, queries: frozenset[str]) -> bool:
    """True when the HH card came from one of the configured language-agnostic saved searches (provenance only)."""
    if not queries:
        return False
    searches = [s for s in hh_metadata(vacancy).get("saved_searches", []) if isinstance(s, dict)]
    if any(f"id:{str(s.get('id')).strip()}" in queries for s in searches if s.get("id")):
        return True
    found = [s.get("query") for s in searches if s.get("query")]
    if not found and getattr(vacancy, "alert_query", None):
        found = str(vacancy.alert_query).split(" | ")
    return any(normalize_search_query(query) in queries for query in found)


def hh_info_items(vacancy) -> list[str]:
    meta = hh_metadata(vacancy)
    items: list[str] = []
    salary = (meta.get("salary") or {}).get("text") if isinstance(meta.get("salary"), dict) else None
    if salary:
        items.append(f"Salary (HH notification): {salary}")
    queries = [s.get("query") for s in meta.get("saved_searches", []) if isinstance(s, dict) and s.get("query")]
    if queries:
        items.append("Matched HH saved search: " + "; ".join(dict.fromkeys(queries))
                     + " (search context, not a stated requirement)")
    return items


def hh_evaluation(vacancy, decision: HHTitleDecision, *, profiles=None) -> VacancyEvaluation:
    """Title-only evaluation: POTENTIAL at most, no score, gaps or requirements."""
    is_ai = decision.category == "ai_engineering"
    resume = decide_resume_variant(ResumePolicyInput(title=vacancy.title, location=vacancy.location,
                                                     application_language="ru"), profiles=profiles)
    reason = decision.reason + "; the HH notification has no description to confirm the stack or requirements."
    return VacancyEvaluation(
        decision=Decision.POTENTIAL_MATCH,
        summary="Title-only HH saved-search notification.",
        decision_reason=reason,
        info_items=hh_info_items(vacancy),
        match_percentage=None,
        evidence_sufficient=False,
        recommended_resume=RecommendedResume.JAVA_AI if is_ai else RecommendedResume.JAVA,
        recommended_cover_template=RecommendedCoverTemplate.AI_ADJACENT if is_ai else RecommendedCoverTemplate.GENERIC,
        resume_variant=resume.variant.value if hasattr(resume.variant, "value") else str(resume.variant),
        resume_variant_reason="HH vacancy: Russian-language application assumed; select another profile if needed.",
        resume_selection_warning=resume.profile_warning,
    )


@dataclass(frozen=True)
class HHRouteResult:
    gate: HHTitleDecision
    disposition: str  # CHECK_MANUALLY, RETAIN, SKIP
    reason: str
    evaluation: VacancyEvaluation | None = None
    feasibility: object | None = None
    recommendation: object | None = None
    selection: object | None = None
    lane: str = "hh"  # hh (priority lane, no daily limit) | language_agnostic (capped CHECK_MANUALLY lane)


def route_hh_vacancy(vacancy, *, constraints, company=None, domain_reason: str | None = None,
                     profiles=None, language_agnostic_search: bool = False) -> HHRouteResult:
    """Narrow HH priority route: title-only CHECK_MANUALLY, generic RETAIN, explicit SKIP.

    ``language_agnostic_search``: the card came from a configured language-agnostic saved search. Only then
    may a generic engineering title (no stack named) use the capped language-agnostic lane; the search is
    routing provenance, never evidence of the vacancy's requirements.

    Existing domain exclusions, candidate hard blockers (seniority, languages,
    explicit no-sponsorship) and source-verified restrictions still apply. An
    advertised city, the job-board domain and the saved-search query are not
    evidence of remote status, location restrictions or requirements.
    """
    from app.company_watch.application_recommendation import RECOMMENDATION_SKIP, recommend_application
    from app.company_watch.feasibility import assess_application_feasibility
    from app.company_watch.selection_policy import DeliverySelection

    gate = hh_title_decision(vacancy.title)
    if domain_reason:
        return HHRouteResult(gate, "SKIP", f"domain exclusion: {domain_reason}")
    if gate.outcome == "REJECT":
        return HHRouteResult(gate, "SKIP", f"title exclusion: {gate.reason}")
    from app.company_watch.language_requirements import mandatory_language_requirement

    language = mandatory_language_requirement(vacancy.title)  # the analysis text holds the query, not requirements
    if language is not None:
        return HHRouteResult(gate, "SKIP", f"language exclusion: {language.reason}")
    evaluation = hh_evaluation(vacancy, gate, profiles=profiles)
    # Location only: the analysis text holds the query, which must not be read as requirements.
    feasibility = assess_application_feasibility(vacancy_text="", location=vacancy.location)
    recommendation = recommend_application(decision=evaluation.decision, feasibility=feasibility,
                                           constraints=constraints, company=company, location=vacancy.location,
                                           seniority=hh_seniority(vacancy.title))
    if recommendation.label == RECOMMENDATION_SKIP:
        reason = "candidate hard blocker: " + ("; ".join(recommendation.reasons) or "recommendation policy")
        return HHRouteResult(gate, "SKIP", reason, evaluation, feasibility, recommendation,
                             DeliverySelection("SKIP", "MISMATCH", "UNKNOWN", reason))
    if feasibility.geographic_restriction_verified or feasibility.work_authorization_verified:
        reason = "source-verified employment restriction"
        return HHRouteResult(gate, "RETAIN", reason, evaluation, feasibility, recommendation,
                             DeliverySelection("RETAIN", "MATCH", "RESTRICTED", reason))
    if gate.outcome == "RETAIN" and gate.category == "generic_engineering" and language_agnostic_search:
        reason = f"{HH_LANGUAGE_AGNOSTIC_LABEL}: {gate.reason}; remote status and employment eligibility unconfirmed"
        return HHRouteResult(gate, HH_CHECK_MANUALLY, reason, evaluation, feasibility, recommendation,
                             DeliverySelection(HH_CHECK_MANUALLY, "MATCH", "UNKNOWN", reason), lane="language_agnostic")
    if gate.outcome == "RETAIN":
        reason = f"HH priority lane, but {gate.reason}"
        return HHRouteResult(gate, "RETAIN", reason, evaluation, feasibility, recommendation,
                             DeliverySelection("RETAIN", "UNCLEAR", "UNKNOWN", reason))
    reason = f"HH priority lane: {gate.reason}; remote status and employment eligibility unconfirmed"
    return HHRouteResult(gate, HH_CHECK_MANUALLY, reason, evaluation, feasibility, recommendation,
                         DeliverySelection(HH_CHECK_MANUALLY, "MATCH", "UNKNOWN", reason))
