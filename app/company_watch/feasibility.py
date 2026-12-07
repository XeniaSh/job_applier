from __future__ import annotations

from dataclasses import dataclass
import re

FEASIBILITY_LIKELY = "LIKELY"
FEASIBILITY_UNCLEAR = "UNCLEAR"
FEASIBILITY_UNLIKELY = "UNLIKELY"
FEASIBILITY_LABELS = (FEASIBILITY_LIKELY, FEASIBILITY_UNCLEAR, FEASIBILITY_UNLIKELY)

_YES_VALUES = frozenset({"yes", "y", "true", "available", "provided", "supported", "offered"})
_NO_VALUES = frozenset({"no", "n", "false", "unavailable", "unsupported", "none"})
_UNKNOWN_VALUES = frozenset({"", "unknown", "null", "none", "n/a", "na", "unspecified", "not specified"})

_VISA_YES_MARKERS = (
    "visa sponsorship",
    "sponsorship available",
    "sponsorship provided",
    "we sponsor",
    "will sponsor",
    "can sponsor",
    "visa support",
    "sponsors visas",
    "sponsorship for",
)
_VISA_NO_MARKERS = (
    "no visa sponsorship",
    "no sponsorship",
    "cannot sponsor",
    "can't sponsor",
    "unable to sponsor",
    "not able to sponsor",
    "does not sponsor",
    "do not sponsor",
    "will not sponsor",
    "won't sponsor",
    "not offering visa",
    "without visa sponsorship",
    "without the need for visa sponsorship",
    "without the need for sponsorship",
    "visa sponsorship is not available",
    "visa sponsorship is not provided",
    "visa sponsorship is not offered",
    "sponsorship not available",
    "do not provide visa sponsorship",
    "cannot offer visa sponsorship",
    "do not offer relocation support or visa sponsorship",
    "unable to support relocation or visa sponsorship",
    "визовая поддержка не предоставляется",
    "не предоставляем визовую поддержку",
)
_RELOCATION_YES_MARKERS = (
    "relocation support",
    "relocation package",
    "relocation assistance",
    "relocation provided",
    "relocation bonus",
    "help with relocation",
    "we offer relocation",
    "relocation is provided",
    "full relocation",
)
# "work from anywhere" / "anywhere in the world" also appear in product slogans ("teams work together from
# anywhere in the world"), company visions, perks ("work from anywhere for up to 4 weeks") and relocation
# offers. They count as worldwide remote employment only in a sentence about where this role is done.
_STRONG_WORLDWIDE = re.compile(r"\b(?:remote worldwide|worldwide remote|globally remote|remote[- ]first globally|"
                               r"remote globally|remote contractors worldwide|(?:we )?hir(?:e|ing) globally)\b")
_WEAK_WORLDWIDE = re.compile(r"\b(?:work from (?:\(almost\) )?anywhere|anywhere in the world)\b")
_ROLE_LOCATION_CUE = re.compile(r"\b(?:this (?:role|position|job)|you (?:can|may|will) (?:\w+ ){0,3}(?:work|be based|live)|"
                                r"(?:be )?based anywhere|located anywhere|remote|hire|hiring|candidates|applicants)\b")
_NOT_EMPLOYMENT_CONTEXT = re.compile(r"\b(?:for up to|weeks?|days?|per year|a year|empowers?|vision|mission|platform|"
                                     r"customers?|users?|entrepreneurs?|businesses|community|relocat\w*|endpoints?|"
                                     r"allowance|membership|devices?)\b")
# "remote worldwide ... in the US" / "work from anywhere within Canada" is country-limited, never worldwide.
_SCOPED = re.compile(r"\b(?:in|within|across|from) (?:the )?(?:us|u\.s\.?|usa|united states|uk|united kingdom|canada|"
                     r"europe|eu|emea|apac|latam|americas|[a-z]+ (?:time ?zones?|hours))\b")


