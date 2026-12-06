"""Separate technical fit, vacancy-side route evidence and routine delivery.

RETAIN is a source-triage decision, never a claim that the candidate lacks rights.
"""
from dataclasses import asdict, dataclass
import re

from app.company_watch.language_requirements import mandatory_language_requirement
from app.models import Decision
from app.requirement_evidence import cached_scope, language_clauses, ordinary_benefit
from app.requirement_matcher import _build_alias_lookup, _canonicalize, candidate_present_skills
from app.resume_policy import ResumePolicyInput, decide_resume_variant
from app.skills_profile_loader import SkillsProfileLoadError, load_candidate_skills


@dataclass(frozen=True)
class DeliverySelection:
    disposition: str  # ROUTINE / RETAIN / SKIP
    technical_fit: str
    employment_evidence: str  # SUPPORTED / UNKNOWN / RESTRICTED (not personal rights)
    reason: str

    def to_record(self):
        return asdict(self)


_DEFAULT_EXPERIENCE = object()


def apply_cached_technical_evidence(vacancy, evaluation, *, profile=None, experience=_DEFAULT_EXPERIENCE):
    """Legacy (logic < 2) entries replay language scope with the same verified experience as fresh analysis."""
    blockers, review = list(evaluation.technical_blockers), list(evaluation.technical_review_points)
    remove = set()
    if evaluation.requirement_logic_version < 2:
        # Scope evidence is replayed without LLM. The existing effective skills
        # loader is used; absence of a profile never invents candidate experience.
        try:
            profile = profile or load_candidate_skills()
        except SkillsProfileLoadError:
            # Simple cached titles without any core-requirement evidence need no
            # new assumptions; specialized/explicit requirements are retained.
            if (re.search(r"security operations|mandatory|must have|experience with|experience in|broker internals|"
                          r"machine learning engineer|со знанием платформы цфт", vacancy.title + " " + vacancy.description, re.I)
                    or any(required and not preferred for _, _, preferred, _, required in language_clauses(vacancy.description))):
                review.append("Technical profile unavailable for core-requirement verification")
        if profile is not None:
            # Same canonical skills and one-way implications as fresh analysis (REST variants etc.).
            present = candidate_present_skills(profile)
            present.update(s.strip().lower() for s in [*profile.strong_skills, *profile.practical_skills])
            for key, aliases in profile.aliases.items():
                if key in present:
                    present.update(a.lower() for a in aliases)
            from app.candidate_experience import load_candidate_experience
            experience = load_candidate_experience() if experience is _DEFAULT_EXPERIENCE else experience
            found, uncertain, remove = cached_scope(title=vacancy.title, text=vacancy.description, present=present,
                                                    experience=experience)
            blockers.extend(found)
            review.extend(uncertain)
            # Legacy gaps that are only spelling variants of a present skill ("rest apis").
            aliases = _build_alias_lookup(profile)
            remove = set(remove) | {g.strip().lower() for g in evaluation.gaps if _canonicalize(g, aliases) in present}
    gaps = [g for g in evaluation.gaps if g.strip().lower() not in remove]
    info = list(evaluation.info_items)
    percentage = evaluation.match_percentage
    if gaps != evaluation.gaps:
        percentage = None  # extraction was not persisted: do not invent a revised numeric score
        info.insert(0, "Legacy stack score withheld: accepted alternatives corrected without LLM rescoring.")
    decision = evaluation.decision
    reason = evaluation.decision_reason
    if blockers:
        decision, reason = Decision.IGNORE, blockers[0]
    elif review:
        decision, reason = Decision.POTENTIAL_MATCH if decision != Decision.IGNORE else decision, review[0]
    return evaluation.model_copy(update={
        "decision": decision, "decision_reason": reason, "gaps": gaps, "match_percentage": percentage,
        "info_items": list(dict.fromkeys(info)), "nuances": [s for s in evaluation.nuances if not ordinary_benefit(s)],
        "technical_blockers": list(dict.fromkeys(blockers)), "technical_review_points": list(dict.fromkeys(review)),
    })


def is_priority_market(vacancy, *, company=None) -> bool:
    """NZ, Russian-speaking/CIS, Habr or HH lane: a priority market, never eligibility."""
    if decide_resume_variant(ResumePolicyInput(location=vacancy.location)).is_nz:
        return True
    russian_cis = company is not None and (
        company.russian_speaking_signal is True or company.cis_employer
        or company.language.casefold() in {"russian", "english_russian_signal"})
    explicit_russian_team = bool(re.search(r"russian.speaking team|русскоязычн\w* команд|рабочий язык.{0,20}русск",
                                           vacancy.description or "", re.I))
    # Habr is an approved priority discovery lane, not proof of team language,
    # contract country, citizenship or unrestricted remote work.
    # HH (saved-search email) is likewise an approved source-level lane; the
    # job-board domain is not evidence of the vacancy's country.
    return russian_cis or explicit_russian_team or vacancy.source in {"habr", "hh-email"}


