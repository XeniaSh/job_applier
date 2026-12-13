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


# Optional/preferred markers. Their scope is the marked segment only, never the whole line:
# "Java required, Kotlin is a plus" keeps Java mandatory.
_OPTIONAL_HEADER = re.compile(
    r"^[\s\-\u2022\u00b7*]*\(?\s*(?:preferred(?: qualifications| skills)?|nice[- ]to[- ]haves?|good[- ]to[- ]have|bonus(?: points)?|"
    r"desirable(?: skills)?|optional|pluses|advantageous|желательно|будет плюсом|плюсом будет|будет преимуществом|"
    r"приветствуется)\s*\)?\s*[:\u2014\-)]?", re.I)
_OPTIONAL_FORWARD = re.compile(
    r"\b(?:ideally|preferably|optionally|bonus points? (?:for|if)|nice to have|good to have)\b|желательно|в идеале|"
    r"плюсом будет|будет плюсом,? если", re.I)
_OPTIONAL_TRAILING = re.compile(
    r"\b(?:is|are|would be|will be|considered)\s+(?:a\s+|an\s+)?(?:big\s+|huge\s+|strong\s+)?"
    r"(?:plus|bonus|advantage|advantageous|beneficial|desirable|nice[- ]to[- ]have|preferred|highly regarded|welcome)\b|"
    r"\b(?:a plus|preferred|desirable|advantageous|nice[- ]to[- ]have|highly regarded)\b(?=[\s.,;!)]*$)|"
    r"будет (?:плюсом|преимуществом)|приветствуется|является преимуществом", re.I)
# Words that make the text before a trailing marker its own (required) segment.
_REQUIRED_WORDS = re.compile(r"\b(?:required|requires|must|mandatory|essential|strong|solid|proficien\w*|expert\w*|deep)\b|"
                             r"обязательн\w*|требуется", re.I)
_ALTERNATIVE_CUE = re.compile(
    r"\bone (?:or more )?of\b|one or more.{0,100}languages?|\beither\b|\bsuch as\b|\bat least one\b|"
    r"\b(?:languages?|technologies|tools|stacks?|frameworks?)\s+(?:like|including)\b|\be\.g\.|\bfor example\b|одн\w* из|"
    r"(?:java|kotlin|golang|go|python|c\+\+|rust|scala|typescript|ruby|php|c#)\s+(?:or|или)\s+", re.I)
# Open lists accept any comparable language ("Python, TypeScript or similar languages").
_OPEN_ALTERNATIVE = re.compile(r"\bor (?:a )?(?:similar|equivalent|comparable|another|other)\b|или аналог\w*|или подобн\w*", re.I)
# A single language given only as an example ("technologies like Python, AWS") is not a must-have.
_ILLUSTRATIVE_CUE = re.compile(r"\b(?:like|such as|e\.g\.|for example|including)\b", re.I)


def _language_position(text: str, skill: str) -> int:
    match = re.search(LANGUAGES[skill], text, re.I)
    if match is None and skill == "golang":
        match = re.search(r"\bGo\b", text)
    return match.start() if match else 0


def _optional_segments(line: str) -> list[tuple[str, bool]]:
    """Split a clause into (segment, optional) parts so a marker only covers what it marks."""
    if _OPTIONAL_HEADER.match(line):
        return [(line, True)]
    forward = _OPTIONAL_FORWARD.search(line)
    if forward:
        return [(line[:forward.start()], False), (line[forward.start():], True)]
    trailing = _OPTIONAL_TRAILING.search(line)
    if trailing:
        before = line[:trailing.start()]
        required = list(_REQUIRED_WORDS.finditer(before))
        if required:
            comma = before.find(",", required[-1].end())
            if comma != -1:
                return [(before[:comma], False), (line[comma + 1:], True)]
        return [(line, True)]
    return [(line, False)]


