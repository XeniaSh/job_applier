"""Advisory salary estimate for one delivered vacancy (on demand only).

Never used for filtering, routing, quotas or discovery, and never calls an LLM
or a paid salary service. Source priority:
1. salary stated by the employer in the stored vacancy data (shown as stated: a
   single figure or an open-ended range never gets an invented bound);
2. (employer-specific salary evidence: none is stored, so none is claimed);
3. a verified market benchmark for the vacancy's country, role and seniority;
4. a broader benchmark (other role family, all levels or an ungraded role title),
   labelled approximate.
Otherwise reliable salary data is unavailable and no figure is suggested. A
benchmark whose source does not state gross/net is shown for information only:
it never produces a copyable expectation. Permanent salaries are never turned
into contractor or hourly rates.

The market is the vacancy's country, never the candidate's location. When the
country is unknown or the role is worldwide remote, no market is assumed.
Seniority comes from the vacancy title only; when it is not stated it stays
unknown and any range used for it is labelled as an assumption.
"""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

DEFAULT_BENCHMARKS_PATH = Path("config/salary_benchmarks.yaml")
ROLE_FAMILIES = ("java_backend", "backend", "fintech_backend", "ai_engineering", "software_development")
_FAMILY_LABEL = {"java_backend": "Java backend", "backend": "backend software engineering",
                 "fintech_backend": "fintech backend", "ai_engineering": "applied AI engineering",
                 "software_development": "general software development (not stack-specific)"}
# software_development is a benchmark family only (never detected from a vacancy): always a labelled fallback.
_FALLBACK = {"fintech_backend": ("fintech_backend", "java_backend", "backend", "software_development"),
             "java_backend": ("java_backend", "backend", "software_development"),
             "backend": ("backend", "software_development", "java_backend"),
             "ai_engineering": ("ai_engineering", "backend", "software_development")}
# ungraded: the source role title has no level; experience_band: the source's years-of-experience band
# (experience_min_years..experience_max_years), never translated into Middle or Senior.
SENIORITIES = ("middle", "senior", "all", "ungraded", "experience_band")
_LEVEL_LABEL = {"middle": "Middle", "senior": "Senior", "all": "all seniority levels",
                "ungraded": "ungraded role title (no seniority level; not equated to Middle)"}
# What the figures pay: never inferred, only recorded from the source.
_COMPENSATION_EN = {"base_salary": "base salary only (bonuses and benefits excluded)",
                    "total_income_incl_bonus": "reported total income including bonuses",
                    "advertised_salary": "salaries advertised in job ads",
                    "invoice_rate": "contractor invoice rate",
                    "unspecified": "pay components not stated by the source"}
_PERIOD_EN = {"month": "per month", "year": "per year", "hour": "per hour"}
_PERIOD_RU = {"month": "в месяц", "year": "в год", "hour": "в час"}
_BASIS_EN = {"gross": "gross", "net_invoice_excl_vat": "net on invoice (excl. VAT)",
             "unspecified": "gross/net not stated by the source"}
_CONTRACT_EN = {"employment": "employment contract", "b2b": "B2B contract", "unspecified": "contract type not stated"}
_SYMBOL = {"PLN": "PLN", "GBP": "£", "RUB": "₽", "NZD": "NZ$", "AUD": "A$", "EUR": "€", "USD": "US$",
           "KZT": "₸", "UZS": "UZS", "CAD": "C$", "SGD": "S$", "AED": "AED"}

# Vacancy location -> market. Order matters only for readability; two matches are ambiguous.
_COUNTRIES: tuple[tuple[str, str, str], ...] = (
    ("NZ", "New Zealand", r"new zealand|auckland|wellington|christchurch|hamilton|tauranga|dunedin|"
                          r"palmerston north|napier|nelson|queenstown"),
    ("AU", "Australia", r"australia|sydney|melbourne|brisbane|perth|adelaide|canberra|\bnsw\b|\bvic\b|"
                        r"queensland"),
    ("PL", "Poland", r"poland|polska|warsaw|warszawa|krak[oó]w|wroc[lł]aw|gda[nń]sk|pozna[nń]|[lł][oó]d[zź]|"
                     r"katowice|gdynia|szczecin|lublin"),
    ("GB", "United Kingdom", r"united kingdom|\buk\b|england|scotland|wales|london|manchester|birmingham|"
                             r"edinburgh|glasgow|leeds|bristol|newcastle upon tyne|cambridge|oxford|reading|"
                             r"belfast|sheffield|nottingham"),
    ("RU", "Russia", r"russia|россия|москва|moscow|санкт|saint petersburg|st\.? petersburg|новосибирск|"
                     r"екатеринбург|казань|kazan|rostov|ростов|нижний новгород|самара|краснодар"),
    ("KZ", "Kazakhstan", r"kazakhstan|казахстан|алматы|almaty|астана|astana"),
    ("UZ", "Uzbekistan", r"uzbekistan|узбекистан|ташкент|tashkent"),
    ("DE", "Germany", r"germany|deutschland|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|"
                      r"düsseldorf|mannheim|bonn"),
    ("NL", "Netherlands", r"netherlands|amsterdam|rotterdam|utrecht|the hague|eindhoven|nieuwegein|delft"),
    ("CA", "Canada", r"canada|toronto|vancouver|montreal|ottawa|calgary|\bon\b,? canada"),
    ("US", "United States", r"united states|\busa\b|new york|san francisco|seattle|austin|boston|chicago"),
    ("SG", "Singapore", r"singapore"),
    ("AE", "United Arab Emirates", r"united arab emirates|\buae\b|dubai|abu dhabi"),
)
_WORLDWIDE = re.compile(r"worldwide|anywhere|global|^\s*remote\s*$|^\s*$", re.IGNORECASE)
_AI = re.compile(r"\b(?:ai|ml|llm|genai|machine learning|ии)\b", re.IGNORECASE)
_FINTECH = re.compile(r"fintech|финтех|\bbank|банк|payments?\b|платёж|платеж|trading|clearing|settlement|"
                      r"lending|кредит|brokerage|safekeeping", re.IGNORECASE)
_JVM = re.compile(r"\b(?:java|kotlin|jvm|spring)\b", re.IGNORECASE)
# Stack evidence for Java-specific benchmarks (the java_backend sources are all "Java Developer" figures).
_JAVA_WORD = re.compile(r"\bjava\b(?!\s*script)", re.IGNORECASE)
_OTHER_JVM = re.compile(r"\b(kotlin|scala)\b", re.IGNORECASE)
_JVM_GENERIC = re.compile(r"\b(?:jvm|spring)\b", re.IGNORECASE)
_OTHER_STACK_TITLE = re.compile(r"\b(?:go|golang|python|django|node(?:\.js|js)?|typescript|javascript|ruby|rails|php|"
                                r"rust|elixir|erlang)\b|(?<![\w.])(?:\.net|c#|c\+\+)(?!\w)", re.IGNORECASE)
