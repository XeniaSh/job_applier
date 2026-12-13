from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.models import Decision, VacancyExtraction
from app.skills_profile_loader import CandidateSkillsProfile
from app.requirement_evidence import (
    LANGUAGES,
    internal_only,
    language_agnostic_requirement,
    proprietary_languages,
    resolve_requirement_logic,
    technical_scope,
)
from app.title_rules import (
    domain_mismatch_title_hits,
    genuine_backend_title_hits,
    normalize_title,
)

OPTIONAL_WEIGHT_MULTIPLIER = 0.3
DEFAULT_SKILL_WEIGHT = 1
JVM_EVIDENCE_TERMS = (
    "java",
    "kotlin",
    "jvm",
    "spring",
    "spring boot",
    "micronaut",
    "quarkus",
    "jakarta ee",
)
CONFLICTING_STACK_TERMS = (
    "python",
    "django",
    "flask",
    "fastapi",
    "go",
    "golang",
    "node",
    "nodejs",
    "node.js",
    "typescript",
    "javascript",
    "dotnet",
    ".net",
    "c#",
    "ruby",
    "rails",
    "php",
    "laravel",
    "frontend",
    "react",
    "angular",
    "vue",
    "mobile",
    "android",
    "ios",
    "qa",
    "tester",
    "devops",
    "sre",
    "data science",
    "data scientist",
    "machine learning",
    "ml",
    "embedded",
)
BACKEND_SIGNAL_TERMS = (
    "backend",
    "back-end",
    "back end",
    "microservice",
    "microservices",
    "platform",
    "api",
    "server-side",
)
# A genuine alternate backend implementation language/framework -- distinct
# from CONFLICTING_STACK_TERMS' broader domain/role markers (mobile, frontend,
# qa, devops, ...), which describe a mismatched role rather than an explicit
# non-JVM backend stack.
NON_JVM_BACKEND_STACK_TERMS = (
    "python",
    "django",
    "flask",
    "fastapi",
    "go",
    "golang",
    "node",
    "nodejs",
    "node.js",
    "typescript",
    "javascript",
    "dotnet",
    ".net",
    "c#",
    "ruby",
    "rails",
    "php",
    "laravel",
)
# Python web frameworks: in an applied AI engineering role (LLM applications, agents, AI automation)
# an unverified framework is a learnable gap when Python itself is verified at the required level; in
# any other role it stays a stack mismatch.
PYTHON_WEB_FRAMEWORKS = frozenset({"fastapi", "django", "flask"})
_APPLIED_AI_ROLE = re.compile(
    r"(?<![\w-])(?:llm|llms|genai|rag|ai|ии)(?![\w])|(?<![\w-])(?:ai|ии)-|generative ai|ai agents?|ии.агент\w*|"
    r"агентн\w+ систем\w*|искусственн\w* интеллект\w*", re.IGNORECASE)
_SPECIALIST_AI_ROLE = re.compile(
    r"machine learning|(?<![\w-])(?:ml|mlops|nlp|cv)(?![\w])|data scien\w*|research\w*|исследовател\w*|"
    r"computer vision|компьютерн\w* зрени\w*|model training|обучени\w* моделей", re.IGNORECASE)


def is_applied_ai_role(*texts: str) -> bool:
    """Applied AI engineering (LLM applications, agents, AI automation), not ML research or data science."""
    joined = " ".join(texts)
    return bool(_APPLIED_AI_ROLE.search(joined)) and not _SPECIALIST_AI_ROLE.search(joined)


MOBILE_CONTEXT_TERMS = (
    "mobile",
    "android",
    "ios",
)
APPLICATION_BACKEND_EVIDENCE_TERMS = (
    "backend",
    "back-end",
    "back end",
    "microservice",
    "microservices",
    "server-side",
    "server side",
)


