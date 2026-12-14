"""Advisory salary estimates: benchmark selection, formats, precedence and isolation (synthetic data)."""
from __future__ import annotations

import inspect
import json
import sqlite3
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import app.cli as cli
from app.salary_estimates import (
    Benchmark,
    BenchmarkRegistry,
    BenchmarkRegistryError,
    estimate_salary,
    format_salary_estimate,
    load_benchmarks,
    parse_stated_salary,
)
from app.storage.telegram_delivery import TelegramDeliveryStorage

TODAY = date(2026, 12, 12)
REGISTRY = load_benchmarks()


def _estimate(title, location, **kw):
    return estimate_salary(title=title, company="Synthetic", location=location, registry=REGISTRY, today=TODAY, **kw)


def test_registry_entries_are_sourced_and_verified():
    ids = {b.id for b in REGISTRY.benchmarks}
    assert {"pl-java-senior-employment", "pl-java-senior-b2b", "gb-java-senior-employment",
            "ru-java-backend-senior", "nz-java-all-employment"} <= ids
    for b in REGISTRY.benchmarks:
        assert b.source_url.startswith("https://") and b.verified_at <= date(2026, 12, 14) and b.low <= b.high
    senior = next(b for b in REGISTRY.benchmarks if b.id == "pl-java-senior-employment")
    assert (senior.low, senior.high, senior.currency, senior.period, senior.tax_basis) == (25000, 28000, "PLN",
                                                                                            "month", "gross")
    b2b = next(b for b in REGISTRY.benchmarks if b.id == "pl-java-senior-b2b")
    assert (b2b.low, b2b.high, b2b.tax_basis) == (23500, 29400, "net_invoice_excl_vat")


def test_polish_senior_java_example_output():
    result = _estimate("Senior Java Developer", "Warsaw (Hybrid)")
    text = format_salary_estimate(result)
    assert result.primary.id == "pl-java-senior-employment" and result.secondary.id == "pl-java-senior-b2b"
    assert "Market range: 25,000–28,000 PLN per month, gross, employment contract" in text
    assert "B2B alternative: 23,500–29,400 PLN per month, net on invoice (excl. VAT), B2B contract" in text
    assert "Suggested negotiation range: 26,500–27,500 PLN per month, gross" in text
    assert "<pre>Salary expectation: 27,000 PLN per month gross (employment contract), negotiable.</pre>" in text
    assert "bulldogjob.com/it-report/salaries/java" in text and "(published 2026-12-02; figures observed 2026-12-04)" in text
    assert "Confidence: medium" in text and "not your minimum" in text
    # Realistic, not the top of the market.
    low, high, figure = result.suggestion
    assert 25000 < figure < 28000 and high < 28000


@pytest.mark.parametrize("title,location,expected_id", [
    ("Senior Java Developer", "London", "gb-java-senior-employment"),
    ("Java Developer (Middle)", "Kraków", "pl-java-middle-employment"),
    ("Middle Java-разработчик", "Москва", "ru-java-backend-middle"),
    ("Senior Python Backend Developer", "Санкт-Петербург", "ru-backend-senior"),
])
def test_country_role_and_seniority_selection(title, location, expected_id):
    assert _estimate(title, location).primary.id == expected_id


def test_b2b_versus_employment_contracts():
    b2b = _estimate("Senior Java Developer", "Poland (Remote)", description="Contract: B2B, long-term project.")
    assert b2b.primary.contract == "b2b" and b2b.secondary is None
    assert "net (B2B invoice, excl. VAT)" in b2b.copy_text
    employment = _estimate("Senior Java Developer", "Wrocław")
    assert employment.primary.contract == "employment" and employment.secondary.contract == "b2b"


def test_monthly_annual_and_hourly_formats():
    assert "per month" in format_salary_estimate(_estimate("Senior Java Developer", "Gdańsk"))
    uk = format_salary_estimate(_estimate("Senior Java Developer", "Manchester"))
    assert "£65,000–£85,000 per year, gross" in uk and "median £70,000" in uk
    hourly = _estimate("Java Developer", "London", description="Part-time contract, £60 per hour.")
    assert hourly.stated.period == "hour" and hourly.stated.low == 60
    assert any("not directly comparable" in n for n in hourly.notes)