_OTHER_STACK_TEXT = re.compile(r"\b(?:golang|python|django|fastapi|node\.?js|ruby|rails|php|laravel|rust|elixir|"
                               r"erlang)\b|(?<![\w.])(?:\.net|c#|asp\.net)(?!\w)|\(go\)|\bgo\s*[,/]|[,/]\s*go\b",
                               re.IGNORECASE)
_B2B = re.compile(r"\bb2b\b|contractor|самозанят|\bип\b", re.IGNORECASE)
_NOT_FULL_TIME = re.compile(r"hourly|per hour|/\s?h(?:ou)?r\b|part[- ]time|почасов|частичн\w+ занятост|"
                            r"project[- ]based|проектн\w+ работ|freelance|фриланс", re.IGNORECASE)
_AMOUNT = r"\d{1,3}(?:[ ,.\u00a0\u202f]\d{3})+|\d+(?:[.,]\d+)?\s?[kк]\b|\d+(?:[.,]\d{1,2})?"
_CURRENCY = (r"(?:\$|€|£|₽|₸|zł|pln|nzd|aud|usd|eur|gbp|rub|руб\.?|kzt|тенге|uzs|сум|cad|sgd|aed)")
_RANGE = re.compile(
    rf"(?:(?:от|from)\s*(?P<from>{_AMOUNT}))?\s*(?:(?:до|to|[-–—])\s*(?P<to>{_AMOUNT}))?\s*(?P<cur>{_CURRENCY})",
    re.IGNORECASE)
_BARE_RANGE = re.compile(rf"(?P<from>{_AMOUNT})\s*[-–—]\s*(?P<to>{_AMOUNT})\s*(?P<cur>{_CURRENCY})", re.IGNORECASE)
_PREFIX_RANGE = re.compile(rf"(?P<cur>{_CURRENCY})\s*(?P<from>{_AMOUNT})(?:\s*[-–—]\s*{_CURRENCY}?\s*(?P<to>{_AMOUNT}))?",
                           re.IGNORECASE)
_SALARY_CONTEXT = re.compile(r"salary|compensation|pay\b|зарплат|оклад|доход|wynagrodzen|vergütung|gehalt|"
                             r"от\s|до\s|per (?:month|year|annum|hour)|в месяц|в год", re.IGNORECASE)


@dataclass(frozen=True)
class Benchmark:
    id: str
    country: str
    market: str
    currency: str
    role_family: str
    seniority: str
    contract: str
    period: str
    tax_basis: str
    low: float
    high: float
    statistic: str
    source_title: str
    source_url: str
    verified_at: date
    source_date: date | None = None
    median: float | None = None
    sample_size: int | None = None
    notes: str | None = None
    compensation: str = "unspecified"  # a _COMPENSATION_EN key
    confidence: str | None = None  # cap from the source's quality (e.g. "low" for a small sample)
    # Publication as named by the source when no exact date is given (e.g. "2026 Salary Guide").
    # source_date is the publication date stated by the source; verified_at is when the figures were observed.
    source_edition: str | None = None
    # Geographic scope narrower than the country (e.g. one city): used only when the vacancy location
    # matches locality_pattern, never for the rest of the country.
    locality: str | None = None
    locality_pattern: str | None = None
    experience_min_years: int | None = None  # experience_band only
    experience_max_years: int | None = None  # experience_band only; None = open-ended ("8+ years")


def _level_label(item: Benchmark) -> str:
    if item.seniority != "experience_band":
        return _LEVEL_LABEL[item.seniority]
    if item.experience_max_years is None:
        return f"{item.experience_min_years}+ years of experience"
    return f"{item.experience_min_years}–{item.experience_max_years} years of experience"


@dataclass(frozen=True)
class BenchmarkRegistry:
    benchmarks: tuple[Benchmark, ...]
    stale_after_days: int = 180
    expire_after_days: int = 365


class BenchmarkRegistryError(ValueError):
    pass


def load_benchmarks(path: Path = DEFAULT_BENCHMARKS_PATH) -> BenchmarkRegistry:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if data.get("schema_version") != 1:
        raise BenchmarkRegistryError("unsupported salary benchmark schema_version")
    allowed = {f for f in Benchmark.__dataclass_fields__}
    items = []
    for raw in data.get("benchmarks") or []:
        unknown = set(raw) - allowed
        if unknown:
            raise BenchmarkRegistryError(f"{raw.get('id')}: unknown fields {sorted(unknown)}")
        item = Benchmark(**raw)
        if (item.role_family not in ROLE_FAMILIES or item.seniority not in SENIORITIES
                or item.compensation not in _COMPENSATION_EN or item.confidence not in {None, "low", "medium"}
                or item.contract not in {"employment", "b2b", "unspecified"} or item.period not in _PERIOD_EN
                or item.tax_basis not in _BASIS_EN or not 0 < item.low <= item.high
                or not str(item.source_url).startswith("https://")
                or (item.locality is None) != (item.locality_pattern is None)
                or (item.seniority == "experience_band") != (item.experience_min_years is not None)
                or (item.experience_max_years is not None and item.seniority != "experience_band")
                or (item.experience_max_years is not None
                    and not 0 <= item.experience_min_years <= item.experience_max_years)):
            raise BenchmarkRegistryError(f"{item.id}: invalid benchmark entry")
        if item.locality_pattern is not None:
            try:
                re.compile(item.locality_pattern)
            except re.error as exc:
                raise BenchmarkRegistryError(f"{item.id}: invalid locality_pattern") from exc
        items.append(item)
    return BenchmarkRegistry(tuple(items), int(data.get("stale_after_days", 180)),
                             int(data.get("expire_after_days", 365)))


@dataclass(frozen=True)
class StatedSalary:
    text: str
    low: float | None
    high: float | None
    currency: str | None
    period: str | None
    kind: str = "range"  # range | single | minimum ("from X") | maximum ("up to X"): never widened


