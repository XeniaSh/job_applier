from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from app.application.autofill.answers import ApplicationAnswerGenerator
from app.application.autofill.ashby import AshbyAdapter
from app.application.autofill.browser import BrowserNavigationError, BrowserSetupError
from app.application.autofill.fields import DiscoveredField
from app.application.autofill.classifier import ClassifiedField, classify_field
from app.application.autofill.greenhouse import GreenhouseAdapter
from app.application.autofill.lever import LeverAdapter
from app.application.autofill.models import AutofillFailureReason, AutofillStatus, FieldClassification
from app.application.autofill.questions import QuestionKind
from app.application.autofill.resolver import ResolvedVacancy, VacancyResolveError
from app.application.autofill.service import AutofillService, _enrich_unresolved, default_adapter_for_source
from app.application.candidate_profile import CandidateProfile
from app.collectors.vacancy_collector import NormalizedVacancy
from app.resume_profiles import ResumeProfiles


def test_anticipated_work_country_checkbox_uses_one_vacancy_country() -> None:
    field = DiscoveredField(
        label="United States",
        context="Please select the country or countries you anticipate working in for the role in which you are applying.",
        field_type="checkbox",
        required=True,
    )
    item = classify_field(field, _profile())
    vacancy = ResolvedVacancy(
        source="target_company:greenhouse:stripe",
        external_id="8035723",
        title="Backend Engineer",
        company="Stripe",
        url="https://job-boards.greenhouse.io/stripe/jobs/8035723",
        application_url="https://job-boards.greenhouse.io/stripe/jobs/8035723",
        vacancy=NormalizedVacancy(
            source="target_company:greenhouse:stripe",
            external_id="8035723",
            title="Backend Engineer",
            company="Stripe",
            location="New York, United States",
            employment=None,
            description="Backend engineering",
            url="https://job-boards.greenhouse.io/stripe/jobs/8035723",
            published_at=None,
        ),
    )
    enriched = _enrich_unresolved(
        item,
        profile=_profile(),
        vacancy=vacancy,
        cover_letter_text=None,
        answer_generator=None,
    )
    assert enriched.kind.value == "anticipated_work_country"
    assert enriched.fill is True
    assert enriched.value is True


def _profile() -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
            },
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
        }
    )


def _profile_with_kotlin_years() -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
            },
            "employment": {
                "professional_tech_stack": ["Kotlin"],
                "technology_years": [{"technology": "Kotlin", "years": 2}],
            },
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
        }
    )


@dataclass
class _FakeSession:
    keep_open: bool = False
    closed: bool = False
    opened_url: str | None = None
    page: object = object()
    is_usable: object = None

    def open(self, url: str, *, is_usable: object = None) -> object:
        self.opened_url = url
        self.is_usable = is_usable
        return self.page

    def close(self) -> None:
        self.closed = True


class _FakeResolver:
    def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
        return ResolvedVacancy(
            source=source,
            external_id=external_id,
            title="Backend Engineer",
            company="Example",
            url="https://job-boards.greenhouse.io/agoda/jobs/1",
            application_url="https://job-boards.greenhouse.io/agoda/jobs/1",
        )


class _FakeAdapter:
    submit_called = False

    def detect_challenge(self, page: object) -> str | None:
        _ = page
        return None

    def recognize(self, page: object) -> bool:
        _ = page
        return True

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(label="First Name", name="first_name", required=True),
            DiscoveredField(label="What is your favorite IDE?", name="favorite_ide", required=True),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        return bool(getattr(classified, "fill", False))

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path, field
        return False

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        return None


class _UnsupportedResolver:
    def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
        raise VacancyResolveError(f"Unsupported vacancy source: {source}")


def test_service_fills_known_fields_and_never_submits() -> None:
    session = _FakeSession()
    waited: list[bool] = []
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: waited.append(True),
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert result.submit_performed is False
    assert any(item.label == "First Name" for item in result.filled_fields)
    assert any("favorite IDE" in item.label for item in result.unresolved_required_fields)
    assert waited == [True]
    assert session.closed is True


_GENERATED_COVER_LETTER_PROSE = (
    "I am a Java Backend Engineer with around seven years of experience developing services."
)


class _FakeCoverLetterProvider:
    def generate(self, vacancy: object, profile: object) -> str | None:
        _ = vacancy, profile
        return _GENERATED_COVER_LETTER_PROSE


class _KayakMisclassifiedResumeAdapter(_FakeAdapter):
    """Reproduces the real Ashby "Kayak" discovery/fill shape that raised
    `OSError: [Errno 63] File name too long`: a single `_systemfield_resume`
    file control whose own live label text also reads as a cover-letter
    question (e.g. "Resume/CV (optionally include a cover letter)"), which
    `questions.map_question` resolves to `QuestionKind.COVER_LETTER` instead
    of `RESUME` -- `_is_cover_letter` runs before `_is_resume` and both read
    the same label text. Once misclassified, `_enrich_unresolved` fills it
    with the generated cover-letter prose below; `observe_final_fill_plan`
    captures that exact post-enrichment item so the test can prove the prose
    really reached the classified fill plan, not just that nothing crashed.
    `fill_field` stands in for the adapter's own `locator.set_input_files`
    call; this test asserts it is never invoked for a file-type field, so
    that prose can never reach a real `set_input_files`.
    """

    def __init__(self) -> None:
        self.fill_field_calls: list[object] = []
        self.final_fill_plan: list[ClassifiedField] = []

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label="Resume/CV (optionally include a cover letter)",
                field_type="file",
                required=True,
                context="_systemfield_resume",
            ),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        self.fill_field_calls.append(classified)
        return bool(getattr(classified, "fill", False))

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path, field
        return False

    def observe_final_fill_plan(self, item: ClassifiedField) -> None:
        self.final_fill_plan.append(item)

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page, field
        return None


def test_ashby_resume_file_field_never_receives_generated_prose() -> None:
    session = _FakeSession()
    adapter = _KayakMisclassifiedResumeAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        cover_letter_provider=_FakeCoverLetterProvider(),
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW

    # The field really was misclassified as COVER_LETTER and really did
    # receive the generated prose in its final classified fill plan -- this
    # is what proves the test reproduces the original failure path, not just
    # that `fill_field` happened not to be called for some unrelated reason.
    assert len(adapter.final_fill_plan) == 1
    plan_item = adapter.final_fill_plan[0]
    assert plan_item.kind is QuestionKind.COVER_LETTER
    assert plan_item.field.field_type == "file"
    assert plan_item.generated is True
    assert plan_item.value == _GENERATED_COVER_LETTER_PROSE

    # Yet the real file-input write (`fill_field`) is never called at all for
    # a file-type field, so that prose can never reach a real
    # `set_input_files`.
    assert adapter.fill_field_calls == []

    # The misclassified, cover-letter-worded resume control stays manual
    # rather than being auto-filled with the generated prose.
    unresolved_labels = [item.label for item in result.unresolved_required_fields]
    assert "Resume/CV (optionally include a cover letter)" in unresolved_labels


class _KayakGenuineResumeAdapter(_FakeAdapter):
    """A single, correctly-worded Kayak-shaped `_systemfield_resume` file
    control (no "cover letter" wording), proving the real upload path
    (`upload_resume`, with the resolved `resume_path`, never `fill_field`)
    still works once the file-type gate in `_fill_open_page` is in place.
    """

    def __init__(self) -> None:
        self.fill_field_calls: list[object] = []
        self.upload_resume_calls: list[object] = []

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label="Resume/CV",
                field_type="file",
                required=True,
                context="_systemfield_resume",
            ),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        self.fill_field_calls.append(classified)
        return bool(getattr(classified, "fill", False))

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page
        self.upload_resume_calls.append((resume_path, field))
        return True

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page, field
        return None


def test_ashby_genuine_resume_file_field_uploads_via_upload_resume_path(default_resume_profiles) -> None:
    session = _FakeSession()
    adapter = _KayakGenuineResumeAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW

    assert adapter.fill_field_calls == []
    assert len(adapter.upload_resume_calls) == 1
    resume_path, field = adapter.upload_resume_calls[0]
    assert field.context == "_systemfield_resume"
    # No-injection path: `AutofillService.run` loaded the normal configured
    # profiles (here, the autouse `default_resume_profiles` fixture standing
    # in at that seam) and resolved them to the "Backend Engineer"/no-location
    # vacancy's default variant -- never the legacy candidate-profile
    # `default_resume`.
    assert resume_path == default_resume_profiles.get("java_backend").pdf.resolve()
    assert any(item.label == "Resume/CV" for item in result.filled_fields)


class _TwoResumeFieldsAdapter(_FakeAdapter):
    """Two separate resume-kind file controls on the same page: a required
    one whose upload never succeeds, and an optional one that does. Proves a
    later successful *optional* resume upload can never overwrite the
    earlier required resume's failure in the final reported result.
    """

    def __init__(self) -> None:
        self.upload_resume_calls: list[object] = []

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label="Resume/CV",
                name="required_resume",
                field_type="file",
                required=True,
                context="_systemfield_resume",
            ),
            DiscoveredField(
                label="Additional Resume",
                name="optional_resume",
                field_type="file",
                required=False,
                context="_systemfield_resume",
            ),
        ]

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path
        self.upload_resume_calls.append(field)
        return field.label != "Resume/CV"

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page, field
        return None


def test_later_optional_resume_success_does_not_mask_earlier_required_failure() -> None:
    session = _FakeSession()
    adapter = _TwoResumeFieldsAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)

    assert result.status is AutofillStatus.NEEDS_MANUAL_INTERVENTION
    assert result.resume_attachment_incomplete is True
    assert result.resume_uploaded is False
    assert any(item.label == "Additional Resume" for item in result.filled_fields)
    assert any(item.label == "Resume/CV" for item in result.unresolved_required_fields)


