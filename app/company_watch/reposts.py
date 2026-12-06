"""High-confidence repost detection for Target Companies (same job board only, no fuzzy matching).

A listing is a repost of an earlier identity when, on the same board, the employer,
normalized title, normalized employment location and the exact description hash
(``vacancy_description_hash``, already stored for every analysed vacancy) are all equal,
and the description is substantial. A shared requisition id or an identical
title/location alone is never enough: distinct team ads differ in their descriptions
and are kept. Only reposts of identities that were delivered, applied to or skipped are
suppressed; anything ambiguous is preserved. Deterministic; no requests, no LLM.
"""
from __future__ import annotations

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