@dataclass
class SalaryEstimate:
    title: str
    company: str | None
    language: str  # language of the copyable line
    country: str | None
    market: str | None
    role_family: str
    seniority: str  # from the title; "unknown" when not stated
    stated: StatedSalary | None = None
    primary: Benchmark | None = None
    secondary: Benchmark | None = None  # e.g. the B2B range when the contract type is unknown
    # Experience bands shown with none selected: the vacancy states no experience, or its range spans several.
    bands: tuple[Benchmark, ...] = ()
    # Experience stated in the vacancy: (minimum, maximum) for a range, (minimum, None) for "5+ years".
    required_experience: tuple[int, int | None] | None = None
    # Why a benchmark for another stack is shown for information only (e.g. Java figures for a Kotlin vacancy).
    proxy: str | None = None
    # How the suggested figure was calculated: a calculated expectation, never a source statistic.
    calculation: str | None = None
    blended: tuple[Benchmark, Benchmark] | None = None  # Middle+ between Middle and Senior
    suggestion: tuple[float, float, float] | None = None  # (negotiation low, high, copy figure)
    suggestion_unit: tuple[str, str, str, str] | None = None  # currency, period, tax basis, contract
    copy_text: str | None = None
    # A benchmark exists but its gross/net basis is not stated: market data for information only.
    informational: bool = False
    confidence: str = "low"
    notes: list[str] = field(default_factory=list)


def detect_country(location: str | None, source: str = "") -> tuple[str | None, str | None, str | None]:
    """(country code, market label, uncertainty note) from the vacancy location only."""
    text = (location or "").strip()
    if source == "uzum" and not text:
        return "UZ", "Uzbekistan", None
    matches = [(code, label) for code, label, pattern in _COUNTRIES if re.search(pattern, text, re.IGNORECASE)]
    codes = {code for code, _ in matches}
    if len(codes) == 1:
        code, label = matches[0]
        note = (f"Advertised as remote ({text}); the {label} market is assumed from the location."
                if "remote" in text.casefold() else None)
        return code, label, note
    if len(codes) > 1:
        return None, None, f"The location \"{text}\" matches several markets; no market is assumed."
    if _WORLDWIDE.search(text):
        return None, None, "Worldwide or unspecified remote location: no single salary market applies."
    return None, None, f"No salary market is recognised for the location \"{text}\"."


def vacancy_stack(title: str, description: str = "") -> str:
    """java | jvm_other (Kotlin or Scala, no Java) | other (a named non-JVM stack) | unknown. The title decides
    first; the description only when the title names no stack."""
    for text, other in ((title or "", _OTHER_STACK_TITLE), (description or "", _OTHER_STACK_TEXT)):
        if _JAVA_WORD.search(text):
            return "java"
        if _OTHER_JVM.search(text):
            return "jvm_other"
        if _JVM_GENERIC.search(text):
            return "java"
        if other.search(text):
            return "other"
    return "unknown"


def detect_role_family(title: str, description: str = "") -> str:
    text = f"{title}\n{description}"
    if _AI.search(title):
        return "ai_engineering"
    if _FINTECH.search(text):
        return "fintech_backend"
    if _JVM.search(text):
        return "java_backend"
    return "backend"


_MIDDLE_PLUS = re.compile(r"\b(?:middle|мидл)\s*(?:\+|plus\b)", re.IGNORECASE)
_MIDDLE = re.compile(r"\b(?:middle|мидл)\b", re.IGNORECASE)


def detect_seniority(title: str) -> str:
    """Salary-only seniority stated in the title (routing classifiers are not changed); "unknown" when not stated."""
    from app.company_watch.hh_route import hh_seniority

    label = hh_seniority(title or "").label
    if label in {"UNKNOWN", "MID"}:
        if _MIDDLE_PLUS.search(title or ""):
            return "middle_plus"
        if _MIDDLE.search(title or "") or label == "MID":
            return "middle"
    return {"SENIOR": "senior", "STAFF_PLUS": "lead", "LEAD_MANAGER": "lead", "JUNIOR": "junior",
            "INTERN": "junior", "MID": "middle"}.get(label, "unknown")


def _amount(value: str | None) -> float | None:
    if not value:
        return None
    raw = value.strip().lower().replace(" ", " ").replace(" ", " ")
    multiplier = 1000 if raw.endswith(("k", "к")) else 1
    raw = raw.rstrip("kк").strip()
    if re.fullmatch(r"\d{1,3}(?:[ ,.]\d{3})+", raw):
        number = float(re.sub(r"[ ,.]", "", raw))
    else:
        number = float(raw.replace(",", "."))
    return number * multiplier


def _currency_code(token: str | None) -> str | None:
    t = (token or "").casefold().rstrip(".")
    return {"$": "USD", "€": "EUR", "£": "GBP", "₽": "RUB", "руб": "RUB", "rub": "RUB", "₸": "KZT", "тенге": "KZT",
            "kzt": "KZT", "zł": "PLN", "pln": "PLN", "nzd": "NZD", "aud": "AUD", "usd": "USD", "eur": "EUR",
            "gbp": "GBP", "uzs": "UZS", "сум": "UZS", "cad": "CAD", "sgd": "SGD", "aed": "AED"}.get(t)


def _period(text: str) -> str | None:
    lowered = text.casefold()
    if re.search(r"per hour|/\s?h(?:ou)?r|в час|hourly", lowered):
        return "hour"
    if re.search(r"per (?:year|annum)|annual|p\.?\s?a\.?\b|/\s?y(?:ea)?r|в год|годов", lowered):
        return "year"
    if re.search(r"per month|monthly|/\s?mo(?:nth)?\b|в месяц|mies", lowered):
        return "month"
    return None


def parse_stated_salary(*texts: str | None) -> StatedSalary | None:
    """Explicit employer salary in the stored vacancy text (HH notification salary, ad text). Never inferred,
    never widened: "from X" stays a minimum, "up to X" a maximum and a single figure a single figure."""
    for text in texts:
        if not text:
            continue
        for clause in re.split(r"[\n;•]|(?<=[.!?])\s", text):
            if not _SALARY_CONTEXT.search(clause) and not re.search(_CURRENCY, clause, re.IGNORECASE):
                continue
            for pattern in (_BARE_RANGE, _RANGE, _PREFIX_RANGE):
                match = pattern.search(clause)
                if match and (match.group("from") or match.group("to")):
                    if not _SALARY_CONTEXT.search(clause) and not (match.group("from") and match.group("to")):
                        continue
                    low, high = _amount(match.group("from")), _amount(match.group("to"))
                    if pattern is _PREFIX_RANGE and high is None:
                        before = clause[:match.start()].casefold()
                        if re.search(r"(?:up to|до|max(?:imum)?)\s*$", before):
                            low, high, kind = None, low, "maximum"
                        elif re.search(r"(?:from|от|starting (?:at|from)|min(?:imum)?)\s*$", before):
                            kind = "minimum"
                        else:
                            high, kind = low, "single"
                    else:
                        kind = ("range" if low is not None and high is not None and low != high else
                                "single" if low is not None and high is not None else
                                "minimum" if low is not None else "maximum")
                    return StatedSalary(text=" ".join(clause.split())[:160], low=low, high=high,
                                        currency=_currency_code(match.group("cur")), period=_period(clause), kind=kind)
    return None