class _AshbyCoverLetterFileAdapter(_FakeAdapter):
    """A Kayak-shaped form with two *separate* file controls: the resume
    (`_systemfield_resume`, no "cover letter" wording) and a distinct
    optional Cover Letter file input. Models the real `upload_resume` /
    `upload_cover_letter_file` split: each call is recorded against its own
    field so a test can prove the two controls are never confused.
    """

    def __init__(self, *, cover_letter_upload_result: bool = True) -> None:
        self.fill_field_calls: list[object] = []
        self.upload_resume_calls: list[object] = []
        self.upload_cover_letter_calls: list[tuple[object, object, bool]] = []
        self._cover_letter_upload_result = cover_letter_upload_result

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label="Resume/CV",
                field_type="file",
                required=True,
                context="_systemfield_resume",
            ),
            DiscoveredField(
                label="Cover Letter",
                field_type="file",
                required=False,
                context="_systemfield_cover_letter",
            ),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        self.fill_field_calls.append(classified)
        return bool(getattr(classified, "fill", False))

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page
        self.upload_resume_calls.append((resume_path, field))
        return True

    def upload_cover_letter_file(self, page: object, file_path: object, field: object) -> bool:
        _ = page
        existed_when_called = file_path.exists()
        self.upload_cover_letter_calls.append((file_path, field, existed_when_called))
        return self._cover_letter_upload_result

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page, field
        return None


class _AshbyCoverLetterAlwaysFailsAdapter(_AshbyCoverLetterFileAdapter):
    """The cover-letter file control's own upload/readback never succeeds --
    e.g. a real `set_input_files` that raises, or a readback that never
    reports the filename attached -- so the retry in
    `service._upload_cover_letter_file` is exhausted both times.
    """

    def __init__(self) -> None:
        super().__init__(cover_letter_upload_result=False)


class _AshbyCoverLetterRaisingUploadAdapter(_AshbyCoverLetterFileAdapter):
    """The adapter's own `upload_cover_letter_file` hook raises a non-
    `PlaywrightError` exception -- e.g. an unexpected `RuntimeError` deep in
    the real hook that `_upload_file_to_field`'s own narrow `except
    PlaywrightError` never catches. `service._upload_cover_letter_file` must
    still fail closed rather than let it escape and fail the whole Prepare
    run.
    """

    def upload_cover_letter_file(self, page: object, file_path: object, field: object) -> bool:
        _ = page, file_path, field
        raise RuntimeError("unexpected adapter failure")


def test_ashby_cover_letter_file_stays_manual_when_upload_hook_raises() -> None:
    """A non-Playwright exception raised by the adapter's own
    `upload_cover_letter_file` hook must be caught by
    `_upload_cover_letter_file`, leaving the field unresolved optional
    rather than failing the whole Prepare run. Resume upload is unaffected.
    """
    session = _FakeSession()
    adapter = _AshbyCoverLetterRaisingUploadAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        cover_letter_provider=_FakeCoverLetterProvider(),
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)

    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert result.resume_uploaded is True
    assert any(item.label == "Resume/CV" for item in result.filled_fields)

    assert result.cover_letter_filled is False
    assert any(item.label == "Cover Letter" for item in result.unresolved_optional_fields)
    assert any("Cover letter file was not attached" in warning for warning in result.warnings)


def test_ashby_cover_letter_file_uploaded_via_generated_pdf_on_generation_success() -> None:
    """When cover-letter generation succeeds, the distinct optional Cover
    Letter file control is uploaded via a freshly generated, vacancy-specific
    PDF document -- never the raw generated prose, never the resume path --
    and the temporary document is cleaned up once the run completes.
    """
    session = _FakeSession()
    adapter = _AshbyCoverLetterFileAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        cover_letter_provider=_FakeCoverLetterProvider(),
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW

    # Resume and cover letter each went through their own distinct upload
    # path, keyed on their own distinct field -- never crossed.
    assert len(adapter.upload_resume_calls) == 1
    assert adapter.upload_resume_calls[0][1].context == "_systemfield_resume"
    assert len(adapter.upload_cover_letter_calls) == 1
    uploaded_path, uploaded_field, existed_when_called = adapter.upload_cover_letter_calls[0]
    assert uploaded_field.context == "_systemfield_cover_letter"
    assert uploaded_path.name == "cover_letter.pdf"
    # A real, freshly rendered file really was on disk at upload time --
    # never a bare path string standing in for one.
    assert existed_when_called is True
    # Never the raw generated prose string, and never a resume-fixture path.
    assert str(uploaded_path) != _GENERATED_COVER_LETTER_PROSE
    assert "resume" not in str(uploaded_path).lower()

    assert result.cover_letter_filled is True
    assert any(item.label == "Cover Letter" for item in result.filled_fields)
    assert any(item.label == "Resume/CV" for item in result.filled_fields)
    # The file upload came from freshly generated cover-letter text, same as
    # a generated inline-text cover letter field -- `generated_fields` tracks
    # both consistently.
    assert any(item.label == "Cover Letter" for item in result.generated_fields)

    # The temporary document is cleaned up once the run completes -- it was
    # never written into the durable prepared-artifacts tree, and cleanup
    # here can never reach a resume file.
    assert not uploaded_path.exists()


def test_ashby_cover_letter_file_stays_manual_when_generation_fails() -> None:
    """No cover-letter provider (or one that fails to produce text) must
    never cause a PDF upload attempt, a crash, or a false
    `cover_letter_filled` -- the optional field is simply left for manual
    review, same as the field starts out before 27b0272/this feature.
    """
    session = _FakeSession()
    adapter = _AshbyCoverLetterFileAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        cover_letter_provider=None,
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW

    assert adapter.upload_cover_letter_calls == []
    assert result.cover_letter_filled is False
    assert any(item.label == "Cover Letter" for item in result.unresolved_optional_fields)
    assert any(item.label == "Resume/CV" for item in result.filled_fields)


def test_ashby_cover_letter_file_stays_manual_when_pdf_generation_fails(monkeypatch) -> None:
    """Non-ASCII generated cover-letter text with no configured Unicode font
    makes `generate_cover_letter_artifacts` fail closed (`pdf_path is None`)
    -- the upload hook must never be called with a nonexistent/invalid path,
    the field stays manual, and the run still completes without crashing.
    """
    import app.cover_letter_documents as documents

    monkeypatch.setattr(documents, "_FONT_CANDIDATES", ())  # simulate a host without any Unicode font
    session = _FakeSession()
    adapter = _AshbyCoverLetterFileAdapter()

    class _NonAsciiCoverLetterProvider:
        def generate(self, vacancy: object, profile: object) -> str | None:
            _ = vacancy, profile
            return "Привет, это сопроводительное письмо без настроенного юникод-шрифта."

    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        cover_letter_provider=_NonAsciiCoverLetterProvider(),
        cover_letter_pdf_font_path=None,
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW

    assert adapter.upload_cover_letter_calls == []
    assert result.cover_letter_filled is False
    assert any(item.label == "Cover Letter" for item in result.unresolved_optional_fields)


def test_ashby_cover_letter_file_stays_manual_when_artifact_generation_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected exception from `generate_cover_letter_artifacts` itself
    (e.g. an `OSError` from `mkdir`/`write_text`, distinct from the
    fail-closed `pdf_path is None` it normally returns for a PDF rendering
    failure) must still be caught by `_upload_cover_letter_file` -- never
    escape it and fail the whole Prepare run. The resume upload must be
    unaffected, the cover letter stays unresolved optional with no upload
    attempt, and the temporary directory is still cleaned up.
    """
    session = _FakeSession()
    adapter = _AshbyCoverLetterFileAdapter()
    captured_dirs: list[Path] = []

    def _raising_generate_cover_letter_artifacts(*, base_dir: Path, **kwargs: object) -> object:
        captured_dirs.append(base_dir)
        raise OSError("disk full")

    monkeypatch.setattr(
        "app.application.autofill.service.generate_cover_letter_artifacts",
        _raising_generate_cover_letter_artifacts,
    )

    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        cover_letter_provider=_FakeCoverLetterProvider(),
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)

    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert result.resume_uploaded is True
    assert any(item.label == "Resume/CV" for item in result.filled_fields)

    assert adapter.upload_cover_letter_calls == []
    assert result.cover_letter_filled is False
    assert any(item.label == "Cover Letter" for item in result.unresolved_optional_fields)
    assert any("Cover letter file was not attached" in warning for warning in result.warnings)

    # The temporary directory it was writing into when the exception struck
    # is still cleaned up -- never left behind.
    assert len(captured_dirs) == 1
    assert not captured_dirs[0].exists()


def test_ashby_cover_letter_file_stays_manual_when_upload_readback_fails() -> None:
    """A cover-letter file control whose upload/readback never succeeds must
    be left for manual review -- never a false `cover_letter_filled`, never
    a crash -- and the generated temporary document is still cleaned up
    even though the upload failed.

    Unlike the resume upload path, this is only ever one bounded attempt,
    never retried: `ashby._upload_cover_letter_file_to_field` already waits
    its own bounded timeout for the exact network response to this file's
    own commit mutation, so a reported failure can still mean that first
    attempt's commit is merely slow rather than truly failed. A second
    `upload_cover_letter_file` call reusing the same temp file could then
    have its own `set_input_files` race the first attempt's still-in-flight
    commit, and that first commit's own response could be mistaken for the
    second attempt's acknowledgement -- a false success reported just as
    the temporary PDF directory is being deleted.
    """
    session = _FakeSession()
    adapter = _AshbyCoverLetterAlwaysFailsAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        cover_letter_provider=_FakeCoverLetterProvider(),
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW

    assert len(adapter.upload_cover_letter_calls) == 1
    uploaded_path = adapter.upload_cover_letter_calls[0][0]

    assert result.cover_letter_filled is False
    assert any(item.label == "Cover Letter" for item in result.unresolved_optional_fields)
    assert any("Cover letter file was not attached" in warning for warning in result.warnings)

    # Cleaned up even on failure -- never left behind.
    assert not uploaded_path.exists()


class _ExplodingFileLocator:
    def set_input_files(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("set_input_files must never be invoked for a file-type field")


class _LocatorReturningPage:
    def __init__(self) -> None:
        self.locator_calls: list[str] = []

    def locator(self, selector: str) -> _ExplodingFileLocator:
        self.locator_calls.append(selector)
        return _ExplodingFileLocator()

    def get_by_label(self, label: str) -> _ExplodingFileLocator:
        self.locator_calls.append(label)
        return _ExplodingFileLocator()


def test_ashby_adapter_fill_field_never_touches_locator_for_classified_file_field_with_prose() -> None:
    """Direct, browser-free unit test of `AshbyAdapter.fill_field` itself
    (not the service layer): even handed a classified file-type field whose
    `.value` is generated prose and `.fill` is True -- the exact shape a
    misclassified resume/cover-letter field reaches it in -- it must return
    `False` without ever resolving a locator. `_ExplodingFileLocator` proves
    this isn't incidental: if `fill_field` ever did reach for a real
    `set_input_files` call here, this fake would raise instead of silently
    succeeding.
    """
    adapter = AshbyAdapter()
    page = _LocatorReturningPage()
    field = DiscoveredField(
        label="Resume/CV (optionally include a cover letter)",
        field_type="file",
        required=True,
        context="_systemfield_resume",
    )
    classified = ClassifiedField(
        field=field,
        classification=FieldClassification.UNKNOWN_REQUIRED,
        value=_GENERATED_COVER_LETTER_PROSE,
        fill=True,
        kind=QuestionKind.COVER_LETTER,
        generated=True,
    )

    result = adapter.fill_field(page, classified)

    assert result is False
    assert page.locator_calls == []


class _AdjustHookFakeAdapter(_FakeAdapter):
    """Like `_FakeAdapter`, but also defines `adjust_classified_field` --
    exercises the optional provider hook `AutofillService._fill_open_page`
    calls (when present) right after `classify_field`, before
    `_enrich_unresolved`. Flips the otherwise-unresolved "favorite IDE"
    field to filled, and records the exact `profile`/`vacancy` it was
    called with so the wiring itself (not just an adapter's own logic) is
    under test.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[object, object]] = []

    def adjust_classified_field(self, item: object, *, profile: object, vacancy: object) -> object:
        self.calls.append((profile, vacancy))
        if getattr(item, "field", None) is not None and item.field.name == "favorite_ide":
            from dataclasses import replace

            from app.application.autofill.models import FieldClassification

            return replace(item, classification=FieldClassification.SUPPORTED_DETERMINISTIC, value="Vim", fill=True)
        return item

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        if field.name == "favorite_ide":
            return "Vim"
        return None


