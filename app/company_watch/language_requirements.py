"""Deterministic guard for explicitly mandatory spoken-language requirements.

Shared by every delivery route (ordinary/priority routing, LinkedIn manual
review, HH, Habr). Only an explicit requirement for a spoken language the
candidate does not speak excludes a vacancy:

- a title that names the language as part of the role ("Mandarin Speaking",
  "German-speaking", "Japanese Bilingual", "Fluent Korean");
- a description clause that ties the language to a requirement marker
  ("Fluent Japanese required", "German C1 mandatory", "Native Korean speaker",
  "Business-level Mandarin", "свободный немецкий обязателен").

Optional wording ("a plus", "preferred", "nice to have", "optional",
"желательно", "будет плюсом"), alternatives that a supported language satisfies
("English or Mandarin"), a company or location associated with a language, and
programming languages are never treated as requirements.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

SUPPORTED_LANGUAGES = frozenset({"english", "russian"})

# Canonical name -> English pattern. "Polish" must be capitalised ("polish the UI").
_LANGUAGES: dict[str, str] = {
    "mandarin": r"mandarin", "chinese": r"chinese", "cantonese": r"cantonese", "japanese": r"japanese",
    "korean": r"korean", "german": r"german|deutsch", "french": r"french", "spanish": r"spanish",
    "italian": r"italian", "portuguese": r"portuguese", "dutch": r"dutch|flemish", "swedish": r"swedish",
    "norwegian": r"norwegian", "danish": r"danish", "finnish": r"finnish", "polish": r"(?-i:Polish|POLISH)",
    "czech": r"czech", "hungarian": r"hungarian", "turkish": r"turkish", "arabic": r"arabic",
    "hebrew": r"hebrew", "hindi": r"hindi", "thai": r"thai", "vietnamese": r"vietnamese",
    "indonesian": r"indonesian|bahasa", "malay": r"malay", "greek": r"greek", "romanian": r"romanian",
    "ukrainian": r"ukrainian", "estonian": r"estonian", "latvian": r"latvian", "lithuanian": r"lithuanian",
    "kazakh": r"kazakh", "uzbek": r"uzbek", "georgian": r"georgian", "armenian": r"armenian",
    "english": r"english", "russian": r"russian",
}
_RU_LANGUAGES: dict[str, str] = {
    "chinese": r"китайск\w*", "japanese": r"японск\w*", "korean": r"корейск\w*", "german": r"немецк\w*",
    "french": r"французск\w*", "spanish": r"испанск\w*", "italian": r"итальянск\w*", "turkish": r"турецк\w*",
    "arabic": r"арабск\w*", "kazakh": r"казахск\w*", "uzbek": r"узбекск\w*", "ukrainian": r"украинск\w*",
    "polish": r"польск\w*", "english": r"английск\w*", "russian": r"русск\w*",
}


def _alternation(mapping: dict[str, str]) -> str:
    return "(?:" + "|".join(f"\\b(?:{pattern})\\b" for pattern in mapping.values()) + ")"


_LANG = _alternation(_LANGUAGES)
_RU_LANG = _alternation(_RU_LANGUAGES)
_LOOKUP = [(name, re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE))
           for mapping in (_LANGUAGES, _RU_LANGUAGES) for name, pattern in mapping.items()]


def _named_languages(text: str) -> list[str]:
    return list(dict.fromkeys(name for name, pattern in _LOOKUP if pattern.search(text)))

_LEVEL = r"(?:[abc][12]\b|\([abc][12]\)|level [abc][12])"
# The language is named as a property of the role in the title.
_TITLE_REQUIREMENT = re.compile(
    rf"(?:(?:{_LANG})\s*[- ]\s*(?:speaking|speaker|bilingual|native|fluent)\b"
    rf"|\b(?:bilingual|fluent|native)\s+(?:in\s+)?(?:{_LANG})"
    rf"|(?:{_LANG})\s+(?:language\s+)?(?:required|mandatory|{_LEVEL}))",
    re.IGNORECASE,
)
# A description clause ties the language to a requirement.
_DESCRIPTION_REQUIREMENT = re.compile(
    rf"(?:\b(?:fluent|fluency|native|proficient|proficiency|business[- ](?:level|fluent|fluency)|"
    rf"working proficiency|bilingual|excellent|strong command of|command of)\s+(?:\w+\s+){{0,2}}?(?:in\s+)?(?:{_LANG})"
    rf"|(?:{_LANG})\s+(?:language\s+)?(?:skills?\s+)?(?:\(?(?:{_LEVEL})\)?|is\s+(?:required|mandatory|essential|a must)|"
    rf"required|mandatory|essential|fluency|proficiency)"
    rf"|\b(?:must|need to|required to)\s+(?:be\s+able\s+to\s+)?(?:speak|be fluent in|communicate in)\s+(?:\w+\s+)?(?:{_LANG})"
    rf"|(?:fließend\w*|verhandlungssicher\w*|sehr gute)\s+(?:{_LANG})"
    rf"|(?:{_LANG})\w*\s+(?:erforderlich|vorausgesetzt))",
    re.IGNORECASE,
)
# "<Language>-speaking" in a description describes a requirement only when the
# clause addresses the candidate or states a requirement ("We are looking for a
# German-speaking engineer"), not "our German-speaking customers".
_DESCRIPTION_SPEAKING = re.compile(rf"(?:{_LANG})\s*[- ]?\s*(?:speaking|speaker)\b", re.IGNORECASE)
_CANDIDATE_REQUIREMENT = re.compile(
    r"\b(?:required|requirement|must|mandatory|essential|fluent|native|you are|you're|you will be|"
    r"candidates?|applicants?|looking for|seeking|we need)\b",
    re.IGNORECASE,
)
_RU_REQUIREMENT = re.compile(
    rf"(?:(?:свободн\w+|уверенн\w+|отличн\w+|носител\w+)\s+(?:владени\w+\s+)?(?:{_RU_LANG})"
    rf"|(?:{_RU_LANG})\s+язык\w*\s*(?:\(?(?:{_LEVEL})\)?|—?\s*обязател\w*|обязател\w*|на уровне\s+[abc][12]))",
    re.IGNORECASE,
)
_OPTIONAL = re.compile(
    r"\b(?:plus|preferred|preferable|preferably|nice[- ]to[- ]have|advantage\w*|bonus|optional|desirable|desired|"
    r"beneficial|ideally|welcome|an asset|is a benefit|would be great|helpful)\b|"
    r"приветствуется|будет плюсом|плюсом|желательн\w*|преимуществ\w*|wünschenswert|von vorteil",
    re.IGNORECASE,
)
_ALTERNATIVE = re.compile(r"\bor\b|\bили\b|and/or|либо|\boder\b|/", re.IGNORECASE)
_CLAUSE_SPLIT = re.compile(r"[.;\n•●▪·|]+|(?<=\))\s*,|\s+-\s+(?=[A-ZА-Я])")


@dataclass(frozen=True)
class LanguageRequirement:
    language: str
    source: str  # "title" or "description"
    evidence: str

    @property
    def reason(self) -> str:
        return (f"mandatory unsupported spoken language: {self.language.capitalize()} "
                f'({self.source}: "{self.evidence}")')


def _clause_supported_alternative(clause: str, supported: frozenset[str]) -> bool:
    """English/Russian offered as an alternative in the same clause ("English or Mandarin")."""
    if not _ALTERNATIVE.search(clause):
        return False
    return bool(set(_named_languages(clause)) & supported)


# Within a clause that also contains optional wording, an optional phrase
# ("French a plus") must not cancel a mandatory one ("Fluent German required").
_SEGMENT_SPLIT = re.compile(r",|\bbut\b|\bwhile\b|\bwhereas\b|\bа также\b|\bно\b", re.IGNORECASE)


def _segments(clause: str, *, optional_check: bool) -> list[str]:
    """Clause parts to evaluate: the whole clause, or its non-optional parts when optional wording is present."""
    if not optional_check or not _OPTIONAL.search(clause):
        return [clause]
    return [part.strip() for part in _SEGMENT_SPLIT.split(clause) if part.strip() and not _OPTIONAL.search(part)]


def _scan(text: str, pattern: re.Pattern, source: str, supported: frozenset[str],
          *, optional_check: bool, requires: re.Pattern | None = None) -> LanguageRequirement | None:
    for clause in _CLAUSE_SPLIT.split(text or ""):
        clause = " ".join(clause.split())
        if not clause:
            continue
        for segment in _segments(clause, optional_check=optional_check):
            if requires is not None and not requires.search(segment):
                continue
            for match in pattern.finditer(segment):
                unsupported = [lang for lang in _named_languages(match.group(0)) if lang not in supported]
                if not unsupported or _clause_supported_alternative(segment, supported):
                    continue
                return LanguageRequirement(unsupported[0], source, clause[:160])
    return None


def mandatory_language_requirement(title: str | None, description: str | None = None, *,
                                   supported: frozenset[str] | set[str] | None = None) -> LanguageRequirement | None:
    """The first explicit mandatory requirement for an unsupported spoken language, or None."""
    languages = frozenset(s.casefold() for s in (supported or SUPPORTED_LANGUAGES))
    found = _scan(title or "", _TITLE_REQUIREMENT, "title", languages, optional_check=True)
    if found:
        return found
    for pattern in (_DESCRIPTION_REQUIREMENT, _RU_REQUIREMENT):
        found = _scan(description or "", pattern, "description", languages, optional_check=True)
        if found:
            return found
    return _scan(description or "", _DESCRIPTION_SPEAKING, "description", languages, optional_check=True,
                 requires=_CANDIDATE_REQUIREMENT)
