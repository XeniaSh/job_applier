"""Verified candidate experience levels for vacancy matching (from the private candidate facts).

The same ignored ``candidate_facts.local.yaml`` used for standalone cover letters is
the source; nothing here is a second skills inventory. Only technology names and
levels are used for matching (no career text), and nothing is logged except a
short diagnostic when the file is unavailable.

Levels: commercial, limited (commercial but restricted), personal_project,
academic, proof_of_concept, familiarity. A vacancy requirement has a strength:
awareness < general < hands_on < commercial < years / advanced. The assessment is
"yes" (counts as experience), "partial" (half weight; never treated as absence)
or "no" (a genuine gap). Without the facts file, matching keeps its previous
behaviour; experience is never invented from a vacancy mentioning a technology.
"""
from __future__ import annotations

import logging
import re

import yaml
from dataclasses import dataclass, field
from pathlib import Path

from app.candidate_facts import DEFAULT_FACTS_PATH, CandidateFactsError, load_candidate_facts

logger = logging.getLogger(__name__)

STRENGTHS = ("awareness", "general", "hands_on", "commercial", "years", "advanced")
# outcome per (level, requirement strength)
_TABLE: dict[str, dict[str, str]] = {
    # Neither advanced expertise nor technology-specific years are inferred from commercial use.
    "commercial": {"awareness": "yes", "general": "yes", "hands_on": "yes", "commercial": "yes", "years": "partial",
                   "advanced": "partial"},
    "limited": {"awareness": "yes", "general": "yes", "hands_on": "partial", "commercial": "partial", "years": "no",
                "advanced": "no"},
    "personal_project": {"awareness": "yes", "general": "yes", "hands_on": "yes", "commercial": "no", "years": "no",
                         "advanced": "no"},
    "academic": {"awareness": "yes", "general": "yes", "hands_on": "yes", "commercial": "no", "years": "no",
                 "advanced": "no"},
    "proof_of_concept": {"awareness": "yes", "general": "partial", "hands_on": "partial", "commercial": "no",
                         "years": "no", "advanced": "no"},
    "familiarity": {"awareness": "yes", "general": "no", "hands_on": "no", "commercial": "no", "years": "no",
                    "advanced": "no"},
}
_RANK = {"yes": 2, "partial": 1, "no": 0}

# Spelled-out counts ("не менее трёх лет", "three years") are year requirements like digits.
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "один": 1, "одного": 1, "два": 2, "двух": 2, "три": 3, "трёх": 3, "трех": 3, "четыре": 4, "четырёх": 4,
    "четырех": 4, "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7, "восемь": 8, "восьми": 8,
    "девять": 9, "девяти": 9, "десять": 10, "десяти": 10,
}
_COUNT = r"(\d{1,2}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
_YEARS_COUNT = re.compile(rf"(?<![\w-]){_COUNT}\s*\+?\s*(?:years?|yrs?|лет|года?)\b", re.I)
_YEARS = _YEARS_COUNT
_ADVANCED = re.compile(
    r"\b(?:expert\w*|deep (?:knowledge|expertise|experience|understanding)|advanced|in-depth|mastery|"
    r"(?:production )?ownership|own(?:ing)? (?:the |our )?\w*\s*(?:services|platform|infrastructure)|architect\w*|"
    r"administ\w*|internals|tuning|index (?:design|management)|cluster (?:design|management|operations)|"
    r"strong production)\b|глубок\w+|эксперт\w*|администрир\w*|архитектур\w*", re.I)
_COMMERCIAL = re.compile(r"\b(?:commercial|professional(?:ly)?|in production|production experience|production-grade|"
                         r"production (?:python|java|go|systems|services|code))\b|коммерческ\w*|промышленн\w*", re.I)
_HANDS_ON = re.compile(r"\b(?:hands[- ]on|practical|working (?:knowledge|experience)|proficien\w*|strong)\b|"
                       r"практическ\w*|уверенн\w*", re.I)
_AWARENESS = re.compile(r"\b(?:familiar(?:ity)? with|awareness of|understanding of|exposure to)\b|знакомство|понимани\w*",
                        re.I)


