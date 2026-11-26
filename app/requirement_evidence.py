"""Preserve explicit requirement logic and core role scope; no overall score threshold."""
import re

from app.models import VacancyExtraction

LANGUAGES = {
    "java": r"\bjava\b", "kotlin": r"\bkotlin\b", "golang": r"\bgolang\b",
    "python": r"\bpython\b", "c++": r"(?<!\w)c\+\+(?!\w)", "c#": r"(?<!\w)c#(?!\w)",
    "rust": r"\brust\b", "scala": r"\bscala\b", "php": r"\bphp\b", "ruby": r"\bruby\b",
    "typescript": r"\btypescript\b", "javascript": r"\bjavascript\b",
}


def language_hits(text: str) -> list[str]:
    hits = [skill for skill, pattern in LANGUAGES.items() if re.search(pattern, text, re.I)]
    # A lowercase English verb ("excellence go hand in hand") is not Go.
    if "golang" not in hits and (text.strip().lower() == "go" or re.search(r"\bGo\b", text)):
        hits.append("golang")
    return hits


def language_clauses(text: str):
    """High-confidence clauses, not an inference from every stack mention."""
    preferred_section = False
    # A semicolon introducing a language list belongs to its OR qualifier.
    text = re.sub(r"(languages?|языков?)\s*;\s*", r"\1: ", text, flags=re.I)
    for raw in re.split(r"\n+|;\s*|(?<=[.!?])\s+(?=[A-ZА-Я])", text):
        line = raw.strip()
        if re.match(r"(?:preferred qualifications|nice[- ]to[- ]have|bonus|желательно|будет плюсом)\s*[:—-]?", line, re.I):
            preferred_section = True
        elif re.match(r"(?:requirements|(?:(?:minimum|required|basic) )?qualifications|what (?:you|we)|who you|must[- ]have|требования|обязательн\w*|обязанности|responsibilities|benefits)\b", line, re.I):
            preferred_section = False
        # Do not turn a separate alternative frontend track into backend must-haves.
        line = re.split(r",?\s+and/or (?:modern )?frontend", line, flags=re.I)[0]
        hits = language_hits(line)
        if not hits or line.casefold().startswith(("title:", "company:", "source url:")):
            continue
        preferred = preferred_section or bool(re.search(r"\bpreferred\b|nice[- ]to[- ]have|\b(?:is|are) (?:a )?(?:plus|bonus)\b|желательн|будет плюсом", line, re.I))
        alternative = len(hits) > 1 and bool(re.search(
            r"\bone (?:or more )?of\b|one or more.{0,100}languages?|\beither\b|\bsuch as\b|\blanguages? like\b|одн\w* из|"
            r"(?:java|kotlin|golang|go|python|c\+\+|rust)\s+(?:or|или)\s+", line, re.I))
        required = bool(re.search(r"experience|proficien|must|required|hands[- ]on|знани|опыт|обязател|требуется", line, re.I))
        yield line, hits, preferred, alternative, required


def resolve_requirement_logic(extraction: VacancyExtraction, present: set[str], text: str = "") -> VacancyExtraction:
    mandatory = list(extraction.mandatory_skills)
    optional = list(extraction.optional_skills)
    groups = [list(group) for group in extraction.mandatory_skill_alternatives if len(group) >= 2]
    preferred_groups = [list(group) for group in extraction.optional_skill_alternatives if len(group) >= 2]
    independently_required, explicitly_preferred = set(), set()
    for _, hits, preferred, alternative, required in language_clauses(text):
        if alternative:
            (preferred_groups if preferred else groups).append(hits)
        elif required and not preferred:
            independently_required.update(hits)
        elif preferred:
            explicitly_preferred.update(hits)
    for skill in explicitly_preferred - independently_required:
        matching = [s for s in mandatory if language_hits(s) == [skill]]
        mandatory = [s for s in mandatory if s not in matching]
        optional.extend(matching)
    mandatory.extend(sorted(independently_required))
    seen = set()
    for items, preferred in [(g, False) for g in groups] + [(g, True) for g in preferred_groups]:
        group = list(dict.fromkeys(s.strip().lower() for s in items if isinstance(s, str) and s.strip()))
        marker = (tuple(sorted(group)), preferred)
        if len(group) < 2 or marker in seen:
            continue
        seen.add(marker)
        # Match one accepted member, never demand every language/framework.
        chosen = next((s if s in present else "go" for s in group if s in present or (s == "golang" and "go" in present)), group[0])
        removable = set(group) - independently_required
        if "golang" in removable:
            removable.add("go")
        mandatory = [s for s in mandatory if s.lower() not in removable]
        optional = [s for s in optional if s.lower() not in removable]
        (optional if preferred else mandatory).append(chosen)
    return extraction.model_copy(update={"mandatory_skills": list(dict.fromkeys(mandatory)),
                                          "optional_skills": [s for s in dict.fromkeys(optional) if s not in mandatory]})


