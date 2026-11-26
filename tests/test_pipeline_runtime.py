import pytest

import app.cli as cli_module
from app.models import Decision, RecommendedCoverTemplate, RecommendedResume, VacancyEvaluation


def _vacancy(*, source: str, external_id: str, title: str, url: str) -> cli_module.NormalizedVacancy:
    return cli_module.NormalizedVacancy(
        source=source,
        external_id=external_id,
        title=title,
        company="ACME",
        location="Remote",
        employment=None,
        description=title,
        url=url,
        published_at=None,
    )


def _evaluation(decision: Decision = Decision.POTENTIAL_MATCH) -> VacancyEvaluation:
    return VacancyEvaluation(
        decision=decision,
        summary="summary",
        matched_points=["python"],
        gaps=[],
        nuances=[],
        match_percentage=80.0,
        matched_score=0.0,
        total_possible_score=0.0,
        explicit_skill_count=1,
        evidence_sufficient=True,
        recommended_resume=RecommendedResume.JAVA,
        recommended_cover_template=RecommendedCoverTemplate.GENERIC,
    )


def test_pipeline_merges_multiple_collectors_with_dedupe() -> None:
    collectors = [
        cli_module.RuntimeCollector(
            name="linkedin-email",
            collect_fn=lambda: [_vacancy(source="linkedin-email", external_id="1", title="Role", url="https://jobs.example.com/1?utm=123")],
        ),
        cli_module.RuntimeCollector(
            name="greenhouse",
            collect_fn=lambda: [_vacancy(source="greenhouse", external_id="2", title="Role", url="https://jobs.example.com/1")],
        ),
    ]
    result = cli_module._collect_pipeline_items(collectors=collectors, safe_error_formatter=lambda source, exc: f"{source}:{exc}")
    assert result.extracted("linkedin-email") == 1
    assert result.extracted("greenhouse") == 1
    assert result.merged_unique() == 2
    assert sum(1 for item in result.items if item.duplicate) == 0


@pytest.mark.parametrize("description,location,eligible", [
    ("Java backend. Must be based in the US.", "Remote - United States", False),
    ("Java backend. Remote worldwide.", "Remote", True),
    ("Java backend.", "Auckland, New Zealand", True),
])
def test_seen_matching_snapshot_replays_delivery_policy_without_llm_or_resend(
    monkeypatch, description, location, eligible,
):
    import json
    from dataclasses import replace
    from app.company_watch.analysis_cache import vacancy_description_hash
    from app.company_watch.domain_policy import DomainPolicy
    v = replace(_vacancy(source="linkedin-email", external_id="replay", title="Senior Java Backend Engineer",
        url="https://example.org/replay"), description=description, location=location)
    snapshot = {"evaluation_json": _evaluation(Decision.STRONG_MATCH).model_dump_json(),
        "vacancy_json": json.dumps({"description_hash": vacancy_description_hash(v)})}
    class NoLLM:
        def analyze(self, *args, **kwargs):
            pytest.fail("A matching seen snapshot must not call the LLM")
    class Seen:
        def is_seen(self, *args):
            return True
        def was_sent(self, *args):
            return True
    class NoSend:
        def send_vacancy_card(self, card):
            pytest.fail("Already delivered identities must not be resent after policy refresh")
    pipeline = cli_module._collect_pipeline_items(
        collectors=[cli_module.RuntimeCollector("linkedin-email", lambda: [v])], safe_error_formatter=lambda *a: "error")
    cli_module._analyze_pipeline_items(analyzer=NoLLM(), seen_jobs=Seen(), pipeline=pipeline,
        limit=1, skip_seen=True, mark_seen=False, domain_policy=DomainPolicy(),
        analysis_lookup=lambda *a: snapshot)
    assert pipeline.items[0].telegram_eligible == eligible
    assert pipeline.items[0].cached_evaluation is not None
    monkeypatch.setattr(cli_module, "_upsert_history_item", lambda *a: None)
    cli_module._deliver_pipeline_items(pipeline=pipeline, deliveries=Seen(), telegram_client=NoSend(), chat_id="test")
    assert pipeline.sent() == 0


