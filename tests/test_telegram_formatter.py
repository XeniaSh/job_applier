from app.telegram.formatter import format_prepared_application_html, format_telegram_card_html
from app.telegram.models import TelegramVacancyCard


def test_ordinary_benefits_suppressed_in_legacy_and_structured_warnings():
    from dataclasses import replace
    from app.models import VacancyEvaluation
    from app.telegram.formatter import card_display_sections
    e = VacancyEvaluation(decision="POTENTIAL_MATCH", summary="Backend", matched_points=[], gaps=[],
        nuances=["Full-time employment", "Healthcare benefits", "Must reside in US"],
        recommended_resume="java", recommended_cover_template="generic")
    assert card_display_sections(e)[0] == []  # old callers use the card's nuances fallback
    e = e.model_copy(update={"warning_signals": [{"code": "condition", "evidence": s} for s in e.nuances]})
    assert card_display_sections(e)[0] == ["Must reside in US"]
    card = TelegramVacancyCard(source="li", external_id="test", decision="POTENTIAL_MATCH", title="Backend",
        company=None, location=None, url="https://example.org/test", match_percentage=None, gaps=[],
        recommended_resume="java", warnings=["Full-time employment", "Healthcare benefits", "US-only full-time role"])
    rendered = format_telegram_card_html(card)
    assert "Healthcare" not in rendered and "Full-time employment" not in rendered
    assert "US-only full-time role" in rendered
    card = replace(card, warnings=[], nuances=e.nuances)
    legacy = format_telegram_card_html(card)
    assert "Must reside in US" in legacy and "Healthcare" not in legacy


def test_formatter_escapes_html_and_limits_lists() -> None:
    card = TelegramVacancyCard(
        source="li",
        external_id="123",
        decision="POTENTIAL_MATCH",
        title='Java <Lead> & "Kotlin"',
        company="ACME <Corp>",
        location="Taguig & Metro",
        url="https://www.linkedin.com/jobs/view/123/",
        match_percentage=87.5,
        gaps=["redis", "webflux", "extra"],
        nuances=["Нужно <проверить>", "Удаленка & география", "Третья", "Четвертая"],
        warnings=["Нужно <проверить>", "Удаленка & география", "Третья", "Четвертая"],
        recommended_resume="java-backend",
        content_completeness="PARTIAL",
        decision_reason="Backend role detected, but the technology stack is unknown",
    )

    rendered = format_telegram_card_html(card)
    assert "POTENTIAL" not in rendered
    assert "STRONG" not in rendered
    assert "Java &lt;Lead&gt; &amp; &quot;Kotlin&quot;" in rendered
    assert "ACME &lt;Corp&gt;" in rendered
    assert "<b>Why:</b>" in rendered
    assert "Backend role detected, but the technology stack is unknown" in rendered
    assert "Стек: 87.5%" in rendered
    assert "— redis" in rendered
    assert "— webflux" in rendered
    assert "— extra" not in rendered
    assert "⚠️ Нужно &lt;проверить&gt;" in rendered
    assert "⚠️ Четвертая" not in rendered


def test_strong_partial_card_shows_why_and_info_not_warning() -> None:
    card = TelegramVacancyCard(
        source="li",
        external_id="1",
        decision="STRONG_MATCH",
        title="Senior Java Backend Engineer",
        company="Nexthink",
        location="Lausanne, Vaud, Switzerland",
        url="https://www.linkedin.com/jobs/view/1/",
        match_percentage=None,
        gaps=[],
        warnings=[],
        info_items=["Job description is not available in the LinkedIn email"],
        recommended_resume="java-backend",
        content_completeness="PARTIAL",
        decision_reason="Explicit Java + backend signals in title",
    )
    rendered = format_telegram_card_html(card)
    assert "STRONG" not in rendered
    assert "Senior Java Backend Engineer" in rendered
    assert "Nexthink" in rendered
    assert "Lausanne, Vaud, Switzerland" in rendered
    assert "<b>Why:</b>" in rendered
    assert "Explicit Java + backend signals in title" in rendered
    assert "<b>Info:</b>" in rendered
    assert "Job description is not available in the LinkedIn email" in rendered
    assert "⚠️" not in rendered
    assert "POTENTIAL" not in rendered


def test_formatter_caps_message_length() -> None:
    very_long = "x" * 5000
    card = TelegramVacancyCard(
        source="li",
        external_id="123",
        decision="STRONG_MATCH",
        title=very_long,
        company=None,
        location=None,
        url="https://www.linkedin.com/jobs/view/123/",
        match_percentage=None,
        gaps=[],
        nuances=[],
        recommended_resume="java-backend",
        content_completeness="MINIMAL",
    )
    rendered = format_telegram_card_html(card)
    assert len(rendered) <= 3500


def test_prepared_layout_human_resume_and_plain_cover_letter_en() -> None:
    rendered = format_prepared_application_html(
        title="Backend Lead (Java/Kotlin)",
        company="Salmon Group Ltd",
        language="en",
        recommended_resume="java-backend",
        cover_letter="I have around seven years of backend experience.",
        warnings=[
            "Описание вакансии неполное — требуется открыть LinkedIn",
            "Локация требует дополнительного уточнения",
            "Роль уровня Lead — стоит проверить ожидания",
        ],
    )
    assert "✅ Application Ready" in rendered
    assert "<b>📄 Resume</b>" in rendered
    assert "Java Backend" in rendered
    assert "<b>📄 Cover Letter (EN)</b>" in rendered
    assert "<pre>" not in rendered
    assert "<b>⚠️ Notes</b>" in rendered
    assert "• ⚠️ Incomplete description" in rendered
    assert "• ⚠️ Verify location" in rendered
    assert "• ⚠️ Verify Lead responsibilities" in rendered


def test_prepared_layout_russian_cover_letter_header_and_resume_mapping() -> None:
    rendered = format_prepared_application_html(
        title="Java Backend Engineer",
        company=None,
        language="ru",
        recommended_resume="fintech-backend",
        cover_letter="Здравствуйте! У меня около семи лет опыта.",
        warnings=["Локация требует дополнительного уточнения"],
    )
    assert "<b>📄 Сопроводительное письмо</b>" in rendered
    assert "FinTech Backend" in rendered
    assert "• ⚠️ Уточнить локацию" in rendered


def test_prepared_layout_maps_canonical_resume_variant_ids_to_human_labels() -> None:
    rendered = format_prepared_application_html(
        title="Backend Engineer",
        company=None,
        language="en",
        recommended_resume="ai_backend_nz",
        cover_letter="Cover letter text.",
        warnings=[],
    )
    assert "Software Engineer | Backend &amp; AI Integration (New Zealand)" in rendered
