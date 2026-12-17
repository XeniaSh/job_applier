from collections.abc import Callable
import re
import logging
from typing import Protocol

from app.models import (
    Decision,
    RecommendedCoverTemplate,
    RecommendedResume,
    VacancyEvaluation,
    VacancyExtraction,
)
from app.research_roles import DOMAIN_GAP, classify_research_role, specialist_title_note
from app.requirement_matcher import (
    CONFLICTING_STACK_TERMS,
    JVM_EVIDENCE_TERMS,
    _contains_any,
    compare_requirements,
)
from app.resume_policy import ResumePolicyInput, decide_resume_variant, force_non_ai
from app.skills_profile_loader import CandidateSkillsProfile
from app.resume_profiles import ResumeProfiles
from app.requirement_evidence import ordinary_benefit
from app.title_rules import (
    RULE_EXPLICIT_JVM_BACKEND,
    RULE_JAVA_ANDROID_DOWNGRADE,
    RULE_JAVA_QA_DOWNGRADE,
    RULE_LLM_FALLBACK,
    TitleMatchClassification,
    classify_title_match,
    domain_mismatch_title_hits,
    genuine_backend_title_hits,
    incomplete_description_info,
    jvm_title_hits,
    log_classification_rule,
    normalize_title,
)

logger = logging.getLogger(__name__)


class LLMAnalyzerClient(Protocol):
    def extract_vacancy(self, prompt: str, vacancy: str) -> VacancyExtraction:
        ...