def test_seen_snapshot_with_unknown_hash_is_not_bulk_reanalyzed():
    from app.company_watch.domain_policy import DomainPolicy
    v = _vacancy(source="linkedin-email", external_id="old", title="Senior Java Engineer", url="https://example.org/old")
    class NoLLM:
        def analyze(self, *a, **k):
            pytest.fail("No bulk reanalysis of legacy seen entries")
    class Seen:
        def is_seen(self, *a):
            return True
    pipeline = cli_module._collect_pipeline_items(
        collectors=[cli_module.RuntimeCollector("linkedin-email", lambda: [v])], safe_error_formatter=lambda *a: "error")
    cli_module._analyze_pipeline_items(analyzer=NoLLM(), seen_jobs=Seen(), pipeline=pipeline,
        limit=1, skip_seen=True, mark_seen=False, domain_policy=DomainPolicy(),
        analysis_lookup=lambda *a: {"evaluation_json": _evaluation().model_dump_json(), "vacancy_json": "{}"})
    assert pipeline.items[0].preanalysis_outcome == "already_seen"
    assert pipeline.items[0].analysis_result is None


def test_domain_exclusion_in_regular_email_pipeline_does_not_mark_seen():
    from app.company_watch.domain_policy import DomainPolicy
    from dataclasses import replace

    vacancy = _vacancy(source="linkedin-email", external_id="domain", title="Senior Java Engineer",
                       url="https://jobs.example.com/domain")
    vacancy = replace(vacancy, company="Coinbase")
    pipeline = cli_module._collect_pipeline_items(
        collectors=[cli_module.RuntimeCollector(name="linkedin-email", collect_fn=lambda: [vacancy])],
        safe_error_formatter=lambda source, exc: "error",
    )
    class NoAnalysis:
        def analyze(self, *args, **kwargs):
            raise AssertionError("Excluded domain must not consume LLM quota")
    class Seen:
        def is_seen(self, *args):
            return False
        def mark_seen(self, *args):
            raise AssertionError("Policy exclusions must remain reconsiderable")
    cli_module._analyze_pipeline_items(
        analyzer=NoAnalysis(), seen_jobs=Seen(), pipeline=pipeline, limit=20, skip_seen=True, mark_seen=True,
        domain_policy=DomainPolicy(excluded_domains=["crypto_exchange"],
                                   employer_domains={"Coinbase": ["crypto_exchange"]}),
    )
    assert pipeline.items[0].title_filtered
    assert pipeline.items[0].prefilter_reason == "excluded employer/project domain: crypto_exchange"
    assert pipeline.items[0].analysis_result is None
    assert pipeline.eligible() == 0


def test_regular_batch_orders_supported_routes_and_keeps_unknowns(monkeypatch):
    from dataclasses import replace
    from app.company_watch.domain_policy import DomainPolicy

    unknown = _vacancy(source="linkedin-email", external_id="unknown", title="Senior Java Engineer",
                       url="https://jobs.example.com/unknown")
    supported = replace(unknown, external_id="supported", description="Remote worldwide.",
                        url="https://jobs.example.com/supported")
    pipeline = cli_module._collect_pipeline_items(
        collectors=[cli_module.RuntimeCollector(name="linkedin-email", collect_fn=lambda: [unknown, supported])],
        safe_error_formatter=lambda *args: "error",
    )
    monkeypatch.setattr(cli_module, "_priority_companies", lambda: {})
    calls = []
    class Analyzer:
        def analyze(self, text, **kwargs):
            calls.append(text)
            return _evaluation(Decision.STRONG_MATCH)
    class Storage:
        def is_seen(self, *args):
            return False
        def was_sent(self, *args):
            return False
        def save_sent(self, **kwargs):
            pass
        def mark_history_status(self, **kwargs):
            pass
    storage = Storage()
    cli_module._analyze_pipeline_items(
        analyzer=Analyzer(), seen_jobs=storage, pipeline=pipeline, limit=20,
        skip_seen=True, mark_seen=False, domain_policy=DomainPolicy(),
    )
    assert len(calls) == 2
    assert "Remote worldwide" in calls[0]
    assert "Remote worldwide" not in calls[1]
    assert pipeline.eligible() == 2
    cards = []
    class Client:
        def send_vacancy_card(self, card):
            cards.append(card)
            return type("R", (), {"message_id": len(cards)})()
    monkeypatch.setattr(cli_module, "_upsert_history_item", lambda *args, **kwargs: None)
    polls = []
    cli_module._deliver_pipeline_items(pipeline=pipeline, deliveries=storage, telegram_client=Client(),
                                       chat_id="synthetic", poll_every_n_sent=1,
                                       poll_callbacks=lambda: polls.append(True))
    assert [c.external_id for c in cards] == ["supported", "unknown"]
    assert cards[1].employment_route == "Manual confirmation required"
    assert len(polls) == 2