def test_explicit_employer_salary_takes_precedence():
    result = _estimate("Java Spring (Финтех)", "Saint Petersburg", source="hh-email",
                       stated_texts=("от 256,000 до 336,000 ₽ per month",))
    assert (result.stated.low, result.stated.high, result.stated.currency, result.stated.period) == (
        256000, 336000, "RUB", "month")
    assert result.confidence == "high" and result.suggestion[1] == 336000
    text = format_salary_estimate(result)
    assert "Employer's stated salary: от 256,000 до 336,000 ₽ per month" in text
    assert "Ожидаемый уровень дохода: 315 000 ₽ в месяц" in result.copy_text


@pytest.mark.parametrize("location,fragment", [
    ("Remote", "Worldwide or unspecified remote"),
    ("Worldwide", "Worldwide or unspecified remote"),
    ("Warsaw or London", "matches several markets"),
    ("Atlantis", "No salary market is recognised"),
])
def test_ambiguous_markets_assume_nothing(location, fragment):
    result = _estimate("Senior Java Developer", location)
    assert result.primary is None and result.copy_text is None and any(fragment in n for n in result.notes)
    assert "Market range: no verified benchmark" in format_salary_estimate(result)


def test_missing_market_data_is_explicit():
    result = _estimate("Senior Java Developer", "Berlin")
    assert result.country == "DE" and result.primary is None and result.copy_text is None
    assert any("No verified salary benchmark for Germany" in n for n in result.notes)


def test_broader_benchmark_is_labelled_approximate():
    # A non-Java backend role in NZ falls back to the general "Senior Software Developer" benchmark, labelled.
    result = _estimate("Senior Software Engineer (Microservices)", "Auckland (On-site)")
    assert result.primary.id == "nz-software-developer-senior" and result.confidence == "low"
    assert any("using general software development (not stack-specific) (approximate)" in n for n in result.notes)
    rec = recommend_salary(result)
    assert "Benchmark role: general software development (not stack-specific), Senior." in rec.details
    # A Java-specific benchmark still wins for a Java role; equal ends collapse to one figure.
    java = _estimate("Senior Java Engineer", "Auckland (On-site)")
    assert java.primary.id == "nz-java-all-employment"
    assert "NZ$130,000 per year, gross" in format_salary_estimate(java)


def test_stale_and_expired_benchmarks():
    base = next(b for b in REGISTRY.benchmarks if b.id == "gb-java-senior-employment")
    stale = BenchmarkRegistry((Benchmark(**{**base.__dict__, "verified_at": date(2026, 4, 1)}),))
    result = estimate_salary(title="Senior Java Developer", company=None, location="London", registry=stale,
                             today=TODAY)
    assert result.primary is not None and any("may be outdated" in n for n in result.notes)
    expired = BenchmarkRegistry((Benchmark(**{**base.__dict__, "verified_at": date(2025, 6, 1)}),))
    result = estimate_salary(title="Senior Java Developer", company=None, location="London", registry=expired,
                             today=TODAY)
    assert result.primary is None and any("too old" in n for n in result.notes)


def test_seniority_not_stated_stays_unknown_and_the_assumption_is_labelled():
    result = _estimate("Java Developer", "Warsaw")
    assert result.blended is not None and result.seniority == "unknown" and result.confidence == "low"
    low, high, figure = result.suggestion
    assert 17000 <= low <= figure <= high <= 26500
    rec = recommend_salary(result)
    assert "Seniority: not stated in the vacancy." in rec.details
    assert any(d.startswith("Assumption: Seniority not stated") for d in rec.details)
    stated = recommend_salary(_estimate("Middle+ Java Developer", "Warsaw"))
    assert "Seniority: Middle+ (from the title)." in stated.details
    assert not any(d.startswith("Assumption:") for d in stated.details)
    nz = recommend_salary(_estimate("Software Engineer (Java)", "Auckland"))  # all-levels benchmark: no assumption
    assert "Seniority: not stated in the vacancy; the benchmark covers all levels." in nz.details


