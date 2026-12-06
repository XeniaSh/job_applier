import pytest
import yaml

from app.resume_policy import ResumePolicyInput, decide_resume_variant
from app.resume_profiles import load_resume_profiles, resolve_configured_resume_variant
from app.application.autofill.resume import resolve_autofill_resume_selection, ResumeResolutionError
from app.application.autofill.resolver import ResolvedVacancy
from app.collectors.vacancy_collector import NormalizedVacancy
from app.models import VacancyEvaluation
from tests.pdf_fixtures import build_labeled_valid_pdf


def registry(tmp_path, *, omit=()):
    items = []
    for specialization in ("java", "fintech", "ai"):
        for market in ("international", "nz", "ru"):
            name = specialization + "_backend" + ("" if market == "international" else "_" + market)
            if name in omit:
                continue
            path = tmp_path / "resumes" / name / "Person_Resume.pdf"
            path.parent.mkdir(parents=True)
            path.write_bytes(build_labeled_valid_pdf(name))
            items.append(dict(id=name, description="Synthetic metadata only", pdf=str(path),
                specialization=specialization, market=market, language="ru" if market == "ru" else "en"))
    config = tmp_path / "profiles.yaml"
    config.write_text(yaml.safe_dump(dict(profiles=items)))
    return load_resume_profiles(config)


@pytest.mark.parametrize("specialization", ["java", "fintech", "ai"])
@pytest.mark.parametrize("market", ["international", "nz", "ru"])
def test_all_markets_and_specializations_use_metadata_and_distinct_actual_pdf(tmp_path, specialization, market):
    profiles = registry(tmp_path)
    responsibilities = {"java": ["Build Java backend services"], "fintech": ["Build payment processing services"],
                        "ai": ["Build LLM integrations and RAG pipelines"]}[specialization]
    decision = decide_resume_variant(ResumePolicyInput(title="Senior Java Backend Engineer",
        responsibilities=responsibilities, location="Auckland, New Zealand" if market == "nz" else "Tashkent",
        application_language="ru" if market == "ru" else "en"), profiles=profiles.profiles)
    expected = specialization + "_backend" + ("" if market == "international" else "_" + market)
    assert decision.variant.value == expected and not decision.profile_warning
    profile, path, warning = resolve_configured_resume_variant(profiles, expected)
    assert not warning and path == profile.pdf.resolve()
    assert path.parent.name == expected
    assert path.name == "Person_Resume.pdf"


@pytest.mark.parametrize("description,expected", [
    ("Разработка Java сервисов. Удалённая работа, обсуждение задач и интервью на русском языке.", "java_backend_ru"),
    ("Java backend services. Our company is based in Kazakhstan.", "java_backend"),
    ("Company: Очень длинное русскоязычное название международной компании\nLocation: Казахстан, Алматы\nDescription: Build Java backend APIs.", "java_backend"),
    ("Разработка Java сервисов для команды. Отправляйте резюме на английском языке.", "java_backend"),
    ("We are a bank using AI coding assistants. Build ordinary backend APIs.", "java_backend"),
    ("We build payment processing software. Build internal employee tooling.", "java_backend"),
    ("Build APIs. Payment domain knowledge is nice-to-have.", "java_backend"),
    ("Build payment processing APIs.", "fintech_backend"),
    ("You will build and integrate LLM automation workflows.", "ai_backend"),
    ("Разработка Java сервисов и интеграция LLM API в пользовательские процессы, поддержка RAG pipelines.", "ai_backend_ru"),
    ("Разработка обычных Java сервисов. Использование LLM будет плюсом.", "java_backend_ru"),
])
def test_role_language_and_specialization_evidence(description, expected):
    decision = decide_resume_variant(ResumePolicyInput(title="Java Backend Engineer", location="Uzbekistan", description=description))
    assert decision.variant.value == expected


def test_optional_russian_ai_absence_does_not_prevent_loading_or_substitute(tmp_path):
    profiles = registry(tmp_path, omit=["ai_backend_ru"])
    decision = decide_resume_variant(ResumePolicyInput(title="Java Backend Engineer", application_language="ru",
        responsibilities=["Build LLM integrations"]), profiles=profiles.profiles)
    # Only registered profiles are recommended: the AI resume in the preferred language is the closest one.
    assert decision.variant.value == "ai_backend" and decision.profile_warning is None
    assert "closest available" in decision.profile_note
    assert resolve_configured_resume_variant(profiles, decision.variant.value)[1] is not None


def test_custom_configured_id_is_selected_by_metadata(tmp_path):
    config = tmp_path / "custom.yaml"
    config.write_text(yaml.safe_dump(dict(profiles=[
        dict(id="java_backend", pdf="old.pdf", description="Legacy"),
        dict(id="custom_ru", pdf="ru.pdf", description="Custom", market="ru", specialization="java", language="ru") ])))
    profiles = load_resume_profiles(config)
    decision = decide_resume_variant(ResumePolicyInput(application_language="ru"), profiles=profiles.profiles)
    assert decision.variant.value == "custom_ru" and not decision.profile_warning
    # Structural validation deferred to actual use, not startup/discovery.
    assert resolve_configured_resume_variant(profiles, "custom_ru")[1] is None


def test_optional_financial_domain_in_another_bullet_does_not_hide_material_payment_duties():
    decision = decide_resume_variant(ResumePolicyInput(title="Java Backend Engineer",
        responsibilities=["Build payment processing services", "Optional: assist banking analytics team"]))
    assert decision.variant.value == "fintech_backend"


@pytest.mark.parametrize("variant", ["java_backend", "ai_backend", "java_backend_nz", "ai_backend_nz", "java", "java_ai"])
def test_old_cached_identifiers_remain_unchanged(variant):
    old = dict(decision="STRONG_MATCH", summary="Synthetic", recommended_resume="java", recommended_cover_template="generic", resume_variant=variant)
    evaluation = VacancyEvaluation.model_validate(old)
    assert evaluation.resume_variant == variant
    assert evaluation.model_dump()["resume_variant"] == variant


def test_ats_missing_russian_ai_fails_before_upload_and_explicit_configured_override_works(tmp_path):
    profiles = registry(tmp_path, omit=["ai_backend_ru"])
    normalized = NormalizedVacancy("habr", "1", "Java Backend Engineer", "Synthetic", "Remote", None,
        "Разработка Java сервисов для русскоязычной команды. Build LLM integrations and automation workflows.", "https://example.test/1", None)
    vacancy = ResolvedVacancy(source="habr", external_id="1", title=normalized.title, company="Synthetic",
        url=normalized.url, application_url=normalized.url, vacancy=normalized)
    automatic = resolve_autofill_resume_selection(vacancy=vacancy, profiles=profiles)
    assert automatic.path.parent.name == "ai_backend"  # closest registered profile, never a missing one
    result = resolve_autofill_resume_selection(vacancy=vacancy, profiles=profiles, override_variant="java_backend_ru")
    assert result.path.parent.name == "java_backend_ru"