def hh_salary_text(visible_text: str | None) -> str | None:
    try:
        data = json.loads(visible_text or "{}")
    except ValueError:
        return None
    salary = data.get("salary") if isinstance(data, dict) and data.get("kind") == "hh_email" else None
    return salary.get("text") if isinstance(salary, dict) else None


def _fresh(item: Benchmark, registry: BenchmarkRegistry, today: date) -> bool:
    return (today - item.verified_at).days <= registry.expire_after_days


def _in_scope(item: Benchmark, location: str | None) -> bool:
    """A locality benchmark (e.g. Barcelona) applies only when the vacancy location names that locality."""
    return item.locality_pattern is None or bool(re.search(item.locality_pattern, location or "", re.IGNORECASE))


_YEARS = re.compile(
    r"(?:at least|minimum(?: of)?|min\.?|over|more than|от|не менее|более|al menos|m[ií]nimo(?: de)?|m[aá]s de)?"
    r"\s*(?P<min>\d{1,2})\s*(?:\+|(?:-|–|to|a|до)\s*(?P<max>\d{1,2}))?\s*\+?\s*(?:years?|yrs?|años|лет|года?)\b",
    re.IGNORECASE)
_EXPERIENCE_WORD = re.compile(r"experience|experiencia|опыт", re.IGNORECASE)
# "We have 20 years of experience": the employer's history, not a requirement.
_EMPLOYER_HISTORY = re.compile(r"\b(?:we|our|company|founded|мы|наш\w*|компани\w*|empresa|nuestr\w*)\b",
                               re.IGNORECASE)


def required_experience(text: str) -> tuple[int, int | None] | None:
    """Experience the vacancy states: (3, 5) for a bounded range ("3-5 years", "от 3 до 5 лет"), (5, None) for an
    open-ended minimum ("5+ years", "at least 5 years", "опыт от 5 лет"). None when not stated. Title seniority
    is never converted into years."""
    for sentence in re.split(r"[\n.;•]", text or ""):
        if not _EXPERIENCE_WORD.search(sentence) or _EMPLOYER_HISTORY.search(sentence):
            continue
        match = _YEARS.search(sentence)
        if match and 0 <= int(match.group("min")) <= 30:
            low, high = int(match.group("min")), match.group("max")
            return (low, int(high)) if high is not None and int(high) > low else (low, None)
    return None


def _experience_text(experience: tuple[int, int | None]) -> str:
    low, high = experience
    return f"{low}–{high} years" if high is not None else f"at least {low} years"


def _bands(registry: BenchmarkRegistry, *, country: str, family: str, contract: str | None, location: str | None,
           today: date) -> tuple[Benchmark, ...]:
    pool = [b for b in registry.benchmarks if b.country == country and b.role_family == family
            and b.seniority == "experience_band" and _fresh(b, registry, today) and _in_scope(b, location)]
    if contract:
        pool = [b for b in pool if b.contract == contract] or [b for b in pool if b.contract != "b2b"]
    else:
        pool = [b for b in pool if b.contract != "b2b"]
    return tuple(sorted(pool, key=lambda b: b.experience_min_years))


def _applicable_bands(bands: tuple[Benchmark, ...], experience: tuple[int, int | None] | None) -> tuple[Benchmark, ...]:
    """A bounded range: every band it overlaps. An open-ended minimum: the band containing the minimum (the
    role's entry level; the requirement is not read as a range up to the top band). None stated: no band."""
    if experience is None:
        return ()
    low, high = experience
    top = low if high is None else high
    return tuple(b for b in bands if b.experience_min_years <= top
                 and (b.experience_max_years is None or low <= b.experience_max_years))


def _pick(registry: BenchmarkRegistry, *, country: str, family: str, seniority: str, contract: str | None,
          today: date, location: str | None = None) -> Benchmark | None:
    pool = [b for b in registry.benchmarks if b.country == country and b.role_family == family
            and b.seniority == seniority and _fresh(b, registry, today) and _in_scope(b, location)]
    if contract:
        exact = [b for b in pool if b.contract == contract]
        if exact:
            return exact[0]
    preferred = [b for b in pool if b.contract in {"employment", "unspecified"}]
    return (preferred or pool or [None])[0]


def _step(value: float) -> float:
    digits = len(str(int(abs(value)))) if value >= 1 else 1
    return float(5 * 10 ** max(0, digits - 3))


def _round(value: float) -> float:
    step = _step(value)
    return round(value / step) * step


_PREFIX_SYMBOLS = {"£", "NZ$", "A$", "US$", "€", "C$", "S$"}


def _digits(value: float, *, ru: bool = False) -> str:
    text = f"{int(round(value)):,}"
    return text.replace(",", "\u00a0") if ru else text


def _money(value: float, currency: str, *, ru: bool = False) -> str:
    symbol = _SYMBOL.get(currency, currency)
    text = _digits(value, ru=ru)
    return f"{symbol}{text}" if symbol in _PREFIX_SYMBOLS else f"{text} {symbol}"


def _money_range(low: float, high: float, currency: str) -> str:
    """One currency mark per range; a single figure when both ends are equal."""
    if round(low) == round(high):
        return _money(low, currency)
    symbol = _SYMBOL.get(currency, currency)
    if symbol in _PREFIX_SYMBOLS:
        return f"{symbol}{_digits(low)}–{symbol}{_digits(high)}"
    return f"{_digits(low)}–{_digits(high)} {symbol}"


def _suggest(low: float, high: float, median: float | None) -> tuple[float, float, float]:
    """Realistic, negotiable: from the market middle towards (not at) the upper end."""
    anchor = median if median is not None and low <= median <= high else (low + high) / 2
    return _round(anchor), _round(anchor + 0.6 * (high - anchor)), _round(anchor + 0.35 * (high - anchor))


def _calculation(low: float, high: float, median: float | None, currency: str, anchor_label: str | None = None) -> str:
    """How _suggest's figure is derived; it is a calculated expectation, not a statistic reported by the source."""
    m = lambda v: _money(v, currency)  # noqa: E731
    if median is not None and low <= median <= high:
        anchor, label = median, anchor_label or "the source's median"
    else:
        anchor, label = (low + high) / 2, anchor_label or "the midpoint of the source range (the source states no median)"
    raw = anchor + 0.35 * (high - anchor)
    figure = _round(raw)
    rounded = f", rounded to {m(figure)}" if round(raw) != round(figure) else ""
    return (f"Calculated expectation (not a source statistic or median): {label} {m(anchor)} plus 35% of the distance "
            f"to the top of the range {m(high)} = {m(raw)}{rounded}. Negotiation range: {m(_round(anchor))}–"
            f"{m(_round(anchor + 0.6 * (high - anchor)))} (from that anchor to 60% of the way to the top).")