def worldwide_remote_evidence(text: str) -> bool:
    """Explicit worldwide remote employment in the posting text (lower-cased)."""
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text or ""):
        strong, weak = _STRONG_WORLDWIDE.search(sentence), _WEAK_WORLDWIDE.search(sentence)
        if not strong and not weak:
            continue
        if _SCOPED.search(sentence[(strong or weak).end():]):
            continue
        if strong or (_ROLE_LOCATION_CUE.search(sentence) and not _NOT_EMPLOYMENT_CONTEXT.search(sentence)):
            return True
    return False


_WORK_AUTH_REQUIRED_MARKERS = (
    "must be authorized to work",
    "must have authorization to work",
    "must have the right to work",
    "must already be eligible to work",
    "must be eligible to work",
    "legal right to work",
    "us work authorization required",
    "work authorization required",
    "work authorisation required",
    "citizens only",
    "permanent residents only",
    "permanent resident only",
)

# Only explicit restrictions, never a job's address or the candidate's location.
# Unknown country compatibility is a manual check, not a factual rejection.
_GEOGRAPHIC_RESTRICTIONS = re.compile(
    r"\b(?:must|need to|required to) (?:already |currently )?"
    r"(?:be based|be located|live|reside|be resident|be physically located) (?:in|within)\b|"
    r"\b(?:only (?:hire|hiring|employ|accept) (?:candidates |applicants |applications |people )?(?:in|from|within)|hiring is limited to|"
    r"remote (?:work|working) (?:is )?(?:limited|restricted) to)\b|"
    r"\b(?:remote|work(?:ing)? remotely) (?:only (?:in|from)|within)\b|"
    r"\b(?:us|usa|uk|eu|eea|europe|russia|new zealand|australia|canada) (?:residents? )?only\b|"
    r"\b(?:allowed|eligible|excluded|supported) countries\b|"
    r"\b(?:residents|local candidates) only\b|"
    r"\bonly considering local candidates\b|"
    r"\bonly (?:consider(?:ing)?|hir(?:e|ing)|accept(?:ing)?) (?:us|united states)[ -]based (?:applicants?|candidates?)\b|"
    r"\b(?:us|united states)[ -]based (?:applicants?|candidates?) only\b|"
    r"\b(?:except|excluding) (?:the )?(?:us|usa|uk|eu|russia|belarus)\b|"
    r"\b(?:not (?:(?:offer |support )(?:a )?|a )?(?:worldwide|globally remote|work[- ]from[- ]anywhere)|cannot work from anywhere)\b|"
    r"(?:удал[её]н\w* (?:работа )?только (?:из|в|по)|"
    r"только (?:на территории|из|в) (?:рф|россии|казахстана|узбекистана)|"
    r"(?:необходимо|нужно|обязательно) прожива\w*|кроме (?:рф|россии|рб|беларуси))",
    re.IGNORECASE,
)

_RUSSIAN_GEOGRAPHIC_RESTRICTIONS = re.compile(
    r"(?:строго|только|проживание|нахождение|работа|работать|удал[её]нно,?)\s+вне (?:РФ|РБ|России|Беларуси)\b|"
    r"(?:только|исключительно) (?:из|в|на территории) (?:РФ|РБ|России|Беларуси|Казахстана|Узбекистана)\b|"
    r"(?:требуется|необходимо|обязательно|только) (?:гражданство|граждане|резидентство|резиденты) (?:РФ|РБ|России|Беларуси)\b",
    re.IGNORECASE,
)
_EXPLICIT_WORK_AUTH = re.compile(
    r"\b(?:must|need to|required to)\b.{0,40}\b(?:authori[sz](?:ed|ation)|right|eligible).{0,20}\bwork\b|"
    r"\bwork authori[sz]ation (?:is )?required\b|\b(?:citizens|permanent residents?) only\b|"
    r"\b(?:existing |valid |current )?work permit (?:is )?required\b|"
    r"\b(?:require|must have|need) (?:an? |the |existing |valid |current )*(?:work permit|work authori[sz]ation|right to work)\b|"
    r"\b(?:must|need to|required to)\b.{0,40}\b(?:working|work) rights\b|"
    r"\b(?:existing|unrestricted|full|current|valid) (?:[a-z]{2,15} )?(?:working|work) rights\b|"
    r"(?:требуется|необходимо|обязательно).{0,35}(?:разрешени\w*|прав\w*) на работу",
    re.IGNORECASE,
)