class VacancyAnalyzer:
    def __init__(
        self,
        llm_client: LLMAnalyzerClient,
        skills_loader: Callable[[], CandidateSkillsProfile],
        prompt_loader: Callable[[], str],
        resume_profiles: ResumeProfiles | None = None,
    ) -> None:
        self._llm_client = llm_client
        self._skills_loader = skills_loader
        self._prompt_loader = prompt_loader
        self._resume_profiles = resume_profiles

    def analyze(self, vacancy: str, content_completeness: str = "FULL") -> VacancyEvaluation:
        completeness = content_completeness.upper().strip()
        title_from_text = _extract_title_from_vacancy_text(vacancy)

        # Deterministic title rules before LLM for incomplete LinkedIn cards.
        # Match strength is independent of content_completeness: missing description
        # must not demote an explicit JVM backend title.
        title_class = classify_title_match(title_from_text) if title_from_text else None
        if title_class is not None and title_class.is_deterministic and completeness in {"PARTIAL", "MINIMAL"}:
            log_classification_rule(
                title=title_from_text or "",
                classification=title_class,
                content_completeness=completeness,
            )
            return _build_deterministic_evaluation(
                classification=title_class,
                content_completeness=completeness,
                title=title_from_text or "",
                vacancy_text=vacancy,
                resume_profiles=self._resume_profiles,
            )
        if title_from_text:
            log_classification_rule(
                title=title_from_text,
                classification=TitleMatchClassification(
                    match_strength=None,
                    rule=(
                        title_class.rule
                        if title_class is not None and title_class.is_deterministic
                        else RULE_LLM_FALLBACK
                    ),
                    reason=(
                        title_class.reason
                        if title_class is not None and title_class.is_deterministic
                        else "No deterministic title rule matched."
                    ),
                    llm_skipped=False,
                    jvm_hits=title_class.jvm_hits if title_class else (),
                    role_hits=title_class.role_hits if title_class else (),
                    negative_hits=title_class.negative_hits if title_class else (),
                ),
                content_completeness=completeness,
            )

        skills = self._skills_loader()
        prompt = self._prompt_loader()
        title_text = title_from_text or ""
        # Research software direction: the description decides ambiguous titles only when it is complete;
        # a title-only card keeps the uncertainty instead of inventing requirements.
        research_role = classify_research_role(title_text, vacancy if completeness == "FULL" else "")
        extraction = self._llm_client.extract_vacancy(prompt=prompt, vacancy=vacancy)
        comparison = compare_requirements(
            extraction=extraction,
            candidate_skills=skills,
            vacancy_title=title_text,
            vacancy_text=vacancy,
            research=research_role.is_research,
        )
        research_blockers, research_info = (_research_qualifications(vacancy, completeness)
                                            if research_role.is_research else ([], []))
        research_holds: list[str] = []
        if research_role.kind == "title" and len(research_blockers) > 0 and research_blockers[-1].startswith(DOMAIN_GAP):
            # Explicit research-software titles: a domain requirement is held for review, not rejected.
            research_holds = [research_blockers.pop()]

        decision = comparison.decision
        gaps = _select_gaps_for_output(
            missing_mandatory=comparison.missing_mandatory,
            mandatory_missing_weights=comparison.mandatory_missing_weights,
            optional_missing=comparison.optional_missing,
            optional_missing_weights=comparison.optional_missing_weights,
        )
        match_percentage = comparison.match_percentage
        matched_score = comparison.matched_score
        total_possible_score = comparison.total_possible_score
        explicit_skill_count = _count_explicit_skills(extraction)
        evidence_sufficient = True
        vacancy_location = _extract_location_from_vacancy_text(vacancy)
        resume_decision = decide_resume_variant(
            ResumePolicyInput(
                role_type=extraction.role_type,
                responsibilities=extraction.responsibilities,
                mandatory_skills=extraction.mandatory_skills,
                optional_skills=extraction.optional_skills,
                title=title_from_text or extraction.role_type,
                description=vacancy,
                location=vacancy_location,
                location_restrictions=extraction.location_restrictions,
            ),
            profiles=self._resume_profiles.profiles if self._resume_profiles else None,
        )
        recommended_resume = RecommendedResume.JAVA_AI if resume_decision.is_ai else RecommendedResume.JAVA

        title_text = title_from_text or extraction.role_type
        alert_query = _extract_alert_query(vacancy)
        incomplete_title_class = ("research" if research_role.is_research else _classify_incomplete_title(
            title=title_from_text or title_text,
            alert_query=alert_query,
        ))
        # Only trust explicit Title: line for seniority upgrades on incomplete cards.
        title_allows_strong = (
            incomplete_title_class == "jvm_explicit_backend" and title_from_text is not None
        )
        has_explicit_jvm_evidence = _has_explicit_jvm_evidence(extraction, title_text=title_text)
        location_nuance, location_cap = _build_location_nuance(
            location_values=comparison.location_restrictions,
            uncertainty_values=comparison.uncertainties,
            vacancy_text=vacancy,
        )
        if location_cap is not None:
            decision = _cap_decision(decision, location_cap)

        lead_nuance, lead_signal = _build_lead_warning(vacancy_text=vacancy)
        is_incomplete = completeness in {"PARTIAL", "MINIMAL"}
        employment_remaining, info_items = _extract_info_items(
            employment_conditions=comparison.employment_conditions,
            vacancy_text=vacancy,
            uncertainties=comparison.uncertainties,
        )
        employment_remaining = [item for item in employment_remaining if not ordinary_benefit(item)]

        if is_incomplete:
            incomplete_description_nuance = "Описание вакансии неполное — требуется открыть LinkedIn"
            stack_missing_nuance = "В email-карточке не указан стек — требуется открыть полное описание"
            combined_incomplete_nuance = "В email-карточке нет полного описания и стека — требуется открыть LinkedIn"
            generic_missing_stack = (
                incomplete_title_class == "generic_backend"
                and not has_explicit_jvm_evidence
            )
            description_info = incomplete_description_info(completeness)
            if description_info and description_info not in info_items:
                info_items = [description_info, *info_items]
            # Keep RU nuance for legacy consumers, but incomplete description is Info not Warning.
            nuances = _clean_and_limit(
                [
                    *([stack_missing_nuance] if generic_missing_stack else []),
                    *( [location_nuance] if location_nuance else []),
                    *( [lead_nuance] if lead_nuance else []),
                ],
                limit=3,
            )
            if generic_missing_stack and incomplete_description_nuance not in nuances:
                # stack-missing cases still surface incompleteness as a soft nuance for history
                nuances = _clean_and_limit([combined_incomplete_nuance, *nuances], limit=3)
            gaps = []
            evidence_sufficient = completeness == "PARTIAL" and (
                explicit_skill_count >= 3 or title_allows_strong
            )

            if completeness == "MINIMAL":
                if title_allows_strong and decision != Decision.IGNORE:
                    decision = Decision.STRONG_MATCH
                    evidence_sufficient = True
                else:
                    decision = _cap_decision(decision, Decision.POTENTIAL_MATCH)
                    match_percentage = None
                    evidence_sufficient = False
            elif completeness == "PARTIAL":
                if title_allows_strong and decision != Decision.IGNORE:
                    decision = Decision.STRONG_MATCH
                elif explicit_skill_count < 3:
                    decision = _cap_decision(decision, Decision.POTENTIAL_MATCH)
                    match_percentage = None
                elif decision == Decision.STRONG_MATCH and not _is_partial_strong_allowed(
                    vacancy_text=vacancy,
                    extraction=extraction,
                ):
                    decision = Decision.POTENTIAL_MATCH
            if (
                generic_missing_stack
                and incomplete_title_class != "hard_negative"
            ):
                decision = Decision.POTENTIAL_MATCH
                match_percentage = None
                gaps = []
                recommended_resume = RecommendedResume.JAVA
                resume_decision = force_non_ai(
                    resume_decision,
                    reason=(
                        "Technology stack is unknown in this incomplete email card; "
                        "defaulting to the Java/Kotlin backend resume."
                    ),
                )
            if incomplete_title_class == "hard_negative":
                decision = Decision.IGNORE
            if incomplete_title_class in {"java_qa", "java_android"}:
                decision = Decision.POTENTIAL_MATCH
                match_percentage = None
            if lead_nuance and not _candidate_targets_lead_roles(skills):
                decision = _cap_decision(decision, Decision.POTENTIAL_MATCH)
        else:
            nuances = _clean_and_limit(
                [
                    *employment_remaining,
                    *( [location_nuance] if location_nuance else []),
                    *comparison.uncertainties,
                    *( [lead_nuance] if lead_nuance else []),
                ],
                limit=3,
            )
            # Remove work-mode / salary lines that were already classified as info.
            nuances = [item for item in nuances if not _is_info_metadata_text(item)]
        decision_reason = _build_decision_reason(
            decision=decision,
            extraction=extraction,
            comparison=comparison,
            location_nuance=location_nuance,
            lead_nuance=lead_nuance,
            explicit_skill_count=explicit_skill_count,
            title_text=title_text,
        )
        if (
            is_incomplete
            and incomplete_title_class == "jvm_explicit_backend"
            and decision == Decision.STRONG_MATCH
        ):
            decision_reason = (
                title_class.reason
                if title_class is not None and title_class.reason
                else "Explicit Java + backend signals in title"
            )
        if is_incomplete and incomplete_title_class == "generic_backend" and decision == Decision.POTENTIAL_MATCH:
            decision_reason = "Backend role detected, but the technology stack is unknown"

        # On FULL cards, title rules still win over LLM scoring for clear cases.
        if (title_class is not None and title_class.is_deterministic and title_class.match_strength is not None
                and not comparison.technical_blockers and not comparison.technical_review_points
                and comparison.decision != Decision.IGNORE):
            decision = title_class.match_strength
            decision_reason = title_class.reason
            if decision == Decision.POTENTIAL_MATCH and completeness in {"PARTIAL", "MINIMAL"}:
                desc = incomplete_description_info(completeness)
                if desc and desc not in info_items:
                    info_items = [desc, *info_items]

        warning_signals = _build_warning_signals(
            nuances=nuances,
            lead_signal=lead_signal,
            location_nuance=location_nuance,
        )
        if research_role.is_research:
            specialist = specialist_title_note(title_text) if research_role.kind == "uncertain" else None
            info_items = [RESEARCH_DIRECTION_INFO if research_role.kind != "uncertain" else RESEARCH_UNCERTAIN_INFO,
                          *([specialist] if specialist else []), *research_info, *info_items]
        review_points = [*comparison.technical_review_points, *research_holds]
        if research_holds and not research_blockers and decision != Decision.IGNORE and not comparison.technical_blockers:
            decision_reason = research_holds[0]
        if research_role.academic:
            research_blockers = [f"Research position rejected: {research_role.reason}"]
        technical_blockers = [*comparison.technical_blockers, *research_blockers]
        if research_blockers:
            # A mandatory PhD or missing specialised scientific experience rejects the research vacancy.
            if decision != Decision.IGNORE or not comparison.technical_blockers:
                decision_reason = research_blockers[0]
            decision = Decision.IGNORE

        return VacancyEvaluation(
            decision=decision,
            summary=extraction.short_summary,
            decision_reason=decision_reason,
            matched_points=_clean_and_limit(comparison.matched_mandatory, limit=5),
            gaps=gaps,
            nuances=nuances,
            info_items=_dedupe_preserve_case(info_items, limit=6 if research_role.is_research else 5),
            match_percentage=match_percentage,
            matched_score=matched_score,
            total_possible_score=total_possible_score,
            explicit_skill_count=explicit_skill_count,
            evidence_sufficient=evidence_sufficient,
            recommended_resume=recommended_resume,
            recommended_cover_template=_recommend_cover_template(extraction.role_type, extraction.short_summary),
            resume_variant=resume_decision.variant.value,
            resume_variant_reason=" ".join(filter(None, (resume_decision.reason, resume_decision.profile_note))),
            resume_selection_warning=resume_decision.profile_warning,
            resume_location_warning=resume_decision.location_warning,
            warning_signals=warning_signals,
            technical_blockers=technical_blockers,
            technical_review_points=review_points,
            requirement_logic_version=2,
            visa_sponsorship=extraction.visa_sponsorship,
            relocation_support=extraction.relocation_support,
            remote_type=extraction.remote_type,
            work_authorization_requirement=extraction.work_authorization_requirement,
            language_requirements=list(extraction.language_requirements),
            location_restrictions=list(extraction.location_restrictions),
        )