def _normalize_skill_name(value: str) -> str:
    normalized = value.strip().lower()
    normalized = normalized.replace("&", " and ")
    normalized = normalized.replace("/", " ")
    normalized = re.sub(r"[^a-z0-9+\s-]", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _normalize_text(value: str) -> str:
    return " ".join(value.strip().split()).lower()


def _clean_text_list(values: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in values:
        normalized = _normalize_text(item)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
    return cleaned


def _contains_skill(text: str, skill: str) -> bool:
    pattern = rf"(?<![a-z0-9+]){re.escape(skill)}(?![a-z0-9+])"
    return re.search(pattern, text) is not None


def _build_alias_lookup(profile: CandidateSkillsProfile) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for canonical, aliases in profile.aliases.items():
        canonical_normalized = _normalize_skill_name(canonical)
        if not canonical_normalized:
            continue
        lookup[canonical_normalized] = canonical_normalized
        for alias in aliases:
            alias_normalized = _normalize_skill_name(alias)
            if alias_normalized:
                lookup[alias_normalized] = canonical_normalized
    return lookup


# Spelling variants of the same technology (generic, not candidate facts). Bare generic
# words ("apis", "api", "database") are deliberately absent: they are not REST/SQL evidence.
TECHNOLOGY_SYNONYMS = {
    **dict.fromkeys(("rest", "rest api", "rest apis", "restful", "restful api", "restful apis", "rest services",
                     "restful services", "rest web services", "restful web services", "restful web service",
                     "rest-based apis", "rest based apis", "rest interfaces", "restful interfaces"), "rest api"),
    **dict.fromkeys(("postgres", "postgresql", "postgre sql", "postgres sql"), "postgresql"),
    **dict.fromkeys(("k8s", "kubernetes"), "kubernetes"),
    **dict.fromkeys(("apache kafka", "kafka"), "kafka"),
    **dict.fromkeys(("spring framework", "spring core", "spring"), "spring"),
    **dict.fromkeys(("hibernate", "hibernate orm"), "hibernate"),
    **dict.fromkeys(("jpa", "java persistence api"), "jpa"),
    **dict.fromkeys(("relational databases", "relational database", "rdbms", "relational db", "sql databases"),
                    "relational databases"),
    # Applied AI wording; RAG, agents and model training stay separate skills.
    **dict.fromkeys(("llm", "llms", "llm api", "llm apis", "llm integration", "llm integrations", "openai api",
                     "large language models", "large language model", "llm-based applications"), "llm integration"),
    **dict.fromkeys(("rag", "retrieval augmented generation", "retrieval-augmented generation"), "rag"),
    # Generic language requirements ("any object-oriented language"): a named language is evidence for them.
    **dict.fromkeys(("object-oriented programming", "object oriented programming", "object-oriented language",
                     "object-oriented languages", "object-oriented programming language", "oop language", "oop"),
                    "object-oriented programming"),
    **dict.fromkeys(("any programming language", "general-purpose programming language",
                     "general purpose programming language"), "general-purpose programming language"),
    # Generic fundamentals, matched only as a whole item (never inside "neural networks" or "discrete mathematics").
    **dict.fromkeys(("databases", "database", "database systems", "dbms"), "databases"),
    **dict.fromkeys(("mathematics", "math", "maths", "mathematical background", "mathematical foundations",
                     "mathematical skills", "strong mathematical background", "good mathematical background"),
                    "mathematics"),
    **dict.fromkeys(("networking", "computer networks", "networks", "network fundamentals", "networking fundamentals",
                     "networking basics", "network protocols", "computer networking"), "networking"),
    **dict.fromkeys(("tcp ip", "tcp", "sockets", "socket programming", "network programming",
                     "low-level networking", "low level networking"), "low-level network programming"),
    **dict.fromkeys(("http", "https", "http protocol"), "http"),
}
# Bare words that are matched only as a whole skill item, never inside a longer phrase.
_EXACT_ONLY_SYNONYMS = {"rest", "spring", "restful", "oop", "databases", "database", "database systems", "dbms",
                        "mathematics", "math", "maths", "mathematical background", "mathematical foundations",
                        "mathematical skills", "strong mathematical background", "good mathematical background",
                        "networking", "computer networks", "networks", "network fundamentals",
                        "networking fundamentals", "networking basics", "network protocols", "computer networking",
                        "tcp ip", "tcp", "sockets", "socket programming", "network programming",
                        "low-level networking", "low level networking", "http", "https", "http protocol"}
# One-way implications: specific experience covers the general skill, never the reverse
# (relational database experience is not MySQL expertise; Spring is not Spring Boot).
SKILL_IMPLICATIONS = {
    "spring boot": ("spring",),
    "hibernate": ("jpa",),
    "postgresql": ("sql", "relational databases", "databases"),
    "oracle": ("sql", "relational databases", "databases"),
    "mysql": ("sql", "relational databases", "databases"),
    "mongodb": ("databases",),
    # A verified object-oriented language at the required strength covers "any object-oriented language".
    "java": ("object-oriented programming", "general-purpose programming language"),
    "kotlin": ("object-oriented programming", "general-purpose programming language"),
    # Mathematical foundations from scientific numerical work, at that work's verified level (academic:
    # general or practical requirements, never commercial, years or advanced mathematics).
    "numerical modelling": ("mathematics",),
    "numerical modeling": ("mathematics",),
    "scientific computing": ("mathematics",),
    "rest api": ("http",),
}
# Application-level protocols and distributed service integrations: evidence for a generic networking
# requirement (partial only), never for low-level network programming (sockets, TCP/IP stacks).
APPLICATION_NETWORKING_EVIDENCE = ("rest api", "http", "grpc", "soap", "kafka", "ibm mq", "rabbitmq", "microservices")


def _canonicalize(raw_skill: str, aliases: dict[str, str]) -> str:
    normalized = _normalize_skill_name(raw_skill)
    normalized = aliases.get(normalized, normalized)
    normalized = TECHNOLOGY_SYNONYMS.get(normalized, normalized)
    return aliases.get(normalized, normalized)


def candidate_present_skills(candidate_skills: CandidateSkillsProfile) -> set[str]:
    """Canonical skills the candidate has (strong + practical), with one-way implications.

    Explicitly absent skills are never implied.
    """
    aliases = _build_alias_lookup(candidate_skills)
    present = {_canonicalize(skill, aliases) for skill in [*candidate_skills.strong_skills, *candidate_skills.practical_skills]}
    absent = {_canonicalize(skill, aliases) for skill in candidate_skills.absent_skills}
    for skill in list(present):
        present.update(implied for implied in SKILL_IMPLICATIONS.get(skill, ()) if implied not in absent)
    return present


def _build_skill_vocabulary(
    profile: CandidateSkillsProfile,
    aliases: dict[str, str],
) -> dict[str, str]:
    vocabulary: dict[str, str] = {}
    all_terms = [
        *profile.strong_skills,
        *profile.practical_skills,
        *profile.absent_skills,
        *profile.aliases.keys(),
        *profile.skill_weights.keys(),
    ]
    for alias_terms in profile.aliases.values():
        all_terms.extend(alias_terms)

    for term in all_terms:
        normalized_term = _normalize_skill_name(term)
        if not normalized_term:
            continue
        vocabulary[normalized_term] = _canonicalize(term, aliases)
    # Spelling variants are recognised inside extracted items ("REST APIs", "K8s"), except bare
    # words that would match unrelated phrases ("rest of the system").
    for variant in TECHNOLOGY_SYNONYMS:
        if variant not in _EXACT_ONLY_SYNONYMS:
            vocabulary.setdefault(variant, _canonicalize(variant, aliases))
    return vocabulary


def _is_atomic_skill_candidate(skill: str) -> bool:
    words = skill.split()
    if not words or len(words) > 4:
        return False
    disallowed = {
        "year",
        "years",
        "experience",
        "senior",
        "middle",
        "junior",
        "lead",
        "backend",
        "frontend",
        "development",
        "responsibilities",
        "timezone",
        "relocation",
        "remote",
        "hybrid",
        "onsite",
    }
    return not any(word in disallowed for word in words)


def _extract_atomic_skills(raw_skills: list[str], vocabulary: dict[str, str]) -> list[str]:
    extracted: list[str] = []
    seen: set[str] = set()
    ordered_variants = sorted(vocabulary.keys(), key=len, reverse=True)

    for raw_skill in raw_skills:
        normalized_item = _normalize_skill_name(raw_skill)
        if not normalized_item:
            continue

        matched_in_item: list[str] = []
        for variant in ordered_variants:
            if _contains_skill(normalized_item, variant):
                matched_in_item.append(vocabulary[variant])

        if matched_in_item:
            for skill in matched_in_item:
                if skill and skill not in seen:
                    seen.add(skill)
                    extracted.append(skill)
            continue

        parts = re.split(r",|;|/|\band\b|\bor\b", normalized_item)
        for part in parts:
            candidate = _normalize_skill_name(part)
            if not candidate:
                continue
            canonical = vocabulary.get(candidate, candidate)
            if not _is_atomic_skill_candidate(canonical):
                continue
            if canonical in seen:
                continue
            seen.add(canonical)
            extracted.append(canonical)

    return extracted


def _filter_uncertainties(values: list[str]) -> list[str]:
    allowed_patterns = (
        "неясно",
        "неясн",
        "неясен",
        "не указ",
        "непонят",
        "не определ",
        "требует уточнен",
        "возможно",
        "unclear",
        "uncertain",
        "not clear",
    )
    allowed_topics = (
        "mandatory",
        "обязатель",
        "optional",
        "географ",
        "location",
        "remote",
        "удален",
        "timezone",
        "таймзон",
        "часы",
        "график",
        "working hours",
        "employment",
        "тип занятости",
        "контракт",
        "legal",
        "правов",
        "eligibility",
    )
    banned_topics = (
        "salary",
        "зарплат",
        "benefit",
        "льгот",
        "responsibilit",
        "обязанност",
        "senior",
        "junior",
        "middle",
        "experience",
        "опыт",
        "architecture",
        "архитектур",
        "code review",
        "ревью",
        "collaboration",
        "взаимодейств",
        "high-load",
        "high load",
        "высоконагруж",
    )
    cleaned = _clean_text_list(values)
    filtered: list[str] = []
    for item in cleaned:
        if any(topic in item for topic in banned_topics):
            continue
        if any(pattern in item for pattern in allowed_patterns) and any(
            topic in item for topic in allowed_topics
        ):
            filtered.append(item)
    return filtered


def _weight_for_skill(
    skill: str,
    skill_weights: dict[str, int],
) -> int:
    return max(skill_weights.get(skill, DEFAULT_SKILL_WEIGHT), DEFAULT_SKILL_WEIGHT)


def _decision_rank(decision: Decision) -> int:
    if decision == Decision.IGNORE:
        return 0
    if decision == Decision.POTENTIAL_MATCH:
        return 1
    return 2


def _apply_cap(decision: Decision, cap: Decision) -> Decision:
    return cap if _decision_rank(decision) > _decision_rank(cap) else decision


def _contains_phrase(text: str, phrase: str) -> bool:
    if not phrase:
        return False
    pattern = rf"(?<![a-z0-9+]){re.escape(phrase)}(?![a-z0-9+])"
    return re.search(pattern, text) is not None


def _contains_any(text: str, tokens: tuple[str, ...]) -> bool:
    return any(_contains_phrase(text, token) for token in tokens)


def _has_application_backend_evidence(*parts: str) -> bool:
    combined = _normalize_text(" ".join(part for part in parts if part))
    if not combined:
        return False
    return any(_contains_phrase(combined, term) for term in APPLICATION_BACKEND_EVIDENCE_TERMS)


def _split_into_clauses(text: str) -> list[str]:
    return [clause.strip() for clause in re.split(r"[.;\n]", text) if clause.strip()]


def _mobile_scoped_jvm_terms(extraction: VacancyExtraction) -> frozenset[str]:
    """JVM terms that prose ties specifically to a mobile/Android/iOS team.

    An extractor can place a JVM term into mandatory/optional skills (a bare
    token with no context of its own) even when the same vacancy's prose
    explains that term is owned by a separate mobile team. That prose is the
    only place such scoping can show up, so it must also discount the
    structured skill entry for that same term, not just the prose mention.
    """
    scoped: set[str] = set()
    prose_clauses = [*_split_into_clauses(extraction.short_summary), *extraction.responsibilities]
    for clause in prose_clauses:
        normalized_clause = _normalize_text(clause)
        if not normalized_clause or not _contains_any(normalized_clause, MOBILE_CONTEXT_TERMS):
            continue
        for term in JVM_EVIDENCE_TERMS:
            if _contains_any(normalized_clause, (term,)):
                scoped.add(term)
    return frozenset(scoped)


def _has_backend_jvm_evidence(*, vacancy_title: str | None, extraction: VacancyExtraction) -> bool:
    """True JVM evidence tied to the actual backend stack.

    A JVM term (java/kotlin/...) declared in the title, role type, or as its
    own mandatory/optional skill entry is trusted -- those are explicit,
    structured signals -- unless prose elsewhere in the same vacancy scopes
    that specific term to an unrelated mobile/Android/iOS team (see
    `_mobile_scoped_jvm_terms`); otherwise a vacancy whose backend stack is
    explicitly Go/Ruby/Python could be rescued by an incidental "mobile team
    uses Kotlin" line, whether that line lands in prose or gets mirrored into
    a skill entry. A JVM term that only appears in free-text prose counts
    only when that same clause does not also scope it to mobile.
    """
    mobile_scoped_terms = _mobile_scoped_jvm_terms(extraction)
    trusted_jvm_terms = tuple(term for term in JVM_EVIDENCE_TERMS if term not in mobile_scoped_terms)

    atomic_segments = [
        vacancy_title or "",
        extraction.role_type,
        *extraction.mandatory_skills,
        *extraction.optional_skills,
    ]
    for segment in atomic_segments:
        if _contains_any(_normalize_text(segment), trusted_jvm_terms):
            return True

    prose_clauses = [*_split_into_clauses(extraction.short_summary), *extraction.responsibilities]
    for clause in prose_clauses:
        normalized_clause = _normalize_text(clause)
        if not normalized_clause:
            continue
        if _contains_any(normalized_clause, JVM_EVIDENCE_TERMS) and not _contains_any(
            normalized_clause, MOBILE_CONTEXT_TERMS
        ):
            return True
    return False


def _apply_specialized_domain_cap(
    *,
    decision: Decision,
    vacancy_title: str | None,
    extraction: VacancyExtraction,
) -> Decision:
    title_text = normalize_title(vacancy_title or "")
    domain_hits = domain_mismatch_title_hits(title_text)
    if not domain_hits:
        return decision
    if genuine_backend_title_hits(title_text):
        return decision
    if _has_application_backend_evidence(
        extraction.role_type,
        extraction.short_summary,
        " ".join(extraction.responsibilities),
    ):
        return decision
    return _apply_cap(decision, Decision.POTENTIAL_MATCH)


def sanitize_extraction(
    extraction: VacancyExtraction,
    candidate_skills: CandidateSkillsProfile,
) -> VacancyExtraction:
    aliases = _build_alias_lookup(candidate_skills)
    vocabulary = _build_skill_vocabulary(candidate_skills, aliases)
    minimum_experience_years = extraction.minimum_experience_years
    if minimum_experience_years is not None and minimum_experience_years < 0:
        minimum_experience_years = None

    return VacancyExtraction(
        mandatory_skills=_extract_atomic_skills(extraction.mandatory_skills, vocabulary),
        optional_skills=_extract_atomic_skills(extraction.optional_skills, vocabulary),
        mandatory_skill_alternatives=[_extract_atomic_skills(group, vocabulary) for group in extraction.mandatory_skill_alternatives],
        optional_skill_alternatives=[_extract_atomic_skills(group, vocabulary) for group in extraction.optional_skill_alternatives],
        minimum_experience_years=minimum_experience_years,
        seniority=_normalize_text(extraction.seniority) if extraction.seniority else None,
        responsibilities=_clean_text_list(extraction.responsibilities),
        employment_conditions=_clean_text_list(extraction.employment_conditions),
        location_restrictions=_clean_text_list(extraction.location_restrictions),
        uncertainties=_filter_uncertainties(extraction.uncertainties),
        role_type=extraction.role_type,
        short_summary=extraction.short_summary,
    )


@dataclass(frozen=True)
class DeterministicMatchResult:
    decision: Decision
    matched_mandatory: list[str]
    matched_optional: list[str]
    missing_mandatory: list[str]
    optional_missing: list[str]
    mandatory_missing_weights: dict[str, int]
    optional_missing_weights: dict[str, int]
    employment_conditions: list[str]
    location_restrictions: list[str]
    uncertainties: list[str]
    role_type: str
    short_summary: str
    match_percentage: float | None
    matched_score: float
    total_possible_score: float
    experience_gap_years: int | None = None
    required_experience_years: int | None = None
    candidate_experience_years: int | None = None
    experience_gap_capped: bool = False
    technical_blockers: list[str] = field(default_factory=list)
    technical_review_points: list[str] = field(default_factory=list)
    partial_mandatory: list[str] = field(default_factory=list)  # limited / proof-of-concept experience


_DEFAULT_EXPERIENCE = object()


def compare_requirements(
    extraction: VacancyExtraction,
    candidate_skills: CandidateSkillsProfile,
    vacancy_title: str | None = None,
    vacancy_text: str = "",
    experience=_DEFAULT_EXPERIENCE,
    research: bool = False,
) -> DeterministicMatchResult:
    """``experience``: verified levels (app.candidate_experience); loaded from the private facts by default,
    None keeps the skills-profile-only behaviour.

    ``research``: a research/scientific software vacancy (app.research_roles). Java/JVM evidence is not
    required and the Java core-skill cap does not apply; every verified-level rule still does (academic or
    personal-project experience never satisfies commercial, years or advanced requirements, and unverified
    mandatory languages or specialisations stay gaps or blockers)."""
    if experience is _DEFAULT_EXPERIENCE:
        from app.candidate_experience import load_candidate_experience
        experience = load_candidate_experience()
    requirement_text = vacancy_text or "\n".join(extraction.mandatory_skills)
    extraction = sanitize_extraction(extraction=extraction, candidate_skills=candidate_skills)
    aliases = _build_alias_lookup(candidate_skills)
    canonical_weights = {
        _canonicalize(skill, aliases): max(int(weight), DEFAULT_SKILL_WEIGHT)
        for skill, weight in candidate_skills.skill_weights.items()
    }
    core_skills = [_canonicalize(skill, aliases) for skill in candidate_skills.core_skills]

    # One-way foundation only (see SKILL_IMPLICATIONS): known relational DB experience covers
    # basic SQL, not every dialect. Explicit candidate absence wins; the profile is never rewritten.
    present_skills = candidate_present_skills(candidate_skills)
    absent = {_canonicalize(skill, aliases) for skill in candidate_skills.absent_skills}
    candidate_years = (int(experience.total_years) if experience is not None and experience.total_years is not None
                       else candidate_skills.experience_years)

    def verified(skill: str) -> str | None:
        """Outcome of the verified experience level for this requirement ("yes"/"partial"/"no"/None)."""
        if experience is None:
            return None
        canonical = lambda n: _canonicalize(n, aliases)  # noqa: E731
        first, strength, _ = experience.assess(skill, requirement_text, canonicalize=canonical)
        outcomes = [first]
        # One-way implications also hold for verified levels (Hibernate => JPA, Spring Boot => Spring); the
        # strength is the one the vacancy states for the required skill.
        for specific, implied in SKILL_IMPLICATIONS.items():
            if skill in implied and skill not in absent:
                outcomes.append(experience.assess(specific, requirement_text, canonicalize=canonical,
                                                  strength=strength)[0])
        ranked = [o for o in outcomes if o is not None]
        return max(ranked, key={"no": 0, "partial": 1, "yes": 2}.get) if ranked else None

    def years_unverified(skill: str) -> bool:
        """A years-based requirement for a specific technology is not proven by total experience.

        Only the profile's core skills (the commercial career itself) count for it, and only up to the
        verified total; otherwise the requirement is partial (unverified), never claimed.
        """
        from app.candidate_experience import required_years, requirement_strength
        if requirement_strength(skill, requirement_text) != "years":
            return False
        need = required_years(skill, requirement_text)
        return not (skill in core_skills and need is not None and candidate_years is not None and need <= candidate_years)

    # Verified practical languages also satisfy an alternative group ("Go or Python").
    verified_languages = {lang for lang in LANGUAGES if verified(lang) == "yes"}
    if "golang" in verified_languages:
        verified_languages.add("go")
    extraction = resolve_requirement_logic(extraction, present_skills | verified_languages, requirement_text)
    # Explicitly language-agnostic vacancies: the generic language requirement is a requirement even when the
    # extraction lost it; an employer's own language without a prior-experience requirement is not a gap; and
    # technologies the employer only says it uses are not requirements of the candidate.
    agnostic_skill = language_agnostic_requirement(vacancy_text)
    if agnostic_skill is not None:
        own_languages = proprietary_languages(vacancy_text)
        mandatory = [m for m in extraction.mandatory_skills if _canonicalize(m, aliases) not in own_languages]
        optional = [o for o in extraction.optional_skills if _canonicalize(o, aliases) not in own_languages]
        internal = [m for m in mandatory if _canonicalize(m, aliases) not in {agnostic_skill, *JVM_EVIDENCE_TERMS}
                    and internal_only(_canonicalize(m, aliases), vacancy_text)]
        mandatory = [m for m in mandatory if m not in internal]
        if agnostic_skill not in {_canonicalize(m, aliases) for m in mandatory}:
            mandatory.append(agnostic_skill)
        extraction = extraction.model_copy(update={"mandatory_skills": mandatory,
                                                    "optional_skills": [*optional, *internal]})
    technical_blockers, technical_review_points = technical_scope(
        title=vacancy_title or "", role_type=extraction.role_type, text=vacancy_text or " ".join(extraction.responsibilities),
        mandatory=extraction.mandatory_skills, present=present_skills, experience=experience,
    )

    partial_mandatory: list[str] = []

    matched_mandatory: list[str] = []
    matched_optional: list[str] = []
    missing_mandatory: list[str] = []
    optional_missing: list[str] = []
    mandatory_missing_weights: dict[str, int] = {}
    optional_missing_weights: dict[str, int] = {}
    seen_mandatory: set[str] = set()
    seen_optional: set[str] = set()

    total_possible_score = 0.0
    matched_score = 0.0

    for skill in extraction.mandatory_skills:
        canonical_skill = _canonicalize(skill, aliases)
        if not canonical_skill or canonical_skill in seen_mandatory:
            continue
        seen_mandatory.add(canonical_skill)
        weight = _weight_for_skill(canonical_skill, canonical_weights)
        total_possible_score += weight
        outcome = "yes" if canonical_skill in present_skills else verified(canonical_skill)
        if outcome == "yes" and years_unverified(canonical_skill):
            outcome = "partial"
        if canonical_skill == "networking" and outcome not in {"yes", "partial"} and any(
                term in present_skills or verified(term) == "yes" for term in APPLICATION_NETWORKING_EVIDENCE):
            outcome = "partial"  # application-level protocols and integrations, not low-level networking
        if outcome == "yes":
            matched_mandatory.append(canonical_skill)
            matched_score += weight
        elif outcome == "partial":  # limited / proof of concept: partial, never absence
            partial_mandatory.append(canonical_skill)
            matched_score += weight * 0.5
        else:
            missing_mandatory.append(canonical_skill)
            mandatory_missing_weights[canonical_skill] = weight

    for skill in extraction.optional_skills:
        canonical_skill = _canonicalize(skill, aliases)
        if not canonical_skill or canonical_skill in seen_optional:
            continue
        seen_optional.add(canonical_skill)
        weight = _weight_for_skill(canonical_skill, canonical_weights)
        contribution = weight * OPTIONAL_WEIGHT_MULTIPLIER
        total_possible_score += contribution
        outcome = "yes" if canonical_skill in present_skills else verified(canonical_skill)
        if outcome in {"yes", "partial"}:
            matched_optional.append(canonical_skill)
            matched_score += contribution * (1 if outcome == "yes" else 0.5)
        else:
            optional_missing.append(canonical_skill)
            optional_missing_weights[canonical_skill] = weight

    match_percentage: float | None
    if total_possible_score <= 0:
        match_percentage = None
        decision = Decision.POTENTIAL_MATCH
    else:
        match_percentage = round((matched_score / total_possible_score) * 100, 1)
        if match_percentage >= 85:
            decision = Decision.STRONG_MATCH
        elif match_percentage >= 65:
            decision = Decision.POTENTIAL_MATCH
        else:
            decision = Decision.IGNORE

    matched_all = set(matched_mandatory) | set(matched_optional)
    role_text = _normalize_text(extraction.role_type)
    skills_text = _normalize_text(" ".join([*extraction.mandatory_skills, *extraction.optional_skills]))
    summary_text = _normalize_text(extraction.short_summary)
    title_text = _normalize_text(vacancy_title or "")
    evidence_text = f"{title_text} {role_text} {skills_text} {summary_text}"
    has_jvm_evidence = _has_backend_jvm_evidence(vacancy_title=vacancy_title, extraction=extraction)
    has_conflicting_stack = _contains_any(evidence_text, NON_JVM_BACKEND_STACK_TERMS)
    has_backend_signal = _contains_any(evidence_text, BACKEND_SIGNAL_TERMS)

    # An explicitly language-agnostic requirement met by a verified language needs no Java in the vacancy.
    language_agnostic = (agnostic_skill is not None and agnostic_skill in matched_mandatory
                         and not technical_blockers)
    # Strong requires explicit positive JVM evidence (not for research software roles).
    if decision == Decision.STRONG_MATCH and not has_jvm_evidence and not research and not language_agnostic:
        decision = Decision.POTENTIAL_MATCH
    # Missing Java/JVM evidence is uncertainty, not rejection.
    if (decision == Decision.IGNORE and not has_conflicting_stack and has_backend_signal and has_jvm_evidence
            and bool(matched_all.intersection({"java", "kotlin", "spring boot", "jvm"}))
            and len(extraction.mandatory_skills) < 3 and not technical_blockers):
        decision = Decision.POTENTIAL_MATCH

    if "spring boot" in seen_mandatory and "spring boot" not in matched_all:
        decision = _apply_cap(decision, Decision.POTENTIAL_MATCH)
    # A met language-agnostic requirement is met through a verified core language (Java/Kotlin).
    if core_skills and not research and not language_agnostic:
        missing_core = [skill for skill in core_skills if skill in seen_mandatory and skill not in matched_all]
        if len(missing_core) == len([skill for skill in core_skills if skill in seen_mandatory]):
            decision = _apply_cap(decision, Decision.POTENTIAL_MATCH)

    decision = _apply_specialized_domain_cap(
        decision=decision,
        vacancy_title=vacancy_title,
        extraction=extraction,
    )

    conditions_text = " ".join([*extraction.employment_conditions, *extraction.uncertainties])
    location_text = " ".join(extraction.location_restrictions)
    all_constraint_text = _normalize_text(f"{conditions_text} {location_text}")

    if _contains_phrase(role_text, "frontend") and not _contains_phrase(role_text, "backend"):
        decision = Decision.IGNORE
    python_first = _contains_phrase(role_text, "python") or _contains_any(
        _normalize_text(" ".join(extraction.mandatory_skills)),
        ("python",),
    )
    meaningful_jvm = any(skill in (set(extraction.mandatory_skills) | set(extraction.optional_skills)) for skill in ("java", "kotlin", "spring boot", "jvm"))
    # A non-JVM stack is a mismatch unless verified experience meets the requirement at the strength the
    # vacancy asks for (e.g. practical Python from working projects for "experience with Python", never for
    # "5+ years of commercial Python"). Such roles are capped at POTENTIAL: never a strong JVM match.
    # Only genuine requirements count: title, role and mandatory skills after example/alternative parsing,
    # never optional skills, example lists or the model's summary.
    required_text = f"{title_text} {role_text} {_normalize_text(' '.join(extraction.mandatory_skills))}"
    conflicting = [term for term in NON_JVM_BACKEND_STACK_TERMS if _contains_phrase(required_text, term)]
    unsupported = [t for t in conflicting if verified("golang" if t == "go" else t) != "yes"]
    # Applied AI roles: an unverified Python web framework is an ordinary scored gap (it stays in
    # missing_mandatory and is never claimed) when Python itself is verified at the strength the vacancy
    # requires. Commercial or multi-year Python requirements fail that check and stay blockers.
    if (unsupported and set(unsupported) <= PYTHON_WEB_FRAMEWORKS and verified("python") == "yes"
            and not technical_blockers and is_applied_ai_role(title_text, role_text, summary_text)):
        unsupported = []
    stack_supported = not unsupported
    if python_first and not meaningful_jvm:
        if not (verified("python") == "yes" and stack_supported):
            decision = Decision.IGNORE
        elif not research:  # research roles keep the score-based decision when Python is verified at that strength
            decision = _apply_cap(decision, Decision.POTENTIAL_MATCH)
    if has_conflicting_stack and not has_jvm_evidence:
        if conflicting and not stack_supported:
            decision = Decision.IGNORE
        elif not research and not (language_agnostic and not conflicting):
            # stack terms only optional/examples, or all verified at the required strength; in a language-agnostic
            # vacancy, preferred or internally used stacks are not requirements and do not cap
            decision = _apply_cap(decision, Decision.POTENTIAL_MATCH)
    if any(token in all_constraint_text for token in ("unpaid", "equity-only", "equity only", "без оплаты", "без зарплаты")):
        decision = Decision.IGNORE
    if any(token in role_text for token in ("cto", "technical co-founder", "tech co-founder", "co-founder")) and any(
        token in all_constraint_text for token in ("without salary", "без зарплаты", "equity", "unpaid")
    ):
        decision = Decision.IGNORE
    if any(token in all_constraint_text for token in ("incompatible location", "несовместим")):
        decision = Decision.IGNORE
    if any(token in role_text for token in ("model evaluation", "model training", "ai evaluator")) and "backend" not in role_text:
        decision = Decision.IGNORE

    experience_gap_years: int | None = None
    required_experience_years = extraction.minimum_experience_years
    candidate_experience_years = candidate_years  # verified employment periods when available
    experience_gap_capped = False
    if required_experience_years is not None and candidate_experience_years is not None:
        experience_gap_years = required_experience_years - candidate_experience_years
        if experience_gap_years >= 1:
            previous_decision = decision
            decision = _apply_cap(decision, Decision.POTENTIAL_MATCH)
            experience_gap_capped = previous_decision != decision or experience_gap_years >= 2

    remote_geo_unclear = any(
        marker in " ".join(extraction.uncertainties)
        for marker in ("remote geography", "география удаленной", "страна удаленной", "удаленной работы")
    )
    timezone_conflict = any(
        marker in all_constraint_text
        for marker in (
            "timezone conflict",
            "конфликт таймзон",
            "time zone conflict",
            "часы пересечения",
            "таймзоне",
            "timezone overlap",
        )
    )
    if remote_geo_unclear or timezone_conflict:
        decision = _apply_cap(decision, Decision.POTENTIAL_MATCH)
    if any(marker in all_constraint_text for marker in ("incompatible country", "страна не подходит", "country restriction incompatible")):
        decision = Decision.IGNORE

    if technical_blockers:
        decision = Decision.IGNORE
    elif technical_review_points:
        decision = _apply_cap(decision, Decision.POTENTIAL_MATCH)

    return DeterministicMatchResult(
        technical_blockers=technical_blockers,
        technical_review_points=technical_review_points,
        decision=decision,
        matched_mandatory=matched_mandatory,
        matched_optional=matched_optional,
        missing_mandatory=missing_mandatory,
        partial_mandatory=partial_mandatory,
        optional_missing=optional_missing,
        mandatory_missing_weights=mandatory_missing_weights,
        optional_missing_weights=optional_missing_weights,
        employment_conditions=list(extraction.employment_conditions),
        location_restrictions=list(extraction.location_restrictions),
        uncertainties=list(extraction.uncertainties),
        role_type=extraction.role_type,
        short_summary=extraction.short_summary,
        match_percentage=match_percentage,
        matched_score=round(matched_score, 3),
        total_possible_score=round(total_possible_score, 3),
        experience_gap_years=experience_gap_years,
        required_experience_years=required_experience_years,
        candidate_experience_years=candidate_experience_years,
        experience_gap_capped=experience_gap_capped,
    )