def test_pipeline_reporting_is_derived_from_items() -> None:
    pipeline = cli_module.PipelineResult(
        items=[
            cli_module.PipelineItem(
                source="linkedin-email",
                vacancy=_vacancy(source="linkedin-email", external_id="1", title="Seen", url="https://jobs.example.com/1"),
                preanalysis_outcome="already_seen",
                already_seen=True,
            ),
            cli_module.PipelineItem(
                source="linkedin-email",
                vacancy=_vacancy(source="linkedin-email", external_id="2", title="Strong", url="https://jobs.example.com/2"),
                preanalysis_outcome="new",
                analysis_result=_evaluation(Decision.STRONG_MATCH),
                telegram_eligible=True,
                telegram_delivered=True,
            ),
        ]
    )
    assert pipeline.unique("linkedin-email") == 2
    assert pipeline.already_seen("linkedin-email") == 1
    assert pipeline.analyzed("linkedin-email") == 1
    assert pipeline.strong_total() == 1
    assert pipeline.eligible() == 1
    assert pipeline.sent() == 1


def test_pipeline_accounting_validation_balances() -> None:
    pipeline = cli_module.PipelineResult(
        items=[
            cli_module.PipelineItem(
                source="linkedin-email",
                vacancy=_vacancy(source="linkedin-email", external_id="1", title="Seen", url="https://jobs.example.com/1"),
                preanalysis_outcome="already_seen",
                already_seen=True,
            ),
            cli_module.PipelineItem(
                source="linkedin-email",
                vacancy=_vacancy(source="linkedin-email", external_id="2", title="Filtered", url="https://jobs.example.com/2"),
                preanalysis_outcome="prefiltered",
                title_filtered=True,
            ),
            cli_module.PipelineItem(
                source="linkedin-email",
                vacancy=_vacancy(source="linkedin-email", external_id="3", title="Analyzed", url="https://jobs.example.com/3"),
                preanalysis_outcome="new",
                analysis_result=_evaluation(Decision.POTENTIAL_MATCH),
            ),
        ]
    )
    pipeline.validate_accounting()

    broken = cli_module.PipelineResult(
        items=[
            cli_module.PipelineItem(
                source="linkedin-email",
                vacancy=_vacancy(source="linkedin-email", external_id="4", title="Broken", url="https://jobs.example.com/4"),
            )
        ]
    )
    with pytest.raises(AssertionError):
        broken.validate_accounting()


def test_pipeline_accepts_new_collector_without_code_changes(monkeypatch) -> None:
    pipeline = cli_module._collect_pipeline_items(
        collectors=[
            cli_module.RuntimeCollector(
                name="rss-feed",
                collect_fn=lambda: [_vacancy(source="rss-feed", external_id="1", title="RSS Role", url="https://rss.example.com/1")],
            )
        ],
        safe_error_formatter=lambda source, exc: f"{source}:{exc}",
    )

    monkeypatch.setattr(
        cli_module,
        "evaluate_title",
        lambda title: type(
            "Gate",
            (),
            {
                "accepted": True,
                "reason": "allowed",
                "normalized_title": title.lower(),
                "positive_rules": [],
                "negative_rules": [],
                "decision": "PASS",
            },
        )(),
    )
    analyzer = type("A", (), {"analyze": lambda self, *args, **kwargs: _evaluation(Decision.POTENTIAL_MATCH)})()
    seen_jobs = type("S", (), {"is_seen": lambda self, source, external_id: False, "mark_seen": lambda self, source, external_id: None})()

    cli_module._analyze_pipeline_items(
        analyzer=analyzer,
        seen_jobs=seen_jobs,
        pipeline=pipeline,
        limit=20,
        skip_seen=True,
        mark_seen=True,
    )
    assert pipeline.sources() == ["rss-feed"]
    assert pipeline.analyzed("rss-feed") == 1