def test_service_calls_optional_adjust_classified_field_hook_when_present() -> None:
    # Only an adapter that defines `adjust_classified_field` is affected --
    # `_FakeAdapter` above (no such method) continues to leave "favorite
    # IDE" unresolved, proving the hook is opt-in via `getattr`, not a
    # required part of every adapter.
    session = _FakeSession()
    adapter = _AdjustHookFakeAdapter()
    profile = _profile()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=lambda: profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == "First Name" for item in result.filled_fields)
    assert any("favorite IDE" in item.label for item in result.filled_fields)
    assert not any("favorite IDE" in item.label for item in result.unresolved_required_fields)
    assert len(adapter.calls) == 2  # one call per discovered field
    for called_profile, called_vacancy in adapter.calls:
        assert called_profile is profile
        assert isinstance(called_vacancy, ResolvedVacancy)


def test_service_calls_on_ready_before_keep_open_wait() -> None:
    session = _FakeSession()
    order: list[str] = []
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: order.append("wait"),
        on_ready=lambda result: order.append(f"ready:{result.status.value}"),
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert order == ["ready:READY_FOR_REVIEW", "wait"]


def test_service_keep_open_false_closes_without_wait() -> None:
    session = _FakeSession()
    waited: list[bool] = []
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: waited.append(True),
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert waited == []
    assert session.closed is True


def test_service_returns_failed_for_unsupported_source() -> None:
    service = AutofillService(
        resolver=_UnsupportedResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=_FakeSession,
        wait_for_review=lambda: None,
    )
    result = service.run("linkedin-email", "99", keep_open=False)
    assert result.status is AutofillStatus.FAILED
    assert result.submit_performed is False
    assert any("Unsupported vacancy source" in item for item in result.warnings)
    assert result.failure_reason is AutofillFailureReason.VACANCY_RESOLVE_FAILED


class _UnsupportedFormAdapter(_FakeAdapter):
    def recognize(self, page: object) -> bool:
        _ = page
        return False


def test_service_unsupported_form_sets_failure_reason() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_UnsupportedFormAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.UNSUPPORTED_FORM
    assert "UNSUPPORTED_FORM" in result.warnings
    # An unsupported form is never left open for a nonexistent "review".
    assert session.closed is True


def test_service_unsupported_form_logs_safe_host_diagnostics(caplog) -> None:
    """A recognition failure must log enough to diagnose it against a live
    ATS page -- the application/current page hosts -- without ever logging
    the page body, candidate data, or raw HTML.
    """
    session = _FakeSession(page=SimpleNamespace(url="https://jobs.lever.co/qonto/some-redirect-target"))
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_UnsupportedFormAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    with caplog.at_level("WARNING"):
        service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    diagnostics = [
        record.getMessage()
        for record in caplog.records
        if "UNSUPPORTED_FORM" in record.getMessage() and "page_host" in record.getMessage()
    ]
    assert len(diagnostics) == 1
    assert "job-boards.greenhouse.io" in diagnostics[0]
    assert "jobs.lever.co" in diagnostics[0]


def _raising_browser_factory():
    raise BrowserSetupError("Playwright browser binaries are missing. Install Chromium with: uv run playwright install chromium")


def test_service_browser_setup_failure_sets_failure_reason() -> None:
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=_raising_browser_factory,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.BROWSER_SETUP_FAILED
    # The resume variant was already resolved before the browser failed to
    # start -- that context must still reach this failed result, never only
    # a successful run.
    assert result.resume_variant == "java_backend"
    assert result.resume_file == "java_backend.pdf"
    assert result.resume_variant_reason


def test_service_opens_with_adapter_recognize_as_usability_check() -> None:
    """The service must give BrowserSession.open() a generic readiness
    check so a recovered navigation timeout can still be judged usable --
    without BrowserSession itself knowing anything about adapters.
    """
    session = _FakeSession()
    adapter = _FakeAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert session.is_usable == adapter.recognize


class _NavigationFailingSession(_FakeSession):
    def open(self, url: str, *, is_usable: object = None) -> object:
        _ = is_usable
        raise BrowserNavigationError(f"Navigation to {url} timed out and the page is not usable")


def test_service_fails_closed_when_navigation_recovery_fails() -> None:
    """A timeout that BrowserSession could not recover from must still fail
    the run the same way an unhandled navigation error always has, rather
    than silently continuing with an unusable page.
    """
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=_NavigationFailingSession,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.UNEXPECTED_ERROR
    assert any("timed out" in warning for warning in result.warnings)


class _ChallengeAdapter(_FakeAdapter):
    def detect_challenge(self, page: object) -> str | None:
        _ = page
        return "captcha"


def test_service_security_challenge_needs_manual_intervention() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_ChallengeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    assert result.status is AutofillStatus.NEEDS_MANUAL_INTERVENTION
    assert result.failure_reason is None
    assert any("captcha" in warning for warning in result.warnings)
    # Manual intervention still keeps the browser open for the user.
    assert session.closed is True  # closed only after wait_for_review() returns (fake resolves immediately)


class _MismatchedYearsAdapter(_FakeAdapter):
    """fill_field reports success, but the years field never actually reads back."""

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(label="First Name", name="first_name", required=True),
            DiscoveredField(
                label="How many years of experience do you have with Kotlin?",
                name="kotlin_years",
                field_type="number",
                required=True,
            ),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        return bool(getattr(classified, "fill", False))

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        if field.name == "kotlin_years":
            return "0"
        return None


def test_service_leaves_mismatched_years_readback_unresolved() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_kotlin_years,
        adapter=_MismatchedYearsAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == "First Name" for item in result.filled_fields)
    assert any("kotlin" in item.label.lower() for item in result.unresolved_required_fields)
    assert any("read-back failed" in warning.lower() for warning in result.warnings)


class _SubstringMismatchedYearsAdapter(_MismatchedYearsAdapter):
    """Actual value "12" numerically contains expected "2" as a substring but must not match."""

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        if field.name == "kotlin_years":
            return "12"
        return None


def test_service_rejects_substring_matching_years_readback() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_kotlin_years,
        adapter=_SubstringMismatchedYearsAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any("kotlin" in item.label.lower() for item in result.unresolved_required_fields)
    assert any("read-back failed" in warning.lower() for warning in result.warnings)


class _NonNumericSuffixYearsAdapter(_MismatchedYearsAdapter):
    """Actual value "12 years" fails numeric parsing but contains expected "2" as a substring."""

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        if field.name == "kotlin_years":
            return "12 years"
        return None


def test_service_rejects_nonnumeric_years_readback_on_native_input() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_kotlin_years,
        adapter=_NonNumericSuffixYearsAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any("kotlin" in item.label.lower() for item in result.unresolved_required_fields)
    assert any("read-back failed" in warning.lower() for warning in result.warnings)


class _MatchedYearsAdapter(_MismatchedYearsAdapter):
    """Same shape as the mismatch case, but the years field reads back correctly."""

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        if field.name == "kotlin_years":
            return "2"
        return None


def test_service_accepts_matching_years_readback_with_no_warning() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_kotlin_years,
        adapter=_MatchedYearsAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any("kotlin" in item.label.lower() for item in result.filled_fields)
    assert all("kotlin" not in item.label.lower() for item in result.unresolved_required_fields)
    assert not any("read-back failed" in warning.lower() for warning in result.warnings)


def _profile_with_country() -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
                "country": "Germany",
            },
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
        }
    )


class _GreenhouseCountryUnconfirmedAdapter(GreenhouseAdapter):
    """Real `GreenhouseAdapter` subclass (so `isinstance(adapter, GreenhouseAdapter)`
    holds): fill_field reports success, but the country combobox never
    actually reads back -- reproducing the fail-closed `_fail_combobox_fill`
    path for `QuestionKind.COUNTRY`."""

    def prepare_page(self, page: object) -> None:
        _ = page

    def detect_challenge(self, page: object) -> str | None:
        _ = page
        return None

    def recognize(self, page: object) -> bool:
        _ = page
        return True

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(label="First Name", name="first_name", required=True),
            DiscoveredField(label="Country", name="country", field_type="combobox", required=True),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        return bool(getattr(classified, "fill", False))

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path, field
        return False

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        return None


def test_service_greenhouse_country_unconfirmed_readback_warns_manual_check() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_country,
        adapter=_GreenhouseCountryUnconfirmedAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any("country" in item.label.lower() for item in result.unresolved_required_fields)
    assert any(
        "residence country selection" in warning.lower() and "not confirmed" in warning.lower()
        for warning in result.warnings
    )
    assert not any(warning == "Read-back failed for 'Country'." for warning in result.warnings)


def _profile_with_current_location() -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
                "current_location": "Berlin, Germany",
            },
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
        }
    )