def test_registry_validation_rejects_unsourced_entries(tmp_path):
    entry = {"id": "x", "country": "PL", "market": "Poland", "currency": "PLN", "role_family": "java_backend",
             "seniority": "senior", "contract": "employment", "period": "month", "tax_basis": "gross",
             "low": 1, "high": 2, "statistic": "s", "source_title": "t", "source_url": "http://insecure",
             "verified_at": "2026-12-01"}
    path = tmp_path / "b.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "benchmarks": [entry]}))
    with pytest.raises(BenchmarkRegistryError):
        load_benchmarks(path)


def test_stated_salary_parser_formats():
    assert parse_stated_salary("Salary: £70,000 - £85,000 per annum").high == 85000
    assert parse_stated_salary("Зарплата до 300 000 руб. в месяц").high == 300000
    assert parse_stated_salary("We use Java 17 and Spring Boot 3") is None  # numbers without salary context


@pytest.mark.parametrize("text, low, high, kind", [
    ("Salary: 70,000 - 80,000 EUR per year", 70000, 80000, "range"),
    ("Зарплата от 300 000 ₸ в месяц", 300000, None, "minimum"),
    ("Зарплата до 500 000 ₸ в месяц", None, 500000, "maximum"),
    ("Salary: €90,000 per year", 90000, 90000, "single"),
    ("Salary: from €90,000 per year", 90000, None, "minimum"),
])
def test_stated_single_figures_and_open_ranges_are_never_widened(text, low, high, kind):
    stated = parse_stated_salary(text)
    assert (stated.low, stated.high, stated.kind) == (low, high, kind)
    result = _estimate("Java Developer", "Almaty", stated_texts=(text,))
    figure = low if kind != "maximum" else high
    if kind != "range":
        assert result.suggestion == (figure, figure, figure)  # no invented second bound
    rec = recommend_salary(result)
    assert rec.source == "employer" and "Confidence: high (stated by the employer)." in rec.details


# --- Telegram action: advisory only, no effect on delivery state -------------------

class _Client:
    def __init__(self):
        self.messages, self.answers = [], []

    def send_text_message(self, text, **kw):
        self.messages.append((text, kw))
        return SimpleNamespace(message_id=1)

    def answer_callback_query(self, callback_id, text=None):
        self.answers.append(text)


def _state(db: Path):
    with sqlite3.connect(db) as conn:
        return [conn.execute(f"select * from {t} order by 1").fetchall()
                for t in ("telegram_deliveries", "telegram_state", "application_history")]


def test_salary_action_replies_without_changing_delivery_or_quota_state(tmp_path, monkeypatch):
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.save_sent(source="hh-email", external_id="ru-1", chat_id="c", message_id=7)
    storage.set_state("linkedin_manual_review_quota", '{"day": "2026-12-04", "identities": []}')
    meta = {"kind": "hh_email", "salary": {"text": "от 256,000 до 336,000 ₽ per month"}}
    storage.save_prepare_cache(source="hh-email", external_id="ru-1", evaluation_json=None,
                               analysis_text="Title: Java Spring (Финтех)\nDescription:\n<not available in LinkedIn "
                                             "email>\n", title="Java Spring (Финтех)", company="Synthetic",
                               location="Saint Petersburg", url="https://hh.ru/vacancy/1",
                               content_completeness="MINIMAL", visible_text=json.dumps(meta, ensure_ascii=False))
    storage.upsert_application_history(source="hh-email", external_id="ru-1", title="Java Spring (Финтех)",
                                       company="Synthetic", location="Saint Petersburg", url="u", decision=None,
                                       decision_reason=None, recommended_resume=None)
    monkeypatch.setattr(cli, "_generate_standalone_cover_letter", lambda **kw: pytest.fail("no LLM call"))
    before = _state(tmp_path / "jobs.db")
    client = _Client()
    cli._send_salary_estimate(client=client, storage=storage, source="hh-email", external_id="ru-1", chat_id="c",  # noqa: SLF001
                              message_id=7, callback_id="cb", today=TODAY)
    (text, kw) = client.messages[0]
    assert kw["parse_mode"] == "HTML" and kw["reply_to_message_id"] == 7
    assert "<code>315,000 RUB/month</code>" in text  # one figure; HH did not state gross/net, so none is invented
    assert "employer's stated salary (от 256,000 до 336,000 ₽ per month)" in text
    assert "Gross/net: not stated by the employer." in text and "Period: per month." in text
    assert client.answers == ["Оценка зарплаты отправлена"] and _state(tmp_path / "jobs.db") == before

    cli._send_salary_estimate(client=client, storage=storage, source="hh-email", external_id="ru-2", chat_id="c",  # noqa: SLF001
                              message_id=7, callback_id="cb", today=TODAY)
    assert "не найдена" in client.answers[-1] and len(client.messages) == 1