def test_identical_external_ids_across_sources_do_not_collide() -> None:
    items = cli_module._collect_pipeline_items(
        collectors=[
            cli_module.RuntimeCollector(
                name="linkedin-email",
                collect_fn=lambda: [_vacancy(source="linkedin-email", external_id="123", title="A", url="https://a.example.com")],
            ),
            cli_module.RuntimeCollector(
                name="greenhouse",
                collect_fn=lambda: [_vacancy(source="greenhouse", external_id="123", title="B", url="https://b.example.com")],
            ),
        ],
        safe_error_formatter=lambda source, exc: f"{source}:{exc}",
    )
    assert items.merged_unique() == 2
    identities = [item.identity for item in items.items if item.vacancy is not None]
    assert "linkedin-email:123" in identities
    assert "greenhouse:123" in identities


def test_url_identity_used_when_external_id_missing() -> None:
    vacancy = _vacancy(source="linkedin-email", external_id="", title="Role", url="https://jobs.example.com/123?utm=1")
    identity = cli_module.vacancy_identity(vacancy)
    assert identity == "url:https://jobs.example.com/123"
    storage_key = cli_module._identity_storage_key(identity=identity, vacancy=vacancy)
    assert storage_key == ("url", "https://jobs.example.com/123")


def test_malformed_vacancies_are_visible_not_silently_dropped(monkeypatch) -> None:
    malformed = cli_module.NormalizedVacancy(
        source="linkedin-email",
        external_id="",
        title="",
        company=None,
        location=None,
        employment=None,
        description="",
        url="not-a-url",
        published_at=None,
    )
    pipeline = cli_module._collect_pipeline_items(
        collectors=[cli_module.RuntimeCollector(name="linkedin-email", collect_fn=lambda: [malformed])],
        safe_error_formatter=lambda source, exc: f"{source}:{exc}",
    )
    monkeypatch.setattr(
        cli_module,
        "evaluate_title",
        lambda title: type(
            "Gate",
            (),
            {
                "accepted": True,
                "reason": "allowed",
                "normalized_title": title.lower(),
                "positive_rules": [],
                "negative_rules": [],
                "decision": "PASS",
            },
        )(),
    )
    analyzer = type("A", (), {"analyze": lambda self, *args, **kwargs: _evaluation()})()
    seen_jobs = type("S", (), {"is_seen": lambda self, source, external_id: False, "mark_seen": lambda self, source, external_id: None})()
    cli_module._analyze_pipeline_items(
        analyzer=analyzer,
        seen_jobs=seen_jobs,
        pipeline=pipeline,
        limit=20,
        skip_seen=True,
        mark_seen=True,
    )
    assert pipeline.unique("linkedin-email") == 1
    assert pipeline.invalid_identity("linkedin-email") == 1
    assert pipeline.new("linkedin-email") == 0


def test_identity_drives_dedupe_and_seen_lookup(monkeypatch) -> None:
    vacancy = _vacancy(source="linkedin-email", external_id="", title="Role", url="https://jobs.example.com/777")
    pipeline = cli_module._collect_pipeline_items(
        collectors=[cli_module.RuntimeCollector(name="linkedin-email", collect_fn=lambda: [vacancy])],
        safe_error_formatter=lambda source, exc: f"{source}:{exc}",
    )
    monkeypatch.setattr(
        cli_module,
        "evaluate_title",
        lambda title: type(
            "Gate",
            (),
            {
                "accepted": True,
                "reason": "allowed",
                "normalized_title": title.lower(),
                "positive_rules": [],
                "negative_rules": [],
                "decision": "PASS",
            },
        )(),
    )
    calls: list[tuple[str, str]] = []

    class Seen:
        def is_seen(self, source, external_id):
            calls.append((source, external_id))
            return True

        def mark_seen(self, source, external_id):
            calls.append((source, external_id))

    analyzer = type("A", (), {"analyze": lambda self, *args, **kwargs: _evaluation()})()
    cli_module._analyze_pipeline_items(
        analyzer=analyzer,
        seen_jobs=Seen(),
        pipeline=pipeline,
        limit=20,
        skip_seen=True,
        mark_seen=True,
    )
    assert calls == [("url", "https://jobs.example.com/777")]
    assert pipeline.already_seen("linkedin-email") == 1