def estimate_salary(*, title: str, company: str | None, location: str | None, description: str = "",
                    source: str = "", stated_texts: tuple[str | None, ...] = (), registry: BenchmarkRegistry,
                    today: date, language: str | None = None, salary_market=None) -> SalaryEstimate:
    """``salary_market`` (app.salary_market.SalaryMarket) overrides the location-based market and contract."""
    family = detect_role_family(title, description)
    seniority = detect_seniority(title)
    if salary_market is not None:
        country, market, place_note = salary_market.country, salary_market.label, None
    else:
        country, market, place_note = detect_country(location, source)
    lang = language or ("ru" if re.search(r"[а-яё]", f"{title} {description}", re.IGNORECASE)
                        or source == "hh-email" else "en")
    result = SalaryEstimate(title=title, company=company, language=lang, country=country, market=market,
                            role_family=family, seniority=seniority)
    if place_note:
        result.notes.append(place_note)
    text = f"{title}\n{description}"
    if salary_market is None and _NOT_FULL_TIME.search(text):
        result.notes.append("Hourly, part-time or project-based terms: full-time monthly/annual benchmarks are "
                            "not directly comparable.")
    contract = "b2b" if _B2B.search(text) else None
    benchmark_allowed = True
    if salary_market is not None:
        contract = salary_market.contract if salary_market.contract in {"b2b", "employment"} else None
        # The registry holds full-time monthly/annual figures only: never stretched to rates or part-time.
        benchmark_allowed = not (salary_market.contract == "contractor" or salary_market.part_time
                                 or salary_market.period in {"hour", "day"})

    result.stated = parse_stated_salary(*stated_texts, description)
    if result.stated is not None and (result.stated.low or result.stated.high):
        stated = result.stated
        if stated.kind == "range":
            mid = (stated.low + stated.high) / 2
            # Employer figures stay exact; only the suggested figure within the range is rounded.
            result.suggestion = (mid, stated.high, _round(mid + 0.5 * (stated.high - mid)))
            result.calculation = ("Calculated, not stated by the employer: the midpoint of the employer's range "
                                  f"({_digits(mid)}) plus half the distance to its top ({_digits(stated.high)}) = "
                                  f"{_digits(result.suggestion[2])}.")
        else:
            # A single figure or one open-ended bound is used as stated: no other bound is invented.
            value = stated.high if stated.kind == "maximum" else stated.low
            result.suggestion = (value, value, value)
            if stated.kind == "minimum":
                result.notes.append("The employer states only a minimum; no upper bound is assumed.")
            elif stated.kind == "maximum":
                result.notes.append("The employer states only a maximum; no lower bound is assumed.")
        result.suggestion_unit = (stated.currency or "", stated.period or "", "as stated by the employer", "")
        result.confidence = "high"
    if country is None or not benchmark_allowed:
        if result.stated is None and country is None:
            result.notes.append("No reliable market benchmark can be selected without a single vacancy market.")
        result.copy_text = _copy_text(result)
        return result

    stack = vacancy_stack(title, description)
    if family == "java_backend" and stack == "other":
        family = result.role_family = "backend"  # e.g. a Python title whose description mentions Java
    # Java-specific benchmarks never serve a named non-JVM stack (Go, Python, .NET...).
    chain = tuple(f for f in _FALLBACK[family] if not (f == "java_backend" and stack == "other"))
    levels = {"senior": ("senior", "all", "ungraded"), "lead": ("senior", "all", "ungraded"),
              "middle": ("middle", "all", "ungraded"), "middle_plus": ("middle_plus", "senior", "all", "ungraded"),
              "junior": ("middle", "all", "ungraded"),
              # Not stated: an all-levels or ungraded benchmark needs no assumption; a Middle–Senior span is
              # labelled one.
              "unknown": ("all", "ungraded", "middle_plus")}[seniority]
    result.required_experience = required_experience(description)
    for fam in chain:
        # A source with years-of-experience bands: one band only when the vacancy's experience falls in exactly one;
        # otherwise the applicable (or, when nothing applies, all) bands are shown and none is selected. Title
        # seniority is never mapped to years.
        bands = _bands(registry, country=country, family=fam, contract=contract, location=location, today=today)
        if bands:
            applicable = _applicable_bands(bands, result.required_experience)
            if len(applicable) == 1:
                result.primary = applicable[0]
            else:
                result.bands = applicable or bands
        for level in levels if not bands else ():
            if level == "middle_plus":
                mid = _pick(registry, country=country, family=fam, seniority="middle", contract=contract, today=today,
                            location=location)
                sen = _pick(registry, country=country, family=fam, seniority="senior", contract=contract, today=today,
                            location=location)
                if mid and sen and (mid.currency, mid.period, mid.contract) == (sen.currency, sen.period, sen.contract):
                    result.blended = (mid, sen)
                    break
                continue
            found = _pick(registry, country=country, family=fam, seniority=level, contract=contract, today=today,
                          location=location)
            if found:
                result.primary = found
                break
        if result.primary or result.blended or result.bands:
            if fam != family:
                result.notes.append(f"No {_FAMILY_LABEL[family]} benchmark for {market}; using "
                                    f"{_FAMILY_LABEL[fam]} (approximate).")
            break
    base = result.primary or (result.blended[1] if result.blended else None) or next(iter(result.bands), None)
    if base is None:
        expired = [b for b in registry.benchmarks if b.country == country and not _fresh(b, registry, today)]
        elsewhere = sorted({b.locality for b in registry.benchmarks if b.country == country and b.locality
                            and _fresh(b, registry, today) and not _in_scope(b, location)})
        if elsewhere:
            result.notes.append(f"Verified benchmarks for {market} cover {', '.join(elsewhere)} only; they are not "
                                f"applied to this location (\"{(location or 'not stated').strip()}\").")
        else:
            result.notes.append(f"No verified salary benchmark for {market} in the registry"
                                + (" (existing data is too old)." if expired else "."))
        result.copy_text = _copy_text(result)
        return result

    if contract is None and base.contract == "employment":
        result.secondary = next((b for b in registry.benchmarks if b.country == base.country
                                 and b.role_family == base.role_family and b.seniority == base.seniority
                                 and b.contract == "b2b" and _fresh(b, registry, today)), None)
    if (today - base.verified_at).days > registry.stale_after_days:
        result.notes.append(f"Benchmark last verified {base.verified_at.isoformat()}: may be outdated.")
    if seniority == "lead":
        result.notes.append("No lead-level benchmark: the Senior range is shown; lead roles often pay more.")
    if seniority == "junior":
        result.notes.append("No junior benchmark: the Middle range is shown as an upper reference.")
    if base.seniority == "all":
        result.notes.append("Benchmark covers all seniority levels (approximate).")
    if base.seniority == "ungraded":
        result.notes.append("The benchmark role title has no seniority level; it is not equated to Middle or any "
                            "other level (approximate).")
    if base.locality and "remote" in (location or "").casefold():
        result.notes.append(f"Remote vacancy: the {base.locality} benchmark is local hiring data, and the source "
                            "notes that remote roles often price differently (approximate).")
    if base.role_family == "java_backend" and stack in {"jvm_other", "unknown"}:
        language = _OTHER_JVM.search(f"{title}\n{description}")
        result.proxy = (f"{language.group(1).capitalize()} vacancy: the source has no {language.group(1).capitalize()} "
                        "figure, so the Java benchmark is shown only as an informational proxy, without a copyable "
                        "salary expectation." if stack == "jvm_other" else
                        "The vacancy names no programming language: the Java benchmark is shown only as an "
                        "informational proxy, without a copyable salary expectation.")
        result.notes.append(result.proxy)
    if result.bands:
        experience = result.required_experience
        if experience is None:
            stated_years = "Required experience not stated in the vacancy"
        elif _applicable_bands(result.bands, experience):
            stated_years = (f"The vacancy's experience range ({_experience_text(experience)}) overlaps several of the "
                            "source's bands")
        else:
            stated_years = f"The vacancy's stated experience ({_experience_text(experience)}) is outside the source's bands"
        result.notes.append(f"{stated_years}: the source gives years-of-experience "
                            "bands only, so no band is selected and no salary expectation is suggested"
                            + (f"; the title's {_seniority_text(seniority).split(' (')[0]} level is not mapped to "
                               "a band." if seniority != "unknown" else "."))
    if contract == "b2b" and base.contract != "b2b" and (base.contract == "employment" or base.locality):
        # Permanent salaries are never converted into contractor or B2B rates.
        result.notes.append("Contractor/B2B terms: only permanent employment benchmarks exist for this market, "
                            "and they are not converted into contractor rates." if base.contract == "employment" else
                            "Contractor/B2B terms: the only benchmark for this market is a salary benchmark that does "
                            "not cover B2B contracts, and it is not converted into contractor rates.")
        result.primary, result.blended, result.secondary, result.bands = None, None, None, ()
        result.copy_text = _copy_text(result)
        return result
    if base.tax_basis == "unspecified":
        result.notes.append("The source does not state whether figures are gross or net: the market range is "
                            "shown for information only, without a copyable expectation.")

    if result.blended:
        mid, sen = result.blended
        low = mid.median or (mid.low + mid.high) / 2
        high = sen.median or (sen.low + sen.high) / 2
        market_low, market_high, median = low, high, None
        result.notes.append(
            "Seniority not stated in the vacancy: assumed range between the Middle and Senior benchmark medians."
            if seniority == "unknown" else "Middle+ (from the title): range between the Middle and Senior medians.")
    else:
        market_low, market_high, median = base.low, base.high, base.median
    if result.suggestion is None and (result.bands or result.proxy):
        result.informational = True  # several bands or another stack's benchmark: market information only
        result.confidence = "low"
    elif result.suggestion is None and base.tax_basis == "unspecified":
        result.informational = True
        exact = (not result.notes or all(n.startswith(("Advertised as remote", "The source does not state"))
                                         for n in result.notes))
        result.confidence = "medium" if exact and base.seniority in {"middle", "senior"} else "low"
    elif result.suggestion is None:
        result.suggestion = _suggest(market_low, market_high, median)
        result.calculation = _calculation(
            market_low, market_high, median, base.currency,
            "the midpoint between the source's Middle and Senior medians" if result.blended else None)
        result.suggestion_unit = (base.currency, base.period, base.tax_basis, base.contract)
        exact = (not result.notes or all(n.startswith("Advertised as remote") for n in result.notes))
        result.confidence = ("medium" if exact and base.seniority in {"middle", "senior", "experience_band"}
                             else "low")
    if base.confidence == "low" and result.stated is None:
        result.confidence = "low"
    result.copy_text = _copy_text(result)
    return result


