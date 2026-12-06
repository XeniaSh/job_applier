"""Which compensation market a salary expectation should use (advisory only).

Deterministic resolution, in order: a market the user confirmed for the vacancy,
the structured vacancy location, then explicit employment-location statements in
a stored description ("must be based in", "remote within", "Location:"). The
employer's headquarters, offices, customers or the countries where it operates
never decide the market, and neither does the candidate's own location. "Remote"
alone is not worldwide. The result never affects filtering, routing or delivery
and is never evidence of work authorization or sponsorship.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from app.salary_estimates import COUNTRY_CURRENCY, detect_country

# code -> (label, currency, pattern). English and Russian names, demonyms and main cities.
_MARKETS: dict[str, tuple[str, str, str]] = {
    "NZ": ("New Zealand", "NZD", r"new zealand|\bnz\b|aotearoa|auckland|wellington|christchurch|tauranga|"
                                 r"новая зеландия|новой зеландии|новую зеландию"),
    "AU": ("Australia", "AUD", r"australia|sydney|melbourne|brisbane|perth|adelaide|canberra|австрали\w*"),
    "PL": ("Poland", "PLN", r"poland|polska|warsaw|warszawa|krak[oó]w|wroc[lł]aw|gda[nń]sk|pozna[nń]|польш\w*|варшав\w*"),
    "GB": ("United Kingdom", "GBP", r"united kingdom|\buk\b|\bu\.k\.|great britain|britain|england|scotland|london|"
                                    r"manchester|edinburgh|великобритани\w*|британи\w*|англи[яиюей]|лондон\w*"),
    "RU": ("Russia", "RUB", r"\brussia\b|росси[яиюей]|\bрф\b|москв\w*|moscow|санкт|saint petersburg|st\.? petersburg"),
    "KZ": ("Kazakhstan", "KZT", r"kazakhstan|казахстан\w*|алматы|almaty|астан\w*|astana"),
    "UZ": ("Uzbekistan", "UZS", r"uzbekistan|узбекистан\w*|ташкент\w*|tashkent"),
    "DE": ("Germany", "EUR", r"germany|deutschland|berlin|munich|münchen|hamburg|frankfurt|cologne|köln|stuttgart|"
                             r"германи\w*|берлин\w*|мюнхен\w*"),
    "NL": ("Netherlands", "EUR", r"netherlands|holland|amsterdam|rotterdam|utrecht|eindhoven|нидерланд\w*|"
                                 r"голланди\w*|амстердам\w*"),
    "CA": ("Canada", "CAD", r"canada|toronto|vancouver|montreal|ottawa|calgary|канад\w*|торонто"),
    "US": ("United States", "USD", r"united states|\busa\b|\bu\.s\.a?\.?|\bus\b(?=[,\s)]|$)|america\b|new york|"
                                   r"san francisco|seattle|сша|соединённ\w+ штат\w*|соединенн\w+ штат\w*|америк\w*"),
    "SG": ("Singapore", "SGD", r"singapore|сингапур\w*"),
    "AE": ("United Arab Emirates", "AED", r"united arab emirates|\buae\b|dubai|abu dhabi|оаэ|эмират\w*|дуба[йи]\w*"),
    "ES": ("Spain", "EUR", r"\bspain\b|españa|madrid|barcelona|испани\w*|мадрид\w*|барселон\w*"),
    "PT": ("Portugal", "EUR", r"portugal|lisbon|lisboa|porto\b|португали\w*|лиссабон\w*"),
    "FR": ("France", "EUR", r"\bfrance\b|paris\b|франци\w*|париж\w*"),
    "IT": ("Italy", "EUR", r"\bitaly\b|italia|milan|rome\b|итали\w*|милан\w*"),
    "IE": ("Ireland", "EUR", r"ireland|dublin|ирланди\w*|дублин\w*"),
    "FI": ("Finland", "EUR", r"finland|helsinki|финлянди\w*|хельсинки"),
    "EE": ("Estonia", "EUR", r"estonia|tallinn|эстони\w*|таллин\w*"),
    "LT": ("Lithuania", "EUR", r"lithuania|vilnius|литв\w*|вильнюс\w*"),
    "LV": ("Latvia", "EUR", r"latvia|riga\b|латви\w*|рига\b|риге\b"),
    "AT": ("Austria", "EUR", r"austria|vienna|wien\b|австри\w*|вен[аеуы]\b"),
    "CY": ("Cyprus", "EUR", r"cyprus|limassol|кипр\w*|лимассол\w*"),
    "SE": ("Sweden", "SEK", r"sweden|stockholm|швеци\w*|стокгольм\w*"),
    "CZ": ("Czechia", "CZK", r"czech|prague|praha|чехи\w*|праг[аеиу]\b"),
    "CH": ("Switzerland", "CHF", r"switzerland|zurich|zürich|geneva|швейцари\w*|цюрих\w*"),
    "RS": ("Serbia", "RSD", r"serbia|belgrade|серби\w*|белград\w*"),
    "GE": ("Georgia", "GEL", r"georgia(?!,? (?:usa|us)\b)|tbilisi|грузи[яиюей]|тбилиси"),
    "AM": ("Armenia", "AMD", r"armenia|yerevan|армени\w*|ереван\w*"),
    "TR": ("Turkey", "TRY", r"turkey|türkiye|istanbul|турци\w*|стамбул\w*"),
    "IL": ("Israel", "ILS", r"israel|tel aviv|израил\w*|тель-авив\w*"),
    "IN": ("India", "INR", r"\bindia\b|bengaluru|bangalore|hyderabad|pune\b|инди[яиюей]"),
    "JP": ("Japan", "JPY", r"\bjapan\b|tokyo|япони\w*|токио"),
}
# Regions: an explicitly labelled approximation in a conventional currency.
_REGIONS: dict[str, tuple[str, str, str]] = {
    "EU": ("Europe remote", "EUR", r"\beurope\b|\beu\b|european union|европ\w*|\bевросоюз\w*|\bес\b"),
    "EMEA": ("EMEA remote", "EUR", r"\bemea\b"),
    "LATAM": ("Latin America remote", "USD", r"\blatam\b|latin america|латинск\w* америк\w*"),
    "APAC": ("APAC remote", "USD", r"\bapac\b|asia[- ]pacific|азиатско-тихоокеанск\w*"),
    "NA": ("North America remote", "USD", r"north america|северн\w* америк\w*"),
}
_WORLDWIDE = re.compile(r"worldwide|anywhere in the world|work from anywhere(?! in (?!the world))|globally remote|"
                        r"global remote|remote[- ]global|\bglobal\b(?= *(?:remote|team|hiring))|по всему миру|весь мир|"
                        r"из любой (?:точки|страны)|international remote|международн\w* удал\w*", re.I)

# Statements that name where the job is done (employment market).
_EMPLOYMENT_CUE = re.compile(
    r"(?:must|should|need to|required to) (?:be )?(?:based|located|living|reside|residing|resident)\w*\s+(?:in|within)|"
    r"\b(?:based|located|living)\s+(?:in|within)|candidates?\s+(?:based\s+)?(?:in|from|within)|residents? of|"
    r"(?:remote|work remotely|remotely)\s*(?:\(|from|within|in|across|[-–:])|open to (?:candidates|applicants|people)"
    r"\s+(?:in|from|based in)|hiring (?:in|from|across)|eligible to work in|right to work in|"
    r"work (?:authori[sz]ation|permit) (?:for|in)|\blocation\s*:|\bwork location\s*:|"
    r"this (?:role|position|job) is (?:based|located|open) in|you(?:'ll| will) (?:be )?(?:based|working) (?:in|from)|"
    r"anywhere in|"
    r"(?:офис|локация|место работы|расположен\w*|проживани\w*|находиться|работа)\s*(?:в|:)|"
    r"удал[её]нн\w*\s+(?:работ\w+\s+)?(?:из|по|в|внутри)|только (?:из|для|в)",
    re.I)
# Context that never decides the market (headquarters, offices, customers, operations).
_INCIDENTAL = re.compile(
    r"headquarter\w*|\bhq\b|offices? (?:in|across|around)|customers?|clients?|users?|partners?|operat\w+ in|"
    r"presence in|founded in|serv\w+ (?:customers|clients|businesses)|штаб-квартир\w*|клиент\w*|офисы в|"
    r"представительств\w*", re.I)

_CONTRACTOR = re.compile(
    r"\b(?:contractor|freelance\w*|independent contractor|day rate|daily rate|hourly rate|"
    r"\d+[- ]months? contract|contract (?:role|position|basis|engagement|assignment|opportunity)|"
    r"contract)\b|фриланс\w*|подряд\w*|договор\w* гпх|\bгпх\b", re.I)
_EMPLOYMENT = re.compile(r"\bpermanent\b|\bperm\b|full[- ]time employee|employment contract|трудов\w+ договор\w*|"
                         r"в штат\w*|штатн\w+|по тк\b|бессрочн\w+", re.I)
_B2B = re.compile(r"\bb2b\b|самозанят\w*|\bип\b|sole trader|business[- ]to[- ]business", re.I)
_HOURLY = re.compile(r"\bhourly\b|per hour|/\s?h(?:ou)?r\b|\bhour\b|почасов\w*|в час\b|ставк\w* в час", re.I)
_DAILY = re.compile(r"\bdaily\b|day rate|daily rate|per day|в день|посуточн\w*|дневн\w+ ставк\w*", re.I)
_MONTHLY = re.compile(r"\bmonthly\b|per month|в месяц|ежемесячн\w*|помесячн\w*", re.I)
_YEARLY = re.compile(r"\bannual\w*|per year|yearly|per annum|в год\b|годов\w+", re.I)
_PART_TIME = re.compile(r"part[- ]time|частичн\w+ занятост\w*|неполн\w+ (?:рабоч\w+ )?(?:день|недел\w+|занятост\w*)", re.I)
# Vacancy descriptions mention "B2B SaaS", "monthly active users", "smart contracts": only explicit
# compensation wording counts there. Short user replies ("Poland, B2B") use the loose patterns above.
_STRICT_B2B = re.compile(
    r"\bb2b\s*(?:contract|agreement|basis|cooperation|engagement|invoice|\(|or\b|/)|(?:on|via|through) (?:a )?b2b\b|"
    r"umow\w* b2b|kontrakt b2b|контракт\w* b2b|по b2b|b2b[- ]контракт\w*|самозанят\w*|"
    r"оформлени\w* (?:через |как )?ип\b|sole trader", re.I)
_STRICT_CONTRACTOR = re.compile(
    r"\b(?:contractor|freelance\w*|independent contractor|day rate|daily rate|hourly rate|"
    r"\d+[- ]months? contract|contract (?:role|position|basis|engagement|assignment|opportunity))\b|"
    r"^\s*contract\s*[-\u2013|:]|фриланс\w*|договор\w* гпх|\bгпх\b", re.I | re.M)
_STRICT_EMPLOYMENT = re.compile(
    r"\bpermanent (?:role|position|employment|contract|job|full[- ]time)\b|employment contract|"
    r"full[- ]time employee|трудов\w+ договор\w*|оформлени\w* (?:в штат|по тк)|бессрочн\w+ договор\w*", re.I)
_PAY = r"(?:salary|compensation|pay|paid|rate|wage|remuneration|зарплат\w*|оклад\w*|ставк\w*|оплат\w*|доход\w*)"
_STRICT_HOURLY = re.compile(r"hourly rate|per hour|/\s?h(?:ou)?r\b|почасов\w*|в час\b", re.I)
_STRICT_DAILY = re.compile(r"day rate|daily rate|per day|в день\b|дневн\w+ ставк\w*", re.I)
_STRICT_MONTHLY = re.compile(rf"{_PAY}[^.\n]{{0,40}}(?:monthly|per month|a month|в месяц)|"
                             rf"(?:monthly|per month)\s+{_PAY}", re.I)
_STRICT_YEARLY = re.compile(rf"{_PAY}[^.\n]{{0,40}}(?:annual\w*|per year|per annum|a year|в год)|"
                            rf"(?:annual|yearly)\s+{_PAY}", re.I)
_HOURS_PER_WEEK = re.compile(r"(\d{1,2})(?:\s*[-–]\s*\d{1,2})?\s*(?:hours|hrs|h|часов|часа|ч)\.?\s*(?:per|a|/|в)\s*"
                             r"(?:week|wk|неделю|нед)\b", re.I)


@dataclass(frozen=True)
class SalaryMarket:
    kind: str  # country | region | worldwide
    code: str  # ISO country code, region code, or WW
    label: str  # "Germany", "Europe remote", "Worldwide remote"
    currency: str  # local currency; USD/EUR as a labelled convention for worldwide/regions
    contract: str | None = None  # employment | b2b | contractor | None (unknown)
    period: str | None = None  # hour | day | month | year | None (market custom)
    hours_per_week: int | None = None  # part-time workload when stated; never invented
    part_time: bool = False
    source: str = "location"  # location | description | user

    @property
    def country(self) -> str | None:
        return self.code if self.kind == "country" else None

    def key(self) -> str:
        """Cache key component: a market change, contract or period change gives a new estimate."""
        return "|".join(str(x) for x in (self.kind, self.code, self.contract or "-", self.period or "-",
                                         self.hours_per_week or "-", "pt" if self.part_time else "ft"))

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str | None) -> "SalaryMarket | None":
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})
        except (ValueError, TypeError, KeyError):
            return None


@dataclass(frozen=True)
class Resolution:
    market: SalaryMarket | None
    question: str | None = None  # one short clarification when the market stays ambiguous


def _find_markets(text: str) -> list[tuple[str, str]]:
    """[(kind, code)] for every country, region or worldwide statement found in a short text."""
    found = [("country", code) for code, (_, _, pattern) in _MARKETS.items() if re.search(pattern, text, re.I)]
    found += [("region", code) for code, (_, _, pattern) in _REGIONS.items() if re.search(pattern, text, re.I)]
    if _WORLDWIDE.search(text):
        found.append(("worldwide", "WW"))
    return found


def _market(kind: str, code: str, **terms) -> SalaryMarket:
    if kind == "country":
        label, currency, _ = _MARKETS[code]
        currency = COUNTRY_CURRENCY.get(code, currency)
    elif kind == "region":
        label, currency, _ = _REGIONS[code]
    else:
        label, currency = "Worldwide remote", "USD"
    return SalaryMarket(kind=kind, code=code, label=label, currency=currency, **terms)


def compensation_terms(text: str, *, strict: bool = True) -> dict:
    """Contract type, period and part-time workload stated in the text (unknown stays None).

    ``strict`` (vacancy descriptions) accepts only explicit compensation wording; short user
    replies are read loosely.
    """
    b2b, employment, contractor = ((_STRICT_B2B, _STRICT_EMPLOYMENT, _STRICT_CONTRACTOR) if strict
                                   else (_B2B, _EMPLOYMENT, _CONTRACTOR))
    hourly, daily, monthly, yearly = ((_STRICT_HOURLY, _STRICT_DAILY, _STRICT_MONTHLY, _STRICT_YEARLY) if strict
                                      else (_HOURLY, _DAILY, _MONTHLY, _YEARLY))
    contract = ("b2b" if b2b.search(text) else "employment" if employment.search(text)
                else "contractor" if contractor.search(text) else None)
    part_time = bool(_PART_TIME.search(text))
    hours = _HOURS_PER_WEEK.search(text)
    hours_per_week = int(hours.group(1)) if hours and 1 <= int(hours.group(1)) < 40 else None
    period = ("hour" if hourly.search(text) else "day" if daily.search(text)
              else "month" if monthly.search(text) else "year" if yearly.search(text) else None)
    if part_time and period is None and hours_per_week is None:
        period = "hour"  # unknown workload: a rate, never an invented monthly total
    return {"contract": contract, "period": period, "hours_per_week": hours_per_week,
            "part_time": part_time or hours_per_week is not None}


def _employment_markets(description: str) -> list[tuple[str, str]]:
    """Markets named in employment-location statements; incidental mentions are ignored."""
    found: list[tuple[str, str]] = []
    for cue in _EMPLOYMENT_CUE.finditer(description):
        start = max(description.rfind(sep, 0, cue.start()) for sep in (".", "\n", ";", "!")) + 1
        if _INCIDENTAL.search(description[start:cue.start()]):
            continue
        tail = re.split(r"[.;\n!]", description[cue.end():cue.end() + 90], maxsplit=1)[0]
        for item in _find_markets(tail):
            if item not in found:
                found.append(item)
    for sentence in re.split(r"(?<=[.!?\n])", description):
        if _WORLDWIDE.search(sentence) and not _INCIDENTAL.search(sentence) and ("worldwide", "WW") not in found:
            found.append(("worldwide", "WW"))
    return found


def _choose(found: list[tuple[str, str]]) -> tuple[tuple[str, str] | None, str | None]:
    countries = [f for f in found if f[0] == "country"]
    regions = [f for f in found if f[0] == "region"]
    if len(countries) == 1:
        return countries[0], None
    if len(countries) > 1:
        names = " или ".join(_MARKETS[c][0] for _, c in countries[:3])
        return None, f"Указано несколько стран. Для какой рассчитать зарплату: {names}?"
    if len(regions) == 1:
        return regions[0], None
    if len(regions) > 1:
        return None, "Укажите регион или страну работы (например, Europe remote или Germany)."
    if found:
        return found[0], None  # worldwide
    return None, None


def resolve_market(*, location: str | None, descriptions: tuple[str | None, ...] = (), source: str = "",
                   title: str = "", confirmed: SalaryMarket | None = None) -> Resolution:
    if confirmed is not None:
        return Resolution(confirmed)
    texts = [d for d in descriptions if d and d.strip()]
    terms = compensation_terms("\n".join([title, *texts]))
    code, label, _ = detect_country(location, source)
    if code is not None:
        return Resolution(_market("country", code, source="location", **terms))
    location_markets = _find_markets(location or "")
    if not location_markets and _WORLDWIDE.search(location or ""):
        location_markets = [("worldwide", "WW")]
    chosen, question = _choose([m for m in location_markets if m[0] != "worldwide"])
    if chosen is not None:
        return Resolution(_market(*chosen, source="location", **terms))
    stated = [m for text in texts for m in _employment_markets(text)]
    restricted = [m for m in stated if m[0] != "worldwide"]
    chosen, question_desc = _choose(restricted)
    if chosen is not None:
        return Resolution(_market(*chosen, source="description", **terms))
    if question or question_desc:
        return Resolution(None, question or question_desc)
    if ("worldwide", "WW") in stated or ("worldwide", "WW") in location_markets:
        return Resolution(_market("worldwide", "WW", source="description" if stated else "location", **terms))
    return Resolution(None)


def parse_market_input(text: str) -> tuple[SalaryMarket | None, str | None, bool]:
    """User reply -> (market, clarification, looks_like_description).

    Short replies name a country, region or worldwide plus optional contract and
    period ("Poland, B2B", "NZ, contractor, hourly"). Long text is treated as a
    vacancy description and resolved like a stored one.
    """
    value = (text or "").strip()
    description = len(value) >= 200 or value.count("\n") >= 3
    terms = compensation_terms(value, strict=False)
    if description:
        resolution = resolve_market(location=None, descriptions=(value,))
        if resolution.market is not None:
            return SalaryMarket(**{**asdict(resolution.market), "source": "user"}), None, True
        return None, (resolution.question or "В описании не указана страна работы. Укажите страну (например, "
                      "Germany или Польша) и, при необходимости, формат работы."), True
    found = _find_markets(value)
    if not found and re.search(r"\bremote\b|удал[её]нн\w*", value, re.I):
        return None, "Укажите страну или регион удалённой работы (например, Germany, Europe remote или Worldwide).", False
    chosen, question = _choose([f for f in found if f[0] != "worldwide"])
    if chosen is None and question is None and ("worldwide", "WW") in found:
        chosen = ("worldwide", "WW")
    if chosen is None:
        return None, question or ("Не удалось распознать страну. Укажите страну (например, Germany или Польша) или "
                                  "вставьте описание вакансии."), False
    return _market(*chosen, source="user", **terms), None, False