class _ComboboxLocationAdapter(_FakeAdapter):
    """fill_field reports success (as `_fill_combobox_location` only ever
    does after clicking one exact-normalized matching listbox option), but
    the configured read-back text may or may not match that same value.
    """

    def __init__(self, *, readback: str) -> None:
        self._readback = readback

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label="Current Location",
                name="current_location",
                field_type="combobox_location",
                required=True,
            ),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        return bool(getattr(classified, "fill", False))

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page, field
        return self._readback


def test_service_rejects_substring_matching_combobox_location_readback() -> None:
    """`_fill_combobox_location` only ever clicks one exact-normalized
    matching option, so a readback of a merely related, narrower value (e.g.
    "Berlin" for a wanted "Berlin, Germany") must not confirm the fill --
    even though the generic LOCATION rule alone would accept it as a
    substring.
    """
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_current_location,
        adapter=_ComboboxLocationAdapter(readback="Berlin"),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:ashby:example", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any("current location" in item.label.lower() for item in result.unresolved_required_fields)
    assert any("read-back failed" in warning.lower() for warning in result.warnings)


def test_service_accepts_exact_normalized_combobox_location_readback() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_current_location,
        adapter=_ComboboxLocationAdapter(readback="berlin, germany"),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:ashby:example", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any("current location" in item.label.lower() for item in result.filled_fields)
    assert all("current location" not in item.label.lower() for item in result.unresolved_required_fields)
    assert not any("read-back failed" in warning.lower() for warning in result.warnings)


def test_default_adapter_for_source_is_source_aware() -> None:
    from app.application.autofill.greenhouse import GreenhouseAdapter
    from app.application.autofill.lever import LeverAdapter
    from app.application.autofill.service import default_adapter_for_source

    assert isinstance(default_adapter_for_source("target_company:greenhouse:agoda"), GreenhouseAdapter)
    assert isinstance(default_adapter_for_source("target_company:lever:qonto"), LeverAdapter)
    # Unknown sources keep the historical Greenhouse default.
    assert isinstance(default_adapter_for_source("linkedin-email"), GreenhouseAdapter)


class _SourceAwareFakeResolver:
    """Echoes back whatever source it is asked to resolve, like the real resolvers do."""

    def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
        return ResolvedVacancy(
            source=source,
            external_id=external_id,
            title="Backend Engineer",
            company="Example",
            url="https://example.test/apply",
            application_url="https://example.test/apply",
        )


def test_service_picks_adapter_by_resolved_source_when_none_given_explicitly() -> None:
    session = _FakeSession()
    seen: list[str] = []

    def _adapter_for_source(source: str) -> _FakeAdapter:
        seen.append(source)
        return _FakeAdapter()

    service = AutofillService(
        resolver=_SourceAwareFakeResolver(),
        profile_loader=_profile,
        adapter_for_source=_adapter_for_source,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:lever:qonto", "abc123", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert seen == ["target_company:lever:qonto"]


class _FakeSubmitAdapter:
    def __init__(self, *, submit_ok: bool = True, confirmed: bool = True) -> None:
        self.submit_ok = submit_ok
        self.confirmed = confirmed
        self.submit_calls = 0
        self.confirm_calls = 0

    def submit(self, page: object) -> bool:
        _ = page
        self.submit_calls += 1
        return self.submit_ok

    def submit_confirmed(self, page: object) -> bool:
        _ = page
        self.confirm_calls += 1
        return self.confirmed


class _AutoSubmitSafeAdapter(_FakeAdapter):
    """Only discovers a field that fills and reads back cleanly, so the policy is AUTO_SUBMIT_SAFE."""

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [DiscoveredField(label="First Name", name="first_name", required=True)]


def test_service_auto_submit_disabled_by_default_never_calls_submit_adapter() -> None:
    session = _FakeSession()
    submit_adapter = _FakeSubmitAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_AutoSubmitSafeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        submit_adapter=submit_adapter,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert result.submit_performed is False
    assert submit_adapter.submit_calls == 0


def test_service_auto_submit_enabled_and_policy_safe_performs_mocked_submit() -> None:
    session = _FakeSession()
    submit_adapter = _FakeSubmitAdapter()
    waited: list[bool] = []
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_AutoSubmitSafeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: waited.append(True),
        auto_submit_enabled=True,
        submit_adapter=submit_adapter,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=True)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert result.submit_performed is True
    assert submit_adapter.submit_calls == 1
    assert submit_adapter.confirm_calls == 1
    # The browser handoff still happens after a successful auto-submit, in
    # case a post-submit challenge (e.g. email verification) needs a human.
    assert waited == [True]
    assert session.closed is True


def test_service_auto_submit_enabled_but_blocked_by_unresolved_required_field() -> None:
    session = _FakeSession()
    submit_adapter = _FakeSubmitAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        auto_submit_enabled=True,
        submit_adapter=submit_adapter,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any("favorite IDE" in item.label for item in result.unresolved_required_fields)
    assert result.submit_performed is False
    assert submit_adapter.submit_calls == 0


class _ChallengeBeforeSubmitAdapter(_AutoSubmitSafeAdapter):
    """Stage 1 detection sees no challenge, but one appears by the time submit is attempted."""

    def __init__(self) -> None:
        self.detect_calls = 0

    def detect_challenge(self, page: object) -> str | None:
        _ = page
        self.detect_calls += 1
        return None if self.detect_calls == 1 else "captcha"


def test_service_auto_submit_blocked_by_challenge_appearing_before_submit() -> None:
    session = _FakeSession()
    submit_adapter = _FakeSubmitAdapter()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_ChallengeBeforeSubmitAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        auto_submit_enabled=True,
        submit_adapter=submit_adapter,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert result.submit_performed is False
    assert submit_adapter.submit_calls == 0


def test_service_explicit_adapter_overrides_source_based_selection() -> None:
    session = _FakeSession()
    seen: list[str] = []

    def _adapter_for_source(source: str) -> _FakeAdapter:
        seen.append(source)
        return _FakeAdapter()

    service = AutofillService(
        resolver=_SourceAwareFakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        adapter_for_source=_adapter_for_source,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:lever:qonto", "abc123", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert seen == []


def test_default_adapter_for_source_selects_lever_and_logs_dispatch(caplog) -> None:
    caplog.set_level(logging.WARNING, logger="app.application.autofill.service")
    adapter = default_adapter_for_source("target_company:lever:qonto")
    assert isinstance(adapter, LeverAdapter)
    dispatch_records = [
        record for record in caplog.records if record.getMessage().startswith("autofill_adapter_dispatch")
    ]
    assert len(dispatch_records) == 1
    assert dispatch_records[0].levelno == logging.WARNING
    message = dispatch_records[0].getMessage()
    assert "provider=lever" in message
    assert "adapter=LeverAdapter" in message
    assert "source=target_company:lever:qonto" in message


def test_default_adapter_for_source_selects_greenhouse_without_dispatch_log(caplog) -> None:
    caplog.set_level(logging.WARNING, logger="app.application.autofill.service")
    adapter = default_adapter_for_source("target_company:greenhouse:agoda")
    assert isinstance(adapter, GreenhouseAdapter)
    assert not any(
        record.getMessage().startswith("autofill_adapter_dispatch") for record in caplog.records
    )


def test_default_adapter_for_source_selects_ashby_and_logs_dispatch(caplog) -> None:
    """Regression: an Ashby-sourced vacancy must be driven by `AshbyAdapter`,
    never silently fall back to `GreenhouseAdapter` (which would drive an
    Ashby page with Greenhouse-specific field semantics).
    """
    caplog.set_level(logging.WARNING, logger="app.application.autofill.service")
    adapter = default_adapter_for_source("target_company:ashby:perk")
    assert isinstance(adapter, AshbyAdapter)
    assert not isinstance(adapter, GreenhouseAdapter)
    dispatch_records = [
        record for record in caplog.records if record.getMessage().startswith("autofill_adapter_dispatch")
    ]
    assert len(dispatch_records) == 1
    assert dispatch_records[0].levelno == logging.WARNING
    message = dispatch_records[0].getMessage()
    assert "provider=ashby" in message
    assert "adapter=AshbyAdapter" in message
    assert "source=target_company:ashby:perk" in message


class _LeverFakeLocator:
    def count(self) -> int:
        return 0

    @property
    def first(self) -> "_LeverFakeLocator":
        return self

    def inner_text(self) -> str:
        return ""


class _LeverFakePage:
    """Minimal double for the same prepare_page -> recognize path the real
    Telegram-triggered runtime drives, without Chromium or network access.
    """

    def __init__(self, url: str) -> None:
        self.url = url

    def locator(self, selector: str) -> _LeverFakeLocator:
        _ = selector
        return _LeverFakeLocator()

    def wait_for_selector(self, selector: str, timeout: int | None = None) -> None:
        _ = selector, timeout
        raise PlaywrightTimeoutError("no application form present")

    def title(self) -> str:
        return ""


class _LeverJobDetailResolver:
    """Resolves to a Lever-hosted URL carrying a query string and fragment,
    like a real tracked-link application URL would.
    """

    def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
        url = "https://jobs.lever.co/qonto/1234-secret-slug?utm_source=telegram#top"
        return ResolvedVacancy(
            source=source,
            external_id=external_id,
            title="Backend Engineer",
            company="Qonto",
            url=url,
            application_url=url,
        )


def test_service_lever_source_dispatches_and_logs_unsupported_form_diagnostics(caplog) -> None:
    """Exercises the same source-aware dispatch -> LeverAdapter.prepare_page ->
    recognize path the real Telegram Prepare runtime uses, ending in the
    generic UNSUPPORTED_FORM failure. Confirms every diagnostic stage
    appears at warning level and never leaks the query string or fragment.
    """
    session = _FakeSession()
    session.page = _LeverFakePage(url="https://jobs.lever.co/qonto/1234-secret-slug?utm_source=telegram#top")
    service = AutofillService(
        resolver=_LeverJobDetailResolver(),
        profile_loader=_profile,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    with caplog.at_level(logging.WARNING):
        result = service.run("target_company:lever:qonto", "1234", keep_open=False)

    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.UNSUPPORTED_FORM

    messages = [r.getMessage() for r in caplog.records]
    dispatch_log = next(m for m in messages if m.startswith("autofill_adapter_dispatch"))
    assert "adapter=LeverAdapter" in dispatch_log
    detail_log = next(m for m in messages if "stage=detail_detection" in m)
    assert "is_job_detail=False" in detail_log
    form_recognition_log = next(m for m in messages if "stage=form_recognition" in m)
    assert "result=False" in form_recognition_log
    assert "reason=no_match" in form_recognition_log
    assert "jobs.lever.co" in detail_log
    assert "jobs.lever.co" in form_recognition_log
    assert all(r.levelno == logging.WARNING for r in caplog.records)
    assert not any("utm_source" in m or "#top" in m for m in messages)


class _AshbyFakeLocator:
    def count(self) -> int:
        return 0

    @property
    def first(self) -> "_AshbyFakeLocator":
        return self

    def inner_text(self) -> str:
        return ""


class _AshbyFakePage:
    """Minimal double for the same prepare_page -> recognize path the real
    Telegram-triggered runtime drives, without Chromium or network access.
    Models a live Ashby `/application` URL whose pre-hydration loading shell
    never gains the strict application panel, so `wait_for_selector` always
    times out -- the same shape a real GET of that URL returns before React
    hydrates.
    """

    def __init__(self, url: str) -> None:
        self.url = url

    def locator(self, selector: str) -> _AshbyFakeLocator:
        _ = selector
        return _AshbyFakeLocator()

    def wait_for_selector(self, selector: str, timeout: int | None = None) -> None:
        _ = selector, timeout
        raise PlaywrightTimeoutError("no application form present")

    def title(self) -> str:
        return ""


class _AshbyJobDetailResolver:
    """Resolves to Ashby's own verified same-posting `/application` URL, the
    exact shape `AshbyTargetVacancyResolver` returns.
    """

    def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
        url = "https://jobs.ashbyhq.com/perk/5f6e7d8c-1234-5678-9abc-def012345678/application"
        return ResolvedVacancy(
            source=source,
            external_id=external_id,
            title="Backend Engineer",
            company="Perk",
            url=url,
            application_url=url,
        )


def test_service_ashby_source_dispatches_and_logs_unsupported_form_diagnostics(caplog) -> None:
    """Exercises the same source-aware dispatch -> AshbyAdapter.prepare_page ->
    recognize path the real Telegram Prepare runtime uses, ending in the
    generic UNSUPPORTED_FORM failure when hydration never completes within
    the bounded wait. Confirms every diagnostic stage appears at warning
    level.
    """
    session = _FakeSession()
    session.page = _AshbyFakePage(
        url="https://jobs.ashbyhq.com/perk/5f6e7d8c-1234-5678-9abc-def012345678/application"
    )
    service = AutofillService(
        resolver=_AshbyJobDetailResolver(),
        profile_loader=_profile,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    with caplog.at_level(logging.WARNING):
        result = service.run("target_company:ashby:perk", "5f6e7d8c-1234-5678-9abc-def012345678", keep_open=False)

    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.UNSUPPORTED_FORM

    messages = [r.getMessage() for r in caplog.records]
    dispatch_log = next(m for m in messages if m.startswith("autofill_adapter_dispatch"))
    assert "adapter=AshbyAdapter" in dispatch_log
    detail_log = next(m for m in messages if "stage=detail_detection" in m)
    assert "is_job_detail=False" in detail_log
    form_recognition_log = next(m for m in messages if "stage=form_recognition" in m)
    assert "result=False" in form_recognition_log
    assert "reason=no_match" in form_recognition_log
    assert all(r.levelno == logging.WARNING for r in caplog.records)


class _RequiredSensitiveAndUnsupportedAdapter(_FakeAdapter):
    """A required demographic field with no decline option, plus a required
    unsupported (signature) control -- neither is fillable, and both must
    still count toward unresolved_required_fields.
    """

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(label="First Name", name="first_name", required=True),
            DiscoveredField(label="Ethnicity", name="ethnicity", field_type="select", required=True),
            DiscoveredField(label="Sign here to certify", name="signature", field_type="signature", required=True),
        ]


def test_service_required_sensitive_and_unsupported_fields_count_as_unresolved_required() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_RequiredSensitiveAndUnsupportedAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == "Ethnicity" for item in result.sensitive_fields)
    assert any(item.label == "Ethnicity" for item in result.unresolved_required_fields)
    assert any("Sign here" in item.label for item in result.unsupported_fields)
    assert any("Sign here" in item.label for item in result.unresolved_required_fields)
    # No duplicate accounting: each field appears in unresolved_required once.
    labels = [item.label for item in result.unresolved_required_fields]
    assert labels.count("Ethnicity") == 1
    assert labels.count("Sign here to certify") == 1


class _OptionalSensitiveAndUnsupportedAdapter(_FakeAdapter):
    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(label="First Name", name="first_name", required=True),
            DiscoveredField(label="Ethnicity", name="ethnicity", field_type="select", required=False),
            DiscoveredField(label="Sign here to certify", name="signature", field_type="signature", required=False),
        ]