# Extracted location entries only signal a possible limit when they say so.
# An advertised office city ("london", "офис в ташкенте"), a work mode
# ("hybrid", "on-site") or a worldwide phrase is not an employment restriction.
_RESTRICTION_SEMANTICS = re.compile(
    r"\bonly\b|\bmust\b|requir|\bresid|\bbased\b|\bwithin\b|citizen|authori[sz]|right to work|eligib|"
    r"\bvisas?\b|permit|time ?zones?|overlap|\blocated\b|\bliving\b|\bexcept\b|exclud|"
    r"только|граждан|резидент|разрешени|прожива|часов\w* пояс|кроме",
    re.IGNORECASE,
)
_UNRESTRICTED_PHRASE = re.compile(
    r"worldwide|anywhere|\bglobal(?:ly)?\b|любой точки мира|из любой стран|по всему миру", re.IGNORECASE)
_NEGATED_SCOPE = re.compile(r"\bnot\b|\bexcept\b|exclud|кроме|\bне\b", re.IGNORECASE)
_ADVERTISED_REMOTE = re.compile(r"\bremote\b|удал[её]н", re.IGNORECASE)


def unverified_restriction_signals(restrictions: list[str]) -> list[str]:
    """Extracted entries stating a limit (not an advertised location or work mode)."""
    signals = []
    for item in restrictions:
        text = " ".join(str(item).split())
        if not text or not _RESTRICTION_SEMANTICS.search(text):
            continue
        if _UNRESTRICTED_PHRASE.search(text) and not _NEGATED_SCOPE.search(text):
            continue
        signals.append(text)
    return signals


def is_advertised_remote_location(location: str | None) -> bool:
    """Location advertises remote work with a place, e.g. "Germany (Remote)".

    This is the advertised arrangement only: it is neither an evidenced
    geographic restriction nor evidence of worldwide remote eligibility.
    """
    text = (location or "").strip()
    stripped = _ADVERTISED_REMOTE.sub("", text).strip(" ()-–,·•")
    return bool(_ADVERTISED_REMOTE.search(text)) and bool(stripped) and not _UNRESTRICTED_PHRASE.search(text)


# "Must be based/located in X" asks for presence (relocation can satisfy it); "must already/currently be
# based in X", residents-only, remote-within and work-rights wording restrict who can be employed.
_LOCAL_PRESENCE = re.compile(
    r"\b(?:must|need to|required to) (?:be based|be located|live|reside|be resident|be physically located) (?:in|within)\b",
    re.IGNORECASE)

# Sponsorship and relocation statements: negation or conditions near the term decide the meaning.
_SPONSOR_TERM = re.compile(r"\bsponsor\w*|\bvisas?\b|work permit|визов\w*|\bвиз(?:а|ы|у|е|ой|ам|ами|ах)?\b",
                           re.IGNORECASE)
_RELOCATION_TERM = re.compile(r"\brelocat\w*|релокац\w*|переезд\w*", re.IGNORECASE)
_NEGATION = re.compile(
    r"\b(?:no|not|unable|cannot|can't|won't|don't|doesn't|isn't|aren't|without|neither|nor|never|unfortunately)\b|"
    r"n't\b|\bне\b|\bнет\b|\bбез\b|отсутств\w*|не предоставля\w*", re.IGNORECASE)
