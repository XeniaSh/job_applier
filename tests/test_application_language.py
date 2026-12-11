"""Application language follows the employer's application, not the aggregator listing (synthetic data)."""
from __future__ import annotations

from dataclasses import dataclass
import json

import pytest

from app.application_language import apply_application_language, resolve_application_language
from app.collectors.habr_details import HabrDetail, HabrDetailClient, parse_detail
from app.models import VacancyEvaluation
from app.resume_policy import ResumePolicyInput, decide_resume_variant, localize_resume_variant
from app.telegram.cover_letter_actions import CoverLetterVacancy, default_language, selected_language
from app.telegram.formatter import card_display_sections
from app.storage.telegram_delivery import TelegramDeliveryStorage
from tests.test_habr_coverage import Analyzer, Clock, FakeDetails, cycle, evaluation, service, vacancy

RU_LISTING = ("Что вы будете делать: проектировать и развивать серверные сервисы, владеть полным жизненным "
              "циклом разработки, тесно сотрудничать с продуктовой командой и инженерами клиентов. ") * 2
EN_LISTING = ("What you will do: design and build backend services, own the full software lifecycle and "
              "work closely with product and client engineers. ") * 2


# --- resolver: evidence order ------------------------------------------------------------------

def test_explicit_requirement_wins_over_the_listing_language():
    result = resolve_application_language(RU_LISTING + " Резюме на английском языке.", external_application=True)
    assert (result.language, result.basis, result.verified) == ("en", "explicit_requirement", True)
    result = resolve_application_language(EN_LISTING + " Application in Russian.")
    assert (result.language, result.basis) == ("ru", "explicit_requirement")


def test_an_original_posting_uses_its_own_language():
    assert resolve_application_language(RU_LISTING).language == "ru"
    result = resolve_application_language(EN_LISTING)
    assert (result.language, result.basis, result.verified, result.note) == ("en", "vacancy_content", True, None)


def test_english_title_company_or_domain_alone_never_mean_english():
    text = "Title: Software Engineer, Platform\nCompany: Example Inc\nURL: https://example.com/careers\n" + RU_LISTING
    assert resolve_application_language(text).language == "ru"
    # External application without a stated country: the listing language is the unverified fallback.
    result = resolve_application_language(text, external_application=True)
    assert (result.language, result.basis, result.verified) == ("ru", "listing_fallback", False)
    assert "not verified" in result.note and "Other profile" in result.note


def test_external_application_for_a_job_abroad_assumes_english_but_says_it_is_unverified():
    result = resolve_application_language(RU_LISTING, external_application=True, posting_country="США")
    assert (result.language, result.basis, result.verified) == ("en", "posting_country", False)
    assert "США" in result.note and "translation" in result.note


@pytest.mark.parametrize("country", ["Россия", "Казахстан", "Россия, США"])
def test_external_application_in_a_russian_language_country_keeps_the_listing_language(country):
    result = resolve_application_language(RU_LISTING, external_application=True, posting_country=country)
    assert (result.language, result.basis, result.verified) == ("ru", "listing_fallback", False)


def test_shared_resume_policy_language_rule_is_unchanged():
    ru = decide_resume_variant(ResumePolicyInput(title="Java-разработчик", description=RU_LISTING))
    en = decide_resume_variant(ResumePolicyInput(title="Java Developer", description=EN_LISTING))
    explicit = decide_resume_variant(ResumePolicyInput(title="Java-разработчик", description=RU_LISTING + " CV in English."))
    assert (ru.market, en.market, explicit.market) == ("ru", "international", "international")


# --- resume localization -------------------------------------------------------------------------

@dataclass
class Profile:
    id: str
    market: str
    specialization: str
    language: str


PROFILES = [Profile("java_backend", "international", "java", "en"), Profile("java_backend_ru", "ru", "java", "ru"),
            Profile("ai_backend", "international", "ai", "en"), Profile("java_backend_nz", "nz", "java", "en")]


def test_localization_keeps_the_specialization_and_switches_the_market():
    assert localize_resume_variant("java_backend_ru", "en")[0] == "java_backend"
    assert localize_resume_variant("ai_backend", "ru")[0] == "ai_backend_ru"
    assert localize_resume_variant("java_backend_ru", "en", PROFILES)[0] == "java_backend"
    variant, _warning, note = localize_resume_variant("ai_backend", "ru", PROFILES)  # no ai_backend_ru registered
    assert variant == "ai_backend" and "closest available" in note