def language_clauses(text: str):
    """High-confidence clauses, not an inference from every stack mention.

    Yields (segment, languages, preferred, alternative, required). Optional markers
    apply to their own segment; open lists ("or similar") and single-language
    examples ("technologies like Python, AWS") are reported as preferred, so they
    never become independent must-haves. Strict alternatives stay alternatives.
    """
    preferred_section = False
    # A semicolon introducing a language list belongs to its OR qualifier.
    text = re.sub(r"(languages?|языков?)\s*;\s*", r"\1: ", text, flags=re.I)
    # Abbreviations ("e.g. Java", "i.e. Kotlin") do not end a sentence: the example cue stays in the clause.
    # A bullet after sentence punctuation or a colon starts a new item when the list was flattened to one line
    # ("Что ожидаем: - От 3 лет ... Python. - ... или аналогичных платформ"): one item's open alternative never
    # makes the whole list optional.
    for raw in re.split(r"\n+|;\s*|(?<![eE]\.[gG]\.)(?<![iI]\.[eE]\.)(?<=[.!?])\s+(?=[A-ZА-Я])|(?<=[.!?:])\s+[-–•]\s+", text):
        line = raw.strip()
        header = _OPTIONAL_HEADER.match(line)
        if header and len(line[header.end():].split()) <= 1:
            preferred_section = True  # a heading alone: the following lines are optional
            continue
        if re.match(r"(?:requirements|(?:(?:minimum|required|basic) )?qualifications|what (?:you|we)|who you|must[- ]have|требования|обязательн\w*|обязанности|responsibilities|benefits)\b", line, re.I):
            preferred_section = False
        # Do not turn a separate alternative frontend track into backend must-haves.
        line = re.split(r",?\s+and/or (?:modern )?frontend", line, flags=re.I)[0]
        if not language_hits(line) or line.casefold().startswith(("title:", "company:", "source url:")):
            continue
        required = bool(re.search(r"experience|proficien|must|required|hands[- ]on|strong|commercial|"
                                  r"\b\d{1,2}\s*\+?\s*(?:years?|yrs?)\b|знани|опыт|обязател|требуется|\bлет\b", line, re.I))
        for segment, optional in _optional_segments(line):
            hits = language_hits(segment)
            if not hits:
                continue
            open_list = bool(_OPEN_ALTERNATIVE.search(segment))
            alternative = len(hits) > 1 and (open_list or bool(_ALTERNATIVE_CUE.search(segment)))
            example_only = len(hits) == 1 and bool(_ILLUSTRATIVE_CUE.search(segment[:_language_position(segment, hits[0])]))
            preferred = preferred_section or optional or open_list or example_only
            yield segment, hits, preferred, alternative, required


# Explicitly language-agnostic requirements ("commercial experience in any object-oriented language",
# "язык программирования не важен"). Named alternatives ("Java or Python") are not language-agnostic.
_LANGUAGE_AGNOSTIC = re.compile(
    r"любо\w*\s+(?:(?:объектно[- ]ориентированн\w*|ооп|oop|современн\w*|универсальн\w*)[- ]?\s*)?язык\w*|"
    r"(?:язык\w*(?:\s+программирования)?|стек\w*)\s+(?:не\s+(?:важен|важно|принципиален|имеет значения)|любо\w*)|"
    r"\bany\s+(?:(?:modern|mainstream|general[- ]purpose|object[- ]oriented|oop)\s+)*(?:programming\s+)?languages?\b|"
    r"\blanguage[- ]agnostic\b|\bregardless of (?:the )?(?:programming )?language\b", re.I)
_OOP_AGNOSTIC = re.compile(r"объектно[- ]ориентированн\w*|\bооп\b|\boop\b|object[- ]oriented", re.I)
# A bare "any language" / "любом языке" counts only in a programming context ("коммерческой разработки на любом
# языке"), never for natural languages ("fluent in any language").
_PROGRAMMING_QUALIFIER = re.compile(r"программ|programming|ориентир|oriented|ооп|oop|современн|универсальн|modern|"
                                    r"mainstream|general[- ]purpose|agnostic|regardless|стек", re.I)
_PROGRAMMING_CONTEXT = re.compile(r"разработ|программ|develop|program|coding|software|engineer", re.I)


def language_agnostic_requirement(text: str) -> str | None:
    """The generic language requirement a vacancy states explicitly, or None.

    "object-oriented programming" for any object-oriented language, "general-purpose programming language" for
    any programming language. Only explicit wording counts; a list of named languages never does.
    """
    for match in _LANGUAGE_AGNOSTIC.finditer(text or ""):
        start = max(text.rfind(sep, 0, match.start()) for sep in (".", ";", "\n", "•")) + 1
        clause = text[start:match.end() + 60]
        if not _PROGRAMMING_QUALIFIER.search(match.group(0)) and not _PROGRAMMING_CONTEXT.search(clause):
            continue
        return "object-oriented programming" if _OOP_AGNOSTIC.search(clause) else "general-purpose programming language"
    return None


# An employer's own programming language (learned on the job unless prior experience is explicitly required).
_PROPRIETARY_CUE = re.compile(
    r"собственн\w*\s+(?:\w+\s+)?(?:язык\w*|dsl)|проприетарн\w*\s+(?:\w+\s+)?язык\w*|"
    r"внутренн\w*\s+язык\w*\s+программирования|язык\w*\s+(?:\w+\s+)?собственной разработки|"
    r"\b(?:proprietary|in-house|internal|custom|(?:our|its|their) own)\s+(?:programming\s+)?(?:language|dsl)\b", re.I)
_NAME_TOKEN = re.compile(r"(?<![\w+#.])[A-Z][A-Za-z0-9+#]{1,14}(?![\w+#])")
_NOT_A_LANGUAGE_NAME = {"dsl", "it", "api", "sql", "we", "our", "the", "in", "a", "an"}
_NO_PRIOR_EXPERIENCE = re.compile(
    r"не\s+(?:требуется|обязател\w*|нужен|нужно|важен)|научим|обучим|обучени\w*|освоите|освоить|изучите|"
    r"будет плюсом|желательно|приветствуется|\b(?:not required|no prior|will (?:teach|train)|we(?:'ll| will) teach|"
    r"training|learn|plus|preferred|nice to have|optional)\b", re.I)
