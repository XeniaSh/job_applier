"""Verified career facts for standalone cover letters (private candidate_facts.local.yaml).

The file is optional. Without it, letters can still be generated from the
candidate profile, but they cannot cite concrete projects and experience
wording falls back to the duration stated in the profile.

Total experience is the union of the listed employment periods (gaps and
overlapping months are not counted twice); ``career_start`` is only a fallback
when no periods are listed.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

DEFAULT_FACTS_PATH = Path("candidate_facts.local.yaml")


class CandidateFactsError(ValueError):
    pass


@dataclass(frozen=True)
class DomainExperience:
    domain: str
    years: float
    en: str
    ru: str
    keywords: tuple[str, ...] = ()


TECHNOLOGY_LEVELS = ("commercial", "limited", "personal_project", "academic", "proof_of_concept", "familiarity")
FACT_KINDS = ("professional", "personal_project", "proof_of_concept", "academic")


@dataclass(frozen=True)
class TechnologyExperience:
    """How the candidate knows a technology; only "commercial" is unrestricted professional expertise."""

    name: str
    level: str
    en: str = ""
    ru: str = ""


@dataclass(frozen=True)
class EmploymentPeriod:
    id: str
    start: date
    end: date | None  # None: current
    title: str | None = None  # verified job title held in this period (first of ``titles``)
    domain: str | None = None
    keywords: tuple[str, ...] = ()
    en: str = ""
    ru: str = ""
    titles: tuple[str, ...] = ()  # all verified titles held in this period (official and functional)

    def years(self, today: date) -> float:
        return round(((self.end or today) - self.start).days / 365.25, 2)


@dataclass(frozen=True)
class Education:
    en: str
    ru: str
    keywords: tuple[str, ...]
    level: str | None = None  # optional, e.g. "specialist_diploma"; formal equivalence is never inferred
    fields: tuple[str, ...] = ()  # optional verified degree fields (used for "degree in X" requirements)


@dataclass(frozen=True)
class CareerFact:
    id: str
    en: str
    ru: str
    tags: tuple[str, ...] = ()
    technologies: tuple[str, ...] = ()
    kind: str = "professional"  # professional | personal_project | proof_of_concept


@dataclass(frozen=True)
class CandidateFacts:
    career_start: date | None = None
    domains: tuple[DomainExperience, ...] = ()
    facts: tuple[CareerFact, ...] = ()
    acting_technical_lead: bool = False
    acting_technical_lead_min_years: float | None = None
    technologies: tuple[str, ...] = field(default_factory=tuple)
    personal_technologies: tuple[str, ...] = field(default_factory=tuple)
    employment: tuple[EmploymentPeriod, ...] = ()
    education: tuple[Education, ...] = ()
    technology_experience: tuple[TechnologyExperience, ...] = ()
    links: tuple[str, ...] = ()
    english_level: str | None = None
    do_not_claim: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (statement, rejection patterns)

    def total_years(self, today: date) -> float | None:
        if self.employment:
            spans = sorted((p.start, p.end or today) for p in self.employment)
            days, current_start, current_end = 0, None, None
            for start, end in spans:
                if current_end is None or start > current_end:
                    if current_end is not None:
                        days += (current_end - current_start).days
                    current_start, current_end = start, end
                else:
                    current_end = max(current_end, end)
            days += (current_end - current_start).days
            return round(days / 365.25, 2)
        if self.career_start is None:
            return None
        return round((today - self.career_start).days / 365.25, 2)

    def degree(self) -> tuple[str | None, tuple[str, ...]]:
        """(level, fields) of the verified degrees, for academic qualification requirements."""
        levels = [e.level for e in self.education if e.level]
        fields = tuple(dict.fromkeys(f for e in self.education for f in e.fields))
        return (levels[0] if levels else None), fields

    def known_technologies(self) -> set[str]:
        """Unrestricted (commercial) technologies; restricted levels come from technology_levels()."""
        restricted = set(self.technology_levels())
        known = {t.casefold() for t in self.technologies}
        known.update(t.name.casefold() for t in self.technology_experience if t.level == "commercial")
        for fact in self.facts:
            if fact.kind == "professional":
                known.update(t.casefold() for t in fact.technologies)
        if not self.technology_experience:  # legacy files: personal technologies were not restricted
            known.update(t.casefold() for t in self.personal_technologies)
        return known - restricted

    def technology_levels(self) -> dict[str, frozenset[str]]:
        """Technologies that may be named only in their verified context (limited, personal, academic, ...)."""
        levels: dict[str, set[str]] = {}
        for item in self.technology_experience:
            levels.setdefault(item.name.casefold(), set()).add(item.level)
        if self.technology_experience:
            for name in self.personal_technologies:
                levels.setdefault(name.casefold(), set()).add("personal_project")
            for fact in self.facts:
                if fact.kind != "professional":
                    for name in fact.technologies:
                        levels.setdefault(name.casefold(), set()).add(fact.kind)
        commercial = {t.casefold() for t in self.technologies} | {
            t.name.casefold() for t in self.technology_experience if t.level == "commercial"}
        return {name: frozenset(found) for name, found in levels.items()
                if name not in commercial and "commercial" not in found}

    def verified_titles(self) -> tuple[str, ...]:
        titles = []
        for period in self.employment:
            titles.extend(period.titles or ((period.title,) if period.title else ()))
        return tuple(dict.fromkeys(titles))

    def scoped_durations(self, today: date) -> tuple[tuple[str, float, tuple[str, ...]], ...]:
        """(label, years, context keywords) for domains, employment periods and acting leadership."""
        scopes = [(d.domain, d.years, d.keywords) for d in self.domains]
        scopes += [(p.id, p.years(today), (*p.keywords, *([p.domain] if p.domain else []),
                                           *(p.titles or ((p.title,) if p.title else ()))))
                   for p in self.employment]
        if self.acting_technical_lead and self.acting_technical_lead_min_years:
            scopes.append(("acting_technical_lead", self.acting_technical_lead_min_years,
                           ("lead", "лидер", "техлид", "тимлид")))
        return tuple(scopes)

    def payload(self, today: date) -> dict:
        """What the model receives: verified facts only, plus the computed total experience."""
        return {
            "total_experience_years": self.total_years(today),
            "employment": [{"id": p.id, "titles": list(p.titles or ((p.title,) if p.title else ())),
                            "domain": p.domain, "start": p.start.isoformat(),
                            "end": p.end.isoformat() if p.end else "current", "years": p.years(today),
                            "en": p.en, "ru": p.ru} for p in self.employment],
            "domain_experience": [{"domain": d.domain, "years": d.years, "en": d.en, "ru": d.ru} for d in self.domains],
            "acting_technical_lead": self.acting_technical_lead,
            "acting_technical_lead_min_years": self.acting_technical_lead_min_years,
            "verified_technologies": sorted({t.casefold() for t in self.technologies}
                                            | {t.casefold() for f in self.facts if f.kind == "professional"
                                               for t in f.technologies}),
            "personal_project_technologies": sorted({t.casefold() for t in self.personal_technologies}),
            "technology_experience": [{"name": t.name, "level": t.level, "en": t.en, "ru": t.ru}
                                      for t in self.technology_experience if t.level != "commercial"],
            "education": [{"en": e.en, "ru": e.ru} for e in self.education],
            "english_level": self.english_level,
            "links": list(self.links),
            "do_not_claim": [statement for statement, _ in self.do_not_claim],
            "facts": [{"id": f.id, "kind": f.kind, "tags": list(f.tags), "en": f.en, "ru": f.ru} for f in self.facts],
        }

    def letter_context(self, today: date):
        """Validation context for llm_client (imported lazily to keep this module dependency-free)."""
        from app.llm_client import StandaloneLetterContext

        return StandaloneLetterContext(
            facts_payload=self.payload(today), total_years=self.total_years(today),
            domain_years=self.scoped_durations(today), technologies=frozenset(self.known_technologies()),
            acting_technical_lead=self.acting_technical_lead, verified_titles=self.verified_titles(),
            education_keywords=tuple(k for e in self.education for k in e.keywords),
            technology_levels=self.technology_levels(), allowed_links=self.links,
            forbidden_patterns=tuple(p for _, patterns in self.do_not_claim for p in patterns))


def _parse_date(value, *, end: bool = False) -> date | None:
    """YYYY-MM (start of month, or end of month for ``end``) or YYYY-MM-DD."""
    if value in (None, "", "current"):
        return None
    text = str(value).strip()
    match = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", text)
    if not match or not 1 <= int(match.group(2)) <= 12:
        raise CandidateFactsError(f"invalid date {text!r}: use YYYY-MM or YYYY-MM-DD")
    year, month = int(match.group(1)), int(match.group(2))
    if match.group(3):
        return date(year, month, int(match.group(3)))
    return date(year, month, calendar.monthrange(year, month)[1] if end else 1)


def load_candidate_facts(path: Path = DEFAULT_FACTS_PATH) -> CandidateFacts | None:
    """None when the private file is absent; malformed files fail loudly."""
    if not Path(path).exists():
        return None
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if data.get("schema_version") != 1:
        raise CandidateFactsError("unsupported candidate facts schema_version")
    try:
        domains = tuple(DomainExperience(domain=str(d["domain"]), years=float(d["years"]), en=str(d["en"]),
                                         ru=str(d["ru"]), keywords=tuple(str(k) for k in d.get("keywords") or ()))
                        for d in data.get("domain_experience") or ())
        facts = tuple(CareerFact(id=str(f["id"]), en=str(f["en"]).strip(), ru=str(f["ru"]).strip(),
                                 tags=tuple(str(t) for t in f.get("tags") or ()),
                                 technologies=tuple(str(t) for t in f.get("technologies") or ()),
                                 kind=str(f.get("kind") or "professional"))
                      for f in data.get("facts") or ())
        employment = tuple(EmploymentPeriod(
            id=str(p["id"]), start=_parse_date(p["start"]), end=_parse_date(p.get("end"), end=True),
            title=p.get("title") or (p.get("titles") or [None])[0], domain=p.get("domain"),
            keywords=tuple(str(k) for k in p.get("keywords") or ()),
            en=str(p.get("en") or ""), ru=str(p.get("ru") or ""),
            titles=tuple(str(t) for t in p.get("titles") or ((p["title"],) if p.get("title") else ())))
            for p in data.get("employment") or ())
        technology_experience = tuple(TechnologyExperience(name=str(t["name"]), level=str(t["level"]),
                                                           en=str(t.get("en") or ""), ru=str(t.get("ru") or ""))
                                      for t in data.get("technology_experience") or ())
        do_not_claim = tuple((str(d["statement"]), tuple(str(x) for x in d.get("patterns") or ()))
                             for d in data.get("do_not_claim") or ())
        education = tuple(Education(en=str(e["en"]), ru=str(e["ru"]),
                                    keywords=tuple(str(k) for k in e.get("keywords") or ()),
                                    level=str(e["level"]) if e.get("level") else None,
                                    fields=tuple(str(f) for f in e.get("fields") or ()))
                          for e in data.get("education") or ())
        lead = data.get("acting_technical_lead", False)
        lead_years = None
        if isinstance(lead, dict):
            lead_years = float(lead["min_years"]) if lead.get("min_years") is not None else None
            lead = bool(lead.get("verified", True))
    except (KeyError, TypeError, ValueError) as exc:
        raise CandidateFactsError(f"invalid candidate facts entry: {exc}") from exc
    if any(f.kind not in FACT_KINDS for f in facts):
        raise CandidateFactsError(f"fact kind must be one of {', '.join(FACT_KINDS)}")
    if any(t.level not in TECHNOLOGY_LEVELS for t in technology_experience):
        raise CandidateFactsError(f"technology level must be one of {', '.join(TECHNOLOGY_LEVELS)}")
    for _, patterns in do_not_claim:
        for pattern in patterns:
            re.compile(pattern)
    return CandidateFacts(career_start=_parse_date(data.get("career_start")), domains=domains, facts=facts,
                          acting_technical_lead=bool(lead), acting_technical_lead_min_years=lead_years,
                          technologies=tuple(str(t) for t in data.get("technologies") or ()),
                          personal_technologies=tuple(str(t) for t in data.get("personal_technologies") or ()),
                          employment=employment, education=education,
                          technology_experience=technology_experience,
                          links=tuple(str(x) for x in data.get("links") or ()),
                          english_level=data.get("english_level"), do_not_claim=do_not_claim)