def technical_scope(*, title: str, text: str, mandatory: list[str], present: set[str], role_type: str = "") -> tuple[list[str], list[str]]:
    blockers, review = [], []
    primary = {language for skill in mandatory for language in language_hits(skill)}
    for skill in sorted(primary):
        if skill not in present and not (skill == "golang" and "go" in present):
            blockers.append(f"Mandatory implementation language is not evidenced: {skill}")
    role = title + " " + role_type
    security = re.search(r"security operations|cloud security|cybersecurity|security (?:software )?engineer", role, re.I)
    requirements = " ".join(mandatory) + " " + text
    if security and re.search(r"aws security architecture|infrastructure.as.code|terraform|cloud governance", requirements, re.I):
        if not present.intersection({"aws security architecture", "security engineering", "cloud security"}):
            blockers.append("Core security/cloud infrastructure specialization is not evidenced")
    if re.search(r"(?:machine learning|ml) engineer|model training", role, re.I):
        if not present.intersection({"machine learning", "model training", "production ml"}):
            blockers.append("Core production ML/model engineering specialization is not evidenced")
    cft_core = (bool(re.search(r"со знанием платформы цфт|knowledge of (?:the )?cft platform", title, re.I))
                or any(s.lower() in {"цфт", "platform cft", "cft platform"} for s in mandatory))
    if cft_core and not present.intersection({"цфт", "cft", "platform cft", "cft platform"}):
        blockers.append("Mandatory CFT banking-platform specialization is not evidenced")
    compact = " ".join(text.split())
    if (re.search(r"implement\w* features.{0,100}(?:distributed messaging systems|message brokers)|broker internals", compact, re.I)
            and not present.intersection({"kafka internals", "message broker development", "distributed messaging infrastructure development"})):
        review.append("Messaging infrastructure feature development is unverified; Kafka application usage is not equivalent")
    return blockers, review


def cached_scope(*, title: str, text: str, present: set[str]) -> tuple[list[str], list[str], set[str]]:
    """Legacy cached scores cannot be exactly recalculated without extraction."""
    mandatory = []
    accepted_alternatives = set()
    for _, hits, preferred, alternative, required in language_clauses(text):
        if preferred:
            continue
        if alternative:
            matched = [s for s in hits if s in present or (s == "golang" and "go" in present)]
            if matched:
                accepted_alternatives.update(set(hits) - set(matched))
            elif required:
                mandatory.extend(hits[:1])
        elif required:
            mandatory.extend(hits)
    # A separately required language is not erased by a different OR clause.
    accepted_alternatives.difference_update(mandatory)
    blockers, review = technical_scope(title=title, text=text, mandatory=mandatory, present=present)
    return blockers, review, accepted_alternatives


def ordinary_benefit(text: str) -> bool:
    if re.search(r"sponsor|visa|relocat|work authori|unpaid|equity.only|\bonly\b|restrict|eligib|\bmust\b|"
                 r"\bwithout\b|только|обязател|огранич|без зарплаты|визов", text, re.I):
        return False
    return bool(re.search(r"full[- ]time|полна[яую] занятость|полный рабочий день|постоянная занятость|healthcare|medical benefits|"
                          r"медицинск\w*.*(?:льгот|страх)|социальн\w* льгот|дмс|paid (?:parental )?leave|401\(?k", text, re.I))