_EXPERIENCE_CUE = re.compile(r"опыт\w*|знани\w*|владени\w*|\b(?:experience|knowledge|proficien\w*|required|must)\b", re.I)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", text or "") if s.strip()]


def proprietary_languages(text: str) -> set[str]:
    """Lower-cased names of the employer's own programming languages that do not require prior experience."""
    names: set[str] = set()
    for sentence in _sentences(text):
        if _PROPRIETARY_CUE.search(sentence):
            names.update(token.lower() for token in _NAME_TOKEN.findall(sentence)
                         if token.lower() not in _NOT_A_LANGUAGE_NAME and token.lower() not in LANGUAGES)
    required = set()
    for name in names:
        pattern = re.compile(rf"(?<![\w+#.]){re.escape(name)}(?![\w+#])", re.I)
        for sentence in _sentences(text):
            if (pattern.search(sentence) and _EXPERIENCE_CUE.search(sentence)
                    and not _NO_PRIOR_EXPERIENCE.search(sentence) and not _PROPRIETARY_CUE.search(sentence)):
                required.add(name)
    return names - required


# Technologies the employer says it uses, as opposed to requirements of the candidate.
_INTERNAL_USE = re.compile(r"использу\w*|наш\w*\s+стек|стек\s*:|написан\w*\s+на|работа\w*\s+на|"
                           r"\b(?:we use|we're using|our (?:tech )?stack|tech stack|built (?:with|on|in)|written in|"
                           r"runs on|powered by)\b", re.I)


def internal_only(skill: str, text: str) -> bool:
    """True when every mention of the skill describes what the employer uses, never what the candidate needs."""
    name = " ".join(skill.split())
    if len(name) < 2:
        return False
    pattern = re.compile(rf"(?<![\w+#.]){re.escape(name)}(?![\w+#])", re.I)
    mentions = [s for s in _sentences(text) if pattern.search(s)]
    return bool(mentions) and all(_INTERNAL_USE.search(s) and not _EXPERIENCE_CUE.search(s) for s in mentions)


def only_illustrative(skill: str, text: str) -> bool:
    """True when every mention of the skill sits inside an example list of its own clause.

    "systems using technologies like AWS, MySQL and Kubernetes" -> examples;
    "Strong AWS experience, e.g. S3" -> AWS is a requirement (mentioned before the cue).
    """
    name = " ".join(skill.split())
    if len(name) < 2 or not text:
        return False
    mentions = list(re.finditer(rf"(?<![\w+#.]){re.escape(name)}(?![\w+#])", text, re.I))
    if not mentions:
        return False
    for mention in mentions:
        start = max(text.rfind(sep, 0, mention.start()) for sep in (".", ";", "\n", "•", "·")) + 1
        if not _ILLUSTRATIVE_CUE.search(text[start:mention.start()]):
            return False
    return True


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
    # Example technologies are not individual must-haves (languages are handled by the clauses above).
    examples = [s for s in mandatory if not language_hits(s) and s.lower() not in independently_required
                and only_illustrative(s, text)]
    mandatory = [s for s in mandatory if s not in examples]
    optional.extend(examples)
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


_STRENGTH_TEXT = {"commercial": "commercial", "years": "several years of", "advanced": "advanced"}


def technical_scope(*, title: str, text: str, mandatory: list[str], present: set[str], role_type: str = "",
                    experience=None) -> tuple[list[str], list[str]]:
    """``experience`` (app.candidate_experience.CandidateExperience) adds verified levels to ``present``."""
    blockers, review = [], []
    primary = {language for skill in mandatory for language in language_hits(skill)}
    for skill in sorted(primary):
        if skill in present or (skill == "golang" and "go" in present):
            continue
        outcome, strength, levels = experience.assess(skill, text) if experience is not None else (None, "general", ())
        if outcome == "yes":
            continue
        if outcome == "partial":
            review.append(f"Mandatory implementation language {skill}: the required years with {skill} are not verified"
                          if strength == "years" else
                          f"Mandatory implementation language {skill}: only limited or proof-of-concept experience is verified")
        elif levels:
            # Never name the candidate's verified levels: decision reasons reach logs, cards and caches.
            blockers.append(f"Mandatory implementation language needs {_STRENGTH_TEXT.get(strength, 'hands-on')} "
                            f"{skill} experience; not verified at that level")
        else:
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


def cached_scope(*, title: str, text: str, present: set[str], experience=None) -> tuple[list[str], list[str], set[str]]:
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
    blockers, review = technical_scope(title=title, text=text, mandatory=mandatory, present=present, experience=experience)
    return blockers, review, accepted_alternatives


def ordinary_benefit(text: str) -> bool:
    if re.search(r"sponsor|visa|relocat|work authori|unpaid|equity.only|\bonly\b|restrict|eligib|\bmust\b|"
                 r"\bwithout\b|только|обязател|огранич|без зарплаты|визов", text, re.I):
        return False
    return bool(re.search(r"full[- ]time|полна[яую] занятость|полный рабочий день|постоянная занятость|healthcare|medical benefits|"
                          r"медицинск\w*.*(?:льгот|страх)|социальн\w* льгот|дмс|paid (?:parental )?leave|401\(?k", text, re.I))