def _build_deterministic_evaluation(
    *,
    classification,
    content_completeness: str,
    title: str,
    vacancy_text: str = "",
    resume_profiles: ResumeProfiles | None = None,
) -> VacancyEvaluation:
    decision = classification.match_strength
    assert decision is not None
    completeness = content_completeness.upper().strip()
    info_items: list[str] = []
    description_info = incomplete_description_info(completeness)
    if description_info:
        info_items.append(description_info)

    reason = classification.reason
    if decision == Decision.STRONG_MATCH and description_info:
        reason = f"{classification.reason}; job description is unavailable in the LinkedIn email."
    if decision == Decision.POTENTIAL_MATCH and classification.rule == RULE_LLM_FALLBACK:
        reason = "Backend role detected, but the technology stack is unknown"

    summary = {
        Decision.STRONG_MATCH: f"Strong match from title: {title}",
        Decision.POTENTIAL_MATCH: f"Potential match from title: {title}",
        Decision.IGNORE: f"Ignored from title: {title}",
    }[decision]

    recommended = RecommendedResume.JAVA
    resume_decision = force_non_ai(
        decide_resume_variant(
            ResumePolicyInput(
                title=title,
                location=_extract_location_from_vacancy_text(vacancy_text),
            ), profiles=resume_profiles.profiles if resume_profiles else None,
        ),
        reason="Deterministic title-only classification always uses the Java/Kotlin backend resume.",
        profiles=resume_profiles.profiles if resume_profiles else None,
    )
    return VacancyEvaluation(
        decision=decision,
        summary=summary,
        decision_reason=reason,
        matched_points=list(classification.jvm_hits[:5]),
        gaps=[],
        nuances=[],
        info_items=info_items,
        match_percentage=None,
        matched_score=0.0,
        total_possible_score=0.0,
        explicit_skill_count=len(classification.jvm_hits),
        evidence_sufficient=decision == Decision.STRONG_MATCH,
        recommended_resume=recommended,
        recommended_cover_template=RecommendedCoverTemplate.GENERIC,
        resume_variant=resume_decision.variant.value,
        resume_variant_reason=" ".join(filter(None, (resume_decision.reason, resume_decision.profile_note))),
        resume_selection_warning=resume_decision.profile_warning,
        resume_location_warning=resume_decision.location_warning,
        warning_signals=[],
    )