def test_salary_module_is_not_used_by_discovery_or_routing():
    import app.company_watch.manual_review as manual_review
    import app.company_watch.selection_policy as selection_policy

    for module in (selection_policy, manual_review):
        assert "salary_estimates" not in inspect.getsource(module)
        assert "salary_market" not in inspect.getsource(module)
    import ast

    tree = ast.parse(inspect.getsource(cli))
    users = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
             and any(isinstance(n, ast.ImportFrom) and n.module in {"app.salary_estimates", "app.salary_market"}
                     for n in ast.walk(node))}
    # Only the on-demand Telegram Salary action uses the salary modules.
    assert users == {"_salary_reply", "_salary_employer_reply", "_process_salary_input", "_send_salary_estimate"}


# --- One recommended expectation (Telegram Salary button) ----------------------------

from app.salary_estimates import (  # noqa: E402
    SalaryRecommendation,
    format_recommendation,
    market_information,
    recommend_salary,
    unavailable_reason,
)


def test_recommendation_line_format():
    assert SalaryRecommendation(75000, "EUR", "year", "gross", "benchmark", "n").line() == "75,000 EUR gross/year"
    assert SalaryRecommendation(27000, "PLN", "month", None, "employer", "n").line() == "27,000 PLN/month"
    assert SalaryRecommendation(25000, "PLN", "month", "B2B invoice excl. VAT", "benchmark", "n", "b2b").line() == \
        "25,000 PLN/month, B2B invoice excl. VAT"
    assert SalaryRecommendation(300000, "RUB", None, None, "employer", "n").line() == "300,000 RUB (period not stated)"


def test_benchmark_recommendation_shows_source_date_range_basis_seniority_and_confidence():
    rec = recommend_salary(_estimate("Senior Java Developer", "Warsaw (Hybrid)"))
    assert rec.line() == "27,000 PLN gross/month" and rec.source == "benchmark"
    text = format_recommendation(rec, title="Senior Java Developer")
    assert text.splitlines()[1] == "<code>27,000 PLN gross/month</code>"
    assert "Poland" in text and "Bulldogjob" in text and "2026-12-02" in text and 'href="https://' in text
    assert "Market range:" in text and "per month, gross" in text and "Seniority: Senior (from the title)." in text
    assert "Confidence: medium" in text


def test_employer_salary_comes_first_and_keeps_its_basis():
    rec = recommend_salary(_estimate("Java Developer", "London", description="Salary: £70,000 - £80,000 per annum gross"))
    assert rec.source == "employer" and rec.line() == "77,500 GBP gross/year"


def test_b2b_benchmark_keeps_invoice_semantics():
    rec = recommend_salary(_estimate("Senior Java Developer", "Poland (Remote)", description="B2B contract."))
    assert rec.line().endswith("PLN/month, B2B invoice excl. VAT") and rec.contract == "b2b"


