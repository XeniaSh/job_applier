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
- ``None``: not research, purely academic research (postdoc, PhD, lecturer, an academic research position
  whose description shows research outputs but no software engineering duties, or a title-only academic
  research title named by a scientific topic, e.g. "Research Fellow (Level A) in HERG Ion Channel
  Simulations") or ML research.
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
# Academic research titles (not engineering titles such as "Research Engineer").
_ACADEMIC_TITLE = re.compile(r"\bresearch\s+(?:associate|assistant|fellow)s?\b|\b(?:staff|computational)\s+scientists?\b",
                             re.IGNORECASE)
_ACADEMIC_GRADE = re.compile(r"\b(?:level|grade|band)\s+[a-e0-9]\d?\b|\bacademic\s+level\b", re.IGNORECASE)
_TOPIC = re.compile(r"\s(?:in|on|for)\s+\S|\s[—–:-]\s*\S|,\s*\S")
# A title topic that names software or computing work keeps the role open for evaluation.
_SOFTWARE_TOPIC = re.compile(
    r"\b(?:software|computing|programm\w*|developers?|engineering|data\s+engineer\w*|infrastructure|platforms?|"
    r"tool(?:s|ing)|automation|devops|cloud|hpc|high[- ]performance\s+computing|digital|systems?\s+development)\b",
    re.IGNORECASE)
# Research-output duties of academic posts, and software engineering duties proper (technology names alone are
# not duties).
_ACADEMIC_EVIDENCE = re.compile(
    r"\b(?:publications?|publish\w*|paper\s+(?:writing|drafts?)|journals?|conference\s+presentations?|"
    r"present\w*\s+(?:research|findings|results)|grant\s+(?:applications?|proposals?|funding)|supervis\w+|"
    r"research\s+outputs?|track\s+record|first[- ]author|conduct\w*\s+(?:independent\s+|original\s+)?research)\b",
    re.IGNORECASE)
_ENGINEERING_DUTIES = re.compile(
    r"\b(?:software\s+(?:development|engineering)|(?:develop|build|design|maintain|implement)\w*\s+(?:and\s+\w+\s+)?"
    r"(?:\w+\s+)?(?:software|tools|code|pipelines?|applications?|packages?|libraries|platforms?|infrastructure|services|"
    r"workflows?|automation)|research\s+software|scientific\s+software|codebases?|code\s+reviews?|review\w*\s+code|"
    r"version\s+control|unit\s+tests?|automated\s+tests?|continuous\s+integration|ci/cd|maintainable|apis?|"
    r"deploy\w*)\b", re.IGNORECASE)
MIN_ACADEMIC_EVIDENCE = 2
MIN_ENGINEERING_DUTIES = 2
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
    academic: bool = False  # an academic research position (not software engineering): the vacancy is rejected

    @property
    def is_research(self) -> bool:
        return self.kind is not None


def academic_topic_title(title: str | None) -> bool:
    """An academic research title named by a scientific topic or grade, with no software/computing wording:
    "Research Fellow (Level A) in HERG Ion Channel Simulations", "Research Associate in Glacier Dynamics"."""
    text = title or ""
    return bool(_ACADEMIC_TITLE.search(text) and not _SOFTWARE_TOPIC.search(text)
                and (_TOPIC.search(text) or _ACADEMIC_GRADE.search(text)))


_SPECIALIST_TITLE = re.compile(
    r"\b(?:ml|machine\s+learning|ai|deep\s+learning|audio|speech|vision|robotics|gpu|cuda|hpc|bio\w*|chem\w*|"
    r"physics|genomic\w*|neuro\w*|climate)\b", re.IGNORECASE)


def specialist_title_note(title: str | None) -> str | None:
    """Card note for a research title that names ML/GPU/scientific-domain work: those requirements are evaluated
    individually and are not covered by general backend or LLM application experience."""
    if not _SPECIALIST_TITLE.search(title or ""):
        return None
    return ("Title names ML/scientific-domain work: requirements such as Python, PyTorch, CUDA/GPU and domain "
            "expertise are unverified; general backend or LLM experience does not satisfy them")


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
        if academic_topic_title(text):
            # Title only: nothing indicates software engineering, and the responsibilities and mandatory
            # qualifications cannot be checked. Research Fellow/Associate titles with a description are evaluated.
            return ResearchRole(None, "academic research title named by a scientific topic; description unavailable, "
                                      "no software engineering role indicated", academic=True)
        return ResearchRole("uncertain", "ambiguous research title; description unavailable, relevance unconfirmed")
    academic = {m.lower() for m in _ACADEMIC_EVIDENCE.findall(body)}
    engineering = {m.lower() for m in _ENGINEERING_DUTIES.findall(body)}
    if len(academic) >= MIN_ACADEMIC_EVIDENCE and len(engineering) < MIN_ENGINEERING_DUTIES:
        return ResearchRole(None, "academic research position: research outputs without software engineering duties",
                            academic=True)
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
# "Hold (or be about to complete) a PhD", "PhD awarded or near completion": still a mandatory PhD.
_PHD_PENDING = re.compile(r"\babout\s+to\s+(?:complete|submit)|\bnear(?:ing)?\s+completion|\bsubmitted\s+(?:your\s+|their\s+|a\s+)?"
                          r"(?:phd\s+)?thesis|\bcompletion\s+of\s+(?:a|your|the)\s+(?:ph\.?\s?d|doctora)|^\W*hold\b", re.IGNORECASE)
# Headings that open a mandatory list ("The applicant must:", "Essential criteria") or a desirable one.
_MUST_HEADING = re.compile(r"\b(?:must|essential|required|requirements|mandatory|selection\s+criteria|qualifications|"
                           r"what\s+you(?:'ll|\s+will)?\s+(?:need|bring)|you\s+will\s+have)\b", re.IGNORECASE)
_HEADING_LINE = re.compile(
    r"^\W*(?:[\w'/-]+\s+){0,3}(?:criteria|requirements|qualifications|essential|desirable|preferred|required|"
    r"must[- ]haves?|nice\s+to\s+have|skills|experience)(?:\s+[\w'/-]+){0,2}\W*$", re.IGNORECASE)
# PhD students/researchers mentioned as people to support or supervise are not a degree requirement.
_PHD_PEOPLE = re.compile(r"\b(?:ph\.?\s?d|doctoral)\s+(?:students?|researchers?|candidates?|projects?|supervis\w*)\b",
                         re.IGNORECASE)
_SOFT_HEADING = re.compile(r"\b(?:desirable|preferred|nice\s+to\s+have|bonus|advantage|plus|would\s+be\s+great)\b",
                           re.IGNORECASE)
_STRONG_PREFERENCE = re.compile(r"\b(?:strong\s+)?preference\s+(?:will\s+be\s+)?given|\bdesirabl\w*", re.IGNORECASE)
# Specialised scientific experience that the verified academic background (degree fields) does not cover.
_DOMAIN = re.compile(
    r"\b(?:molecular\s+dynamics|md\s+simulations?|atomistic\s+simulations?|biophysic\w*|membrane\s+proteins?|"
    r"ion\s+channels?|protein\s+(?:folding|structures?|simulations?)|physical\s+chemistry|computational\s+chemistry|"
    r"quantum\s+chemistry|density\s+functional\s+theory|statistical\s+mechanic\w*|condensed\s+matter|bioinformatics|"
    r"genomics|proteomics|structural\s+biology|drug\s+discovery|cheminformatics|electrophysiology|neuroscience|"
    r"neuroimaging|epidemiolog\w*|climate\s+model\w*|ocean\s+model\w*|computational\s+fluid\s+dynamics|cfd|"
    r"finite\s+element\w*|plasma\s+physics|particle\s+physics|lattice\s+qcd|materials\s+science|astrophysic\w*|"
    r"astronomy|seismology|geophysics)\b", re.IGNORECASE)
# Domain gaps come only from experience requirements, never from a description of the research topic.
_EXPERIENCE_REQUIREMENT = re.compile(r"\b(?:experience|background|expertise|track\s+record|proficien\w*|skills?\s+in)\b",
                                     re.IGNORECASE)
# "Experience building software for bioinformatics teams" is software experience, not scientific expertise.
_SOFTWARE_CONTEXT = re.compile(r"\b(?:software|tool(?:s|ing)|pipelines?|code|applications?|platforms?|infrastructure)\b",
                               re.IGNORECASE)
_EXAMPLES = re.compile(r"\bsuch\s+as\b|\be\.g\.|\bfor\s+example\b|\bany\s+(?:scientific\s+|research\s+)?(?:domain|field|discipline)|"
                       r"\bacross\s+(?:domains|disciplines)", re.IGNORECASE)


@dataclass(frozen=True)
class QualificationAssessment:
    hold_reason: str | None = None  # an incompatible mandatory qualification: the vacancy is rejected
    notes: list[str] = field(default_factory=list)  # uncertainty shown on the card; never a penalty
    domain_gaps: tuple[str, ...] = ()  # mandatory specialised scientific experience not in the verified background


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", text or "") if s.strip()]


def _sections(text: str) -> list[tuple[str, bool]]:
    """(sentence, in a mandatory list) pairs: a heading line ending with ":" (or a short heading) opens a
    mandatory or desirable list until the next heading."""
    out, mandatory = [], False
    for sentence in _sentences(text):
        stripped = sentence.strip()
        heading = (not re.search(rf"\b{_PHD}", stripped, re.IGNORECASE) and not _DOMAIN.search(stripped)
                   and (stripped.endswith(":") or bool(_HEADING_LINE.match(stripped))))
        if heading and (_MUST_HEADING.search(stripped) or _SOFT_HEADING.search(stripped)):
            mandatory = bool(_MUST_HEADING.search(stripped)) and not _SOFT_HEADING.search(stripped)
            continue
        out.append((sentence, mandatory))
    return out


def _mandatory(sentence: str, in_mandatory_list: bool) -> bool:
    if _SOFT.search(sentence) or _STRONG_PREFERENCE.search(sentence):
        return False
    return in_mandatory_list or bool(_REQUIRED.search(sentence))


def assess_qualifications(text: str, *, degree_level: str | None = None,
                          degree_fields: tuple[str, ...] = ()) -> QualificationAssessment:
    """Academic qualification requirements of a vacancy against the verified degree.

    PhD: mandatory without an alternative -> hold; preferred/desirable or "or equivalent experience" -> no
    penalty (noted). Master's required: the verified degree's formal equivalence is never claimed (noted).
    A required relevant scientific degree is satisfied when the verified degree field is named.
    """
    hold, notes, domains = None, [], []
    fields = tuple(f.lower() for f in degree_fields)
    for sentence, in_list in _sections(text):
        lower = sentence.lower()
        if re.search(rf"\b{_PHD}", lower, re.IGNORECASE) and not _PHD_PEOPLE.search(lower):
            if _SOFT.search(lower):
                notes.append("PhD preferred, not required")
            elif _EQUIVALENT.search(lower):
                notes.append("PhD or equivalent experience accepted")
            elif (_REQUIRED.search(lower) or _PHD_PENDING.search(lower) or in_list) and hold is None:
                hold = ("Mandatory PhD required (including candidates about to complete one); no "
                        "equivalent-experience route is stated")
            continue
        if (_mandatory(sentence, in_list) and _EXPERIENCE_REQUIREMENT.search(lower) and not _EXAMPLES.search(lower)
                and not _SOFTWARE_CONTEXT.search(lower)):
            for match in _DOMAIN.finditer(lower):
                term = match.group(0)
                if not any(f in term or term in f for f in fields):
                    domains.append(term)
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
    return QualificationAssessment(hold, list(dict.fromkeys(notes)), tuple(dict.fromkeys(domains)))


DOMAIN_GAP = "Mandatory specialised scientific experience not in the verified background"


def domain_gap_reason(gaps: tuple[str, ...]) -> str | None:
    if not gaps:
        return None
    return (f"{DOMAIN_GAP}: " + ", ".join(gaps[:4])
            + " (academic numerical modelling is not evidence of it)")