def _copy_text(result: SalaryEstimate) -> str | None:
    if result.suggestion is None or result.suggestion_unit is None:
        return None
    _low, _high, figure = result.suggestion
    currency, period, basis, contract = result.suggestion_unit
    if not currency:
        return None
    amount = _money(figure, currency, ru=result.language == "ru")
    if result.language == "ru":
        unit = _PERIOD_RU.get(period, "")
        basis_ru = {"gross": " до вычета налогов", "net_invoice_excl_vat": " (B2B, без НДС)"}.get(basis, "")
        return f"Ожидаемый уровень дохода: {amount} {unit}{basis_ru}, обсуждается.".replace("  ", " ")
    unit = _PERIOD_EN.get(period, "")
    extra = {"gross": " gross", "net_invoice_excl_vat": " net (B2B invoice, excl. VAT)"}.get(basis, "")
    contract_text = {"employment": " (employment contract)", "b2b": ""}.get(contract, "")
    return f"Salary expectation: {amount} {unit}{extra}{contract_text}, negotiable.".replace("  ", " ")


def source_dates(item: Benchmark) -> str:
    """Publication (as stated by the source) and observation dates, never conflated."""
    if item.source_date:
        published = f"published {item.source_date.isoformat()}"
    elif item.source_edition:
        published = f"{item.source_edition}, exact publication date not stated"
    else:
        published = "publication date not stated"
    return f"{published}; figures observed {item.verified_at.isoformat()}"


def _range_line(item: Benchmark, low: float | None = None, high: float | None = None) -> str:
    low = item.low if low is None else low
    high = item.high if high is None else high
    median = f", median {_money(item.median, item.currency)}" if item.median and low == item.low else ""
    return (f"{_money_range(low, high, item.currency)} {_PERIOD_EN[item.period]}, "
            f"{_BASIS_EN[item.tax_basis]}, {_CONTRACT_EN[item.contract]}{median}")