def _experience_gap_reason(comparison) -> str | None:
    if not getattr(comparison, "experience_gap_capped", False):
        return None
    gap = getattr(comparison, "experience_gap_years", None)
    required = getattr(comparison, "required_experience_years", None)
    candidate = getattr(comparison, "candidate_experience_years", None)
    if gap is None or gap < 1 or required is None or candidate is None:
        return None
    return (
        "Technical stack is relevant, but required experience "
        f"({required} years) exceeds candidate experience ({candidate} years)."
    )


def _build_decision_reason(
    *,
    decision: Decision,
    extraction: VacancyExtraction,
    comparison,
    location_nuance: str | None,
    lead_nuance: str | None,
    explicit_skill_count: int,
    title_text: str,
) -> str:
    if comparison.technical_blockers:
        return comparison.technical_blockers[0]
    if comparison.technical_review_points:
        return comparison.technical_review_points[0]
    role = extraction.role_type.strip() or "role"
    mandatory = set(comparison.missing_mandatory)
    location_text = " ".join(comparison.location_restrictions).lower()
    uncertainty_text = " ".join(comparison.uncertainties).lower()
    all_constraints = f"{location_text} {uncertainty_text}"
    role_text = role.lower()
    evidence_text = " ".join(
        [
            title_text.lower(),
            role_text,
            extraction.short_summary.lower(),
            " ".join(extraction.mandatory_skills).lower(),
            " ".join(extraction.optional_skills).lower(),
        ]
    )
    has_jvm_evidence = _contains_any(evidence_text, JVM_EVIDENCE_TERMS)
    has_conflicting_stack = _contains_any(evidence_text, CONFLICTING_STACK_TERMS)
    experience_reason = _experience_gap_reason(comparison)
    if decision == Decision.STRONG_MATCH:
        if comparison.matched_mandatory:
            top = ", ".join(comparison.matched_mandatory[:3])
            return f"Core requirements are matched ({top}) with strong backend alignment."
        return "Core backend requirements are matched with strong alignment."
    if decision == Decision.POTENTIAL_MATCH:
        normalized_title = normalize_title(title_text)
        if domain_mismatch_title_hits(normalized_title) and not genuine_backend_title_hits(
            normalized_title
        ):
            return (
                "Specialized compiler/runtime/systems domain in title; "
                "not a clear Java backend application role."
            )
        if experience_reason:
            return experience_reason
        if location_nuance:
            return "Role appears relevant but location/remote constraints require confirmation."
        if lead_nuance:
            return "Role is relevant but lead-level expectations need manual verification."
        if not has_jvm_evidence and _contains_any(role_text, ("backend",)) and not has_conflicting_stack:
            return "Backend role but the email summary does not specify the technology stack."
        if explicit_skill_count < 3 and not _contains_any(
            title_text.lower(),
            ("java", "kotlin", "jvm", "spring"),
        ):
            return "Backend signal is present, but the email card lacks enough explicit stack evidence."
        if mandatory:
            missing = ", ".join(sorted(mandatory)[:2])
            return f"Role is relevant, but some required skills are missing ({missing})."
        return "Backend role matches partially, but evidence is not strong enough for a full match."
    if any(token in all_constraints for token in ("incompatible", "must reside in philippines", "country restriction")):
        return "Location restriction is incompatible with the candidate profile."
    if has_conflicting_stack and not has_jvm_evidence:
        return _conflicting_stack_reason(extraction, evidence_text)
    if _contains_any(role_text, ("frontend", "react", "angular", "qa", "tester", "devops", "python")):
        return f'Role focus is "{role}", which is outside the target Java backend scope.'
    if not any(token in (set(extraction.mandatory_skills) | set(extraction.optional_skills)) for token in ("java", "kotlin", "jvm", "spring boot")):
        return "No Java/Kotlin/JVM requirement is explicitly present in the vacancy requirements."
    if mandatory:
        missing = ", ".join(sorted(mandatory)[:3])
        return f"Required skills are missing for this profile ({missing})."
    return "Vacancy requirements do not align with the target Java backend profile."