@pytest.mark.parametrize("variant, language", [("java_backend", "en"), ("java_backend_ru", "ru"),
                                               ("java_backend_nz", "ru"), ("research_software", "ru"),
                                               ("unknown_profile", "en")])
def test_localization_leaves_matching_nz_research_and_unknown_resumes(variant, language):
    assert localize_resume_variant(variant, language, PROFILES) is None


def test_only_external_applications_are_re_decided():
    original = evaluation("STRONG_MATCH", resume_variant="java_backend_ru")
    assert apply_application_language(original, text=RU_LISTING, profiles=PROFILES) is original
    updated = apply_application_language(original, text=RU_LISTING, external_application=True,
                                         posting_country="США", profiles=PROFILES)
    assert updated.resume_variant == "java_backend" and updated.application_language == "en"
    assert updated.application_language_note and "Application language: en (posting_country)" in updated.resume_variant_reason
    # A stored evaluation without the new fields still loads.
    assert VacancyEvaluation.model_validate_json(original.model_dump_json(exclude={"application_language",
                                                 "application_language_note"})).application_language == ""


# --- Habr detail evidence ------------------------------------------------------------------------

def page(job_id="1000000001", *, external=False, country="США"):
    posting = {"@context": "https://schema.org/", "@type": "JobPosting", "title": "Software Engineer",
               "identifier": {"@type": "PropertyValue", "value": job_id}, "validThrough": "2030-01-01",
               "description": f"<p>{RU_LISTING}</p>",
               "jobLocation": {"@type": "Place", "address": {"addressCountry": {"@type": "Country", "name": country}}}}
    button = ('<a class="button-comp" href="#"><span>Откликнуться у&nbsp;компании</span></a>' if external else
              '<button><span>Откликнуться</span></button>')
    state = f'"externalLink":"/vacancies/{job_id}/external_response"' if external else '"externalLink":null'
    return (f'<script type="application/ld+json">{json.dumps(posting, ensure_ascii=False)}</script>'
            f"{button}<script>{{{state}}}</script>")


def test_detail_records_external_application_and_country_without_following_the_link():
    external = parse_detail(page(external=True), "1000000001", now=0)
    ordinary = parse_detail(page(country="Россия"), "1000000001", now=0)
    assert (external.external_application, external.country) == (True, "США")
    assert (ordinary.external_application, ordinary.country) == (False, "Россия")


def test_details_cached_before_the_new_fields_still_load(tmp_path):
    path = tmp_path / "details.json"
    path.write_text(json.dumps({"1000000001": {"text": "x", "completeness": "PARTIAL", "status": "text",
                                               "checked_at": 1.0, "expired": False}}))
    entry = HabrDetailClient(path).entries["1000000001"]
    assert (entry.external_application, entry.country) == (False, "")


# --- delivery: card, Other profile, cover letter --------------------------------------------------

class ExternalDetails(FakeDetails):
    def fetch(self, url, *, allow_network=True):
        self.requests += 1
        return HabrDetail(text=RU_LISTING, completeness="FULL", status="text", checked_at=0,
                          external_application=True, country="США")


@pytest.fixture
def storage(tmp_path):
    return TelegramDeliveryStorage(db_path=tmp_path / "jobs.db")


def test_habr_external_application_card_uses_the_english_resume_and_shows_the_uncertainty(tmp_path, storage, monkeypatch):
    clock = Clock()
    adapter = service(tmp_path, storage, items=[vacancy(title="Senior Java Developer")], clock=clock)
    adapter.detail_factory = ExternalDetails
    analyzer = Analyzer(evaluation("STRONG_MATCH", resume_variant="java_backend_ru"))
    result, cards = cycle(adapter, analyzer, storage, monkeypatch)
    assert len(cards) == 1 and cards[0].recommended_resume == "java_backend"
    # Get resume and Cover letter read the stored evaluation (_upsert_history_item) of this same item.
    stored = result.items[0].analysis_result
    assert (stored.resume_variant, stored.application_language) == ("java_backend", "en")
    assert any("not verified" in warning for warning in cards[0].warnings)
    # Cached result on a later poll: the same resolution without another LLM call.
    cached = adapter.analysis_cache.get(adapter._key(_pooled(adapter)))
    assert cached.evaluation.resume_variant == "java_backend" and analyzer.calls == 1