def format_salary_estimate(result: SalaryEstimate) -> str:
    """Telegram HTML; the copyable line is in a <pre> block."""
    e = html.escape
    lines = [f"💰 Salary estimate — {e(result.title)}" + (f" ({e(result.company)})" if result.company else "")]
    level = _seniority_text(result.seniority)
    lines.append(f"Market: {e(result.market or 'not determined')} · {e(_FAMILY_LABEL[result.role_family])} · {e(level)}")
    if result.stated is not None:
        lines.append(f"Employer's stated salary: {e(result.stated.text)}")
    else:
        lines.append("Employer's stated salary: not stated in the stored vacancy data")
    if result.blended:
        mid, sen = result.blended
        low = mid.median or (mid.low + mid.high) / 2
        high = sen.median or (sen.low + sen.high) / 2
        lines.append(f"Market range: {e(_range_line(sen, low, high))} (Middle–Senior medians)")
        sources = {(mid.source_title, mid.source_url, source_dates(mid))}
    elif result.primary:
        lines.append(f"Market range: {e(_range_line(result.primary))}")
        sources = {(result.primary.source_title, result.primary.source_url, source_dates(result.primary))}
    else:
        lines.append("Market range: no verified benchmark")
        sources = set()
    if result.secondary:
        lines.append(f"B2B alternative: {e(_range_line(result.secondary))}")
    if result.suggestion and result.suggestion_unit and result.suggestion_unit[0]:
        low, high, _ = result.suggestion
        currency, period, basis, _contract = result.suggestion_unit
        unit = _PERIOD_EN.get(period, "(period not stated)")
        basis_text = _BASIS_EN.get(basis, basis)
        lines.append(f"Suggested negotiation range: {e(_money_range(low, high, currency))} "
                     f"{e(unit)}, {e(basis_text)}")
        if result.calculation:
            lines.append(e(result.calculation))
    for title, url, when in sorted(sources, key=str):
        lines.append(f"Source: <a href=\"{e(url)}\">{e(title)}</a> ({e(when)})")
    stat = result.primary or (result.blended[1] if result.blended else None)
    if stat is not None:
        lines.append(f"Basis: {e(stat.statistic)}")
    if result.copy_text:
        lines.append("Copyable expectation:")
        lines.append(f"<pre>{e(result.copy_text)}</pre>")
    lines.append(f"Confidence: {e(result.confidence)}. Market benchmarks are not this employer's salary band; "
                 "the suggestion is a negotiable expectation, not your minimum.")
    lines.extend(f"⚠️ {e(note)}" for note in result.notes)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Single recommended expectation for application forms (Telegram Salary button)

COUNTRY_CURRENCY = {"NZ": "NZD", "AU": "AUD", "PL": "PLN", "GB": "GBP", "RU": "RUB", "KZ": "KZT", "UZ": "UZS",
                    "DE": "EUR", "NL": "EUR", "CA": "CAD", "US": "USD", "SG": "SGD", "AE": "AED"}
_GROSS_TEXT = re.compile(r"до вычета|gross|before tax|brutto|брутто", re.IGNORECASE)
_NET_TEXT = re.compile(r"на руки|после вычета|\bnet\b|after tax|netto|нетто", re.IGNORECASE)
_BASIS_LABEL = {"gross": "gross", "net": "net", "net_invoice_excl_vat": "B2B invoice excl. VAT",
                "b2b_net": "B2B invoice excl. VAT"}
_STATED_KIND = {"range": "Suggested figure within the employer's stated range (middle to upper half).",
                "single": "The employer states a single figure.",
                "minimum": "The employer states only a minimum (\u201cfrom\u201d); no upper bound is assumed.",
                "maximum": "The employer states only a maximum (\u201cup to\u201d); no lower bound is assumed."}


@dataclass(frozen=True)
class SalaryRecommendation:
    amount: float
    currency: str
    period: str | None  # hour | day | month | year; None when not stated (never invented)
    basis: str | None  # gross | net | B2B invoice excl. VAT | None when unknown
    source: str  # employer | benchmark (no other source exists)
    note: str  # the source line
    contract: str | None = None  # employment | b2b | None
    details: tuple[str, ...] = ()  # range, seniority, gross/net, confidence and assumptions
    source_url: str | None = None

    def line(self) -> str:
        """For example "75,000 EUR gross/year" or "26,000 PLN/month, B2B invoice excl. VAT"."""
        amount = f"{int(round(self.amount)):,} {self.currency}"
        if self.period is None:
            return f"{amount}{' ' + self.basis if self.basis else ''} (period not stated)"
        if self.basis and "invoice" in self.basis:
            return f"{amount}/{self.period}, {self.basis}"
        return f"{amount} {self.basis + '/' if self.basis else '/'}{self.period}".replace(" /", "/")


def _seniority_text(seniority: str) -> str:
    if seniority == "unknown":
        return "not stated in the vacancy"
    return {"middle_plus": "Middle+", "lead": "Lead/Staff"}.get(seniority, seniority.capitalize()) + " (from the title)"


def recommend_salary(estimate: SalaryEstimate, *, contract: str | None = None) -> SalaryRecommendation | None:
    """Employer figure first, then the verified benchmark; None when neither yields a usable figure.

    ``contract`` is the requested contract type: a benchmark for another contract type is not used.
    """
    if estimate.suggestion is None or estimate.suggestion_unit is None:
        return None
    currency, period, basis, item_contract = estimate.suggestion_unit
    figure = estimate.suggestion[2]
    if estimate.stated is not None:
        if not currency:
            return None  # no currency stated: never invented
        text = estimate.stated.text
        stated_basis = "gross" if _GROSS_TEXT.search(text) else "net" if _NET_TEXT.search(text) else None
        details = (_STATED_KIND[estimate.stated.kind],
                   *([estimate.calculation] if estimate.calculation else []),
                   f"Period: {_PERIOD_EN.get(period, period) if period else 'not stated by the employer'}.",
                   f"Gross/net: {stated_basis or 'not stated by the employer'}.",
                   "Confidence: high (stated by the employer).")
        return SalaryRecommendation(figure, currency, period or None, stated_basis, "employer",
                                    f"Source: the employer's stated salary ({text}).", details=details)
    if any("not directly comparable" in n for n in estimate.notes):
        return None  # hourly / part-time / project terms: a full-time figure would mislead
    item = estimate.primary or (estimate.blended[1] if estimate.blended else None)
    # A salary benchmark whose source does not state the contract type may serve an employment vacancy (labelled);
    # it never serves a B2B one.
    if item is None or (contract == "b2b" and item_contract != "b2b") or (
            contract == "employment" and item_contract not in {"employment", "unspecified"}):
        return None
    note, details = _benchmark_context(estimate, item)
    if item_contract == "unspecified":
        details = (*details[:-1], "Contract type: not stated by the source; this salary benchmark is not used for "
                                  "B2B, contractor, hourly or daily terms.", details[-1])
    basis_label = _BASIS_LABEL.get(basis)
    if basis_label == "gross" and item.compensation == "base_salary":
        basis_label = "gross base"  # the source's base salary: bonuses, benefits and pension contributions excluded
    return SalaryRecommendation(figure, currency, period, basis_label, "benchmark", note,
                                contract=item_contract if item_contract in {"b2b", "employment"} else None,
                                details=details, source_url=item.source_url)


