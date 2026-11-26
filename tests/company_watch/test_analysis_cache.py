from pathlib import Path

from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.analysis_cache import (
    TargetCompanyAnalysisCache,
    vacancy_description_hash,
)
from app.company_watch.application_recommendation import ApplicationRecommendation
from app.company_watch.feasibility import ApplicationFeasibility
from app.company_watch.seniority import SeniorityClassification
from app.models import (
    Decision,
    RecommendedCoverTemplate,
    RecommendedResume,
    VacancyEvaluation,
)


def test_analysis_cache_module_is_importable() -> None:
    import app.company_watch.analysis_cache as analysis_cache

    assert analysis_cache.DEFAULT_TARGET_COMPANY_ANALYSIS_CACHE_PATH.name == (
        "target_company_analysis_cache.json"
    )
    assert analysis_cache.TargetCompanyAnalysisCache is TargetCompanyAnalysisCache


def test_changed_policy_is_persistable_for_identity_lookup_and_unchanged_hit_is_readonly(tmp_path):
    import json
    cache = TargetCompanyAnalysisCache(tmp_path / "cache.json")
    seniority = SeniorityClassification(label="SENIOR", reasons=[])
    cache.put(_vacancy(), evaluation=_evaluation(), feasibility=_feasibility(),
              recommendation=ApplicationRecommendation("SKIP", ["old policy"]), seniority=seniority)
    cache.save()
    assert cache.refresh_policy(_vacancy(), feasibility=_feasibility(),
        recommendation=ApplicationRecommendation("CHECK_MANUALLY", ["country status unknown"]), seniority=seniority)
    cache.save()
    loaded = TargetCompanyAnalysisCache(cache.path)
    loaded.load()
    record = loaded.get_by_identity(_vacancy().source, _vacancy().external_id)
    assert record.recommendation.label == "CHECK_MANUALLY"
    assert record.evaluation == _evaluation()
    observed = json.loads(cache.path.read_text())["entries"][0]["recommendation_observations"]
    assert observed[-1]["from"] == "SKIP" and observed[-1]["to"] == "CHECK_MANUALLY"
    assert "observed_at" in observed[-1]
    before = cache.path.read_bytes()
    assert not loaded.refresh_policy(_vacancy(), feasibility=record.feasibility,
                                    recommendation=record.recommendation, seniority=record.seniority)
    assert cache.path.read_bytes() == before


def test_delivery_retention_change_is_observed_without_relabeling_or_destroying_technical_cache(tmp_path):
    import json
    cache = TargetCompanyAnalysisCache(tmp_path / "cache.json")
    seniority = SeniorityClassification(label="SENIOR", reasons=[])
    recommendation = ApplicationRecommendation("CHECK_MANUALLY", ["personal eligibility unknown"])
    cache.put(_vacancy(), evaluation=_evaluation(), feasibility=_feasibility(),
        recommendation=recommendation, seniority=seniority, delivery_selection={"disposition": "ROUTINE"})
    assert cache.refresh_policy(_vacancy(), feasibility=_feasibility(), recommendation=recommendation,
        seniority=seniority, delivery_selection={"disposition": "RETAIN"})
    cache.save()
    cache.load()
    record = cache.get_by_identity(_vacancy().source, _vacancy().external_id)
    assert record.recommendation == recommendation
    assert record.evaluation == _evaluation()
    assert record.delivery_selection == {"disposition": "RETAIN"}
    observation = json.loads(cache.path.read_text())["entries"][0]["recommendation_observations"][-1]
    assert observation["from"] == observation["to"] == "CHECK_MANUALLY"
    assert observation["previous_delivery_disposition"] == "ROUTINE"
    assert observation["delivery_disposition"] == "RETAIN"


def test_optional_remote_alternative_survives_cache_and_legacy_records(tmp_path):
    from dataclasses import replace
    import json

    cache = TargetCompanyAnalysisCache(tmp_path / "cache.json")
    cache.put(_vacancy(), evaluation=_evaluation(),
              feasibility=replace(_feasibility(), alternative_remote_route=True),
              recommendation=ApplicationRecommendation(label="CHECK_MANUALLY", reasons=["route unclear"]),
              seniority=SeniorityClassification(label="SENIOR", reasons=[]))
    cache.save()
    loaded = TargetCompanyAnalysisCache(cache.path)
    loaded.load()
    assert loaded.get(_vacancy()).feasibility.alternative_remote_route is True
    old = json.loads(cache.path.read_text())
    old["entries"][0].pop("alternative_remote_route")
    cache.path.write_text(json.dumps(old))
    loaded.load()
    assert loaded.get(_vacancy()).feasibility.alternative_remote_route is False
    assert loaded.get(_vacancy()).recommendation.label == "CHECK_MANUALLY"


