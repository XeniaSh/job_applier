from __future__ import annotations

import re

from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.models import TargetCompany
from app.title_rules import matched_whole_words, normalize_title

ABOVE_SENIORITY_TITLE_MARKERS: tuple[str, ...] = ("staff", "principal")

DEFAULT_EXCLUDE_TITLE_KEYWORDS: tuple[str, ...] = (
    "sales",
    "account executive",
    "customer success",
    "marketing",
    "finance",
    "legal",
    "hr",
    "recruiter",
    "talent",
    "people",
    "product manager",
    "project manager",
    "program manager",
    "engineering manager",
    "director",
    "head of",
    "vp",
    "graduate",
    "junior",
    "intern",
    "support",
    "solutions architect",
    "solution architect",
    "consultant",
    "frontend",
    "front-end",
)


def _normalized_phrase(text: str) -> str:
    collapsed = re.sub(r"[^a-z0-9]+", " ", text.casefold())
    return f" {collapsed.strip()} " if collapsed.strip() else ""


def title_contains_keyword(title: str, keyword: str) -> bool:
    needle = _normalized_phrase(keyword)
    haystack = _normalized_phrase(title)
    return bool(needle) and needle in haystack


def any_title_keyword_matches(title: str, keywords: list[str] | tuple[str, ...]) -> bool:
    cleaned = [item.strip() for item in keywords if item.strip()]
    return any(title_contains_keyword(title, keyword) for keyword in cleaned)


def include_title_keywords(company: TargetCompany) -> list[str]:
    if company.role_title_keywords:
        return list(company.role_title_keywords)
    return list(company.role_keywords)


def exclude_title_keywords(company: TargetCompany) -> list[str]:
    combined: list[str] = []
    seen: set[str] = set()
    for keyword in (*DEFAULT_EXCLUDE_TITLE_KEYWORDS, *company.exclude_title_keywords):
        normalized = _normalized_phrase(keyword)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        combined.append(keyword)
    return combined


# --- Recall additions (title census 2026-12-07) -------------------------------------------------
# Global engineering title families accepted for every employer in addition to its own include
# keywords (employer excludes still apply). Never a bare "engineer" substring match.
MEMBER_OF_TECHNICAL_STAFF = re.compile(r"\bmember\s+of\s+(?:the\s+)?technical\s+staff\b", re.IGNORECASE)
_SOFTWARE_FAMILIES = re.compile(
    r"\bsoftware\s+developers?\b"
    r"|\bsoftware\s+development\s+engineers?\b(?!.*\bin\s+test\b)"
    r"|\bapplication\s+(?:developer|engineer)s?\b"
    r"|\bproduct\s+engineers?\b"
    r"|\bmember\s+of\s+(?:the\s+)?technical\s+staff\b"
    # The job noun is just "Engineer" (optional seniority, level and team): "Senior Engineer - Payments".
    r"|^\s*(?:(?:senior|sr\.?|intermediate|mid(?:[-\s]level)?)\s+)?engineer(?:\s+(?:i{1,3}|iv|[1-4]))?\s*(?:[,\-\u2013\u2014:(|/]|$)",
    re.IGNORECASE,
)
_AI_FAMILIES = re.compile(
    r"\b(?:applied\s+ai|ai|llm|gen\s?ai|generative\s+ai|agentic(?:\s+ai)?|ai\s+agents?|agents?|"
    r"ai\s+(?:automation|application|integration|product))\s+(?:software\s+)?engineers?\b",
    re.IGNORECASE,
)
# A newly admitted family never admits specialist, customer-facing or other-occupation engineering, nor
# Lead titles (an excluded seniority downstream; existing keyword matches keep their current treatment).
_NEW_FAMILY_GUARD = re.compile(
    r"\blead\b|research|scientist|machine\s+learning|\bml\b|model\s+training|\bphd\b|data\s+engineer|analytics\s+engineer|"
    r"security|threat|detection|hardware|firmware|embedded|mechanical|electrical|civil|manufactur|robot|graphics|"
    r"gameplay|solutions?\b|implementation|forward[\s-]?deployed|\bfde\b|customer|client|field|pre-?sales|sales|"
    r"support|professional\s+services|technical\s+account|partner|advocate|developer\s+relations|evangelist|"
    r"salesforce|zendesk|servicenow|workday|netsuite|\bios\b|android|mobile|front[\s-]?end|\bqa\b|quality|"
    r"\bin\s+test\b|\bsdet\b|devops|\bsre\b|site\s+reliability|network|kernel|linux|test\s+engineer",
    re.IGNORECASE,
)
# API/Integration titles: admitted only with backend-integration evidence in an available description.
_INTEGRATION_FAMILY = re.compile(r"\b(?:api|integrations?)\s+(?:software\s+)?(?:engineer|developer)s?\b",
                                 re.IGNORECASE)