def _benchmark_context(estimate: SalaryEstimate, item: Benchmark) -> tuple[str, tuple[str, ...]]:
    """Source line and context lines: range, pay basis, role and level, dates, assumptions, confidence."""
    if estimate.blended:
        mid, sen = estimate.blended
        span = _range_line(sen, mid.median or (mid.low + mid.high) / 2, sen.median or (sen.low + sen.high) / 2)
        range_text = f"Market range: {span} (Middle–Senior medians); {item.statistic}."
    else:
        range_text = f"Market range: {_range_line(item)}; {item.statistic}."
    level = _seniority_text(estimate.seniority)
    if item.seniority == "experience_band" and not estimate.bands and estimate.required_experience:
        low, high = estimate.required_experience
        level += (f"; the vacancy requires a minimum of {low} years of experience, so the band containing that "
                  "minimum is used" + ("; more experienced candidates may fall in a higher band"
                                       if item.experience_max_years is not None else "")
                  if high is None else
                  f"; the vacancy's experience range ({low}–{high} years) falls within this band")
    if estimate.seniority == "unknown" and item.seniority in {"all", "ungraded"}:
        level += ("; the benchmark covers all levels" if item.seniority == "all"
                  else "; the benchmark role title is ungraded")
    sample = f"; {item.sample_size:,} responses" if item.sample_size else ""
    if estimate.bands:
        range_text = "Market ranges by experience: " + "; ".join(
            f"{_level_label(b)}: {_money_range(b.low, b.high, b.currency)}" for b in estimate.bands
        ) + f" {_PERIOD_EN[item.period]}, {_BASIS_EN[item.tax_basis]}, {_CONTRACT_EN[item.contract]}; {item.statistic}."
        role_level = "years-of-experience bands"
    else:
        role_level = _level_label(item)
    scope = ([f"Geographic scope: {item.locality} only (not {item.market}-wide); not applied elsewhere in "
              f"{item.market}."] if item.locality else [])
    calculation = ([estimate.calculation] if estimate.calculation and not estimate.informational
                   and estimate.stated is None else [])
    details = (range_text,
               *calculation,
               f"Pay basis: {_COMPENSATION_EN[item.compensation]}; {_BASIS_EN[item.tax_basis]}{sample}.",
               f"Benchmark role: {_FAMILY_LABEL[item.role_family]}, {role_level}.",
               *scope,
               f"Seniority: {level}.",
               *[n for n in estimate.notes if not n.startswith("Seniority not stated")],
               *(["Assumption: " + n for n in estimate.notes if n.startswith("Seniority not stated")]),
               f"Confidence: {estimate.confidence} (verified market benchmark, not this employer's salary band).")
    where = f"{item.locality}, {estimate.market}" if item.locality else estimate.market
    return f"Source: {item.source_title} ({source_dates(item)}) — {where}.", details


@dataclass(frozen=True)
class MarketInformation:
    """A sourced market range shown for information only: no copyable salary expectation."""
    headline: str
    note: str
    details: tuple[str, ...]
    source_url: str


def market_information(estimate: SalaryEstimate) -> MarketInformation | None:
    """The sourced range when its gross/net basis is not stated (``estimate.informational``)."""
    item = estimate.primary or (estimate.blended[1] if estimate.blended else None) or next(iter(estimate.bands), None)
    if not estimate.informational or estimate.stated is not None or item is None:
        return None
    note, details = _benchmark_context(estimate, item)
    details = tuple(d for d in details if not d.startswith("The source does not state whether"))
    if estimate.proxy:
        headline = ("Market data for information only. No copyable salary expectation: the benchmark is for "
                    "another stack (Java) and is shown as a labelled proxy.")
    elif estimate.bands:
        headline = ("Market data for information only. No copyable salary expectation: the source gives "
                    "years-of-experience bands only, and none can be selected for this vacancy.")
    else:
        headline = ("Market data for information only. No copyable salary expectation: the source does not state "
                    "whether the figures are gross or net.")
    return MarketInformation(headline, note, details, item.source_url)


def unavailable_reason(estimate: SalaryEstimate, *, market: str | None = None, contract: str | None = None) -> str:
    """Why no salary expectation is given (no employer salary and no usable verified benchmark)."""
    where = market or estimate.market or "this market"
    if any("not directly comparable" in n for n in estimate.notes):
        return (f"Reliable salary data is unavailable for {where}: hourly, part-time or project-based terms have "
                "no verified rate benchmark. No salary expectation is suggested.")
    terms = f" ({contract})" if contract else ""
    scope = "".join(" " + n for n in estimate.notes
                    if "are not applied to this location" in n or "salary benchmark that does not cover B2B" in n)
    return (f"Reliable salary data is unavailable for {where}{terms}: the vacancy states no salary and there is "
            f"no verified benchmark for this market, role and contract type.{scope} No salary expectation is "
            "suggested.")


def format_recommendation(rec: SalaryRecommendation | None, *, title: str, reason: str | None = None,
                          information: MarketInformation | None = None) -> str:
    """Compact Telegram HTML: the copyable figure, the source line and the context lines.

    Without a recommendation, ``information`` (a sourced range of unknown gross/net basis) is shown as plain
    context with no copyable line; otherwise ``reason`` explains why no figure is given.
    """
    def e(text: str) -> str:
        return html.escape(text, quote=False)
    if rec is None and information is not None:
        link = f'<a href="{html.escape(information.source_url)}">Benchmark source</a>'
        return "\n".join([f"💰 {e(title)}", e(information.headline), e(information.note), link,
                          *(e(d) for d in information.details)])
    if rec is None:
        return f"💰 {e(title)}\n{e(reason or 'Reliable salary data is unavailable. No salary expectation is suggested.')}"
    source = e(rec.note)
    if rec.source_url:
        source = f'{source}\n<a href="{html.escape(rec.source_url)}">Benchmark source</a>'
    return "\n".join([f"💰 {e(title)}", f"<code>{e(rec.line())}</code>", source, *(e(d) for d in rec.details)])
