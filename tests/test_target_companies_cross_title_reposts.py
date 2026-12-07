"""Cross-title repost suppression for Target Companies (current listings only). Synthetic data."""
from __future__ import annotations

from dataclasses import replace

from app.company_watch.reposts import equivalence_key, equivalent_title, substantive_description
from app.models import Decision
from tests.test_run_target_companies import _CountingAnalyzer, _evaluation, _run_cycle, _vacancy

ROLE = """About the team
The Payments for Banks team builds the services that let partner banks offer our transfers to their customers.
What you'll do
Design, build and operate highly available services in Java and Spring Boot on a microservices architecture.
Own APIs used by partner banks and improve reliability, observability and performance.
What you'll need
Experience designing distributed systems and working closely with product partners.
What we offer
Starting salary: 111,000 - 145,000 + RSUs
"""
RECRUITER_FOOTER = """Interested?
Find out more:
Interested in more than one role?
If you're interested in multiple roles, please apply for just one - the one you're most excited about.
If you submit multiple applications requiring the same assessment, we'll continue your recruitment journey using your first application.
This helps ensure a fair and consistent interview process.
"""
ORIGINAL_TITLE = "Senior Software Engineer II - Payments for Banks"


def vac(external_id, *, title=ORIGINAL_TITLE, description=ROLE, location="Remote"):
    return replace(_vacancy(company="Agoda", external_id=external_id, title=title, description=description),
                   location=location)


def deliver_first(monkeypatch, tmp_path, original):
    _, _, telegram, deliveries = _run_cycle(monkeypatch, tmp_path, vacancies=[original],
                                            analyzer=_CountingAnalyzer(_evaluation(Decision.STRONG_MATCH)))
    assert len(telegram.cards) == 1
    return deliveries


def analysed_titles(monkeypatch, tmp_path, deliveries, vacancies):
    result, analyzer, telegram, _ = _run_cycle(monkeypatch, tmp_path, vacancies=vacancies, deliveries=deliveries,
                                               analyzer=_CountingAnalyzer(_evaluation(Decision.STRONG_MATCH)))
    return [v.title for v in vacancies if any(v.description in call and v.title in call for call in analyzer.calls)], \
        telegram, result


def test_developer_title_with_recruiter_footer_is_the_delivered_role(monkeypatch, tmp_path):
    original = vac("100")
    deliveries = deliver_first(monkeypatch, tmp_path, original)
    duplicate = vac("200", title="Senior Software Developer II - Payments for Banks", description=ROLE + RECRUITER_FOOTER)
    analysed, telegram, _ = analysed_titles(monkeypatch, tmp_path, deliveries, [original, duplicate])
    assert analysed == [] and telegram.cards == []  # no LLM request, no card


def test_cash_management_like_lower_band_is_a_distinct_vacancy(monkeypatch, tmp_path):
    original = vac("100", title="Senior Software Engineer II - Cash Management")
    deliveries = deliver_first(monkeypatch, tmp_path, original)
    lower_band = vac("200", title="Senior Software Developer for Cash Management Team",
                     description=ROLE.replace("111,000 - 145,000", "87,000 - 111,000"))
    analysed, telegram, _ = analysed_titles(monkeypatch, tmp_path, deliveries, [original, lower_band])
    assert analysed == ["Senior Software Developer for Cash Management Team"] and len(telegram.cards) == 1


def key(**kwargs):
    return equivalence_key(vac("1", **kwargs))


def test_identical_description_for_a_different_team_is_kept_apart():
    assert key() != key(title="Senior Software Engineer II - Wise for Enterprise")


def test_different_seniority_or_level_is_kept_apart():
    assert key() != key(title="Senior Software Engineer III - Payments for Banks")
    assert key() != key(title="Software Engineer II - Payments for Banks")


def test_different_mandatory_technical_requirements_are_kept_apart():
    java, go = ROLE + "Required: production experience with Java.\n", ROLE + "Required: production experience with Go.\n"
    assert key(description=java) != key(description=go)


def test_different_compensation_or_employment_restrictions_are_kept_apart():
    assert key() != key(description=ROLE.replace("111,000", "95,000"))
    assert key() != key(description=ROLE + "You must be based in London and have the right to work in the UK.\n")
    assert key() != key(location="Tallinn, Estonia")


def test_recruiter_boilerplate_and_equivalent_titles_do_not_separate_the_same_role():
    assert key() == key(description=ROLE + RECRUITER_FOOTER)
    assert key() == key(title="Sr. Software Developer II – Payments for Banks")
    assert equivalent_title("Senior Software Developer, Payments") == equivalent_title("Sr Software Engineer - Payments")


def test_boilerplate_lines_with_protected_content_are_kept():
    text = "Interested? Starting salary 90,000 GBP.\nApply for just one role if you are based in London.\nFind out more:"
    kept = substantive_description(text)
    assert "90,000" in kept and "based in london" in kept and "find out more" not in kept


def test_only_delivered_applied_or_skipped_twins_suppress(monkeypatch, tmp_path):
    twin, other = vac("100"), vac("200", title="Senior Software Developer II - Payments for Banks")
    analysed, _, _ = analysed_titles(monkeypatch, tmp_path, None, [twin, other])
    assert len(analysed) == 2  # neither was delivered: both are analysed


def test_applied_or_skipped_twin_suppresses(monkeypatch, tmp_path):
    from app.storage.telegram_delivery import TelegramDeliveryStorage

    for status, field in (("APPLIED", "applied_at"), ("SKIPPED", "skipped_at")):
        path = tmp_path / status
        path.mkdir()
        storage = TelegramDeliveryStorage(path / "jobs.db")
        twin = vac("100")
        storage.upsert_application_history(source=twin.source, external_id="100", title=twin.title, company="Wise",
                                           location=twin.location, url=twin.url, decision="STRONG_MATCH",
                                           decision_reason="", recommended_resume="java")
        storage.mark_history_status(source=twin.source, external_id="100", status=status, timestamp_field=field)
        other = vac("200", title="Senior Software Developer II - Payments for Banks")
        analysed, _, _ = analysed_titles(monkeypatch, path, storage, [twin, other])
        assert "Senior Software Developer II - Payments for Banks" not in analysed


def test_twin_that_is_a_confirmed_repost_of_a_delivered_card_suppresses(monkeypatch, tmp_path):
    original = vac("100")
    deliveries = deliver_first(monkeypatch, tmp_path, original)
    repost = vac("150")  # same title and exact description: the existing repost key
    equivalent = vac("200", title="Senior Software Developer II - Payments for Banks", description=ROLE + RECRUITER_FOOTER)
    analysed, telegram, result = analysed_titles(monkeypatch, tmp_path, deliveries, [repost, equivalent])
    assert analysed == [] and telegram.cards == []