def _mentions(skill: str, text: str) -> list[str]:
    """Sentences of the vacancy text that name the skill."""
    name = re.escape(skill.strip())
    pattern = rf"(?<![\w+#.]){name}(?![\w+#])" if skill != "golang" else r"\bgolang\b|\bGo\b"
    flags = 0 if skill == "golang" else re.I
    sentences = re.split(r"(?<=[.!?;])\s+|\n+", text or "")
    return [s for s in sentences if re.search(pattern, s, flags)]


def _count_value(token: str) -> int:
    return int(token) if token.isdigit() else _NUMBER_WORDS[token.casefold()]


def required_years(skill: str, text: str) -> int | None:
    """Largest number of years the vacancy states in sentences naming the skill."""
    values = [_count_value(m.group(1)) for sentence in _mentions(skill, text) for m in _YEARS_COUNT.finditer(sentence)]
    return max(values) if values else None


def requirement_strength(skill: str, text: str) -> str:
    """How strongly the vacancy requires the skill; "general" when the text says nothing more."""
    found = "general"
    sentences = _mentions(skill, text)
    if not sentences:
        return found
    order = {name: i for i, name in enumerate(STRENGTHS)}
    for sentence in sentences:
        current = ("years" if _YEARS.search(sentence) else "advanced" if _ADVANCED.search(sentence)
                   else "commercial" if _COMMERCIAL.search(sentence) else "hands_on" if _HANDS_ON.search(sentence)
                   else "awareness" if _AWARENESS.search(sentence) else "general")
        if order[current] > order[found] or found == "general" and current == "awareness":
            found = current
    return found


@dataclass(frozen=True)
class CandidateExperience:
    """Verified levels by normalized technology name (several levels may apply)."""

    levels: dict[str, frozenset[str]] = field(default_factory=dict)
    total_years: float | None = None

    def levels_for(self, canonical: str, canonicalize=lambda s: s) -> frozenset[str]:
        found: set[str] = set()
        for name, levels in self.levels.items():
            if name == canonical or canonicalize(name) == canonical:
                found.update(levels)
        return frozenset(found)

    def assess(self, canonical: str, text: str, canonicalize=lambda s: s, *, strength: str | None = None,
               ) -> tuple[str | None, str, frozenset[str]]:
        """(outcome or None when nothing is verified, requirement strength, levels)."""
        levels = self.levels_for(canonical, canonicalize)
        strength = strength or requirement_strength(canonical, text)
        if not levels:
            return None, strength, levels
        best = max((_TABLE[level][strength] for level in levels if level in _TABLE), key=_RANK.get, default="no")
        return best, strength, levels


def experience_from_facts(facts) -> CandidateExperience:
    levels: dict[str, set[str]] = {}

    def add(name: str, level: str) -> None:
        key = " ".join(str(name).strip().lower().split())
        if key:
            levels.setdefault(key, set()).add(level)

    for name in facts.technologies:
        add(name, "commercial")
    for item in facts.technology_experience:
        add(item.name, item.level)
    for name in facts.personal_technologies:
        add(name, "personal_project")
    for fact in facts.facts:
        level = {"professional": "commercial"}.get(fact.kind, fact.kind)
        for name in fact.technologies:
            add(name, level)
    from datetime import date

    return CandidateExperience(levels={k: frozenset(v) for k, v in levels.items()},
                               total_years=facts.total_years(date.today()))


_CACHE: dict[str, tuple[float, CandidateExperience | None]] = {}
_REPORTED: set[str] = set()


def load_candidate_experience(path: Path | None = None) -> CandidateExperience | None:
    """Experience from the private facts file, reloaded only when it changes; None when unavailable.

    ``CANDIDATE_FACTS_PATH`` overrides the default location (tests point it at a missing file).
    """
    import os

    path = Path(path or os.environ.get("CANDIDATE_FACTS_PATH") or DEFAULT_FACTS_PATH)
    key = str(path)
    try:
        mtime = Path(path).stat().st_mtime
    except OSError:
        return None  # no private facts: previous matching behaviour
    cached = _CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        facts = load_candidate_facts(Path(path))
        experience = experience_from_facts(facts) if facts is not None else None
    except (CandidateFactsError, OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        if key not in _REPORTED:
            logger.warning("Candidate facts unavailable for matching (%s); using the skills profile only",
                           type(exc).__name__)
            _REPORTED.add(key)
        experience = None
    _CACHE[key] = (mtime, experience)
    return experience