def test_unsupported_market_or_part_time_gives_no_figure():
    assert recommend_salary(_estimate("Senior Java Developer", "Remote")) is None
    kazakhstan = _estimate("Java Developer", "Алматы", source="hh-email")
    assert recommend_salary(kazakhstan) is None
    assert unavailable_reason(kazakhstan).startswith("Reliable salary data is unavailable for Kazakhstan")
    part_time = _estimate("Java Developer", "Berlin", description="Part-time, 20 hours per week.")
    assert recommend_salary(part_time) is None and "hourly, part-time" in unavailable_reason(part_time)
    text = format_recommendation(None, title="Java Developer", reason=unavailable_reason(kazakhstan))
    assert "<code>" not in text and "No salary expectation is suggested." in text


def _salary_cache_keys(tmp_path) -> list[str]:
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        return [k for (k,) in conn.execute("select key from telegram_state where key like 'salary_estimate:%' and value != ''")]


def _salary_world(tmp_path, monkeypatch, *, location, title="Senior Java Developer"):
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    storage.save_sent(source="linkedin-email", external_id="v1", chat_id="c", message_id=7)
    storage.save_prepare_cache(source="linkedin-email", external_id="v1", evaluation_json=None,
                               analysis_text=f"Title: {title}\nDescription:\nBackend services in Java.\n",
                               title=title, company="Synthetic", location=location, url="https://x/1",
                               content_completeness="FULL")
    calls = []

    def no_llm(*args, **kwargs):
        calls.append(kwargs)
        raise AssertionError("Salary must never call an LLM")

    from app.llm_client import LLMClient
    monkeypatch.setattr(LLMClient, "_request_content", no_llm)
    monkeypatch.setattr(cli, "_generate_standalone_cover_letter", lambda **kw: pytest.fail("no letter"))
    client = _Client()

    def press():
        cli._send_salary_estimate(client=client, storage=storage, source="linkedin-email", external_id="v1",  # noqa: SLF001
                                  chat_id="c", message_id=7, callback_id="cb", today=TODAY)
    return storage, client, calls, press


def test_benchmark_market_makes_no_llm_request(tmp_path, monkeypatch):
    _, client, calls, press = _salary_world(tmp_path, monkeypatch, location="Warsaw")
    press()
    assert calls == [] and "<code>27,000 PLN gross/month</code>" in client.messages[0][0]


def test_missing_benchmark_reports_unavailable_data_without_llm_or_cache(tmp_path, monkeypatch):
    storage, client, calls, press = _salary_world(tmp_path, monkeypatch, location="Berlin")
    press()
    press()
    assert calls == [] and len(client.messages) == 2 and _salary_cache_keys(tmp_path) == []
    for text, _ in client.messages:
        assert "unavailable for Germany" in text and "<code>" not in text and "No salary expectation" in text


def test_cached_llm_guess_is_never_served(tmp_path, monkeypatch):
    storage, client, calls, press = _salary_world(tmp_path, monkeypatch, location="Almaty", title="Java Developer")
    guess = json.dumps({"amount": 3600000, "currency": "KZT", "period": "year", "basis": "gross",
                        "source": "approximate", "note": "Approximate market estimate — Kazakhstan."})
    storage.set_state("salary_estimate:linkedin-email:v1",
                      json.dumps({"created": "2026-12-04", "recommendation": guess}))
    press()
    (text, _), = client.messages
    assert calls == [] and "3,600,000" not in text and "unavailable for Kazakhstan" in text
    assert _salary_cache_keys(tmp_path) == ["salary_estimate:linkedin-email:v1"]  # left in place, never read


def test_unknown_market_opens_the_input_without_llm(tmp_path, monkeypatch):
    _, client, calls, press = _salary_world(tmp_path, monkeypatch, location="Remote")
    press()
    (text, kw) = client.messages[0]
    assert calls == [] and text.startswith("Укажите страну") and "<code>" not in text
    assert [b.text for row in kw["buttons"] for b in row] == ["✖️ Отмена"]  # Cancel only


def test_no_llm_salary_estimator_remains():
    from app.llm_client import LLMClient

    assert not hasattr(LLMClient, "estimate_salary") and not hasattr(cli, "_approximate_salary_with_llm")
    assert not Path("prompts/estimate_salary.md").exists()
    import app.salary_estimates as salary_estimates
    for module in (salary_estimates, __import__("app.salary_market", fromlist=["x"])):
        assert "llm_client" not in inspect.getsource(module) and "LLMClient" not in inspect.getsource(module)