def _pooled(adapter):
    from app.collectors.vacancy_collector import NormalizedVacancy
    pooled = NormalizedVacancy(**adapter.state["pool"][0])
    assert pooled.external_application and pooled.posting_country == "США"
    return pooled


def test_card_warning_and_cover_letter_default_follow_the_resolved_language():
    resolved = apply_application_language(evaluation(resume_variant="java_backend_ru"), text=RU_LISTING,
                                          external_application=True, posting_country="США")
    warnings, _ = card_display_sections(resolved)
    assert any("not verified" in w for w in warnings)
    letter = CoverLetterVacancy(source="habr", external_id="1", title="Software Engineer", company="Example",
                                location=None, description=RU_LISTING, complete=True, evaluation=resolved,
                                recommended_profile="java_backend")
    assert default_language(letter, None) == "en"
    # A re-pasted Russian translation of the listing is not new evidence against the English resolution.
    assert default_language(letter, RU_LISTING) == "en"
    plain = CoverLetterVacancy(source="hh-email", external_id="2", title="Java", company=None, location=None,
                               description="", complete=False, evaluation=evaluation(), recommended_profile=None)
    assert default_language(plain, None) == "ru"  # unchanged without a resolved language


# --- letter language precedence ---------------------------------------------------------------------

def letter(description="", *, complete=True, evaluation_=None, source="habr"):
    return CoverLetterVacancy(source=source, external_id="1", title="Software Engineer", company="Example",
                              location=None, description=description, complete=complete, evaluation=evaluation_,
                              recommended_profile="java_backend")


def uncertain(language):
    country = "США" if language == "en" else "Россия"
    return apply_application_language(evaluation(resume_variant="java_backend_ru"), text=RU_LISTING,
                                      external_application=True, posting_country=country)


def test_an_explicit_user_language_choice_always_wins():
    vacancy = letter(RU_LISTING + " Резюме на русском.", evaluation_=uncertain("en"))
    assert selected_language(vacancy, EN_LISTING, "en") == "en"
    assert selected_language(letter(EN_LISTING), RU_LISTING, "ru") == "ru"
    assert selected_language(letter(EN_LISTING), None, None) == "en"


def test_an_explicit_employer_requirement_beats_a_pasted_translation():
    vacancy = letter(EN_LISTING + " Please send your CV in English.", complete=False)
    assert default_language(vacancy, RU_LISTING) == "en"
    # A requirement stated only in the pasted vacancy text is still the employer's requirement.
    assert default_language(letter(RU_LISTING, complete=False), RU_LISTING + " Application in English.") == "en"


def test_a_verified_language_or_complete_original_vacancy_beats_a_pasted_description():
    verified = evaluation(application_language="en")  # resolved without an uncertainty note
    assert default_language(letter(RU_LISTING, evaluation_=verified), RU_LISTING) == "en"
    assert default_language(letter(EN_LISTING, complete=True), RU_LISTING) == "en"


def test_pasted_original_content_improves_only_an_uncertain_fallback():
    listing_fallback = uncertain("ru")
    assert listing_fallback.application_language == "ru" and listing_fallback.application_language_note
    assert default_language(letter(RU_LISTING, evaluation_=listing_fallback), EN_LISTING) == "en"
    assert default_language(letter(RU_LISTING, evaluation_=listing_fallback), RU_LISTING) == "ru"
    assert default_language(letter(RU_LISTING, evaluation_=uncertain("en")), RU_LISTING) == "en"


def test_partial_descriptions_and_hh_defaults_are_unchanged():
    assert default_language(letter("Short snippet.", complete=False), RU_LISTING) == "ru"
    assert default_language(letter("", complete=False, source="hh-email"), None) == "ru"
    assert default_language(letter(EN_LISTING, complete=False), None) == "en"


def test_prepare_uses_the_resolved_application_language_for_the_cover_letter_file(monkeypatch):
    from app.application import explicit_prepare_runtime as runtime
    captured = {}

    class Service:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("app.application.autofill.service.AutofillService", Service)
    monkeypatch.setattr(runtime, "_load_resume_profiles", lambda: None)
    monkeypatch.setattr(runtime, "_optional_llm_client", lambda: None)
    monkeypatch.setattr(runtime, "_cover_letter_document_settings", lambda: ("", "en", None))
    runtime.build_prepare_application_service(None, application_language="ru")
    assert captured["cover_letter_language"] == "ru"
    runtime.build_prepare_application_service(None)
    assert captured["cover_letter_language"] == "en"