_STACK_LABELS = {"golang": "Go", "go": "Go", "node": "Node.js", "nodejs": "Node.js", "node.js": "Node.js",
                 "dotnet": ".NET", ".net": ".NET", "c#": "C#", "typescript": "TypeScript", "javascript": "JavaScript",
                 "php": "PHP", "ios": "iOS", "qa": "QA", "sre": "SRE", "ml": "ML"}


def _conflicting_stack_reason(extraction: VacancyExtraction, evidence_text: str) -> str:
    """Name the conflicting technologies actually found; never present the role title as a stack."""
    def found(text: str) -> list[str]:
        labels = []
        for term in CONFLICTING_STACK_TERMS:
            if _contains_any(text, (term,)):
                label = _STACK_LABELS.get(term, term if " " in term else term.capitalize())
                if label not in labels:
                    labels.append(label)
        return labels

    required = found(" ".join(extraction.mandatory_skills).lower())
    terms = required or found(evidence_text)
    if not terms:
        return "Primary stack is unknown; no Java/JVM requirement was identified."
    source = "Required stack" if required else "Vacancy stack signals"
    return f"{source}: {', '.join(terms[:3])}; no Java/JVM requirement was identified."


def _clean_and_limit(values: list[str], limit: int) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in values:
        normalized = " ".join(item.strip().split()).lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
        if len(cleaned) >= limit:
            break
    return cleaned


def _dedupe_preserve_case(values: list[str], limit: int) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in values:
        normalized = " ".join(item.strip().split())
        if not normalized:
            continue
        key = normalized.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(normalized)
        if len(cleaned) >= limit:
            break
    return cleaned


def _select_gaps_for_output(
    missing_mandatory: list[str],
    mandatory_missing_weights: dict[str, int],
    optional_missing: list[str],
    optional_missing_weights: dict[str, int],
) -> list[str]:
    ranked_mandatory = sorted(
        _clean_and_limit(missing_mandatory, limit=100),
        key=lambda skill: (-mandatory_missing_weights.get(skill, 1), skill),
    )
    if ranked_mandatory:
        return ranked_mandatory[:3]

    useful_optional = [
        skill
        for skill in _clean_and_limit(optional_missing, limit=100)
        if optional_missing_weights.get(skill, 1) >= 4
    ]
    ranked_optional = sorted(
        useful_optional,
        key=lambda skill: (-optional_missing_weights.get(skill, 1), skill),
    )
    return ranked_optional[:3]


def _recommend_cover_template(role_type: str, summary: str) -> RecommendedCoverTemplate:
    context = f"{role_type} {summary}".lower()
    if "ai" in context:
        return RecommendedCoverTemplate.AI_ADJACENT
    if "fintech" in context:
        return RecommendedCoverTemplate.FINTECH
    if "agency" in context:
        return RecommendedCoverTemplate.AGENCY
    if "product" in context:
        return RecommendedCoverTemplate.PRODUCT
    return RecommendedCoverTemplate.GENERIC


def _is_partial_strong_allowed(vacancy_text: str, extraction: VacancyExtraction) -> bool:
    text = vacancy_text.lower()
    has_language_core = any(token in text for token in ("java", "kotlin", "jvm", "spring"))
    has_backend_context = any(
        token in text
        for token in ("backend", "back end", "back-end", "spring", "api", "engineer", "developer")
    )
    if not (has_language_core and has_backend_context):
        return False

    location_conflict_markers = ("incompatible", "несовместим", "country restriction")
    if any(
        marker in " ".join(extraction.location_restrictions).lower()
        for marker in location_conflict_markers
    ):
        return False

    hard_negative_role_markers = (
        "frontend",
        "react",
        "angular",
        "qa",
        "tester",
        "support",
        "analyst",
        "devops",
        "python",
        "php",
        ".net",
        "mobile",
        "data scientist",
        "ml engineer",
    )
    role_text = extraction.role_type.lower()
    if any(marker in role_text for marker in hard_negative_role_markers):
        return False

    return True


def _count_explicit_skills(extraction: VacancyExtraction) -> int:
    return len(_clean_and_limit([*extraction.mandatory_skills, *extraction.optional_skills], limit=100))


def _candidate_targets_lead_roles(profile: CandidateSkillsProfile) -> bool:
    markers = ("lead", "tech lead", "principal", "staff", "architect", "head of engineering", "manager")
    all_terms = [*profile.strong_skills, *profile.practical_skills, *profile.core_skills]
    text = " ".join(all_terms).lower()
    return any(marker in text for marker in markers)


