"""Research software engineering direction: role detection, academic grades and qualification requirements.

Deterministic, no LLM. Candidate facts never live here: verified degree fields/levels are passed in by the
caller from the private facts file.

Detection (``classify_research_role``):
- ``title``: an explicit research/scientific software family ("Research Software Engineer", "Scientific
  Programmer", "Research Computing Support Engineer", "Software Engineer, Scientific Computing", ...);
- ``description``: an ambiguous research title ("Research Engineer", "Research Associate", "Computational
  Scientist", "Research Fellow", "Software Engineer (Research)") whose description shows software
  engineering work;
- ``uncertain``: an ambiguous research title without a description (title-only email cards): kept for
  analysis, but relevance is not asserted;
- ``None``: not research, purely academic research (postdoc, PhD, lecturer) or ML research.
A research search alert alone never makes a vacancy research.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_FAMILY = re.compile(
    r"\bresearch\s+software\s+(?:engineer|developer|engineering|specialist)s?\b|\brse\b"
    r"|\bscientific\s+(?:software\s+(?:engineer|developer)|programmer|application\s+developer|python\s+developer)s?\b"
    r"|\bresearch\s+computing\s+(?:\w+\s+){0,2}(?:engineer|developer|specialist|programmer)s?\b"
    r"|\bcomputational\s+research\s+engineers?\b|\bresearch\s+infrastructure\s+engineers?\b"
    r"|\bresearch\s+data\s+engineers?\b|\bastronomy\s+software\s+(?:engineer|developer)s?\b"
    r"|\bscience\s+software\s+(?:engineer|developer)s?\b"
    r"|\bsoftware\s+(?:engineer|developer)s?\W+(?:\w+\W+){0,3}(?:scientific\s+(?:computing|software)|research\s+computing)\b"
    r"|\b(?:scientific\s+computing|research\s+computing)\W+(?:\w+\W+){0,3}software\s+(?:engineer|developer)s?\b",
    re.IGNORECASE)
_AMBIGUOUS = re.compile(
    r"\bresearch\s+engineers?\b|\bresearch\s+(?:associate|assistant|fellow)s?\b|\bcomputational\s+scientists?\b"
    r"|\bstaff\s+scientists?\b|\bscientific\s+developers?\b"
    r"|\bsoftware\s+(?:engineer|developer)s?\W+(?:\w+\W+){0,2}(?:research|science|astronomy)\b",
    re.IGNORECASE)
_ACADEMIC_ONLY = re.compile(
    r"\bpost-?doc\w*|\bpost-?doctoral\b|\bph\.?d\.?\s+(?:student|candidate|position|studentship|scholarship|fellow)\w*"
    r"|\bprofessor\b|\blecturer\b|\btenure\b|\bdoctoral\s+(?:student|candidate|researcher)s?\b", re.IGNORECASE)
_ML_RESEARCH = re.compile(
    r"\bresearch\s+scientists?\b|\bmachine\s+learning\s+(?:research|scientist)\w*|\b(?:ml|ai|deep\s+learning)\s+research\w*"
    r"|\bai\s+researchers?\b|\bresearch\s+engineer\W+(?:\w+\W+){0,1}(?:machine\s+learning|ml|ai|deep\s+learning|llms?)\b",
    re.IGNORECASE)
_SOFTWARE_EVIDENCE = re.compile(
    r"\b(?:software\s+(?:development|engineering|developer|engineer)|develop\w*\s+(?:software|code|tools|pipelines?|"
    r"applications?)|research\s+software|scientific\s+software|codebases?|code\s+reviews?|version\s+control|git(?:hub|lab)?|"
    r"unit\s+tests?|automated\s+tests?|testing|continuous\s+integration|ci/cd|apis?|databases?|pipelines?|"
    r"reproducib\w*|python|java|fortran|packag\w+|maintainable)\b", re.IGNORECASE)
_ML_EVIDENCE = re.compile(
    r"\b(?:model\s+training|train\w*\s+(?:large\s+)?models?|neurips|icml|iclr|publish\w*\s+(?:in|at)\s+(?:top|leading)|"
    r"novel\s+(?:algorithms|architectures)|pre-?training|reinforcement\s+learning|foundation\s+models?)\b", re.IGNORECASE)
MIN_SOFTWARE_EVIDENCE = 3


@dataclass(frozen=True)
class ResearchRole:
    kind: str | None  # "title" | "description" | "uncertain" | None
    reason: str

    @property
    def is_research(self) -> bool:
        return self.kind is not None


def research_title(title: str | None) -> bool:
    """An explicit or ambiguous research-software title that the generic title gates must not reject."""
    text = title or ""
    if _ACADEMIC_ONLY.search(text) or _ML_RESEARCH.search(text):
        return False
    return bool(_FAMILY.search(text) or _AMBIGUOUS.search(text))


def classify_research_role(title: str | None, description: str | None = "") -> ResearchRole:
    text = title or ""
    if _ACADEMIC_ONLY.search(text):
        return ResearchRole(None, "purely academic research position (not software engineering)")
    if _FAMILY.search(text) and not _ML_RESEARCH.search(text):
        return ResearchRole("title", "research/scientific software title")
    if _ML_RESEARCH.search(text):
        return ResearchRole(None, "machine-learning research role (outside the research software direction)")
    if not _AMBIGUOUS.search(text):
        return ResearchRole(None, "not a research software title")
    body = description or ""
    if not body.strip():
        return ResearchRole("uncertain", "ambiguous research title; description unavailable, relevance unconfirmed")
    software = {m.lower() for m in _SOFTWARE_EVIDENCE.findall(body)}
    ml = _ML_EVIDENCE.findall(body)
    if len(software) >= MIN_SOFTWARE_EVIDENCE and len(ml) < max(2, len(software) // 2):
        return ResearchRole("description", "ambiguous research title with software engineering responsibilities")
    return ResearchRole(None, "ambiguous research title without software engineering evidence")


# Academic grade words that are not commercial seniority levels in research titles.
_ACADEMIC_GRADES = re.compile(
    r"\b(?:associate|fellow(?:ship)?|staff|grade\s+\w+|level\s+\d+|band\s+\w+|scale\s+\w+|[ivx]{1,3})\b", re.IGNORECASE)


def research_seniority(title: str):
    """Seniority of a research-software title with academic grades removed (Associate, Fellow, Staff, Grade 7).

    Principal, lead/manager, intern and explicit junior/graduate wording keep their usual meaning.
    """
    from app.company_watch.seniority import classify_seniority

    return classify_seniority(_ACADEMIC_GRADES.sub(" ", title or ""))


# --- academic qualification requirements -----------------------------------------------------------

_PHD = r"(?:ph\.?\s?d\.?|doctorate|doctoral\s+degree)"
_MASTERS = r"(?:master'?s?(?:\s+degree)?|msc|m\.sc\.?|ma\b|meng)"
_BACHELOR = r"(?:bachelor'?s?(?:\s+degree)?|bsc|b\.sc\.?|undergraduate\s+degree|degree)"
_SOFT = re.compile(r"\b(?:prefer\w*|desirabl\w*|ideally|nice\s+to\s+have|a\s+plus|advantage\w*|bonus|beneficial|"
                   r"welcome|optional|not\s+required)\b", re.IGNORECASE)
_EQUIVALENT = re.compile(r"\bor\s+(?:an?\s+)?(?:equivalent|comparable|relevant|significant|demonstrable)\b"
                         r"|\bequivalent\s+(?:professional\s+|industry\s+|practical\s+|work\s+)?experience\b"
                         r"|\bor\s+(?:\w+\s+){0,3}experience\b", re.IGNORECASE)
_REQUIRED = re.compile(r"\b(?:required|essential|must|mandatory|need\s+to\s+have|you\s+(?:will\s+)?(?:have|hold)|"
                       r"hold\s+an?|have\s+(?:a|an)|completed|awarded)\b", re.IGNORECASE)


@dataclass(frozen=True)
class QualificationAssessment:
    hold_reason: str | None = None  # an incompatible mandatory qualification
    notes: list[str] = field(default_factory=list)  # uncertainty shown on the card; never a penalty


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", text or "") if s.strip()]


def assess_qualifications(text: str, *, degree_level: str | None = None,
                          degree_fields: tuple[str, ...] = ()) -> QualificationAssessment:
    """Academic qualification requirements of a vacancy against the verified degree.

    PhD: mandatory without an alternative -> hold; preferred/desirable or "or equivalent experience" -> no
    penalty (noted). Master's required: the verified degree's formal equivalence is never claimed (noted).
    A required relevant scientific degree is satisfied when the verified degree field is named.
    """
    hold, notes = None, []
    fields = tuple(f.lower() for f in degree_fields)
    for sentence in _sentences(text):
        lower = sentence.lower()
        if re.search(rf"\b{_PHD}", lower, re.IGNORECASE):
            if _SOFT.search(lower):
                notes.append("PhD preferred, not required")
            elif _EQUIVALENT.search(lower):
                notes.append("PhD or equivalent experience accepted")
            elif _REQUIRED.search(lower) and hold is None:
                hold = "Mandatory completed PhD required; no equivalent-experience route is stated"
            continue
        if re.search(rf"\b{_MASTERS}", lower, re.IGNORECASE) and _REQUIRED.search(lower) and not _SOFT.search(lower):
            if _EQUIVALENT.search(lower):
                notes.append("Master's degree or equivalent accepted")
            else:
                notes.append("Master's degree required; formal equivalence of the verified degree is unconfirmed"
                             if degree_level else "Master's degree required; no verified degree on file")
            continue
        if re.search(rf"\b{_BACHELOR}\b", lower, re.IGNORECASE) and _REQUIRED.search(lower) and not _SOFT.search(lower):
            if fields and any(re.search(rf"\b{re.escape(f)}\b", lower) for f in fields):
                notes.append("Required degree field matches the verified degree")
    return QualificationAssessment(hold, list(dict.fromkeys(notes)))
