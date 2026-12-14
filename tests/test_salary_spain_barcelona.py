"""Barcelona salary benchmarks (Blu Selection guide): locality scope, experience bands, contracts, precedence.

Synthetic vacancies except the Marfeel regression, whose stored data is only the title, company and location.
"""
from __future__ import annotations

import re
from datetime import date

import pytest
import yaml

from app.salary_estimates import (
    BenchmarkRegistryError,
    estimate_salary,
    format_recommendation,
    load_benchmarks,
    market_information,
    recommend_salary,
    required_experience,
    unavailable_reason,
)
from app.salary_market import resolve_market
from tests.test_salary_market_input import SalaryEnv

TODAY = date(2026, 12, 14)
REGISTRY = load_benchmarks()


def _salary(title, location, description="", stated=()):
    """The Salary action's path: market resolution, estimate, recommendation or information or reason."""
    market = resolve_market(location=location, descriptions=(description,), title=title).market
    estimate = estimate_salary(title=title, company="Synthetic", location=location, description=description,
                               source="linkedin-email", stated_texts=stated, registry=REGISTRY, today=TODAY,
                               salary_market=market)
    rec = recommend_salary(estimate, contract=market.contract if market else None)
    info = market_information(estimate) if rec is None else None
    reason = None if rec or info else unavailable_reason(estimate, market=market.label if market else None,
                                                          contract=market.contract if market else None)
    return estimate, rec, format_recommendation(rec, title=title, reason=reason, information=info)


def test_registry_holds_the_verified_barcelona_figures_only():
    spain = {b.id: b for b in REGISTRY.benchmarks if b.country == "ES"}
    assert {k: (b.role_family, b.experience_min_years, b.experience_max_years, b.low, b.high)
            for k, b in spain.items()} == {
        "es-barcelona-java-1-3y": ("java_backend", 1, 3, 30000, 40000),
        "es-barcelona-java-4-7y": ("java_backend", 4, 7, 40000, 60000),
        "es-barcelona-java-8y-plus": ("java_backend", 8, None, 60000, 100000),
        "es-barcelona-ai-engineer-1-3y": ("ai_engineering", 1, 3, 40000, 55000),
        "es-barcelona-ai-engineer-4-7y": ("ai_engineering", 4, 7, 55000, 85000),
        "es-barcelona-ai-engineer-8y-plus": ("ai_engineering", 8, None, 85000, 110000),
    }
    for b in spain.values():
        assert (b.locality, b.seniority, b.currency, b.period, b.tax_basis, b.compensation, b.contract) == (
            "Barcelona", "experience_band", "EUR", "year", "gross", "base_salary", "unspecified")
        assert b.median is None and b.sample_size is None and b.source_date is None  # never invented
        assert b.source_url == "https://www.bluselection.com/employers/barcelona-salary-guide-2026"
    # No Kotlin, generic backend or other Spanish figures were added.
    assert {b.role_family for b in spain.values()} == {"java_backend", "ai_engineering"}


def test_marfeel_java_developer_barcelona_shows_bands_without_choosing_one():
    """Regression: Marfeel "Java Developer", location "Barcelona", no description in the LinkedIn email."""
    estimate, rec, text = _salary("Java Developer", "Barcelona")
    assert rec is None and estimate.informational and estimate.confidence == "low"
    assert [b.id for b in estimate.bands] == ["es-barcelona-java-1-3y", "es-barcelona-java-4-7y",
                                              "es-barcelona-java-8y-plus"]
    assert "1–3 years of experience: €30,000–€40,000; 4–7 years of experience: €40,000–€60,000; " \
           "8+ years of experience: €60,000–€100,000 per year, gross" in text
    assert "Required experience not stated in the vacancy" in text and "none can be selected" in text
    assert "Barcelona only (not Spain-wide)" in text and "— Barcelona, Spain." in text
    assert "last updated November 2026" in text and "<code>" not in text
    assert not re.search(r"\b(?:Middle|Senior)\b", text)  # bands are never translated into grades


