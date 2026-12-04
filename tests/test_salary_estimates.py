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

TODAY = date(2026, 12, 4)
REGISTRY = load_benchmarks()


def _estimate(title, location, **kw):
    return estimate_salary(title=title, company="Synthetic", location=location, registry=REGISTRY, today=TODAY, **kw)


def test_registry_entries_are_sourced_and_verified():
    ids = {b.id for b in REGISTRY.benchmarks}
    assert {"pl-java-senior-employment", "pl-java-senior-b2b", "gb-java-senior-employment",
            "ru-java-backend-senior", "nz-java-all-employment"} <= ids
    for b in REGISTRY.benchmarks:
        assert b.source_url.startswith("https://") and b.verified_at <= TODAY and b.low <= b.high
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
    assert "bulldogjob.com/it-report/salaries/java" in text and "(2026-12-02)" in text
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
    result = _estimate("Senior Software Engineer (Microservices)", "Auckland (On-site)")
    assert result.primary.id == "nz-java-all-employment" and result.confidence == "low"
    assert any("approximate" in n for n in result.notes)
    assert "NZ$130,000 per year, gross" in format_salary_estimate(result)  # equal ends collapse to one figure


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


def test_seniority_not_stated_uses_middle_plus_between_medians():
    result = _estimate("Java Developer", "Москва")
    assert result.blended is not None and result.seniority == "middle_plus"
    low, high, figure = result.suggestion
    assert 248749 <= low <= figure <= high <= 380000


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
    assert "Employer's stated salary: от 256,000 до 336,000 ₽ per month" in text and "<pre>" in text
    assert client.answers == ["Оценка зарплаты отправлена"] and _state(tmp_path / "jobs.db") == before

    cli._send_salary_estimate(client=client, storage=storage, source="hh-email", external_id="ru-2", chat_id="c",  # noqa: SLF001
                              message_id=7, callback_id="cb", today=TODAY)
    assert "не найдена" in client.answers[-1] and len(client.messages) == 1


def test_salary_module_is_not_used_by_discovery_or_routing():
    import app.company_watch.manual_review as manual_review
    import app.company_watch.selection_policy as selection_policy

    for module in (selection_policy, manual_review):
        assert "salary_estimates" not in inspect.getsource(module)
    cli_source = inspect.getsource(cli)
    assert cli_source.count("app.salary_estimates") == 1  # only the on-demand Telegram action
