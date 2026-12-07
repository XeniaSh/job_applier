"""NZ-first Target Companies analysis scheduling (analysis selection only). Synthetic data."""
from __future__ import annotations

from dataclasses import replace

from app.models import Decision
from tests.test_run_target_companies import _CountingAnalyzer, _evaluation, _run_cycle, _vacancy


def nz(external_id, company="Halter", title="Software Engineer - Platform"):
    v = _vacancy(company=company, external_id=external_id, title=title,
                 description=f"Build backend services in Java. Team {external_id}. " * 8)
    return replace(v, location="Auckland, New Zealand")


def other(external_id, company="Stripe"):
    return _vacancy(company=company, external_id=external_id, title="Senior Java Backend Engineer",
                    description=f"Build payment services in Java and Kotlin. Team {external_id}. " * 8)


def test_nz_vacancies_win_budget_contention_without_stated_sponsorship(monkeypatch, tmp_path):
    vacancies = [other(str(i)) for i in range(5)] + [other(str(i), company="Adyen") for i in range(10, 15)] + [nz("90")]
    _, analyzer, _, _ = _run_cycle(monkeypatch, tmp_path, vacancies=vacancies, analyze_limit=2,
                                   analyzer=_CountingAnalyzer(_evaluation(Decision.IGNORE)))
    assert len(analyzer.calls) == 2 and any("Team 90." in call for call in analyzer.calls)


def test_per_employer_cap_still_applies_to_nz_vacancies(monkeypatch, tmp_path):
    vacancies = [nz(str(i)) for i in range(12)] + [other("50")]
    _, analyzer, _, _ = _run_cycle(monkeypatch, tmp_path, vacancies=vacancies, analyze_limit=30,
                                   analyze_limit_per_company=10,
                                   analyzer=_CountingAnalyzer(_evaluation(Decision.IGNORE)))
    nz_calls = [call for call in analyzer.calls if "Halter" in call or "Auckland" in call]
    assert len(nz_calls) == 10 and len(analyzer.calls) == 11  # NZ capped at 10; the other employer still analysed