_CONDITIONAL = re.compile(r"\b(?:may|might|could|possibly|potentially|case[- ]by[- ]case|where (?:possible|applicable)|"
                          r"for (?:the right|exceptional) candidates?|can be discussed|negotiable)\b|возможн\w*|обсужда\w*",
                          re.IGNORECASE)
_QUESTION = re.compile(r"\b(?:do|will|would) you (?:now or in the future )?(?:require|need)\b|"
                       r"\bare you (?:legally )?(?:authori[sz]ed|eligible)\b", re.IGNORECASE)
_POSITIVE_SPONSOR = re.compile(
    r"\b(?:we|company|employer|they) (?:can |will |do |are able to |happily )?(?:sponsor|offer|provide|support)\b|"
    r"sponsorship (?:is |will be )?(?:available|provided|offered|supported)|visa (?:sponsorship|support) (?:is )?"
    r"(?:available|provided|offered)|(?:offer|provide|providing|including|with) (?:full )?(?:visa|work permit)"
    r"(?: sponsorship| support)?|sponsors? visas|визов\w* поддержк\w*|помо\w*[^.]{0,30}\bвиз\w*", re.IGNORECASE)
_POSITIVE_RELOCATION = re.compile(
    r"relocation (?:support|package|assistance|bonus|allowance|budget|is provided|provided|help)|"
    r"(?:help|support|assist)\w* (?:you )?with (?:your )?relocation|we offer relocation|full relocation|"
    r"relocat\w* (?:is )?(?:available|offered|covered)|помо\w*.{0,20}(?:релокац|переезд)|релокац\w* (?:предоставля|оплачива)",
    re.IGNORECASE)


