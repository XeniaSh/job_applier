"""Application language: the language of the employer's application, not of the listing that found it.

Evidence, strongest first:
1. an explicit resume/application-language requirement in the vacancy;
2. the verified original employer posting or application form (used only where it can be retrieved
   without restricted pages: Habr's external-application redirect is disallowed by robots.txt);
3. the original vacancy content (a direct employer posting, or an aggregator listing the employer
   wrote for an application on the aggregator itself);
4. the aggregator listing as a fallback when the application happens on the employer's own site:
   the listing may be a translation, so the result is marked unverified and explained.

A company name, a foreign domain or an English job title alone is never evidence. The candidate-facing
Telegram interface language is separate and never changes here.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

_ENGLISH_REQUIRED = re.compile(r"(?:resume|cv|application)\s+(?:must be |in )*(?:english)|резюме\s+на\s+английском", re.I)
_RUSSIAN_REQUIRED = re.compile(r"(?:resume|cv|application)\s+(?:must be |in )*russian|резюме\s+на\s+русском", re.I)
_METADATA_LINE = re.compile(
    r"\s*(?:company|location|url|source|external[_ ]id|published(?:_at)?|employment)\s*:", re.I)

# Countries where a Russian-language application is the ordinary case for a Russian listing.
RUSSIAN_LANGUAGE_COUNTRIES = frozenset(name.casefold() for name in (
    "Россия", "Russia", "Russian Federation", "Беларусь", "Belarus", "Казахстан", "Kazakhstan",
    "Кыргызстан", "Киргизия", "Kyrgyzstan", "Узбекистан", "Uzbekistan", "Таджикистан", "Tajikistan",
    "Армения", "Armenia"))


@dataclass(frozen=True)
class ApplicationLanguage:
    language: str  # "ru" or "en"
    basis: str  # explicit_requirement | vacancy_content | posting_country | listing_fallback
    verified: bool
    note: str | None = None


def posting_text(text: str) -> str:
    """The posting itself, without metadata lines (company, location, URL...)."""
    return "\n".join(line for line in text.splitlines() if not _METADATA_LINE.match(line))


def explicit_application_language(text: str) -> str | None:
    if _ENGLISH_REQUIRED.search(text):
        return "en"
    if _RUSSIAN_REQUIRED.search(text):
        return "ru"
    return None


def content_language(text: str) -> str:
    """Russian when the posting is substantially written in Russian, otherwise English."""
    cyrillic = len(re.findall(r"[а-яё]", text, re.I))
    letters = len(re.findall(r"[^\W\d_]", text))
    return "ru" if cyrillic >= 40 and cyrillic / max(letters, 1) >= .2 else "en"


def resolve_application_language(text: str, *, external_application: bool = False,
                                 posting_country: str | None = None) -> ApplicationLanguage:
    """``external_application``: the listing comes from an aggregator but the application is made on the
    employer's own site, so the listing is not verified as the original posting or form.
    ``posting_country``: the job posting's country names (comma separated), when the source states them."""
    text = posting_text(text)
    explicit = explicit_application_language(text)
    if explicit:
        return ApplicationLanguage(explicit, "explicit_requirement", True)
    listing = content_language(text)
    if not external_application:
        return ApplicationLanguage(listing, "vacancy_content", True)
    countries = [c.strip() for c in (posting_country or "").split(",") if c.strip()]
    if listing == "ru" and countries and not any(c.casefold() in RUSSIAN_LANGUAGE_COUNTRIES for c in countries):
        return ApplicationLanguage("en", "posting_country", False, (
            "Application language not verified: the application is on the employer's site for a job in "
            f"{', '.join(countries)}, and the Russian listing is likely a translation. An English resume is "
            "assumed; check the original posting (Other profile is available)."))
    return ApplicationLanguage(listing, "listing_fallback", False, (
        "Application language not verified: the application is on the employer's own site; the listing "
        f"language ({listing.upper()}) is used. Check the original posting (Other profile is available)."))


def apply_application_language(evaluation, *, text: str, external_application: bool = False,
                               posting_country: str | None = None, profiles=None):
    """Evaluation whose resume follows the resolved application language (same specialization, Russian vs
    international market). Only external applications are re-decided: otherwise the analyzer already used
    the vacancy content. New Zealand, research and unknown resumes are never switched."""
    if not external_application or evaluation is None:
        return evaluation
    from app.resume_policy import localize_resume_variant, normalize_resume_variant_id

    resolved = resolve_application_language(text, external_application=True, posting_country=posting_country)
    update = {"application_language": resolved.language, "application_language_note": resolved.note}
    variant = evaluation.resume_variant or normalize_resume_variant_id(evaluation.recommended_resume.value)
    localized = localize_resume_variant(variant, resolved.language, profiles) if variant else None
    if localized is not None:
        new_variant, warning, note = localized
        update["resume_variant"] = new_variant
        update["resume_variant_reason"] = " ".join(filter(None, (
            evaluation.resume_variant_reason, f"Application language: {resolved.language} ({resolved.basis}).", note)))
        if warning:
            update["resume_selection_warning"] = warning
    return evaluation.model_copy(update=update)