_BACKEND_INTEGRATION_EVIDENCE = re.compile(
    r"\b(?:rest(?:ful)?|apis?|microservices?|kafka|rabbitmq|message\s+(?:queue|broker)s?|event[-\s]driven|grpc|soap|"
    r"middleware|esb|mulesoft|apache\s+camel|integration\s+platform|ipaas|backend|back-end|java|kotlin|spring|"
    r"webhooks?|distributed\s+systems?)\b", re.IGNORECASE)
_CUSTOMER_FACING_EVIDENCE = re.compile(
    r"onboard\w*\s+(?:new\s+)?(?:customers|merchants|clients|users|partners)|escalations?|troubleshoot\w*|"
    r"pre-?sales|post-?sales|solutions?\s+(?:architects?|consult\w*)|client[-\s]facing|customer[-\s]facing|"
    r"professional\s+services|implementation\s+(?:projects?|consultants?|managers?)|technical\s+account|"
    r"support\s+tickets?|(?:resolv|debug)\w*\s+(?:user|customer|merchant)s?'?\s+(?:integration\s+)?(?:issues|code)|"
    r"go[-\s]live|customer\s+success|account\s+managers?|sales\s+(?:team|cycle|engineers?)", re.IGNORECASE)
MIN_BACKEND_INTEGRATION_EVIDENCE = 3
MAX_CUSTOMER_FACING_EVIDENCE = 1
# Exclusion words that name a department or product as often as an occupation.
CONTEXTUAL_EXCLUDE_KEYWORDS = frozenset({"support", "finance", "people", "marketing", "hr", "talent", "legal"})
_ENGINEERING_OCCUPATION = re.compile(
    r"\b(?:software|backend|back-end|platform|application|full[\s-]?stack|java|kotlin|ai)\s+(?:engineer|developer)s?\b"
    r"|\bsoftware\s+development\s+engineers?\b", re.IGNORECASE)
_CONTEXTUAL_OCCUPATION = re.compile(
    r"\btechnical\s+support\b|\bl[1-3]\s+support\b|\bsupport\s+(?:engineer|specialist|analyst|agent|representative|"
    r"associate|manager|lead)s?\b|\b(?:finance|financial|hr|people|talent|legal|marketing)\s+(?:analyst|manager|"
    r"partner|business\s+partner|specialist|coordinator|director|associate|counsel|recruiter|advisor|operations)s?\b",
    re.IGNORECASE)


def _above_seniority(title: str) -> bool:
    """Staff/Principal markers; "Member of Technical Staff" is a job title, not the Staff level."""
    return bool(matched_whole_words(normalize_title(MEMBER_OF_TECHNICAL_STAFF.sub(" ", title)),
                                    ABOVE_SENIORITY_TITLE_MARKERS))


def _excluded(title: str, company: TargetCompany) -> bool:
    hits = [keyword for keyword in exclude_title_keywords(company) if title_contains_keyword(title, keyword)]
    if not hits:
        return False
    if any(_normalized_phrase(keyword).strip() not in CONTEXTUAL_EXCLUDE_KEYWORDS for keyword in hits):
        return True
    # Only department/product words: "Software Engineer, Finance Platform" is engineering;
    # "Technical Support Engineer" or "Finance Analyst" is the occupation itself.
    return not _ENGINEERING_OCCUPATION.search(title) or bool(_CONTEXTUAL_OCCUPATION.search(title))


def admitted_by_recall_family(title: str) -> bool:
    """A census-confirmed engineering family outside the employer's own include keywords."""
    return bool((_SOFTWARE_FAMILIES.search(title) or _AI_FAMILIES.search(title)) and not _NEW_FAMILY_GUARD.search(title))


def integration_title_decision(vacancy: NormalizedVacancy) -> bool | None:
    """None when not an API/Integration title. Without a description (a title-only probe before the
    detail is converted) it is admitted provisionally and decided again on the full vacancy."""
    title = vacancy.title or ""
    if not _INTEGRATION_FAMILY.search(title) or _NEW_FAMILY_GUARD.search(title):
        return None
    text = (vacancy.description or "").strip()
    if not text or text.casefold() == title.strip().casefold():  # a probe falls back to the title
        return True
    return (len(_BACKEND_INTEGRATION_EVIDENCE.findall(text)) >= MIN_BACKEND_INTEGRATION_EVIDENCE
            and len(_CUSTOMER_FACING_EVIDENCE.findall(text)) <= MAX_CUSTOMER_FACING_EVIDENCE)


def passes_role_prefilter(vacancy: NormalizedVacancy, company: TargetCompany) -> bool:
    title = vacancy.title
    if _above_seniority(title):
        return False
    if _excluded(title, company):
        return False
    include = include_title_keywords(company)
    if not include or any_title_keyword_matches(title, include):
        return True
    if admitted_by_recall_family(title):
        return True
    return bool(integration_title_decision(vacancy))