# --- Benchmark interpretation: approved NZ/AU/RU entries (2026-12-12) ---------------------------------

def test_approved_benchmarks_keep_their_source_basis():
    by_id = {b.id: b for b in REGISTRY.benchmarks}
    for item_id in ("nz-software-developer-ungraded", "nz-software-developer-senior", "nz-ai-engineer-ungraded",
                    "au-java-ungraded", "au-java-senior", "au-ai-engineer-ungraded"):
        b = by_id[item_id]
        assert (b.period, b.tax_basis, b.compensation, b.contract) == ("year", "gross", "base_salary", "employment")
        assert b.source_date is None and b.source_edition == "2026 Salary Guide"
        assert b.verified_at == date(2026, 12, 12) and "roberthalf.com" in b.source_url
    assert by_id["nz-software-developer-ungraded"].role_family == "software_development"
    assert by_id["au-java-ungraded"].role_family == "java_backend"
    assert (by_id["au-java-senior"].low, by_id["au-java-senior"].median, by_id["au-java-senior"].high) == (
        140000, 150000, 165000)
    ai = by_id["ru-ai-engineer-middle"]
    assert (ai.role_family, ai.seniority, ai.confidence, ai.tax_basis, ai.compensation, ai.sample_size) == (
        "ai_engineering", "middle", "low", "unspecified", "total_income_incl_bonus", 40)
    java = by_id["ru-java-backend-senior"]
    assert (java.low, java.median, java.high, java.sample_size) == (310833, 380000, 450833, 341)
    assert "locations%5B%5D=ct_444" in java.source_url and "in Russia" in java.statistic
    for item_id, values in (("ru-backend-senior", (285000, 351666, 431666, 1766)),
                            ("ru-backend-middle", (162500, 224545, 291666, 2667))):
        backend = by_id[item_id]
        assert (backend.low, backend.median, backend.high, backend.sample_size) == values
        assert "locations%5B%5D=ct_444" in backend.source_url and "in Russia" in backend.statistic
        assert (backend.tax_basis, backend.compensation, backend.verified_at) == (
            "unspecified", "total_income_incl_bonus", date(2026, 12, 12))
    # Not approved: Kazakhstan, Uzbekistan, ML developer substitutes, contractor rates.
    assert not {b.country for b in REGISTRY.benchmarks} & {"KZ", "UZ"}
    assert not any("ML" in b.source_title or "ml-engineer" in b.source_url for b in REGISTRY.benchmarks)
    assert all(b.period != "hour" and b.compensation != "invoice_rate" for b in REGISTRY.benchmarks
               if b.country in {"NZ", "AU"})


def test_ungraded_role_is_not_equated_to_middle():
    result = _estimate("Middle Java Developer", "Sydney")
    assert result.primary.id == "au-java-ungraded" and result.confidence == "low"
    rec = recommend_salary(result)
    assert "Benchmark role: Java/Kotlin backend, ungraded role title (no seniority level; not equated to Middle)." \
        in rec.details
    assert any("not equated to Middle or any other level" in d for d in rec.details)
    assert "Seniority: Middle (from the title)." in rec.details
    unknown = recommend_salary(_estimate("Java Developer", "Melbourne"))
    assert "Seniority: not stated in the vacancy; the benchmark role title is ungraded." in unknown.details
    senior = _estimate("Senior Java Developer", "Brisbane")
    assert senior.primary.id == "au-java-senior" and senior.confidence == "medium"


def test_australian_senior_java_shows_basis_and_dates():
    result = _estimate("Senior Java Developer", "Sydney NSW")
    rec = recommend_salary(result)
    assert rec.source == "benchmark" and rec.currency == "AUD" and rec.period == "year" and rec.basis == "gross base"
    assert 150000 <= rec.amount < 165000 and rec.line().endswith("AUD gross base/year")
    assert rec.note == ("Source: Robert Half 2026 Australia Salary Guide — Senior Java Developer (2026 Salary "
                        "Guide, exact publication date not stated; figures observed 2026-12-12) — Australia.")
    assert "Pay basis: base salary only (bonuses and benefits excluded); gross." in rec.details
    assert any("excluding bonuses, benefits and superannuation" in d for d in rec.details)