def select_delivery(vacancy, evaluation, feasibility, *, company=None, recommendation=None) -> DeliverySelection:
    text = vacancy.description
    restricted = feasibility.geographic_restriction_verified or feasibility.work_authorization_verified
    # Positive vacancy-side evidence only. Generic remote, office address and a
    # bare sponsorship question do not establish an alternative hiring route.
    visa_route = (feasibility.visa_sponsorship == "yes" and feasibility.work_authorization_requirement != "required"
        and not re.search(r"only considering local candidates|transfer of visa|existing visa", text, re.I) and bool(re.search(
        r"we (?:can|will|do) sponsor|sponsorship (?:is )?(?:available|provided|offered)|"
        r"(?:with|including) [^.?!]{0,40}visa sponsorship support|"
        r"(?:provide|offer|providing) visa (?:support|sponsorship)|визов\w* поддерж\w* (?:предостав|оказыва)", text, re.I)))
    worldwide = feasibility.remote_type == "worldwide" and not restricted
    relocation_route = (feasibility.relocation_support == "yes" and feasibility.visa_sponsorship != "no"
                        and feasibility.work_authorization_requirement != "required" and not restricted
                        and bool(re.search(r"relocation (?:support|assistance|package)|support.{0,20}relocation|помо\w*.{0,20}релокац", text, re.I)))
    evidence = "SUPPORTED" if worldwide or visa_route or relocation_route else "RESTRICTED" if restricted else "UNKNOWN"
    if evaluation.decision == Decision.IGNORE or evaluation.technical_blockers:
        return DeliverySelection("SKIP", "MISMATCH", evidence, "Technical/core-role mismatch")
    # Shared guard: no route (priority market, routine, manual review) may
    # deliver a vacancy that explicitly requires a spoken language the
    # candidate does not speak.
    language = mandatory_language_requirement(vacancy.title, text)
    if language is not None:
        return DeliverySelection("SKIP", "MATCH", evidence, language.reason)
    if recommendation is not None and recommendation.label == "SKIP":
        return DeliverySelection("SKIP", "REVIEW" if evaluation.technical_review_points else "MATCH",
            evidence, "; ".join(recommendation.reasons) or "Existing recommendation policy exclusion")
    if evaluation.technical_review_points:
        return DeliverySelection("RETAIN", "REVIEW", evidence, evaluation.technical_review_points[0])
    if worldwide or visa_route or relocation_route:
        return DeliverySelection("ROUTINE", "MATCH", "SUPPORTED", "Explicit worldwide/sponsorship/relocation route; personal eligibility still manual")
    # Each reason names one kind of evidence: explicit refusal, existing work rights, restricted employment
    # scope, local presence, or sponsorship simply not stated. Missing information is never a refusal.
    if feasibility.visa_sponsorship == "no" and not feasibility.alternative_remote_route:
        return DeliverySelection("RETAIN", "MATCH", evidence, "Explicit sponsorship refusal; no evidenced alternative employment route")
    if feasibility.work_authorization_verified:
        return DeliverySelection("RETAIN", "MATCH", "RESTRICTED",
                                 "Verified work-authorization requirement: existing local work rights are required")
    if restricted:
        # Priority protects missing evidence, not a verified source restriction.
        return DeliverySelection("RETAIN", "MATCH", "RESTRICTED", "Country-restricted employment or remote scope without an evidenced alternative route")
    presence = getattr(feasibility, "local_presence_required", False)
    if presence and feasibility.relocation_support == "no":
        return DeliverySelection("RETAIN", "MATCH", "UNKNOWN", "Local presence required and relocation explicitly not offered")
    priority = is_priority_market(vacancy, company=company)
    location = (vacancy.location or "").strip().casefold()
    if priority or location in {"", "remote", "unknown", "not specified"}:
        # A local-presence requirement in a priority market (e.g. "must be based in Auckland") means
        # relocating; it is not a work-rights restriction and never confirms eligibility.
        if presence and priority:
            return DeliverySelection("ROUTINE", "MATCH", "UNKNOWN", "Priority market; local presence required (relocation), "
                                     "sponsorship not stated: CHECK_MANUALLY, never confirmed eligibility")
        return DeliverySelection("ROUTINE", "MATCH", "UNKNOWN", "Priority/unspecified route: CHECK_MANUALLY, never confirmed eligibility")
    if feasibility.unverified_restriction_flags:
        return DeliverySelection("RETAIN", "MATCH", "UNKNOWN", "Unverified cached restrictions; non-priority employment route needs confirmation")
    strong = getattr(evaluation, "decision", None) == Decision.STRONG_MATCH
    detail = ("local presence required, sponsorship not stated" if presence
              else "sponsorship not stated (unknown, not refused)")
    return DeliverySelection("RETAIN", "MATCH", "UNKNOWN", f"Non-priority location; {detail}"
                             + ("; strong technical match: manual-review candidate" if strong else ""))
