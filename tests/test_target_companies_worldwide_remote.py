"""Worldwide remote evidence: slogans, perks and country-scoped remote are not worldwide. Synthetic data."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.company_watch.feasibility import assess_application_feasibility, worldwide_remote_evidence
from app.company_watch.selection_policy import select_delivery
from app.models import Decision
from tests.test_run_target_companies import _evaluation, _vacancy


@pytest.mark.parametrize("text", [
    "From idea to product, our platform empowers teams to work together in real time from anywhere in the world.",
    "Our vision is to reimagine the way people come together, from anywhere in the world, and on any device.",
    "Hybrid roles have the flexibility to work from anywhere for up to 4 weeks per year.",
    "For certain roles, we can help with relocation from anywhere in the world.",
    "We help entrepreneurs start an internet business from anywhere in the world.",
    "This role is remote within the United States; you can work from anywhere in the US.",
    "Remote worldwide is not offered: work from anywhere in Canada.",
])
def test_slogans_perks_relocation_and_country_scoped_remote_are_not_worldwide(text):
    assert not worldwide_remote_evidence(text.lower())


@pytest.mark.parametrize("text", ["This is a globally remote role.", "Fully remote: we hire globally.",
                                  "We believe you can do your best work from anywhere.",
                                  "Remote worldwide; candidates can be based anywhere."])
def test_explicit_worldwide_employment_statements_remain_worldwide(text):
    assert worldwide_remote_evidence(text.lower())


def test_us_office_role_with_a_product_slogan_is_not_routed_as_worldwide():
    vacancy = replace(_vacancy(company="Agoda", external_id="7", title="Senior Java Engineer",
                               description="Our product empowers teams to collaborate from anywhere in the world. "
                                           "Build Java services. " * 3), location="San Francisco, CA, United States")
    feasibility = assess_application_feasibility(vacancy_text=vacancy.to_analysis_text(), location=vacancy.location)
    assert feasibility.remote_type != "worldwide" and not feasibility.alternative_remote_route
    selection = select_delivery(vacancy, _evaluation(Decision.STRONG_MATCH), feasibility)
    assert "worldwide" not in selection.reason.lower()