def test_service_optional_sensitive_and_unsupported_fields_are_not_unresolved_required() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_OptionalSensitiveAndUnsupportedAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == "Ethnicity" for item in result.sensitive_fields)
    assert any("Sign here" in item.label for item in result.unsupported_fields)
    assert not any(item.label == "Ethnicity" for item in result.unresolved_required_fields)
    assert not any("Sign here" in item.label for item in result.unresolved_required_fields)


_NATIONALITY_LABEL = "Are you a national of the country where you are applying to work?"


class _NationalityFakeAdapter:
    """Records whatever value AutofillService fills and echoes it back on
    read-back, like a real select control's post-fill visible text would.
    """

    def __init__(self) -> None:
        self.filled: dict[str | None, object] = {}

    def detect_challenge(self, page: object) -> str | None:
        _ = page
        return None

    def recognize(self, page: object) -> bool:
        _ = page
        return True

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label=_NATIONALITY_LABEL,
                name="nationality",
                field_type="select",
                options=["Yes", "No"],
                required=True,
            )
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        if not getattr(classified, "fill", False):
            return False
        self.filled[classified.field.name] = classified.value
        return True

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path, field
        return False

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        value = self.filled.get(field.name)
        return None if value is None else str(value)


class _NationalityResolver:
    """Resolves to a vacancy whose structured location is `location`, like
    the real Greenhouse/Lever resolvers' `NormalizedVacancy.location`.
    """

    def __init__(self, location: str | None) -> None:
        self._location = location

    def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
        normalized = NormalizedVacancy(
            source=source,
            external_id=external_id,
            title="Backend Engineer",
            company="Wolt",
            location=self._location,
            employment=None,
            description="",
            url="https://example.test/apply",
            published_at=None,
        )
        return ResolvedVacancy(
            source=source,
            external_id=external_id,
            title="Backend Engineer",
            company="Wolt",
            url="https://example.test/apply",
            application_url="https://example.test/apply",
            vacancy=normalized,
        )


def _profile_with_citizenship(citizenship: list[str]) -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
            },
            "work_eligibility": {"citizenship": citizenship},
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
        }
    )


def test_service_nationality_answers_yes_when_citizenship_matches_vacancy_country() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany"),
        profile_loader=lambda: _profile_with_citizenship(["Germany"]),
        adapter=_NationalityFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _NATIONALITY_LABEL for item in result.filled_fields)
    assert not any(item.label == _NATIONALITY_LABEL for item in result.unresolved_required_fields)
    filled_item = next(item for item in result.filled_fields if item.label == _NATIONALITY_LABEL)
    # A vacancy-aware deterministic enrichment must report as such, not as
    # the pre-enrichment UNKNOWN_REQUIRED classification it started from.
    assert filled_item.classification is FieldClassification.SUPPORTED_DETERMINISTIC


def test_service_nationality_answers_no_when_citizenship_does_not_match_vacancy_country() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany"),
        profile_loader=lambda: _profile_with_citizenship(["Spain"]),
        adapter=_NationalityFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _NATIONALITY_LABEL for item in result.filled_fields)
    assert not any(item.label == _NATIONALITY_LABEL for item in result.unresolved_required_fields)


def test_service_nationality_stays_unresolved_when_vacancy_country_is_ambiguous() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany or Amsterdam, Netherlands"),
        profile_loader=lambda: _profile_with_citizenship(["Germany"]),
        adapter=_NationalityFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _NATIONALITY_LABEL for item in result.unresolved_required_fields)
    assert not any(item.label == _NATIONALITY_LABEL for item in result.filled_fields)


def test_service_nationality_stays_unresolved_when_citizenship_is_missing() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany"),
        profile_loader=lambda: _profile_with_citizenship([]),
        adapter=_NationalityFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _NATIONALITY_LABEL for item in result.unresolved_required_fields)
    assert not any(item.label == _NATIONALITY_LABEL for item in result.filled_fields)


def test_service_nationality_stays_unresolved_when_vacancy_location_is_none() -> None:
    """A vacancy with no structured location at all (not merely an ambiguous
    one) must fail closed the same way -- `_single_vacancy_work_country`
    returns None before `countries_mentioned` is even consulted.
    """
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver(None),
        profile_loader=lambda: _profile_with_citizenship(["Germany"]),
        adapter=_NationalityFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _NATIONALITY_LABEL for item in result.unresolved_required_fields)
    assert not any(item.label == _NATIONALITY_LABEL for item in result.filled_fields)


def _profile_with_citizenship_and_matching_residence(
    citizenship: list[str],
    *,
    current_location: str,
    country: str,
    work_authorized_country: str,
) -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
                "current_location": current_location,
                "country": country,
            },
            "work_eligibility": {
                "citizenship": citizenship,
                "work_authorizations": [{"country": work_authorized_country, "authorized": True}],
            },
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
        }
    )


def test_service_nationality_stays_unresolved_when_residence_and_work_authorization_match_but_citizenship_is_empty() -> None:
    """Residence and work authorization must never substitute for citizenship.
    Both explicitly point at Germany here, the vacancy's single work
    country, yet with citizenship left empty the nationality question must
    still stay unresolved instead of being answered from either fact.
    """
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany"),
        profile_loader=lambda: _profile_with_citizenship_and_matching_residence(
            [],
            current_location="Berlin, Germany",
            country="Germany",
            work_authorized_country="Germany",
        ),
        adapter=_NationalityFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _NATIONALITY_LABEL for item in result.unresolved_required_fields)
    assert not any(item.label == _NATIONALITY_LABEL for item in result.filled_fields)


_WORK_AUTH_GENERIC_LABEL = "Are you legally authorized to work in the country for which you applied?"
_WORK_AUTH_GENERIC_ROLE_LOCATED_LABEL = (
    "Are you legally authorized to work in the country in which this role is located?"
)