_EXPORT_CONTROL = re.compile(r"\bexport\b|licen[cs]e|\bITAR\b|\bEAR\b|deemed export|sanction", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", text or "") if s.strip()]


def scan_statement(text: str, term: re.Pattern, positive: re.Pattern) -> tuple[str, str]:
    """("yes" / "no" / "unknown", evidence) for sponsorship or relocation wording.

    A refusal needs a negation near the term ("unable to offer visa sponsorship", "applicants
    requiring sponsorship will not be considered", "no relocation assistance"). Conditional
    wording ("may be available") and application questions ("Will you require sponsorship?")
    are not offers. A plain mention is not an offer either.
    """
    offered = conditional = ""
    for sentence in _sentences(text):
        if not term.search(sentence) or _QUESTION.search(sentence) or sentence.rstrip().endswith("?"):
            continue
        if _EXPORT_CONTROL.search(sentence):
            continue  # "sponsorship for an export license" is not visa sponsorship
        # A negation counts only within its own clause ("relocation support but cannot sponsor visas").
        for clause in re.split(r",?\s+\b(?:but|however|whereas|while|although|though)\b|\s+[–—-]\s+|,\s*а\s|,\s*но\s",
                               sentence, flags=re.IGNORECASE):
            for match in term.finditer(clause):
                window = clause[max(0, match.start() - 60):match.end() + 45]
                # "Sponsorship not specified/mentioned" states missing information, not a refusal.
                window = re.sub(r"\b(?:not|isn't|is not)\s+(?:yet\s+)?(?:specified|mentioned|stated|listed|known|"
                                r"disclosed|clear|confirmed|provided in (?:the|this) (?:ad|posting))\b|не указан\w*|"
                                r"\bno\b[^.]{0,40}\b(?:visa|sponsorship)\s+(?:information|details|info)\b",
                                " ", window, flags=re.IGNORECASE)
                if _NEGATION.search(window):
                    return "no", sentence.strip()[:200]
        if _CONDITIONAL.search(sentence):
            conditional = conditional or sentence.strip()[:200]
        elif positive.search(sentence):
            offered = offered or sentence.strip()[:200]
    if offered:
        return "yes", offered
    return "unknown", conditional


def _verified_restrictions(text: str, location: str) -> tuple[list[str], bool]:
    """Source wording, not copied extraction flags or an employer's address."""
    geography = []
    for pattern in (_GEOGRAPHIC_RESTRICTIONS, _RUSSIAN_GEOGRAPHIC_RESTRICTIONS):
        for match in pattern.finditer(text):
            # Export licensing lists are not hiring/residence requirements.
            context = text[max(0, match.start() - 120):match.end() + 120]
            if match.group().lower().endswith("countries") and re.search(r"export.control|sanction|licens", context, re.I):
                continue
            if (pattern is _GEOGRAPHIC_RESTRICTIONS and _LOCAL_PRESENCE.fullmatch(match.group().strip())
                    and not _remote_context(text, location)):
                continue  # presence for an office/hybrid role; reported separately by local_presence()
            geography.append(re.split(r"[.;\n]", text[match.start():], maxsplit=1)[0][:240].strip())
    if re.search(r"\bremote\s*[-–,:()]\s*(?:united states|us|usa)\b", location, re.I):
        geography.append(location)
    authorization = any(not re.search(r"\b(?:no|not|without)\s*$", text[max(0, m.start() - 12):m.start()], re.I)
                        for m in _EXPLICIT_WORK_AUTH.finditer(text))
    return list(dict.fromkeys(geography)), authorization


_REMOTE_CONTEXT = re.compile(r"\bremote\b|work from anywhere|worldwide|anywhere in the world|удал[её]н", re.IGNORECASE)


def _remote_context(text: str, location: str = "") -> bool:
    """For a remote role, "must be based in X" limits where it may be done: a scope restriction."""
    return bool(_REMOTE_CONTEXT.search(f"{text} {location}"))


def local_presence(text: str, location: str = "") -> list[str]:
    """Office/hybrid roles that must be done from a place ("must be based in Auckland"): relocation can satisfy it."""
    if _remote_context(text, location):
        return []
    return list(dict.fromkeys(re.split(r"[.;\n]", text[m.start():], maxsplit=1)[0][:240].strip()
                              for m in _LOCAL_PRESENCE.finditer(text or "")))


@dataclass(frozen=True)
class ApplicationFeasibility:
    label: str
    visa_sponsorship: str
    relocation_support: str
    remote_type: str
    work_authorization_requirement: str
    language_requirements: list[str]
    location_restrictions: list[str]
    warnings: list[str]
    alternative_remote_route: bool = False
    geographic_restriction_verified: bool = False
    work_authorization_verified: bool = False
    unverified_restriction_flags: bool = False
    local_presence_required: bool = False  # relocation can satisfy it; not a work-rights restriction
    local_presence_evidence: tuple[str, ...] = ()
    sponsorship_evidence: str = ""  # the sentence behind the sponsorship value (empty when not stated)
    relocation_evidence: str = ""


def assess_application_feasibility(
    *,
    vacancy_text: str = "",
    location: str | None = None,
    visa_sponsorship: str = "unknown",
    relocation_support: str = "unknown",
    remote_type: str = "unknown",
    work_authorization_requirement: str = "unknown",
    language_requirements: list[str] | None = None,
    location_restrictions: list[str] | None = None,
    alternative_remote_route: bool | None = None,
) -> ApplicationFeasibility:
    restrictions, verified_auth = _verified_restrictions(vacancy_text, location or "")
    unverified = ((_normalize_work_auth(work_authorization_requirement) == "required" and not verified_auth)
                  or (_normalize_remote(remote_type) == "country_limited" and not restrictions
                      and not is_advertised_remote_location(location))
                  or (bool(unverified_restriction_signals(location_restrictions or [])) and not restrictions))
    combined = " ".join(
        part
        for part in (
            vacancy_text,
            location or "",
        )
        if part
    ).lower()

    source_text = " ".join(part for part in (vacancy_text, location or "") if part)
    scanned_visa, visa_evidence = scan_statement(source_text, _SPONSOR_TERM, _POSITIVE_SPONSOR)
    if scanned_visa == "unknown" and _scan_ternary(combined, (), _VISA_NO_MARKERS) == "no":
        scanned_visa = "no"  # explicit legacy refusal phrases
    scanned_relocation, relocation_evidence = scan_statement(source_text, _RELOCATION_TERM, _POSITIVE_RELOCATION)
    visa = _merge_ternary(visa_sponsorship, scanned_visa)
    relocation = _merge_ternary(relocation_support, scanned_relocation)
    presence = local_presence(vacancy_text, location or "")
    remote = _merge_remote("unknown" if _normalize_remote(remote_type) == "country_limited" and not restrictions
                           else remote_type, combined, geographically_restricted=bool(restrictions))
    work_auth = "required" if verified_auth else "unknown"
    languages = [item for item in (language_requirements or []) if item.strip()]
    if alternative_remote_route is None:
        alternative_remote_route = (
            remote == "worldwide"
            or (bool(restrictions) and _normalize_remote(remote_type) == "country_limited"
                and bool(re.search(r"\bremote\b|удал[её]н", combined)))
            or bool(re.search(r"\bremote (?:worldwide|contractors?|work|role|within|only|from)\b|"
                              r"\bwork remotely\b|удал[её]н\w* работ", combined))
            or worldwide_remote_evidence(combined)
        )

    label, warnings = _classify(
        visa=visa,
        relocation=relocation,
        remote=remote,
        work_auth=work_auth,
        languages=languages,
        location=location,
        location_limited=has_location_limits(restrictions),
        alternative_remote_route=alternative_remote_route,
    )
    if unverified:
        warnings.append("Cached/extracted restriction flags are unverified; confirm posting/employment eligibility")
        if label == FEASIBILITY_LIKELY:
            label = FEASIBILITY_UNCLEAR
    return ApplicationFeasibility(
        label=label,
        visa_sponsorship=visa,
        relocation_support=relocation,
        remote_type=remote,
        work_authorization_requirement=work_auth,
        language_requirements=languages,
        location_restrictions=restrictions,
        warnings=warnings,
        alternative_remote_route=alternative_remote_route,
        geographic_restriction_verified=bool(restrictions),
        work_authorization_verified=verified_auth,
        unverified_restriction_flags=bool(unverified),
        local_presence_required=bool(presence),
        local_presence_evidence=tuple(presence),
        sponsorship_evidence=visa_evidence,
        relocation_evidence=relocation_evidence,
    )


def _classify(
    *,
    visa: str,
    relocation: str,
    remote: str,
    work_auth: str,
    languages: list[str],
    location: str | None,
    location_limited: bool = False,
    alternative_remote_route: bool = False,
) -> tuple[str, list[str]]:
    warnings: list[str] = []
    explicit_local_block = visa == "no" and remote != "worldwide" and not alternative_remote_route

    if explicit_local_block:
        if work_auth == "required":
            warnings.append("local work authorization required")
        if visa == "no":
            warnings.append("visa sponsorship not offered")
        if location:
            warnings.append(f"check eligibility for {location.strip()}")
        return FEASIBILITY_UNLIKELY, warnings

    if (work_auth == "required" or remote == "country_limited" or location_limited
            or (visa == "no" and alternative_remote_route and remote != "worldwide")):
        # No country-specific candidate facts are available in this layer.
        # Even positive marketing/sponsorship cannot settle a conflicting limit.
        warnings.append(
            "visa/relocation not mentioned; check manually" if visa == "unknown" and relocation == "unknown"
            else "country/work-authorization compatibility requires confirmation"
        )
        if remote == "country_limited":
            warnings.append("explicit geographic hiring restriction; check compatibility manually")
        if work_auth == "required":
            warnings.append("existing local work authorization requires confirmation")
        return FEASIBILITY_UNCLEAR, warnings

    likely_signals: list[str] = []
    if visa == "yes":
        likely_signals.append("visa sponsorship mentioned")
    if relocation == "yes":
        likely_signals.append("relocation support mentioned")
    if remote == "worldwide":
        likely_signals.append("remote worldwide")
    if likely_signals:
        return FEASIBILITY_LIKELY, likely_signals

    warnings.append("visa/relocation not mentioned; check manually")
    if location:
        warnings.append(f"location is {location.strip()}")
    if languages:
        warnings.append("language requirements: " + ", ".join(languages[:3]))
    return FEASIBILITY_UNCLEAR, warnings


def has_location_limits(restrictions: list[str]) -> bool:
    """Unparsed location/timezone limits need confirmation, not invented rights."""
    unrestricted = {"worldwide", "remote worldwide", "worldwide remote", "global", "anywhere"}
    return any(item.strip().casefold() not in unrestricted for item in restrictions if item.strip())


def _normalize_ternary(value: str | None) -> str:
    text = " ".join((value or "").strip().lower().replace("_", " ").split())
    if text in _UNKNOWN_VALUES:
        return "unknown"
    if text in _YES_VALUES:
        return "yes"
    if text in _NO_VALUES:
        return "no"
    if text.startswith("yes"):
        return "yes"
    if text.startswith("no"):
        return "no"
    return "unknown"


def _normalize_remote(value: str | None) -> str:
    text = " ".join((value or "").strip().lower().replace("-", " ").replace("_", " ").split())
    if text in _UNKNOWN_VALUES:
        return "unknown"
    if "worldwide" in text or "anywhere" in text or text == "global":
        return "worldwide"
    if "hybrid" in text:
        return "hybrid"
    if "onsite" in text or "on site" in text or "office" == text:
        return "onsite"
    if "country" in text or "region" in text:
        return "country_limited"
    if text == "remote":
        return "unknown"
    return "unknown"


def _normalize_work_auth(value: str | None) -> str:
    text = " ".join((value or "").strip().lower().replace("-", " ").replace("_", " ").split())
    if text in _UNKNOWN_VALUES:
        return "unknown"
    if text in {"required", "must", "yes"}:
        return "required"
    if text in {"not required", "not_required", "no"}:
        return "not_required"
    if "not required" in text:
        return "not_required"
    if "required" in text:
        return "required"
    return "unknown"


def _scan_ternary(text: str, yes_markers: tuple[str, ...], no_markers: tuple[str, ...]) -> str:
    if any(marker in text for marker in no_markers):
        return "no"
    if any(marker in text for marker in yes_markers):
        return "yes"
    return "unknown"


def _merge_ternary(extracted: str, scanned: str) -> str:
    extracted_norm = _normalize_ternary(extracted)
    if scanned == "no" or extracted_norm == "no":
        return "no"
    if extracted_norm == "yes" or scanned == "yes":
        return "yes"
    return "unknown"


def _merge_remote(extracted: str, text: str, *, geographically_restricted: bool | None = None) -> str:
    extracted_norm = _normalize_remote(extracted)
    restricted = geographically_restricted if geographically_restricted is not None else bool(_GEOGRAPHIC_RESTRICTIONS.search(text))
    if restricted:
        return "country_limited"
    if extracted_norm in {"country_limited", "hybrid", "onsite"}:
        return extracted_norm
    if extracted_norm == "worldwide" or worldwide_remote_evidence(text):
        return "worldwide"
    if extracted_norm != "unknown":
        return extracted_norm
    if "hybrid" in text:
        return "hybrid"
    if any(marker in text for marker in ("on-site", "onsite", "on site", "in-office")):
        return "onsite"
    return "unknown"


def _merge_work_auth(extracted: str, text: str) -> str:
    extracted_norm = _normalize_work_auth(extracted)
    scanned = "required" if any(marker in text for marker in _WORK_AUTH_REQUIRED_MARKERS) else "unknown"
    if extracted_norm == "required" or scanned == "required":
        return "required"
    if extracted_norm == "not_required":
        return "not_required"
    return "unknown"