@pytest.mark.parametrize("title,location", [
    ("Senior AI Engineer", "Auckland"),
    ("AI Engineer (LLM agents)", "Sydney"),
])
def test_applied_ai_uses_ai_engineer_benchmarks(title, location):
    result = _estimate(title, location)
    assert result.role_family == "ai_engineering" and result.primary.role_family == "ai_engineering"
    assert result.primary.seniority == "ungraded"


def test_unknown_gross_net_is_information_only_without_a_copyable_figure():
    result = _estimate("Middle AI Engineer (LLM)", "Москва")
    assert result.primary.id == "ru-ai-engineer-middle" and result.informational
    assert result.suggestion is None and result.copy_text is None and recommend_salary(result) is None
    assert result.confidence == "low"  # the entry's small-sample cap
    info = market_information(result)
    assert info is not None and "does not state whether the figures are gross or net" in info.headline
    assert any(d.startswith("Market range: 84,166–179,583 ₽ per month") for d in info.details)
    assert "Pay basis: reported total income including bonuses; gross/net not stated by the source; " \
        "40 responses." in info.details
    assert "live salary calculator, exact publication date not stated; figures observed 2026-12-12" in info.note
    text = format_recommendation(None, title="Middle AI Engineer (LLM)", information=info)
    assert "<code>" not in text and "<pre>" not in text and "Market data for information only" in text
    # Russian Java benchmarks are informational too (gross/net not stated by Habr Career).
    java = _estimate("Senior Java Developer", "Москва")
    assert java.primary.id == "ru-java-backend-senior" and java.informational and java.copy_text is None


def test_employer_salary_still_wins_over_an_informational_benchmark():
    result = _estimate("Senior Java Developer", "Москва", stated_texts=("Зарплата от 400 000 ₽ в месяц",))
    assert result.stated is not None and not result.informational
    rec = recommend_salary(result)
    assert rec.source == "employer" and rec.amount == 400000
    assert market_information(result) is None


def test_permanent_salaries_are_never_converted_to_contractor_rates():
    from app.salary_market import SalaryMarket

    contractor = SalaryMarket(kind="country", code="AU", label="Australia", currency="AUD", contract="contractor", period="day")
    result = estimate_salary(title="Senior Java Developer", company=None, location="Sydney", registry=REGISTRY,
                             today=TODAY, salary_market=contractor)
    assert result.primary is None and recommend_salary(result) is None and market_information(result) is None
    b2b_text = _estimate("Senior Java Developer", "Sydney", description="Independent contractor, 6 month contract.")
    assert b2b_text.primary is None and b2b_text.copy_text is None
    assert any("not converted into contractor rates" in n for n in b2b_text.notes)
    hourly = SalaryMarket(kind="country", code="NZ", label="New Zealand", currency="NZD", contract="contractor", period="hour")
    nz = estimate_salary(title="AI Engineer", company=None, location="Wellington", registry=REGISTRY, today=TODAY,
                         salary_market=hourly)
    assert recommend_salary(nz) is None and market_information(nz) is None


def test_registry_rejects_unknown_compensation_and_level(tmp_path):
    entry = {"id": "x", "country": "NZ", "market": "New Zealand", "currency": "NZD", "role_family": "java_backend",
             "seniority": "senior", "contract": "employment", "period": "year", "tax_basis": "gross",
             "low": 1, "high": 2, "statistic": "s", "source_title": "t", "source_url": "https://example.org",
             "verified_at": "2026-12-01"}
    for bad in ({"compensation": "guess"}, {"seniority": "junior"}, {"confidence": "high"},
                {"role_family": "ml_engineering"}):
        path = tmp_path / "b.yaml"
        path.write_text(yaml.safe_dump({"schema_version": 1, "benchmarks": [{**entry, **bad}]}))
        with pytest.raises(BenchmarkRegistryError):
            load_benchmarks(path)