class _WorkAuthFakeAdapter:
    """Records whatever value AutofillService fills and echoes it back on
    read-back, like a real select control's post-fill visible text would.
    """

    def __init__(self, label: str = _WORK_AUTH_GENERIC_LABEL) -> None:
        self.label = label
        self.filled: dict[str | None, object] = {}

    def detect_challenge(self, page: object) -> str | None:
        _ = page
        return None

    def recognize(self, page: object) -> bool:
        _ = page
        return True

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label=self.label,
                name="work_authorization",
                field_type="select",
                options=["Yes", "No"],
                required=True,
            )
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        if not getattr(classified, "fill", False):
            return False
        self.filled[classified.field.name] = classified.value
        return True

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path, field
        return False

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        value = self.filled.get(field.name)
        return None if value is None else str(value)


def _profile_with_work_authorization(country: str | None, authorized: bool | None) -> CandidateProfile:
    work_eligibility: dict[str, object] = {}
    if country is not None and authorized is not None:
        work_eligibility["work_authorizations"] = [{"country": country, "authorized": authorized}]
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
            },
            "work_eligibility": work_eligibility,
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
        }
    )


@pytest.mark.parametrize(
    "label",
    [_WORK_AUTH_GENERIC_LABEL, _WORK_AUTH_GENERIC_ROLE_LOCATED_LABEL],
)
def test_service_generic_work_authorization_answers_yes_for_single_vacancy_country(label: str) -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany"),
        profile_loader=lambda: _profile_with_work_authorization("Germany", True),
        adapter=_WorkAuthFakeAdapter(label),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == label for item in result.filled_fields)
    assert not any(item.label == label for item in result.unresolved_required_fields)
    filled_item = next(item for item in result.filled_fields if item.label == label)
    # Vacancy-aware deterministic enrichment must report as such, not as the
    # pre-enrichment UNKNOWN_REQUIRED classification it started from.
    assert filled_item.classification is FieldClassification.SUPPORTED_DETERMINISTIC


def test_service_generic_work_authorization_answers_no_when_explicit_false() -> None:
    session = _FakeSession()
    adapter = _WorkAuthFakeAdapter()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany"),
        profile_loader=lambda: _profile_with_work_authorization("Germany", False),
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _WORK_AUTH_GENERIC_LABEL for item in result.filled_fields)
    assert adapter.filled["work_authorization"] == "No"


def test_service_generic_work_authorization_stays_unresolved_when_vacancy_country_is_ambiguous() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany or Amsterdam, Netherlands"),
        profile_loader=lambda: _profile_with_work_authorization("Germany", True),
        adapter=_WorkAuthFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _WORK_AUTH_GENERIC_LABEL for item in result.unresolved_required_fields)
    assert not any(item.label == _WORK_AUTH_GENERIC_LABEL for item in result.filled_fields)


def test_service_generic_work_authorization_stays_unresolved_when_profile_fact_is_missing() -> None:
    session = _FakeSession()
    service = AutofillService(
        resolver=_NationalityResolver("Berlin, Germany"),
        profile_loader=lambda: _profile_with_work_authorization(None, None),
        adapter=_WorkAuthFakeAdapter(),
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:wolt", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert any(item.label == _WORK_AUTH_GENERIC_LABEL for item in result.unresolved_required_fields)
    assert not any(item.label == _WORK_AUTH_GENERIC_LABEL for item in result.filled_fields)


_ADYEN_VISA_RELOCATION_LABEL = (
    "Do you need visa and/or relocation support for this role? If yes, please, elaborate."
)


class _AdyenVisaRelocationAdapter(_FakeAdapter):
    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(label="First Name", name="first_name", required=True),
            DiscoveredField(
                label=_ADYEN_VISA_RELOCATION_LABEL,
                name="visa_relocation",
                field_type="textarea",
                required=True,
            ),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        if getattr(classified.field, "name", None) == "visa_relocation":
            raise AssertionError(
                "fill_field must not be called for the unresolved visa/relocation textarea"
            )
        return bool(getattr(classified, "fill", False))

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.name == "first_name":
            return "Ada"
        return None


def test_service_adyen_combined_visa_relocation_textarea_stays_unresolved_required() -> None:
    """Exact regression for the Adyen-shaped combined visa/relocation
    elaboration textarea: discovered required, never filled, an empty
    read-back, and counted exactly once as unresolved-required -- never in
    filled_fields. Mirrors the adapter-level coverage in
    test_visually_required_elaboration_textarea_stays_unresolved_required_never_true.
    """
    adapter = _AdyenVisaRelocationAdapter()
    field = DiscoveredField(
        label=_ADYEN_VISA_RELOCATION_LABEL,
        name="visa_relocation",
        field_type="textarea",
        required=True,
    )
    assert field.required is True
    assert adapter.read_back(object(), field) is None

    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    unresolved_labels = [item.label for item in result.unresolved_required_fields]
    assert unresolved_labels.count(_ADYEN_VISA_RELOCATION_LABEL) == 1
    assert not any(item.label == _ADYEN_VISA_RELOCATION_LABEL for item in result.filled_fields)


# Narrowly recognized Greenhouse sanctions/export-control checkbox family: a
# primary group's "None of the above" option and a dependent follow-up
# "Not applicable" confirmation, discovered as separate checkbox fields
# (label=option text, context=shared group text), same shape as the
# _checkbox_question_meta/_checkbox_display_label discovery in greenhouse.py.
# Group recognition requires evidence of the full observed option set (both
# named-country options plus the Russia/Belarus compound and "None of the
# above"), so the context below always carries all four.
_SANCTIONS_GROUP_CONTEXT = (
    "Please confirm whether any of the below applies to you. Select all that apply. "
    "Citizen or permanent resident of Cuba, Iran, North Korea, or Syria. "
    "Ordinarily a resident of Cuba, Iran, North Korea, Syria, or specified regions of Ukraine. "
    "Ordinarily a resident of Russia or Belarus and not willing to relocate for a Databricks "
    "role. None of the above."
)
_SANCTIONS_NONE_OF_ABOVE_LABEL = "None of the above"
_SANCTIONS_FOLLOWUP_LABEL = "Not applicable (i.e., I selected 'none of the above' for the prior question)"


def _profile_with_question_overrides(overrides: list[dict[str, object]]) -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "identity": {
                "first_name": "Ada",
                "last_name": "Example",
                "email": "ada.example@example.test",
                "phone": "+15555550100",
            },
            "application_files": {"default_resume": "tests/fixtures/autofill/resume.txt"},
            "application_policy": {"question_overrides": overrides},
        }
    )


class _SanctionsGroupAdapter:
    """Discovers the primary group's "None of the above" checkbox and the
    dependent follow-up "Not applicable" checkbox, and reports every
    fill_field call so the test can assert the follow-up is only ever
    attempted after the primary is confirmed checked -- never from stale or
    global state.
    """

    def __init__(self) -> None:
        self.fill_calls: list[tuple[str, object, object]] = []

    def detect_challenge(self, page: object) -> str | None:
        _ = page
        return None

    def recognize(self, page: object) -> bool:
        _ = page
        return True

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(
                label=_SANCTIONS_NONE_OF_ABOVE_LABEL,
                field_type="checkbox",
                context=_SANCTIONS_GROUP_CONTEXT,
                required=True,
                element_id="group_none_of_above",
            ),
            DiscoveredField(
                label=_SANCTIONS_FOLLOWUP_LABEL,
                field_type="checkbox",
                context="Please also confirm the following.",
                required=True,
                element_id="group_followup_not_applicable",
            ),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        self.fill_calls.append((classified.field.element_id, classified.fill, classified.value))
        return bool(getattr(classified, "fill", False))

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path, field
        return False

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.element_id in {"group_none_of_above", "group_followup_not_applicable"}:
            return "true"
        return None


def test_sanctions_followup_fills_only_after_primary_none_of_above_confirmed() -> None:
    """With an explicit question_overrides declaration unambiguously selecting
    'None of the above' for the primary group, the primary checkbox is
    confirmed checked first, and only then does the dependent follow-up
    'Not applicable' checkbox get filled -- in this same run, never from
    stale/global state.
    """
    adapter = _SanctionsGroupAdapter()
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=lambda: _profile_with_question_overrides(
            [{"question_contains": ["russia", "belarus"], "answer": "None of the above"}]
        ),
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    filled_labels = [item.label for item in result.filled_fields]
    assert _SANCTIONS_NONE_OF_ABOVE_LABEL in filled_labels
    assert _SANCTIONS_FOLLOWUP_LABEL in filled_labels
    # The primary must have been attempted (and confirmed) before the
    # dependent follow-up was ever attempted with a truthy value.
    none_of_above_index = next(
        index for index, call in enumerate(adapter.fill_calls) if call[0] == "group_none_of_above"
    )
    followup_calls = [call for call in adapter.fill_calls if call[0] == "group_followup_not_applicable"]
    assert followup_calls, "the follow-up checkbox must have been attempted"
    followup_index = adapter.fill_calls.index(followup_calls[0])
    assert none_of_above_index < followup_index
    assert followup_calls[0][1] is True
    assert followup_calls[0][2] is True


def test_sanctions_followup_never_fills_without_confirmed_primary() -> None:
    """Without an explicit override, the primary 'None of the above' stays
    manual/unresolved -- so the dependent follow-up must never be filled
    (and fill_field must never be attempted with a truthy value for it),
    even though both checkboxes were discovered.
    """
    adapter = _SanctionsGroupAdapter()
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=lambda: _profile_with_question_overrides([]),
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    filled_labels = [item.label for item in result.filled_fields]
    assert _SANCTIONS_NONE_OF_ABOVE_LABEL not in filled_labels
    assert _SANCTIONS_FOLLOWUP_LABEL not in filled_labels
    unresolved_labels = [item.label for item in result.unresolved_required_fields]
    assert _SANCTIONS_NONE_OF_ABOVE_LABEL in unresolved_labels
    assert _SANCTIONS_FOLLOWUP_LABEL in unresolved_labels
    followup_calls = [call for call in adapter.fill_calls if call[0] == "group_followup_not_applicable"]
    assert followup_calls == [], (
        "fill_field must never be attempted for the follow-up when the primary was not confirmed"
    )