def _build_lead_warning(vacancy_text: str) -> tuple[str | None, dict[str, str] | None]:
    markers = (
        "tech lead",
        "team lead",
        "lead software engineer",
        "lead backend engineer",
        "engineering manager",
        "manage team",
        "people management",
        "direct reports",
    )
    section = "description"
    for raw_line in vacancy_text.splitlines():
        line = raw_line.strip()
        lowered = line.lower()
        if lowered.startswith("title:"):
            section = "title"
        elif lowered.startswith("alert query:"):
            section = "alert_query"
        elif lowered.startswith("snippet:"):
            section = "description"
            continue
        elif lowered.startswith("description:"):
            section = "description"
            continue
        elif lowered.startswith("source url:"):
            section = "url"
        if not line:
            continue
        padded = f" {lowered} "
        title_lead = (section == "title" or len(vacancy_text.splitlines()) == 1) and re.search(r"\blead\b", lowered)
        if not title_lead and not any(marker in padded for marker in markers):
            continue
        return (
            "Роль уровня Lead — стоит проверить ожидания по управлению и архитектурной ответственности",
            {"code": "lead_level", "source": section, "evidence": line[:160]},
        )
    return None, None


def _build_warning_signals(
    *,
    nuances: list[str],
    lead_signal: dict[str, str] | None,
    location_nuance: str | None,
) -> list[dict[str, str]]:
    signals: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    if lead_signal is not None:
        key = (lead_signal.get("code", ""), lead_signal.get("source", ""), lead_signal.get("evidence", ""))
        seen.add(key)
        signals.append(lead_signal)
    for nuance in nuances:
        text = " ".join(nuance.strip().split())
        if not text:
            continue
        if _is_info_metadata_text(text):
            continue
        lowered = text.lower()
        if "роль уровня lead" in lowered:
            code = "lead_level"
            source = lead_signal.get("source", "vacancy_text") if lead_signal else "vacancy_text"
            evidence = lead_signal.get("evidence", text) if lead_signal else text
        elif location_nuance and text == location_nuance:
            code = "location_constraint"
            source = "vacancy_text"
            evidence = text
        elif "неполное" in lowered or "нет полного описания" in lowered:
            code = "incomplete_description"
            source = "email_summary"
            evidence = text
        elif _is_warning_worthy_text(text):
            code = "nuance"
            source = "heuristic"
            evidence = text
        else:
            continue
        key = (code, source, evidence)
        if key in seen:
            continue
        seen.add(key)
        signals.append({"code": code, "source": source, "evidence": evidence})
    return signals


def _extract_info_items(
    *,
    employment_conditions: list[str],
    vacancy_text: str,
    uncertainties: list[str],
) -> tuple[list[str], list[str]]:
    remaining: list[str] = []
    info_items: list[str] = []
    seen_info: set[str] = set()

    def add_info(label: str, value: str) -> None:
        item = f"{label}: {value}"
        key = item.lower()
        if key in seen_info:
            return
        seen_info.add(key)
        info_items.append(item)

    for raw in employment_conditions:
        text = " ".join(raw.strip().split())
        if not text:
            continue
        lowered = text.lower()
        work_mode = _detect_work_mode(lowered)
        if work_mode == "hybrid":
            add_info("Work mode", "Hybrid")
            continue
        if work_mode == "on-site":
            add_info("Constraints", "On-site")
            continue
        if work_mode == "remote":
            add_info("Work mode", "Remote")
            continue
        salary = _detect_salary(text)
        if salary is not None:
            add_info("Salary", salary)
            continue
        remaining.append(text)

    combined = " ".join([vacancy_text, *uncertainties]).lower()
    if not any(item.lower().startswith("work mode:") for item in info_items):
        mode = _detect_work_mode(combined)
        if mode == "hybrid":
            add_info("Work mode", "Hybrid")
        elif mode == "on-site":
            add_info("Constraints", "On-site")
        elif mode == "remote":
            add_info("Work mode", "Remote")
    if not any(item.lower().startswith("salary:") for item in info_items):
        salary = _detect_salary(vacancy_text)
        if salary is not None:
            add_info("Salary", salary)

    return remaining, info_items


def _detect_work_mode(text: str) -> str | None:
    if "hybrid" in text:
        return "hybrid"
    if any(token in text for token in ("on-site", "onsite", "on site", "in-office", "in office")):
        return "on-site"
    if any(token in text for token in ("remote", "удален")):
        return "remote"
    return None


_SALARY_FRAGMENT_LIMIT = 120


def _detect_salary(text: str) -> str | None:
    raw = text.strip()
    if not raw:
        return None
    if _looks_like_full_vacancy(raw):
        return _salary_fragment_from_text(raw)
    cleaned = " ".join(raw.split())
    if cleaned.lower().startswith("salary:"):
        value = cleaned.split(":", 1)[1].strip()
        if value and not _looks_like_full_vacancy(value) and _has_concrete_salary_hint(value):
            return _clip_salary_fragment(value)
        return None
    if not _has_salary_marker(cleaned) or not _has_concrete_salary_hint(cleaned):
        return None
    return _clip_salary_fragment(cleaned)