def test_telegram_eligibility_uses_min_match_without_dropping_analysis(monkeypatch) -> None:
    assert cli_module._meets_telegram_min_match("STRONG_MATCH", "STRONG") is True
    assert cli_module._meets_telegram_min_match("POTENTIAL_MATCH", "STRONG") is False
    assert cli_module._meets_telegram_min_match("IGNORE", "STRONG") is False
    assert cli_module._meets_telegram_min_match("POTENTIAL_MATCH", "POTENTIAL") is True
    assert cli_module._meets_telegram_min_match("STRONG_MATCH", "POTENTIAL") is True

    pipeline = cli_module._collect_pipeline_items(
        collectors=[
            cli_module.RuntimeCollector(
                name="linkedin-email",
                collect_fn=lambda: [
                    _vacancy(source="linkedin-email", external_id="p", title="Potential Java", url="https://jobs.example.com/p"),
                    _vacancy(source="linkedin-email", external_id="s", title="Strong Java", url="https://jobs.example.com/s"),
                ],
            )
        ],
        safe_error_formatter=lambda source, exc: f"{source}:{exc}",
    )
    monkeypatch.setattr(
        cli_module,
        "evaluate_title",
        lambda title: type(
            "Gate",
            (),
            {
                "accepted": True,
                "reason": "allowed",
                "normalized_title": title.lower(),
                "positive_rules": ["java"],
                "negative_rules": [],
                "decision": "PASS",
            },
        )(),
    )

    class Analyzer:
        def analyze(self, analysis_text, **kwargs):
            _ = kwargs
            if "Potential Java" in analysis_text:
                return _evaluation(Decision.POTENTIAL_MATCH)
            return _evaluation(Decision.STRONG_MATCH)

    seen_jobs = type(
        "S",
        (),
        {"is_seen": lambda self, source, external_id: False, "mark_seen": lambda self, source, external_id: None},
    )()
    cli_module._analyze_pipeline_items(
        analyzer=Analyzer(),
        seen_jobs=seen_jobs,
        pipeline=pipeline,
        limit=20,
        skip_seen=True,
        mark_seen=True,
        telegram_min_match="STRONG",
    )
    by_id = {item.vacancy.external_id: item for item in pipeline.items if item.vacancy is not None}
    assert by_id["p"].analysis_result.decision == Decision.POTENTIAL_MATCH
    assert by_id["p"].telegram_eligible is False
    assert by_id["s"].analysis_result.decision == Decision.STRONG_MATCH
    assert by_id["s"].telegram_eligible is True
    assert pipeline.potential_total() == 1
    assert pipeline.strong_total() == 1
    assert pipeline.eligible() == 1

    history: list[str] = []
    sent: list[str] = []

    class Storage:
        def upsert_application_history(self, **kwargs):
            history.append(kwargs["external_id"])

        def save_prepare_cache(self, **kwargs):
            _ = kwargs

        def was_sent(self, source, external_id, chat_id):
            _ = source, external_id, chat_id
            return False

        def save_sent(self, **kwargs):
            sent.append(kwargs["external_id"])

        def mark_history_status(self, **kwargs):
            _ = kwargs

    monkeypatch.setattr(cli_module, "TelegramDeliveryStorage", lambda: Storage())
    client = type(
        "T",
        (),
        {"send_vacancy_card": lambda self, card: type("R", (), {"message_id": 1})()},
    )()
    cli_module._deliver_pipeline_items(
        pipeline=pipeline,
        deliveries=Storage(),
        telegram_client=client,
        chat_id="123",
    )
    assert history == ["p", "s"]
    assert sent == ["s"]
