"""Advisory salary estimate for one delivered vacancy (on demand only).

Never used for filtering, routing, quotas or discovery, and never calls an LLM
or a paid salary service. Source priority:
1. salary stated by the employer in the stored vacancy data;
2. (employer-specific salary evidence: none is stored, so none is claimed);
3. a verified market benchmark for the vacancy's country, role and seniority;
4. a broader benchmark (other role family or all levels), labelled approximate.

The market is the vacancy's country, never the candidate's location. When the
country is unknown or the role is worldwide remote, no market is assumed.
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
ROLE_FAMILIES = ("java_backend", "backend", "fintech_backend", "ai_engineering")
_FAMILY_LABEL = {"java_backend": "Java/Kotlin backend", "backend": "backend software engineering",
                 "fintech_backend": "fintech backend", "ai_engineering": "AI engineering"}
_FALLBACK = {"fintech_backend": ("fintech_backend", "java_backend", "backend"),
             "java_backend": ("java_backend", "backend"),
             "backend": ("backend", "java_backend"),
             "ai_engineering": ("ai_engineering", "backend")}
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
_B2B = re.compile(r"\bb2b\b|contractor|самозанят|\bип\b", re.IGNORECASE)
_NOT_FULL_TIME = re.compile(r"hourly|per hour|/\s?h(?:ou)?r\b|part[- ]time|почасов|частичн\w+ занятост|"
                            r"project[- ]based|проектн\w+ работ|freelance|фриланс", re.IGNORECASE)
_AMOUNT = r"\d{1,3}(?:[ ,.\u00a0\u202f]\d{3})+|\d+(?:[.,]\d+)?\s?[kк]\b|\d+(?:[.,]\d{1,2})?"
_CURRENCY = (r"(?:\$|€|£|₽|₸|zł|pln|nzd|aud|usd|eur|gbp|rub|руб\.?|kzt|тенге|uzs|сум|cad|sgd|aed)")
_RANGE = re.compile(
    rf"(?:(?:от|from)\s*(?P<from>{_AMOUNT}))?\s*(?:(?:до|to|[-–—])\s*(?P<to>{_AMOUNT}))?\s*(?P<cur>{_CURRENCY})",
    re.IGNORECASE)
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
        if (item.role_family not in ROLE_FAMILIES or item.seniority not in {"middle", "senior", "all"}
                or item.contract not in {"employment", "b2b", "unspecified"} or item.period not in _PERIOD_EN
                or item.tax_basis not in _BASIS_EN or not 0 < item.low <= item.high
                or not str(item.source_url).startswith("https://")):
            raise BenchmarkRegistryError(f"{item.id}: invalid benchmark entry")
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


@dataclass
class SalaryEstimate:
    title: str
    company: str | None
    language: str  # language of the copyable line
    country: str | None
    market: str | None
    role_family: str
    seniority: str
    stated: StatedSalary | None = None
    primary: Benchmark | None = None
    secondary: Benchmark | None = None  # e.g. the B2B range when the contract type is unknown
    blended: tuple[Benchmark, Benchmark] | None = None  # Middle+ between Middle and Senior
    suggestion: tuple[float, float, float] | None = None  # (negotiation low, high, copy figure)
    suggestion_unit: tuple[str, str, str, str] | None = None  # currency, period, tax basis, contract
    copy_text: str | None = None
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
    """Salary-only seniority (routing classifiers are not changed): Middle/Middle+ titles are recognised here."""
    from app.company_watch.hh_route import hh_seniority

    label = hh_seniority(title or "").label
    if label in {"UNKNOWN", "MID"}:
        if _MIDDLE_PLUS.search(title or ""):
            return "middle_plus"
        if _MIDDLE.search(title or "") or label == "MID":
            return "middle"
    return {"SENIOR": "senior", "STAFF_PLUS": "lead", "LEAD_MANAGER": "lead", "JUNIOR": "junior",
            "INTERN": "junior", "MID": "middle"}.get(label, "middle_plus")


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
    """Explicit employer salary in the stored vacancy text (HH notification salary, ad text). Never inferred."""
    for text in texts:
        if not text:
            continue
        for clause in re.split(r"[\n;•]|(?<=[.!?])\s", text):
            if not _SALARY_CONTEXT.search(clause) and not re.search(_CURRENCY, clause, re.IGNORECASE):
                continue
            for pattern in (_RANGE, _PREFIX_RANGE):
                match = pattern.search(clause)
                if match and (match.group("from") or match.group("to")):
                    if not _SALARY_CONTEXT.search(clause) and not (match.group("from") and match.group("to")):
                        continue
                    low, high = _amount(match.group("from")), _amount(match.group("to"))
                    if low is None and high is not None and pattern is _PREFIX_RANGE:
                        low, high = high, None
                    return StatedSalary(text=" ".join(clause.split())[:160], low=low, high=high,
                                        currency=_currency_code(match.group("cur")), period=_period(clause))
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


def _pick(registry: BenchmarkRegistry, *, country: str, family: str, seniority: str, contract: str | None,
          today: date) -> Benchmark | None:
    pool = [b for b in registry.benchmarks if b.country == country and b.role_family == family
            and b.seniority == seniority and _fresh(b, registry, today)]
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
        low = result.stated.low or result.stated.high * 0.85
        high = result.stated.high or result.stated.low * 1.2
        mid = (low + high) / 2
        # Employer figures stay exact; only the suggested single figure is rounded.
        result.suggestion = (mid, high, _round(mid + 0.5 * (high - mid)))
        result.suggestion_unit = (result.stated.currency or "", result.stated.period or "", "as stated by the employer",
                                  "")
        result.confidence = "high"
        if not result.stated.high:
            result.notes.append("The employer states only a minimum; the suggestion starts at that minimum.")
    if country is None or not benchmark_allowed:
        if result.stated is None and country is None:
            result.notes.append("No reliable market benchmark can be selected without a single vacancy market.")
        result.copy_text = _copy_text(result)
        return result

    chain = _FALLBACK[family]
    levels = {"senior": ("senior", "all"), "lead": ("senior", "all"), "middle": ("middle", "all"),
              "middle_plus": ("middle_plus", "senior", "all"), "junior": ("middle", "all")}[seniority]
    for fam in chain:
        for level in levels:
            if level == "middle_plus":
                mid = _pick(registry, country=country, family=fam, seniority="middle", contract=contract, today=today)
                sen = _pick(registry, country=country, family=fam, seniority="senior", contract=contract, today=today)
                if mid and sen and (mid.currency, mid.period, mid.contract) == (sen.currency, sen.period, sen.contract):
                    result.blended = (mid, sen)
                    break
                continue
            found = _pick(registry, country=country, family=fam, seniority=level, contract=contract, today=today)
            if found:
                result.primary = found
                break
        if result.primary or result.blended:
            if fam != family:
                result.notes.append(f"No {_FAMILY_LABEL[family]} benchmark for {market}; using "
                                    f"{_FAMILY_LABEL[fam]} (approximate).")
            break
    base = result.primary or (result.blended[1] if result.blended else None)
    if base is None:
        expired = [b for b in registry.benchmarks if b.country == country and not _fresh(b, registry, today)]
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
    if base.tax_basis == "unspecified":
        result.notes.append("The source does not state whether figures are gross or net; confirm the basis "
                            "the application form expects.")

    if result.blended:
        mid, sen = result.blended
        low = mid.median or (mid.low + mid.high) / 2
        high = sen.median or (sen.low + sen.high) / 2
        market_low, market_high, median = low, high, None
        result.notes.append("Seniority not stated: Middle+ range between the Middle and Senior benchmark medians.")
    else:
        market_low, market_high, median = base.low, base.high, base.median
    if result.suggestion is None:
        result.suggestion = _suggest(market_low, market_high, median)
        result.suggestion_unit = (base.currency, base.period, base.tax_basis, base.contract)
        exact = (not result.notes or all(n.startswith("Advertised as remote") for n in result.notes))
        result.confidence = "medium" if exact and base.seniority != "all" else "low"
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
    level = {"middle_plus": "Middle+ (not stated)", "lead": "Lead/Staff"}.get(result.seniority,
                                                                             result.seniority.capitalize())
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
        sources = {(mid.source_title, mid.source_url, mid.source_date)}
    elif result.primary:
        lines.append(f"Market range: {e(_range_line(result.primary))}")
        sources = {(result.primary.source_title, result.primary.source_url, result.primary.source_date)}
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
    for title, url, when in sorted(sources, key=str):
        date_text = when.isoformat() if when else "date not stated"
        lines.append(f"Source: <a href=\"{e(url)}\">{e(title)}</a> ({e(date_text)})")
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
CACHE_PREFIX = "salary_estimate:"
CACHE_DAYS = 30
RATE_PERIODS = ("hour", "day", "month", "year")


@dataclass(frozen=True)
class SalaryRecommendation:
    amount: float
    currency: str
    period: str | None  # hour | day | month | year; None when not stated (never invented)
    basis: str | None  # gross | net | B2B invoice excl. VAT | None when unknown
    source: str  # employer | benchmark | approximate
    note: str  # one short context line
    contract: str | None = None  # employment | b2b | contractor | None

    def line(self) -> str:
        """For example "75,000 EUR gross/year", "26,000 PLN/month, B2B invoice excl. VAT",
        "120 NZD/hour, contractor rate"."""
        amount = f"{int(round(self.amount)):,} {self.currency}"
        if self.period is None:
            return f"{amount}{' ' + self.basis if self.basis else ''} (period not stated)"
        if self.basis and "invoice" in self.basis:
            return f"{amount}/{self.period}, {self.basis}"
        if self.contract == "contractor" and self.basis is None:
            return f"{amount}/{self.period}, contractor rate"
        return f"{amount} {self.basis + '/' if self.basis else '/'}{self.period}".replace(" /", "/")

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str) -> "SalaryRecommendation":
        data = json.loads(raw)  # entries cached before `contract` existed stay readable
        if data.get("basis") == "net B2B invoice":
            data["basis"] = "B2B invoice excl. VAT"
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


def _level_label(seniority: str) -> str:
    return {"middle_plus": "Middle+", "lead": "Lead"}.get(seniority, seniority.capitalize())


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
        return SalaryRecommendation(figure, currency, period or None, stated_basis, "employer",
                                    f"Based on the employer's stated salary ({text}).")
    if any("not directly comparable" in n for n in estimate.notes):
        return None  # hourly / part-time / project terms: a full-time figure would mislead
    item = estimate.primary or (estimate.blended[1] if estimate.blended else None)
    if item is None or (contract in {"b2b", "employment"} and item_contract != contract):
        return None
    when = item.source_date.isoformat() if item.source_date else "undated"
    approximate = estimate.confidence == "low"
    note = (f"Source: verified market benchmark{' (approximate)' if approximate else ''} — {estimate.market}, "
            f"{_level_label(estimate.seniority)}; {item.source_title.split(' — ')[0]} ({when}).")
    return SalaryRecommendation(figure, currency, period, _BASIS_LABEL.get(basis), "benchmark", note,
                                contract=item_contract if item_contract in {"b2b", "employment"} else None)


def approximate_request(estimate: SalaryEstimate, *, title: str, company: str | None, location: str | None,
                        description: str, market=None) -> dict | None:
    """Model input for one rough estimate, or None when no market (and so no currency) is known.

    The currency is fixed here: the market's local currency, or USD/EUR as an explicit
    estimation convention for worldwide or regional remote work. A requested period
    (hourly/daily rate, part-time) is fixed too.
    """
    if market is None:
        currency = COUNTRY_CURRENCY.get(estimate.country or "")
        if currency is None or any("not directly comparable" in n for n in estimate.notes):
            return None
        contract = "b2b" if _B2B.search(f"{title}\n{description}") else "unknown"
        return {"title": title, "company": company, "location": location, "country": estimate.market,
                "market_kind": "country", "currency": currency, "seniority": _level_label(estimate.seniority),
                "specialization": _FAMILY_LABEL[estimate.role_family], "contract_type": contract, "period": None,
                "hours_per_week": None, "vacancy_excerpt": (description or "")[:1500]}
    period = market.period
    if market.part_time:
        period = "hour"  # part-time: a rate (a monthly total only from a stated workload, computed afterwards)
    elif market.kind != "country" and period is None:
        period = "year" if market.contract == "employment" else "month"
    return {"title": title, "company": company, "location": location, "country": market.label,
            "market_kind": market.kind, "currency": market.currency, "seniority": _level_label(estimate.seniority),
            "specialization": _FAMILY_LABEL[estimate.role_family], "contract_type": market.contract or "unknown",
            "period": period, "hours_per_week": market.hours_per_week, "vacancy_excerpt": (description or "")[:1500]}


def parse_approximate(raw: str, *, request: dict) -> SalaryRecommendation:
    """Validate the model's JSON: the currency (and a requested period) must be what we asked for."""
    data = json.loads(raw)
    amount, period, basis = data.get("amount"), data.get("period"), data.get("basis")
    if data.get("currency") != request["currency"]:
        raise ValueError("currency differs from the vacancy market")
    if not isinstance(amount, (int, float)) or amount <= 0 or period not in RATE_PERIODS:
        raise ValueError("invalid amount or period")
    if request.get("period") and period != request["period"]:
        raise ValueError("period differs from the requested period")
    contract = request.get("contract_type")
    basis_label = {"gross": "gross", "net": "net", "b2b_net": "B2B invoice excl. VAT"}.get(basis)
    if contract == "b2b":
        basis_label = "B2B invoice excl. VAT"
    elif contract == "contractor":
        basis_label = None  # a contractor rate is never take-home income
    kind = request.get("market_kind", "country")
    if kind == "worldwide":
        note = (f"Approximate international remote {'employment' if contract == 'employment' else 'contractor'} "
                "estimate (USD as an estimation convention, not the employer's currency).")
    elif kind == "region":
        note = f"Approximate regional estimate — {request['country']} ({request['currency']} as a convention)."
    else:
        note = f"Approximate market estimate — {request['country']}."
    hours = request.get("hours_per_week")
    value, unit = float(amount), period
    if period == "hour" and hours:
        value, unit = float(amount) * hours * 52 / 12, "month"
        note += f" Part-time {hours} h/week at about {_round(float(amount)):,.0f} {request['currency']}/hour."
    return SalaryRecommendation(_round(value), request["currency"], unit, basis_label, "approximate", note,
                                contract=contract if contract in {"employment", "b2b", "contractor"} else None)


def format_recommendation(rec: SalaryRecommendation | None, *, title: str, reason: str | None = None) -> str:
    """Compact Telegram HTML: the copyable figure and one context line."""
    def e(text: str) -> str:
        return html.escape(text, quote=False)
    if rec is None:
        return f"💰 {e(title)}\n{e(reason or 'Not enough information for a salary expectation.')}"
    return f"💰 {e(title)}\n<code>{e(rec.line())}</code>\n{e(rec.note)}"