def _looks_like_full_vacancy(text: str) -> bool:
    lowered = text.lower()
    padded = f"\n{lowered}"
    has_title = padded.startswith("\ntitle:") or "\ntitle:" in padded
    return "description:" in lowered or (has_title and "company:" in lowered)


def _has_salary_marker(text: str) -> bool:
    lowered = text.lower()
    if "salary" in lowered or "compensation" in lowered or "₱" in text:
        return True
    if "php " in lowered or lowered.startswith("php"):
        return True
    padded = f" {lowered} "
    return " pay " in padded


def _has_concrete_salary_hint(text: str) -> bool:
    lowered = text.lower()
    if any(symbol in text for symbol in ("₱", "$", "€", "£")):
        return True
    if "php" in lowered:
        return True
    return any(character.isdigit() for character in text)


def _clip_salary_fragment(value: str) -> str:
    cleaned = " ".join(value.strip().split())
    if len(cleaned) <= _SALARY_FRAGMENT_LIMIT:
        return cleaned
    return cleaned[: _SALARY_FRAGMENT_LIMIT - 1].rstrip() + "…"


def _salary_fragment_from_text(text: str) -> str | None:
    for raw_line in text.splitlines():
        line = " ".join(raw_line.strip().split())
        if not line:
            continue
        lowered = line.lower()
        if lowered.startswith(("title:", "company:", "location:", "description:", "source url:", "published")):
            continue
        if _looks_like_full_vacancy(line):
            candidate = _window_around_salary_marker(line)
        elif len(line) > _SALARY_FRAGMENT_LIMIT:
            candidate = _window_around_salary_marker(line)
        else:
            candidate = line if _has_salary_marker(line) else None
        if candidate is None:
            continue
        if _looks_like_full_vacancy(candidate):
            continue
        if not _has_salary_marker(candidate) or not _has_concrete_salary_hint(candidate):
            continue
        return _clip_salary_fragment(candidate)
    return _window_around_salary_marker(" ".join(text.split()))


def _window_around_salary_marker(text: str) -> str | None:
    lowered = text.lower()
    markers = ("salary", "compensation", "₱", "php ", " pay ")
    indexes = []
    for marker in markers:
        if marker == "₱":
            pos = text.find(marker)
        else:
            pos = lowered.find(marker)
        if pos >= 0:
            indexes.append(pos)
    if not indexes:
        return None
    idx = min(indexes)
    start = max(0, idx - 24)
    end = min(len(text), idx + 96)
    fragment = " ".join(text[start:end].split())
    if not fragment or _looks_like_full_vacancy(fragment):
        return None
    if not _has_salary_marker(fragment) or not _has_concrete_salary_hint(fragment):
        return None
    return _clip_salary_fragment(fragment)


def _is_info_metadata_text(text: str) -> bool:
    lowered = text.lower()
    if lowered.startswith("work mode:") or lowered.startswith("constraints:") or lowered.startswith("salary:"):
        return True
    return _detect_work_mode(lowered) is not None and not _is_warning_worthy_text(text)


def _is_warning_worthy_text(text: str) -> bool:
    if ordinary_benefit(text):
        return False
    lowered = text.lower()
    warning_markers = (
        "sponsorship",
        "visa",
        "relocation",
        "relocate",
        "lead",
        "архитектур",
        "управлен",
        "contract",
        "контракт",
        "филиппин",
        "philippines",
        "неполное",
        "нет полного описания",
        "unusual",
        "must reside",
    )
    return any(marker in lowered for marker in warning_markers)


def _build_location_nuance(
    location_values: list[str],
    uncertainty_values: list[str],
    vacancy_text: str,
) -> tuple[str | None, Decision | None]:
    raw_location = " ".join(location_values).lower()
    uncertainties = " ".join(uncertainty_values).lower()
    vacancy = vacancy_text.lower()
    combined = " ".join([raw_location, uncertainties, vacancy])

    if not combined.strip():
        return None, None
    if any(marker in combined for marker in ("worldwide remote", "remote worldwide", "work from anywhere", "anywhere in the world")):
        return None, None

    residency_required = any(
        marker in combined
        for marker in (
            "must reside in philippines",
            "reside in philippines",
            "philippines residents only",
            "only philippines",
            "based in philippines only",
        )
    )
    if residency_required:
        return (
            "Указано требование проживания на Филиппинах — для текущего профиля это ограничение критично",
            Decision.IGNORE,
        )

    if "philippines" in combined:
        if any(marker in combined for marker in ("remote", "удален", "relocation", "on-site", "office", "hybrid")):
            return (
                "Вакансия ориентирована на кандидатов на Филиппинах — нужно проверить возможность работы из другой страны",
                Decision.POTENTIAL_MATCH,
            )
        return (
            "Вакансия ориентирована на кандидатов на Филиппинах — нужно проверить возможность работы из другой страны",
            Decision.POTENTIAL_MATCH,
        )

    if any(marker in combined for marker in ("manila", "national capital region")):
        return (
            "Указана локация Manila; удалённый международный формат не подтверждён",
            Decision.POTENTIAL_MATCH,
        )

    remote_geo_unclear = any(
        marker in combined
        for marker in (
            "remote geography",
            "география удаленной",
            "страна удаленной",
            "удаленной работы",
            "unclear remote",
        )
    )
    if remote_geo_unclear:
        return (
            "Неясна география удалённой работы — нужно уточнить доступность международного формата",
            Decision.POTENTIAL_MATCH,
        )

    return None, None