class _SanctionsGroupReadbackFailureAdapter(_SanctionsGroupAdapter):
    """Same discovery as `_SanctionsGroupAdapter`, but the primary 'None of
    the above' checkbox's click succeeds while its read-back never confirms
    a checked state -- the real-world failure mode this guard must survive.
    """

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        if field.element_id == "group_none_of_above":
            return "false"
        if field.element_id == "group_followup_not_applicable":
            return "true"
        return None


def test_sanctions_followup_never_fills_when_primary_click_readback_fails() -> None:
    """Even with an explicit override unambiguously selecting 'None of the
    above', if the primary checkbox's click/read-back never confirms a
    checked state, the dependent follow-up must never be filled -- run-local
    confirmation state must come from an actually confirmed fill, not merely
    an attempted one.
    """
    adapter = _SanctionsGroupReadbackFailureAdapter()
    session = _FakeSession()
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=lambda: _profile_with_question_overrides(
            [{"question_contains": ["russia", "belarus"], "answer": "None of the above"}]
        ),
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    filled_labels = [item.label for item in result.filled_fields]
    assert _SANCTIONS_NONE_OF_ABOVE_LABEL not in filled_labels
    assert _SANCTIONS_FOLLOWUP_LABEL not in filled_labels
    unresolved_labels = [item.label for item in result.unresolved_required_fields]
    assert _SANCTIONS_FOLLOWUP_LABEL in unresolved_labels
    followup_calls = [call for call in adapter.fill_calls if call[0] == "group_followup_not_applicable"]
    assert followup_calls == [], (
        "fill_field must never be attempted for the follow-up when the primary's "
        "click/read-back never confirmed a checked state"
    )


class _RecordingAnswerGenerator:
    """Stands in for `ApplicationAnswerGenerator`, recording the sibling
    context `_enrich_unresolved` threads through for each field so the test
    can assert it reflects the other fields actually discovered on the form.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def generate(
        self,
        field: DiscoveredField,
        profile: object,
        vacancy: object = None,
        *,
        markdown_profile: str | None = None,
        sibling_kinds: frozenset[QuestionKind] = frozenset(),
        sibling_has_dedicated_new_zealand_question: bool = False,
    ) -> str | None:
        self.calls.append(
            {
                "label": field.label,
                "markdown_profile": markdown_profile,
                "sibling_kinds": sibling_kinds,
                "sibling_has_dedicated_new_zealand_question": sibling_has_dedicated_new_zealand_question,
            }
        )
        return "Generated answer."


def test_enrich_unresolved_threads_sibling_context_from_the_wider_form() -> None:
    """A professional_free_text catch-all sitting alongside a dedicated
    relocation question must see that sibling's kind, and alongside a
    dedicated New Zealand free-text question must see that too --
    `_enrich_unresolved` is the seam the service loop uses to pass this
    through.
    """
    catchall = classify_field(
        DiscoveredField(label="Anything else you want to share?", field_type="textarea"),
        _profile(),
    )
    vacancy = ResolvedVacancy(
        source="target_company:ashby:halter",
        external_id="8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
        title="Backend Engineer",
        company="Halter",
        url="https://jobs.ashbyhq.com/halter/8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
        application_url="https://jobs.ashbyhq.com/halter/8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
        vacancy=NormalizedVacancy(
            source="target_company:ashby:halter",
            external_id="8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
            title="Backend Engineer",
            company="Halter",
            location="Auckland, New Zealand",
            employment=None,
            description="",
            url="https://jobs.ashbyhq.com/halter/8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
            published_at=None,
        ),
    )
    answer_generator = _RecordingAnswerGenerator()
    _enrich_unresolved(
        catchall,
        profile=_profile(),
        vacancy=vacancy,
        cover_letter_text=None,
        answer_generator=answer_generator,
        sibling_kinds=frozenset({QuestionKind.RELOCATION}),
        sibling_has_dedicated_new_zealand_question=True,
    )
    assert answer_generator.calls == [
        {
            "label": "Anything else you want to share?",
            "markdown_profile": "",
            "sibling_kinds": frozenset({QuestionKind.RELOCATION}),
            "sibling_has_dedicated_new_zealand_question": True,
        }
    ]


def test_enrich_unresolved_threads_markdown_profile_narrative_context() -> None:
    """`_enrich_unresolved` must forward the narrative `candidate_profile.md`
    text it receives straight through to `answer_generator.generate` -- this
    is the seam `AutofillService.run` uses (via `_load_markdown_profile`) to
    give free-text answer generation the same richer factual context
    cover-letter generation already has.
    """
    catchall = classify_field(
        DiscoveredField(label="Briefly describe your backend experience.", field_type="textarea"),
        _profile(),
    )
    answer_generator = _RecordingAnswerGenerator()
    _enrich_unresolved(
        catchall,
        profile=_profile(),
        vacancy=None,
        cover_letter_text=None,
        answer_generator=answer_generator,
        markdown_profile="NARRATIVE_MARKER_TEXT",
    )
    assert answer_generator.calls
    assert answer_generator.calls[0]["markdown_profile"] == "NARRATIVE_MARKER_TEXT"


class _HalterLikeAdapter:
    """Approximates the free-text fields observed on the Halter Ashby
    posting (8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce, Auckland): a `why_company`
    textarea, a generic catch-all `professional_free_text` textarea
    ("Anything else you want to share?"), and a Cover Letter file control --
    with no dedicated relocation or visa_sponsorship question on the form.
    Also includes a work-authorization question that happens to name New
    Zealand, to prove that an unrelated sibling naming New Zealand never
    globally suppresses the catch-all's facts.

    Records the actual value handed to `fill_field` (and echoes it back from
    `read_back`) so tests can assert on what would really be typed into the
    form, not just the LLM prompt.
    """

    def __init__(self) -> None:
        self.filled_values: dict[str, object] = {}

    def detect_challenge(self, page: object) -> str | None:
        _ = page
        return None

    def recognize(self, page: object) -> bool:
        _ = page
        return True

    def discover_fields(self, page: object) -> list[DiscoveredField]:
        _ = page
        return [
            DiscoveredField(label="Why do you want to work here?", field_type="textarea"),
            DiscoveredField(label="Anything else you want to share?", field_type="textarea"),
            DiscoveredField(
                label="Are you legally authorized to work in New Zealand?",
                field_type="radio",
                options=["Yes", "No"],
            ),
            DiscoveredField(label="Cover Letter", field_type="file"),
        ]

    def fill_field(self, page: object, classified: object) -> bool:
        _ = page
        if not getattr(classified, "fill", False):
            return False
        self.filled_values[classified.field.label] = classified.value
        return True

    def upload_resume(self, page: object, resume_path: object, field: object) -> bool:
        _ = page, resume_path, field
        return False

    def read_back(self, page: object, field: DiscoveredField) -> str | None:
        _ = page
        value = self.filled_values.get(field.label)
        return str(value) if value is not None else None


class _NzResolver:
    def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
        return ResolvedVacancy(
            source=source,
            external_id=external_id,
            title="Backend Engineer",
            company="Halter",
            url="https://jobs.ashbyhq.com/halter/8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
            application_url="https://jobs.ashbyhq.com/halter/8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
            vacancy=NormalizedVacancy(
                source=source,
                external_id=external_id,
                title="Backend Engineer",
                company="Halter",
                location="Auckland, New Zealand",
                employment=None,
                description="",
                url="https://jobs.ashbyhq.com/halter/8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce",
                published_at=None,
            ),
        )


class _RecordingAnswerLLM:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def create_short_application_answer(self, **kwargs: object) -> tuple[str, bool]:
        self.calls.append(kwargs)
        return "Short generated answer.", True


def test_service_ashby_halter_like_field_set_puts_nz_facts_only_in_catchall_free_text() -> None:
    """Regression for the Halter posting: the generic catch-all
    `professional_free_text` field should volunteer the bounded NZ
    relocation facts since nothing else on the form covers them, while the
    unrelated `why_company` field must not -- and an unrelated sibling that
    merely names New Zealand (the work-authorization question) must not
    suppress them either. Asserts the actual value that would be typed into
    the form (what `fill_field` received and `read_back` confirmed), not
    just the LLM prompt -- a prompt-only injection never guarantees the
    LLM's final answer actually includes the facts.
    """
    llm = _RecordingAnswerLLM()
    adapter = _HalterLikeAdapter()
    service = AutofillService(
        resolver=_NzResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: _FakeSession(),
        wait_for_review=lambda: None,
        answer_generator=ApplicationAnswerGenerator(llm),
    )
    result = service.run("target_company:ashby:halter", "8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW

    why_company_value = str(adapter.filled_values["Why do you want to work here?"])
    catchall_value = str(adapter.filled_values["Anything else you want to share?"])

    assert "New Zealand" not in why_company_value
    assert "New Zealand" in catchall_value
    assert "meet in person" in catchall_value
    assert "employer-supported work visa" in catchall_value
    assert "open to relocating" in catchall_value.lower()
    # The catch-all answer is built deterministically, never from the LLM.
    assert not any(call.get("question") == "Anything else you want to share?" for call in llm.calls)


def test_service_run_threads_narrative_markdown_profile_into_llm_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end: `AutofillService.run` must load the narrative
    `candidate_profile.md` text and have it actually reach the LLM's
    `candidate_profile` argument for a generated free-text answer -- not
    just the compact `professional_context_from_profile` summary.
    """
    marker = "NARRATIVE_MARKER: confirmed OpenShift and production incident investigation experience."
    monkeypatch.setattr(
        "app.application.autofill.service.load_candidate_profile_context",
        lambda: type("Ctx", (), {"text": marker})(),
    )
    llm = _RecordingAnswerLLM()
    adapter = _HalterLikeAdapter()
    service = AutofillService(
        resolver=_NzResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: _FakeSession(),
        wait_for_review=lambda: None,
        answer_generator=ApplicationAnswerGenerator(llm),
    )
    result = service.run("target_company:ashby:halter", "8eafdca9-3003-4730-b2ae-d1ddf9b7b7ce", keep_open=False)
    assert result.status is AutofillStatus.READY_FOR_REVIEW
    why_company_call = next(call for call in llm.calls if call.get("question") == "Why do you want to work here?")
    assert marker in str(why_company_call["candidate_profile"])