def _vacancy(
    *,
    title: str = "Java Backend Engineer",
    description: str = "Java backend services",
) -> NormalizedVacancy:
    return NormalizedVacancy(
        source="target_company:greenhouse:adyen",
        external_id="101",
        title=title,
        company="Adyen",
        location="Amsterdam",
        employment="Full-time",
        description=description,
        url="https://job-boards.greenhouse.io/adyen/jobs/101",
        published_at="2026-09-05T10:00:00Z",
    )


def _evaluation() -> VacancyEvaluation:
    return VacancyEvaluation(
        decision=Decision.STRONG_MATCH,
        summary="Strong Java backend role",
        decision_reason="Java backend match",
        matched_points=["java", "backend"],
        match_percentage=86.0,
        recommended_resume=RecommendedResume.JAVA,
        recommended_cover_template=RecommendedCoverTemplate.GENERIC,
    )


def _feasibility() -> ApplicationFeasibility:
    return ApplicationFeasibility(
        label="UNCLEAR",
        visa_sponsorship="unknown",
        relocation_support="unknown",
        remote_type="unknown",
        work_authorization_requirement="unknown",
        language_requirements=[],
        location_restrictions=[],
        warnings=["visa/relocation not mentioned; check manually"],
    )


def test_description_hash_uses_description_when_present() -> None:
    first = vacancy_description_hash(_vacancy(description="Java backend services"))
    second = vacancy_description_hash(_vacancy(description="Java backend services"))
    changed = vacancy_description_hash(_vacancy(description="Java backend services and Kafka"))
    assert first == second
    assert first != changed


def test_description_hash_falls_back_to_title_location_url() -> None:
    base = _vacancy(description="")
    same = _vacancy(description="   ")
    different_title = _vacancy(description="", title="Staff Java Engineer")
    assert vacancy_description_hash(base) == vacancy_description_hash(same)
    assert vacancy_description_hash(base) != vacancy_description_hash(different_title)


def test_cache_roundtrip_restores_analysis(tmp_path: Path) -> None:
    cache_file = tmp_path / "missing-dir" / "cache.json"
    cache = TargetCompanyAnalysisCache(cache_file)
    vacancy = _vacancy()
    cache.put(
        vacancy,
        evaluation=_evaluation(),
        feasibility=_feasibility(),
        recommendation=ApplicationRecommendation(
            label="CHECK_MANUALLY",
            reasons=["sponsorship/relocation/location is unclear"],
        ),
        seniority=SeniorityClassification(label="UNKNOWN", reasons=["title has no explicit seniority"]),
    )
    cache.save()

    loaded = TargetCompanyAnalysisCache(cache_file)
    loaded.load()
    record = loaded.get(vacancy)

    assert cache_file.is_file()
    assert record is not None
    assert record.evaluation.decision == Decision.STRONG_MATCH
    assert record.evaluation.match_percentage == 86.0
    assert record.feasibility.label == "UNCLEAR"
    assert record.recommendation.label == "CHECK_MANUALLY"
    assert record.seniority.label == "UNKNOWN"
    assert loaded.get(_vacancy(description="changed")) is None
    assert loaded.get_by_identity("target_company:greenhouse:adyen", "101") is not None
    assert loaded.get_by_identity("target_company:greenhouse:adyen", "101").recommendation.label == (
        "CHECK_MANUALLY"
    )
    assert loaded.get_by_identity("target_company:greenhouse:adyen", "999") is None
    assert loaded.get_by_identity("target_company:greenhouse:other", "101") is None


def test_identity_lookup_keeps_latest_analysis_across_description_change(tmp_path: Path) -> None:
    cache_file = tmp_path / "cache.json"
    cache = TargetCompanyAnalysisCache(cache_file)
    vacancy = _vacancy()
    cache.put(
        vacancy,
        evaluation=_evaluation(),
        feasibility=_feasibility(),
        recommendation=ApplicationRecommendation(label="CHECK_MANUALLY", reasons=["unclear"]),
        seniority=SeniorityClassification(label="UNKNOWN", reasons=[]),
    )
    cache.put(
        _vacancy(description="Java backend services and Kafka"),
        evaluation=_evaluation(),
        feasibility=_feasibility(),
        recommendation=ApplicationRecommendation(label="APPLY_NOW", reasons=["clear fit"]),
        seniority=SeniorityClassification(label="SENIOR", reasons=["title has senior"]),
    )
    cache.save()

    loaded = TargetCompanyAnalysisCache(cache_file)
    loaded.load()
    record = loaded.get_by_identity("target_company:greenhouse:adyen", "101")
    assert record is not None
    assert record.recommendation.label == "APPLY_NOW"
    assert loaded.get(vacancy) is None