def _cap_decision(current: Decision, cap: Decision) -> Decision:
    order = {
        Decision.IGNORE: 0,
        Decision.POTENTIAL_MATCH: 1,
        Decision.STRONG_MATCH: 2,
    }
    return cap if order[current] > order[cap] else current


def _extract_title_from_vacancy_text(vacancy_text: str) -> str | None:
    for line in vacancy_text.splitlines():
        if line.lower().startswith("title:"):
            value = " ".join(line.split(":", 1)[1].strip().split())
            return value or None
    return None


def _extract_alert_query(vacancy_text: str) -> str | None:
    for line in vacancy_text.splitlines():
        if line.lower().startswith("alert query:"):
            value = " ".join(line.split(":", 1)[1].strip().split())
            return value or None
    return None


def _extract_location_from_vacancy_text(vacancy_text: str) -> str | None:
    for line in vacancy_text.splitlines():
        if line.lower().startswith("location:"):
            value = " ".join(line.split(":", 1)[1].strip().split())
            return value or None
    return None


def _has_explicit_jvm_evidence(extraction: VacancyExtraction, *, title_text: str = "") -> bool:
    all_skills = [*extraction.mandatory_skills, *extraction.optional_skills]
    combined = f"{title_text} {' '.join(all_skills)}".strip()
    return bool(jvm_title_hits(combined.lower()))


RESEARCH_DIRECTION_INFO = "Research software direction"
RESEARCH_UNCERTAIN_INFO = "Possible research software role; description unavailable, relevance unconfirmed"
RESEARCH_SPONSORSHIP_INFO = "University or research employment does not establish visa sponsorship"


def _research_qualifications(vacancy: str, completeness: str) -> tuple[list[str], list[str]]:
    """(blockers, card notes) for academic qualification requirements: a mandatory PhD (also "about to complete")
    and mandatory specialised scientific experience outside the verified degree fields reject the vacancy. The
    degree comes from private facts."""
    notes = [RESEARCH_SPONSORSHIP_INFO]
    if completeness != "FULL":
        return [], notes
    import os
    from pathlib import Path

    from app.candidate_facts import DEFAULT_FACTS_PATH, CandidateFactsError, load_candidate_facts
    from app.research_roles import assess_qualifications, domain_gap_reason

    try:  # same source and override as experience matching (app.candidate_experience)
        facts = load_candidate_facts(Path(os.environ.get("CANDIDATE_FACTS_PATH") or DEFAULT_FACTS_PATH))
    except (CandidateFactsError, OSError, ValueError):
        facts = None
    level, fields = facts.degree() if facts is not None else (None, ())
    assessment = assess_qualifications(vacancy, degree_level=level, degree_fields=fields)
    blockers = [b for b in (assessment.hold_reason, domain_gap_reason(assessment.domain_gaps)) if b]
    return blockers, [*assessment.notes, *notes]


def _classify_incomplete_title(*, title: str, alert_query: str | None) -> str:
    classified = classify_title_match(title)
    if classified.rule == RULE_JAVA_QA_DOWNGRADE:
        return "java_qa"
    if classified.rule == RULE_JAVA_ANDROID_DOWNGRADE:
        return "java_android"
    if classified.rule in {
        "INCOMPATIBLE_EDUCATION_ROLE",
        "INCOMPATIBLE_NON_ENGINEERING_ROLE",
    }:
        return "hard_negative"
    if classified.rule == RULE_EXPLICIT_JVM_BACKEND:
        return "jvm_explicit_backend"

    text = title.lower()
    hard_negative_markers = (
        "frontend",
        "front-end",
        "react",
        "angular",
        "qa",
        "tester",
        "support",
        "analyst",
        "devops",
        "python",
        "php",
        ".net",
        "dotnet",
        "mobile",
        "ios",
        "android",
        "data science",
        "data scientist",
        "machine learning",
    )
    if any(marker in text for marker in hard_negative_markers):
        return "hard_negative"

    has_backend_marker = any(marker in text for marker in ("backend", "back-end", "back end"))
    has_generic_backend_context = (
        ("software engineer" in text or "software developer" in text)
        and any(marker in text for marker in ("platform", "server-side", "distributed", "microservices", "infrastructure"))
    )
    if has_backend_marker or has_generic_backend_context:
        return "generic_backend"

    if alert_query:
        weak_jvm = jvm_title_hits(alert_query.lower())
        if weak_jvm and any(marker in text for marker in ("engineer", "developer", "platform")):
            return "generic_backend"
    return "other"