def test_marfeel_regression_through_the_salary_button(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.vacancy("linkedin-email", "v1", title="Java Developer", company="Marfeel", location="Barcelona",
                completeness="PARTIAL", analysis_text="Title: Java Developer\nCompany: Marfeel\nLocation: Barcelona\n"
                                                      "Description:\n<not available in LinkedIn email>\n")
    env.salary()
    (result,) = env.results()
    assert "4–7 years of experience: €40,000–€60,000" in result and "8+ years of experience: €60,000–€100,000" in result
    assert "Market data for information only" in result and "<code>" not in result and env.llm_calls == []


@pytest.mark.parametrize("description, band_id", [
    ("Requirements: 5+ years of experience with Java and Spring.", "es-barcelona-java-4-7y"),
    ("At least 2 years of professional experience in Java.", "es-barcelona-java-1-3y"),
    ("You have 10+ years of backend experience.", "es-barcelona-java-8y-plus"),
    ("Requisitos: al menos 4 años de experiencia con Java.", "es-barcelona-java-4-7y"),
    ("Опыт от 8 лет в разработке на Java.", "es-barcelona-java-8y-plus"),
])
def test_open_ended_minimum_selects_the_band_containing_the_minimum(description, band_id):
    estimate, rec, text = _salary("Java Developer", "Barcelona, Catalonia, Spain", description)
    assert estimate.required_experience[1] is None  # a minimum, not a bounded range
    assert estimate.primary.id == band_id and not estimate.bands
    assert rec.source == "benchmark" and rec.currency == "EUR" and rec.period == "year" and rec.basis == "gross base"
    assert estimate.primary.low <= rec.amount <= estimate.primary.high
    assert "requires a minimum of" in text and "falls within this band" not in text
    assert estimate.confidence == "medium"


def test_minimum_below_the_top_band_says_more_experienced_candidates_may_sit_higher():
    _, _, text = _salary("Java Developer", "Barcelona", "5+ years of experience with Java.")
    assert "a minimum of 5 years of experience, so the band containing that minimum is used" in text
    assert "more experienced candidates may fall in a higher band" in text
    _, _, top = _salary("Java Developer", "Barcelona", "10+ years of experience with Java.")
    assert "more experienced candidates" not in top  # already the open-ended top band


def test_experience_parsing_distinguishes_ranges_from_minimums():
    assert required_experience("3-5 years of experience in Java.") == (3, 5)
    assert required_experience("Опыт от 3 до 5 лет.") == (3, 5)
    assert required_experience("5+ years of experience.") == (5, None)
    assert required_experience("At least 5 years of experience.") == (5, None)
    assert required_experience("Опыт от 5 лет.") == (5, None)


def test_range_within_one_band_selects_it():
    estimate, rec, text = _salary("Java Developer", "Barcelona", "4-6 years of experience with Java.")
    assert estimate.primary.id == "es-barcelona-java-4-7y" and rec.source == "benchmark"
    assert "the vacancy's experience range (4–6 years) falls within this band" in text


@pytest.mark.parametrize("description, band_ids", [
    ("3-5 years of experience building Java services.", ["es-barcelona-java-1-3y", "es-barcelona-java-4-7y"]),
    ("Опыт от 6 до 10 лет на Java.", ["es-barcelona-java-4-7y", "es-barcelona-java-8y-plus"]),
])
def test_range_spanning_several_bands_shows_the_applicable_bands(description, band_ids):
    estimate, rec, text = _salary("Java Developer", "Barcelona", description)
    assert rec is None and estimate.primary is None and [b.id for b in estimate.bands] == band_ids
    assert "overlaps several of the source's bands" in text and "<code>" not in text
    assert len(re.findall(r"years of experience: €", text)) == 2  # only the applicable bands


def test_marfeel_with_a_stated_requirement_gives_a_copyable_figure():
    estimate, rec, text = _salary("Java Developer", "Barcelona", "5+ years of experience with Java.")
    assert "<code>53,500 EUR gross base/year</code>" in text
    assert "Market range: €40,000–€60,000 per year, gross, contract type not stated" in text
    assert "4–7 years of experience" in text
    # The figure is explained as a calculation, never as a market median or a source statistic.
    assert ("Calculated expectation (not a source statistic or median): the midpoint of the source range (the "
            "source states no median) €50,000 plus 35% of the distance to the top of the range €60,000 = €53,500."
            ) in text
    assert "Negotiation range: €50,000–€56,000" in text
    assert ", median" not in text and "median €" not in text  # no figure is labelled a median


def test_source_median_is_named_as_the_anchor_when_the_source_reports_one():
    from tests.test_salary_estimates import _estimate
    rec = recommend_salary(_estimate("Senior Java Developer", "Brisbane"))
    calc = next(d for d in rec.details if d.startswith("Calculated expectation"))
    assert "the source's median A$150,000" in calc and "not a source statistic or median" in calc


def test_employer_history_is_not_a_requirement():
    assert required_experience("We have 20 years of experience in media analytics.") is None
    assert required_experience("Java and Spring Boot experience.") is None


def test_unknown_seniority_and_title_level_are_never_mapped_to_a_band():
    estimate, rec, text = _salary("Senior Java Developer", "Barcelona")
    assert rec is None and len(estimate.bands) == 3 and estimate.primary is None
    assert "the title's Senior level is not mapped to a band" in text and "<code>" not in text
    # Out-of-band stated experience is labelled, not stretched.
    estimate, rec, text = _salary("Java Developer", "Barcelona", "No prior experience required: 0 years of experience.")
    assert rec is None and "outside the source's bands" in text


@pytest.mark.parametrize("location", ["Spain (Remote)", "Madrid, Community of Madrid, Spain", "Valencia, Spain",
                                      "Spain"])
def test_spain_outside_barcelona_gets_no_barcelona_figure(location):
    estimate, rec, text = _salary("Java Software Engineer", location, "5+ years of experience with Java.")
    assert rec is None and estimate.primary is None and not estimate.bands and not estimate.informational
    assert "unavailable for Spain" in text and "cover Barcelona only" in text and "€" not in text


def test_remote_permanent_barcelona_role_keeps_the_salary_benchmark_with_a_caveat():
    estimate, rec, text = _salary("Java Developer", "Barcelona, Catalonia, Spain (Remote)",
                                  "Permanent position. 5+ years of experience with Java.")
    assert rec is not None and rec.source == "benchmark" and estimate.primary.id == "es-barcelona-java-4-7y"
    assert "remote roles often price differently" in text and estimate.confidence == "low"
    assert "Contract type: not stated by the source" in text
    assert "contract" not in (rec.contract or "")  # remote is not read as a contractor arrangement


@pytest.mark.parametrize("description, fragment", [
    ("International B2B contract with our Barcelona team. 5+ years of experience.", "Spain (b2b)"),
    ("Independent contractor, 6 month contract. 5+ years of experience.", "Spain (contractor)"),
    ("Hourly rate, freelance engagement. 5+ years of experience.", "Spain (contractor)"),
])
def test_b2b_contractor_and_hourly_terms_never_use_the_salary_bands(description, fragment):
    estimate, rec, text = _salary("Java Developer", "Barcelona", description)
    assert rec is None and estimate.primary is None and not estimate.bands
    assert fragment in text and "<code>" not in text and "€" not in text


def test_employer_stated_compensation_takes_precedence():
    estimate, rec, text = _salary("Java Developer", "Barcelona",
                                  "Salary: €55,000 - €65,000 per year gross. 5+ years of experience.")
    assert rec.source == "employer" and "employer's stated salary" in text and "Blu Selection" not in text
    assert "Calculated, not stated by the employer: the midpoint of the employer's range (60,000)" in text


def test_barcelona_ai_engineer_band():
    estimate, rec, text = _salary("AI Engineer (LLM applications)", "Barcelona",
                                  "4+ years of experience building LLM applications in production.")
    assert estimate.primary.id == "es-barcelona-ai-engineer-4-7y" and rec.source == "benchmark"
    assert "Blu Selection — Barcelona Salary Guide 2026 (AI Engineer)" in text


@pytest.mark.parametrize("change", [
    {"locality": None},  # a pattern without its locality label
    {"experience_min_years": None},  # a band without bounds
    {"experience_min_years": 8, "experience_max_years": 3},
    {"locality_pattern": "barcelona("},
])
def test_registry_rejects_inconsistent_scope_or_band_entries(tmp_path, change):
    data = yaml.safe_load(open("config/salary_benchmarks.yaml", encoding="utf-8"))
    entry = next(b for b in data["benchmarks"] if b["id"] == "es-barcelona-java-4-7y")
    entry.update(change)
    path = tmp_path / "bench.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    with pytest.raises(BenchmarkRegistryError):
        load_benchmarks(path)


# --- stack: Java-specific benchmarks ------------------------------------------------

def test_kotlin_vacancy_gets_java_figures_only_as_a_labelled_proxy():
    estimate, rec, text = _salary("Kotlin Developer", "Barcelona", "5+ years of experience with Kotlin.")
    assert rec is None and estimate.informational and estimate.primary.id == "es-barcelona-java-4-7y"
    assert "Kotlin vacancy: the source has no Kotlin figure, so the Java benchmark is shown only as an " \
           "informational proxy" in text
    assert "another stack (Java)" in text and "<code>" not in text and "Calculated expectation" not in text
    # Every market: Java-specific figures never become a Kotlin recommendation.
    estimate, rec, text = _salary("Senior Kotlin Developer", "Warsaw, Poland")
    assert rec is None and "Kotlin vacancy" in text and "<code>" not in text


def test_kotlin_and_java_vacancy_keeps_the_java_recommendation():
    _, rec, text = _salary("Kotlin/Java Developer", "Barcelona", "5+ years of experience.")
    assert rec.source == "benchmark" and "<code>53,500 EUR gross base/year</code>" in text


@pytest.mark.parametrize("title, description", [
    ("Go Developer", "5+ years of experience."),
    ("Backend Engineer (Go)", "5+ years of experience building services."),
    ("Python Developer", "5+ years of experience. Java is a plus."),
    (".NET Developer", "5+ years of experience with C#."),
    ("Backend Developer", "Our stack: Python, Django and PostgreSQL. 5+ years of experience."),
])
def test_named_non_jvm_stacks_never_use_java_benchmarks(title, description):
    estimate, rec, text = _salary(title, "Barcelona", description)
    assert rec is None and estimate.primary is None and not estimate.bands and not estimate.informational
    assert "Java" not in text and "€" not in text and "unavailable for Spain" in text


def test_named_non_jvm_stack_gets_no_java_fallback_in_other_markets():
    from tests.test_salary_estimates import _estimate
    result = _estimate("Senior Go Developer", "Sydney")
    assert result.primary is None and result.copy_text is None and recommend_salary(result) is None


def test_backend_vacancy_without_a_named_language_gets_a_labelled_java_proxy():
    estimate, rec, text = _salary("Backend Developer", "Barcelona", "5+ years of experience building APIs.")
    assert rec is None and estimate.informational
    assert "names no programming language: the Java benchmark is shown only as an informational proxy" in text