def test_load_markdown_profile_returns_empty_string_on_profile_load_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing/empty `candidate_profile.md` must never break answer
    generation -- `_load_markdown_profile` fails closed to an empty string
    rather than raising, so answers fall back to the compact structured
    profile only.
    """
    from app.application.autofill.service import _load_markdown_profile
    from app.profile_loader import ProfileLoadError

    def _raise() -> None:
        raise ProfileLoadError("missing")

    monkeypatch.setattr("app.application.autofill.service.load_candidate_profile_context", _raise)
    assert _load_markdown_profile() == ""


def _resume_profiles_for(tmp_path: Path, **pdfs: bytes | None) -> ResumeProfiles:
    from app.resume_profiles import ResumeProfile
    from tests.pdf_fixtures import write_minimal_valid_pdf

    profiles = []
    for variant_id in ("java_backend", "ai_backend", "java_backend_nz", "ai_backend_nz"):
        path = tmp_path / f"{variant_id}.pdf"
        if variant_id in pdfs and pdfs[variant_id] is not None:
            path.write_bytes(pdfs[variant_id])
        else:
            write_minimal_valid_pdf(path)
        profiles.append(ResumeProfile(variant_id, f"{variant_id} description.", path))
    return ResumeProfiles(tuple(profiles))


def test_configured_resume_profiles_path_reaches_ats_adapter(tmp_path: Path) -> None:
    """The configured, strictly validated PDF for the deterministically
    chosen variant must be exactly what `upload_resume` receives -- never
    the legacy candidate-profile default once `resume_profiles` is set.
    """
    session = _FakeSession()
    adapter = _KayakGenuineResumeAdapter()
    resume_profiles = _resume_profiles_for(tmp_path)
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        resume_profiles=resume_profiles,
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)

    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert len(adapter.upload_resume_calls) == 1
    uploaded_path, _field = adapter.upload_resume_calls[0]
    assert uploaded_path == (tmp_path / "java_backend.pdf").resolve()
    assert result.resume_variant == "java_backend"
    assert result.resume_file == "java_backend.pdf"


def test_resume_variant_override_forces_specific_variant_upload(tmp_path: Path) -> None:
    session = _FakeSession()
    adapter = _KayakGenuineResumeAdapter()
    resume_profiles = _resume_profiles_for(tmp_path)
    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: session,
        wait_for_review=lambda: None,
        resume_profiles=resume_profiles,
        resume_variant_override="ai_backend_nz",
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)

    assert result.status is AutofillStatus.READY_FOR_REVIEW
    uploaded_path, _field = adapter.upload_resume_calls[0]
    assert uploaded_path == (tmp_path / "ai_backend_nz.pdf").resolve()
    assert result.resume_variant == "ai_backend_nz"


def test_invalid_configured_resume_pdf_fails_closed_before_browser_opens(tmp_path: Path) -> None:
    """An invalid/truncated configured PDF must fail visibly without ever
    opening the browser -- never fall back to a different variant or the
    legacy candidate-profile default.
    """
    from app.resume_profiles import ResumeProfile, ResumeProfiles

    resume_profiles = ResumeProfiles(
        (ResumeProfile("java_backend", "desc", tmp_path / "truncated.pdf"),)
    )
    (tmp_path / "truncated.pdf").write_bytes(b"%PDF-1.4\nnot a real pdf body")

    browser_factory_calls: list[bool] = []

    def _browser_factory() -> _FakeSession:
        browser_factory_calls.append(True)
        return _FakeSession()

    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=_browser_factory,
        wait_for_review=lambda: None,
        resume_profiles=resume_profiles,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)

    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.RESUME_RESOLUTION_FAILED
    assert not browser_factory_calls
    assert any("java_backend" in warning for warning in result.warnings)
    # Typed variant/filename metadata must survive even on this failure --
    # never just a raw warning string the caller has to parse.
    assert result.resume_variant == "java_backend"
    assert result.resume_file == "truncated.pdf"


def test_unconfigured_resume_variant_fails_closed_before_browser_opens(tmp_path: Path) -> None:
    """A deterministically chosen variant that has no matching entry in
    resume_profiles.yaml must fail closed rather than substitute another
    variant's file.
    """
    from app.resume_profiles import ResumeProfile, ResumeProfiles
    from tests.pdf_fixtures import write_minimal_valid_pdf

    resume_profiles = ResumeProfiles(
        (ResumeProfile("java_backend", "desc", write_minimal_valid_pdf(tmp_path / "java_backend.pdf")),)
    )

    class _NzLocationResolver:
        def resolve(self, source: str, external_id: str):
            return ResolvedVacancy(
                source=source,
                external_id=external_id,
                title="Backend Engineer",
                company="Example",
                url="https://job-boards.greenhouse.io/agoda/jobs/1",
                application_url="https://job-boards.greenhouse.io/agoda/jobs/1",
                vacancy=NormalizedVacancy(
                    source=source,
                    external_id=external_id,
                    title="Backend Engineer",
                    company="Example",
                    location="Auckland, New Zealand",
                    employment=None,
                    description="",
                    url="https://job-boards.greenhouse.io/agoda/jobs/1",
                    published_at=None,
                ),
            )

    browser_factory_calls: list[bool] = []

    def _browser_factory() -> _FakeSession:
        browser_factory_calls.append(True)
        return _FakeSession()

    service = AutofillService(
        resolver=_NzLocationResolver(),
        profile_loader=_profile,
        adapter=_FakeAdapter(),
        browser_factory=_browser_factory,
        wait_for_review=lambda: None,
        resume_profiles=resume_profiles,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)

    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.RESUME_RESOLUTION_FAILED
    assert not browser_factory_calls
    assert result.resume_variant == "java_backend_nz"


def test_candidate_profile_load_failure_fails_closed_before_browser_opens() -> None:
    """A missing/disabled candidate_profile.local.yaml must fail the run via
    the normal CandidateProfileLoadError path -- and never open a browser --
    rather than the loader silently falling back to the synthetic example
    profile.
    """
    from app.application.candidate_profile_loader import CandidateProfileLoadError

    def _raise_profile_load_error() -> None:
        raise CandidateProfileLoadError("Candidate profile local overlay not found: candidate_profile.local.yaml")

    browser_factory_calls: list[bool] = []

    def _browser_factory() -> _FakeSession:
        browser_factory_calls.append(True)
        return _FakeSession()

    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_raise_profile_load_error,
        adapter=_FakeAdapter(),
        browser_factory=_browser_factory,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)

    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.PROFILE_LOAD_FAILED
    assert not browser_factory_calls


def test_default_no_injection_resume_fails_closed_before_browser_opens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, default_resume_profiles: ResumeProfiles
) -> None:
    """The no-injection path (no `resume_profiles=` passed to
    `AutofillService`) must load the normal configured profiles and fail
    closed exactly like the explicit-injection path above when the selected
    variant's PDF is missing/invalid -- it must never silently fall back to
    the legacy candidate-profile `default_resume`. The legacy `default_resume`
    here is deliberately a real, structurally valid synthetic PDF (not a
    fake `.txt` file): if the code ever regressed to using that legacy
    fallback, `upload_resume` would succeed and this run would reach
    READY_FOR_REVIEW with the browser opened, so this test would then
    actually fail -- a fake/invalid legacy file would make this test pass
    for the wrong reason regardless of whether the fallback was used.
    """
    from app.resume_profiles import ResumeProfile, ResumeProfiles
    from tests.pdf_fixtures import write_minimal_valid_pdf

    legacy_default = write_minimal_valid_pdf(tmp_path / "legacy_default_resume.pdf")

    def _profile_with_valid_legacy_default() -> CandidateProfile:
        profile = _profile()
        return profile.model_copy(
            update={
                "application_files": profile.application_files.model_copy(
                    update={"default_resume": str(legacy_default)}
                )
            }
        )

    broken_profiles = ResumeProfiles(
        (ResumeProfile("java_backend", "desc", tmp_path / "missing.pdf"),)
    )
    monkeypatch.setattr("app.application.autofill.service.load_resume_profiles", lambda: broken_profiles)

    browser_factory_calls: list[bool] = []

    def _browser_factory() -> _FakeSession:
        browser_factory_calls.append(True)
        return _FakeSession()

    service = AutofillService(
        resolver=_FakeResolver(),
        profile_loader=_profile_with_valid_legacy_default,
        adapter=_FakeAdapter(),
        browser_factory=_browser_factory,
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:greenhouse:agoda", "1", keep_open=False)

    assert result.status is AutofillStatus.FAILED
    assert result.failure_reason is AutofillFailureReason.RESUME_RESOLUTION_FAILED
    assert not browser_factory_calls
    assert result.resume_variant == "java_backend"


@pytest.mark.parametrize(
    ("title", "location", "expected_variant"),
    [
        ("Backend Engineer", "Berlin, Germany", "java_backend"),
        ("Backend Engineer building LLM integrations", "Berlin, Germany", "ai_backend"),
        ("Backend Engineer", "Auckland, New Zealand", "java_backend_nz"),
        ("Backend Engineer building LLM integrations", "Auckland, New Zealand", "ai_backend_nz"),
    ],
)
def test_four_resume_variant_combinations_reach_upload_path(
    title: str, location: str, expected_variant: str, default_resume_profiles: ResumeProfiles
) -> None:
    """Every one of the four AI x New Zealand combinations must reach
    `upload_resume` with exactly that variant's configured PDF path -- never
    a different variant's file and never the legacy candidate-profile
    default.
    """

    class _VariantResolver:
        def resolve(self, source: str, external_id: str) -> ResolvedVacancy:
            return ResolvedVacancy(
                source=source,
                external_id=external_id,
                title=title,
                company="Example",
                url="https://job-boards.greenhouse.io/agoda/jobs/1",
                application_url="https://job-boards.greenhouse.io/agoda/jobs/1",
                vacancy=NormalizedVacancy(
                    source=source,
                    external_id=external_id,
                    title=title,
                    company="Example",
                    location=location,
                    employment=None,
                    description=title,
                    url="https://job-boards.greenhouse.io/agoda/jobs/1",
                    published_at=None,
                ),
            )

    adapter = _KayakGenuineResumeAdapter()
    service = AutofillService(
        resolver=_VariantResolver(),
        profile_loader=_profile,
        adapter=adapter,
        browser_factory=lambda: _FakeSession(),
        wait_for_review=lambda: None,
    )
    result = service.run("target_company:ashby:kayak", "1", keep_open=False)

    assert result.status is AutofillStatus.READY_FOR_REVIEW
    assert len(adapter.upload_resume_calls) == 1
    uploaded_path, _field = adapter.upload_resume_calls[0]
    assert uploaded_path == default_resume_profiles.get(expected_variant).pdf.resolve()
    assert result.resume_variant == expected_variant
