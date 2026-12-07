"""High-confidence repost detection for Target Companies (same job board only, no fuzzy matching).

A listing is a repost of an earlier identity when, on the same board, the employer,
normalized title, normalized employment location and the exact description hash
(``vacancy_description_hash``, already stored for every analysed vacancy) are all equal,
and the description is substantial. A shared requisition id or an identical
title/location alone is never enough: distinct team ads differ in their descriptions
and are kept. Only reposts of identities that were delivered, applied to or skipped are
suppressed; anything ambiguous is preserved. Deterministic; no requests, no LLM.

Cross-title equivalence (current listings only; nothing new is persisted): two listings on the
same board are the same vacancy when the employer, normalized location, equivalent title
("Software Developer" = "Software Engineer", "Sr." = "Senior", punctuation ignored; team,
specialization, seniority and level words must match) and the description after removing only
explicit recruitment/application-process boilerplate lines are all equal. A boilerplate line that
also carries numbers, compensation, seniority, location, remote, sponsorship or eligibility words is
kept. When in doubt a sentence is kept: false negatives are preferred to suppressing a genuine role.
"""
from __future__ import annotations

import hashlib
import re

from app.company_watch.analysis_cache import vacancy_description_hash

MIN_DESCRIPTION_CHARS = 200


def _norm(text: str | None) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", (text or "").casefold()).split())


def repost_key(*, source: str, company: str | None, title: str | None, location: str | None,
               description_hash: str) -> tuple[str, str, str, str, str]:
    return (source, _norm(company), _norm(title), _norm(location), description_hash)


def key_for(vacancy) -> tuple[str, str, str, str, str] | None:
    """None when the description is too short to identify a vacancy reliably."""
    if len((vacancy.description or "").strip()) < MIN_DESCRIPTION_CHARS:
        return None
    return repost_key(source=vacancy.source, company=vacancy.company, title=vacancy.title, location=vacancy.location,
                      description_hash=vacancy_description_hash(vacancy))


def find_protected_original(vacancy, index: dict, is_protected) -> tuple[str, str] | None:
    """(source, external_id) of a different, already delivered/applied/skipped identity with the same key."""
    key = key_for(vacancy)
    if key is None:
        return None
    for identity in sorted(index.get(key, ())):
        if identity != str(vacancy.external_id) and is_protected(vacancy.source, identity):
            return vacancy.source, identity
    return None


# --- cross-title equivalence -----------------------------------------------------------------
_TITLE_SYNONYMS = ((re.compile(r"\bsoftware developers?\b"), "software engineer"), (re.compile(r"\bsr\b"), "senior"))
# Explicit recruitment, application-process and administrative boilerplate (never by frequency).
_RECRUITMENT_BOILERPLATE = re.compile(
    r"^interested\??$|^find out more:?$|^interested\? find out more:?$|interested in more than one role|"
    r"apply for just one|submit multiple applications|continue your recruitment journey|"
    r"discuss this with your recruiter|fair and consistent interview process|^#li-[a-z0-9]+$|"
    r"equal (?:employment )?opportunit(?:y|ies) employer|reasonable accommodations? (?:during|in) the (?:application|"
    r"interview|hiring) process|applicants? will receive consideration for employment|privacy notice for (?:applicants|candidates)")
_PROTECTED = re.compile(
    r"\d|[£$€]|\b(?:junior|senior|staff|principal|lead|level|ii|iii|iv|mid|years?|countr\w*|remote|hybrid|on-?site|office|"
    r"based|located|location|relocat\w*|visa|sponsor\w*|eligib\w*|authori[sz]\w*|citizen\w*|residen\w*|right to work)\b")


def equivalent_title(title: str | None) -> str:
    normalized = _norm(title)
    for pattern, replacement in _TITLE_SYNONYMS:
        normalized = pattern.sub(replacement, normalized)
    return normalized


def _clean(text: str) -> str:
    text = (text.casefold().replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"')
            .replace("\u201d", '"').replace("\u2013", "-").replace("\u2014", "-").replace("\xa0", " "))
    return " ".join(text.split())


def substantive_description(description: str | None) -> str:
    """The description without explicit recruitment boilerplate lines/sentences (kept when uncertain)."""
    kept = []
    for line in (description or "").splitlines():
        for sentence in re.split(r"(?<=[.!?])\s+", _clean(line)):
            if sentence and (not _RECRUITMENT_BOILERPLATE.search(sentence) or _PROTECTED.search(sentence)):
                kept.append(sentence)
    return "\n".join(kept)


def equivalence_key(vacancy) -> tuple[str, str, str, str, str] | None:
    if len((vacancy.description or "").strip()) < MIN_DESCRIPTION_CHARS:
        return None
    body = substantive_description(vacancy.description)
    return (vacancy.source, _norm(vacancy.company), equivalent_title(vacancy.title), _norm(vacancy.location),
            hashlib.sha256(body.encode("utf-8")).hexdigest())


def equivalence_index(vacancies) -> dict[tuple, list]:
    """Current listings grouped by equivalence key (built per cycle; not persisted)."""
    index: dict[tuple, list] = {}
    for vacancy in vacancies:
        key = equivalence_key(vacancy)
        if key is not None:
            index.setdefault(key, []).append(vacancy)
    return index


def find_protected_equivalent(vacancy, index: dict, *, is_protected, protected_original) -> tuple[str, str] | None:
    """A different current listing with the same equivalence key that was delivered, applied to or skipped,
    or is a confirmed repost of such an identity."""
    key = equivalence_key(vacancy)
    if key is None:
        return None
    for other in sorted(index.get(key, ()), key=lambda v: str(v.external_id)):
        if str(other.external_id) == str(vacancy.external_id):
            continue
        if is_protected(other.source, str(other.external_id)) or protected_original(other) is not None:
            return other.source, str(other.external_id)
    return None
