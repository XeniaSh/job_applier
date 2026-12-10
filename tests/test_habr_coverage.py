"""Habr coverage: applied AI and generic-title admission, bounded POTENTIAL review, diagnostics.

All vacancies, companies and texts are synthetic.
"""
from dataclasses import replace
from datetime import datetime, timezone
from html import escape
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.collectors.habr_details import HabrDetail
from app.collectors.habr_discovery import (
    POTENTIAL_ACTIVATION_KEY, POTENTIAL_QUOTA_KEY, POTENTIAL_REVIEW_ROUTE, HabrDiscovery, HabrDiscoveryConfig,
)
from app.collectors.habr_rss import FeedDiagnostic, HabrRecord, HabrRSSResult, evaluate_record, parse_feed
from app.collectors.title_filter import evaluate_title
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.candidate_constraints import CandidateConstraints
from app.company_watch.domain_policy import DomainPolicy
from app.company_watch.manual_review import ManualReviewQuota
from app.models import VacancyEvaluation
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.formatter import format_telegram_card_html

NOW = datetime(2026, 11, 26, tzinfo=timezone.utc)


# --- prefilter -----------------------------------------------------------------------------------

def rss_item(title, tags="#senior, #Python, #LLM", job_id="1000000001"):
    description = (f"Компания «Synthetic Example» ищет хорошего специалиста на вакансию «{title}». "
                   f"Полный рабочий день. Можно удалённо. Требуемые навыки: {tags}.")
    return (f"<item><title>{escape('Требуется «' + title + '»')}</title><description>{escape(description)}</description>"
            f"<author>Synthetic Example</author><pubDate>Wed, 25 Nov 2026 12:00:00 +0300</pubDate>"
            f"<link>https://career.habr.com/vacancies/{job_id}</link><guid>{job_id}</guid></item>")


def row(title, tags="#senior, #Python, #LLM"):
    xml = ("<?xml version='1.0' encoding='UTF-8'?><rss><channel>" + rss_item(title, tags) + "</channel></rss>").encode()
    return evaluate_record(parse_feed(xml)[0][0], policy=DomainPolicy(), now=NOW, max_age_days=30)


@pytest.mark.parametrize("title", [
    "AI Engineer", "Senior LLM Engineer", "AI Automation Engineer", "AI Integration Engineer",
    "AI Application Engineer", "AI Agent Engineer", "Python Developer — LLM / AI services", "AI Developer",
    "ИИ-разработчик", "Разработчик AI-сервисов", "Senior AI Engineer (Python / LLM / AI Agents)",
    "AI Engineer / Python Developer | LLM Agents & RAG", "Старший LLM-разработчик в сервис документов",
])
def test_applied_ai_titles_reach_analysis_without_java_or_backend(title):
    result = row(title)
    assert result["analysis_candidate"] and result["prefilter_track"] == "ai"
    assert not result["jvm_candidate"]  # the existing JVM admission is unchanged


def test_ai_role_with_learnable_rag_or_orchestration_gap_is_not_rejected_by_the_prefilter():
    result = row("AI Engineer", tags="#middle, #Python, #RAG, #LangGraph, #PostgreSQL")
    assert result["prefilter_track"] == "ai"


@pytest.mark.parametrize("title,tags,reason", [
    ("ML Engineer", "#senior, #Python, #PyTorch", "ml_research"),
    ("AI Researcher", "#senior, #Python, #LLM", "ml_research"),
    ("Senior Data Scientist (NLP, LLM)", "#senior, #Python", "ml_research"),
    ("Computer Vision Engineer (AI)", "#senior, #Python", "ml_research"),
    ("AI Engineer", "#senior, #PyTorch, #CUDA, #Computer Vision", "ml_research"),
    ("Разметчик данных для AI", "#middle", "ml_research"),
    ("Python-разработчик", "#senior, #Python, #Django", "incompatible_language"),
    ("Middle Backend-разработчик (Python/Django)", "#middle, #Python", "incompatible_language"),
    ("Senior LLM Engineer (.NET)", "#senior, #C#", "incompatible_language"),
    ("AQA Engineer (Python, AI)", "#senior, #Python", "qa"),
    ("Android Developer (AI features)", "#senior, #Kotlin", "frontend_mobile"),
    ("DevOps Engineer (AI platform)", "#senior", "infrastructure_security"),
    ("Бизнес-аналитик (AI-трансформация)", "#senior", "non_engineering"),
])
def test_incompatible_roles_stay_out(title, tags, reason):
    result = row(title, tags)
    assert not result["analysis_candidate"] and result["prefilter_reason"] == reason


@pytest.mark.parametrize("title,tags", [
    ("Software Engineer, Consumer Platform", "#middle, #Java, #Kotlin"),
    ("Software Developer", "#senior, #Kotlin"),
    ("Backend Developer", "#senior, #Java, #Spring"),
    ("Бэкенд-разработчик", "#senior, #Java"),
    ("Fullstack-разработчик", "#senior, #Java, #React"),  # full-stack is not rejected by the word alone
])
def test_generic_titles_need_and_accept_jvm_evidence(title, tags):
    assert row(title, tags)["prefilter_track"] == "generic_jvm"
    assert row(title, "#senior, #TypeScript")["prefilter_reason"] == "no_jvm_evidence"


def test_generic_titles_with_incompatible_language_or_frontend_stay_out():
    assert row("Fullstack-разработчик (PHP / Laravel + React)", "#senior, #Java")["prefilter_reason"] == "frontend_mobile"
    assert row("Software Engineer (Go)", "#senior, #Java")["prefilter_reason"] == "incompatible_language"
    assert row("Software Engineer", "#senior, #JavaScript")["prefilter_reason"] == "no_jvm_evidence"


def test_junior_and_lead_grades_and_existing_jvm_rules_are_unchanged():
    assert row("AI Engineer", "#junior, #Python")["prefilter_reason"] == "seniority"
    assert row("AI Engineer", "#lead, #Python")["prefilter_reason"] == "seniority"
    java = row("Senior Java Developer", "#senior, #Java")
    assert java["jvm_candidate"] and java["prefilter_track"] == "jvm"
    assert row("QA Automation Java", "#senior, #Java")["prefilter_reason"] == "qa"


def test_shared_title_filter_for_other_sources_is_unchanged():
    assert not evaluate_title("Senior AI Engineer (Python / LLM)").accepted
    assert not evaluate_title("Python Developer — LLM / AI services").accepted


# --- POTENTIAL review lane -----------------------------------------------------------------------

def constraints():
    return CandidateConstraints(known_languages=["english", "russian"], requires_visa_sponsorship=True,
        open_to_relocation=True, open_to_remote_worldwide=True, target_seniority=["MID", "SENIOR"],
        excluded_seniority=["JUNIOR", "INTERN", "LEAD_MANAGER"])


def vacancy(job_id="1000000001", title="AI Engineer", **updates):
    v = NormalizedVacancy("habr", job_id, title, "Synthetic Example", "Алматы (Казахстан)", "full time",
                          "Можно удалённо. Требуемые навыки: #senior, #Python, #LLM, #RAG.",
                          f"https://career.habr.com/vacancies/{job_id}", "2026-11-25T00:00:00+00:00",
                          content_completeness="PARTIAL")
    return replace(v, **updates)


def evaluation(decision="POTENTIAL_MATCH", **updates):
    values = dict(decision=decision, summary="synthetic partial fit", recommended_resume="java",
                  recommended_cover_template="generic", decision_reason="Synthetic: relevant role, some skills missing",
                  gaps=["rag", "langgraph"])
    values.update(updates)
    return VacancyEvaluation(**values)


class Analyzer:
    def __init__(self, result):
        self.result, self.calls = result, 0

    def analyze(self, text, **kwargs):
        self.calls += 1
        return self.result


class FakeDetails:
    def __init__(self, *args, **kwargs):
        self.requests = self.cache_hits = 0

    def fetch(self, url, *, allow_network=True):
        self.requests += 1
        return HabrDetail(text="Разработка LLM-сервисов: интеграции, промпты, структурированные ответы. " * 4,
                          completeness="FULL", status="text", checked_at=NOW.timestamp())


class Seen:
    def is_seen(self, *args):
        return True

    def mark_seen(self, *args):
        pytest.fail("Habr never marks seen")


class Clock:
    def __init__(self):
        self.now = NOW.timestamp()

    def __call__(self):
        return self.now


def service(tmp_path, storage, *, items, clock, limit=2, eligible="STRONG", logs=None, **config):
    def rss_fetch(_):
        return HabrRSSResult([HabrRecord(v, None, "Можно удалённо", ("senior",)) for v in items],
                             [FeedDiagnostic(0, pages=1, raw=len(items), stop="empty", status=200)])
    quota = ManualReviewQuota(storage, limit=limit, state_key=POTENTIAL_QUOTA_KEY, timezone_name="UTC", clock=clock)
    return HabrDiscovery(
        HabrDiscoveryConfig(state_dir=tmp_path / "habr", potential_review_daily_limit=limit, **config),
        was_sent=lambda v: storage.get_message_ref(source="habr", external_id=v.external_id, chat_id="test") is not None,
        clock=clock, rss_fetch=rss_fetch, detail_factory=FakeDetails, constraints=constraints(), review_quota=quota,
        eligible_decision=lambda decision: cli._meets_telegram_min_match(decision, eligible),
        log=(logs.append if logs is not None else (lambda _: None)))


def cycle(adapter, analyzer, storage, monkeypatch, *, send=None, min_match="STRONG"):
    monkeypatch.setattr(cli, "_upsert_history_item", lambda *a, **k: None)
    result = cli._collect_pipeline_items(
        collectors=[cli.RuntimeCollector("habr", adapter.collect, habr_discovery=adapter)],
        safe_error_formatter=lambda source, exc: cli._format_collector_error(source=source, exc=exc, imap_host="", secrets=[]))
    cli._analyze_pipeline_items(analyzer=analyzer, seen_jobs=Seen(), pipeline=result, limit=20, skip_seen=True,
                               mark_seen=True, domain_policy=DomainPolicy(), telegram_min_match=min_match)
    cards = []
    client = SimpleNamespace(send_vacancy_card=send or (lambda card: cards.append(card) or SimpleNamespace(message_id=len(cards))))
    cli._deliver_pipeline_items(pipeline=result, deliveries=storage, telegram_client=client, chat_id="test")
    return result, cards


@pytest.fixture
def storage(tmp_path):
    return TelegramDeliveryStorage(db_path=tmp_path / "jobs.db")


def test_potential_is_delivered_as_clearly_labelled_manual_review_with_actual_gaps(tmp_path, storage, monkeypatch):
    clock = Clock()
    adapter = service(tmp_path, storage, items=[vacancy()], clock=clock)
    result, cards = cycle(adapter, Analyzer(evaluation()), storage, monkeypatch)
    assert len(cards) == 1
    card = cards[0]
    assert card.decision == "POTENTIAL_MATCH" and card.employment_route == POTENTIAL_REVIEW_ROUTE
    html = format_telegram_card_html(card)
    assert "POTENTIAL" in html and "rag" in html and "langgraph" in html
    assert "юридическое лицо" in html  # existing Habr eligibility notices stay visible
    assert storage.get_message_ref(source="habr", external_id="1000000001", chat_id="test") is not None
    assert ManualReviewQuota(storage, limit=2, state_key=POTENTIAL_QUOTA_KEY, timezone_name="UTC",
                             clock=clock).used() == ["habr:1000000001"]
    line = cli._habr_outcome_line(result)
    assert "review_selected=1" in line and "delivered_review=1" in line and "newly_analyzed=1" in line


def test_strong_delivery_is_unchanged_and_uses_no_review_slot(tmp_path, storage, monkeypatch):
    clock = Clock()
    adapter = service(tmp_path, storage, items=[vacancy(title="Senior Java Backend Developer")], clock=clock)
    _, cards = cycle(adapter, Analyzer(evaluation("STRONG_MATCH")), storage, monkeypatch)
    assert cards[0].employment_route == "CHECK_MANUALLY" and cards[0].decision == "STRONG_MATCH"
    assert storage.get_state(POTENTIAL_QUOTA_KEY) is None


def test_limit_defers_extra_potentials_and_cached_results_are_reused_without_llm(tmp_path, storage, monkeypatch):
    clock = Clock()
    items = [vacancy(str(1000000001 + i)) for i in range(3)]
    adapter = service(tmp_path, storage, items=items, clock=clock, limit=1, initial_backlog_limit=5)
    analyzer = Analyzer(evaluation())
    result, cards = cycle(adapter, analyzer, storage, monkeypatch)
    assert len(cards) == 1 and analyzer.calls == 3
    assert "deferred_by_limit=2" in cli._habr_outcome_line(result)
    clock.now += 3601  # next poll, same day: still no slot, no new LLM call
    _, cards = cycle(adapter, Analyzer(None), storage, monkeypatch)
    assert not cards
    clock.now += 86400  # next local day: one more cached POTENTIAL, still without an LLM call
    no_llm = Analyzer(None)
    no_llm.analyze = lambda *a, **k: pytest.fail("cached POTENTIAL must not be re-analysed")
    _, cards = cycle(adapter, no_llm, storage, monkeypatch)
    assert len(cards) == 1 and cards[0].employment_route == POTENTIAL_REVIEW_ROUTE


def test_no_duplicate_after_potential_becomes_strong(tmp_path, storage, monkeypatch):
    clock = Clock()
    items = [vacancy()]
    adapter = service(tmp_path, storage, items=items, clock=clock)
    _, cards = cycle(adapter, Analyzer(evaluation()), storage, monkeypatch)
    assert len(cards) == 1
    items[0] = replace(items[0], description=items[0].description + " Updated posting.")  # new analysis key
    clock.now += 3601
    analyzer = Analyzer(evaluation("STRONG_MATCH"))
    _, cards = cycle(adapter, analyzer, storage, monkeypatch)
    assert not cards and analyzer.calls == 0  # already delivered: not even re-analysed


def test_historical_potential_from_before_activation_is_never_sent(tmp_path, storage, monkeypatch):
    clock = Clock()
    disabled = service(tmp_path, storage, items=[vacancy()], clock=clock, limit=0)
    _, cards = cycle(disabled, Analyzer(evaluation()), storage, monkeypatch)
    assert not cards and POTENTIAL_ACTIVATION_KEY not in disabled.state
    clock.now += 3601
    enabled = service(tmp_path, storage, items=[vacancy()], clock=clock)
    logs = []
    enabled.log = logs.append
    _, cards = cycle(enabled, Analyzer(None), storage, monkeypatch)
    assert not cards
    assert any("cached_potential_hold=1" in line for line in logs)


def test_explicit_incompatible_restriction_blocks_the_review_lane(tmp_path, storage, monkeypatch):
    clock = Clock()
    restricted = vacancy(description="Relocation assistance. No remote work. No visa sponsorship. "
                                     "Must have the right to work in the UK. #senior #Python #LLM")
    adapter = service(tmp_path, storage, items=[restricted], clock=clock)
    _, cards = cycle(adapter, Analyzer(evaluation(remote_type="onsite")), storage, monkeypatch)
    assert not cards and storage.get_state(POTENTIAL_QUOTA_KEY) is None


def test_send_failure_releases_the_slot_and_retries_without_llm(tmp_path, storage, monkeypatch):
    clock = Clock()
    adapter = service(tmp_path, storage, items=[vacancy()], clock=clock, limit=1)
    def fail(card):
        raise ValueError("synthetic send failure")
    analyzer = Analyzer(evaluation())
    result, _ = cycle(adapter, analyzer, storage, monkeypatch, send=fail)
    quota = ManualReviewQuota(storage, limit=1, state_key=POTENTIAL_QUOTA_KEY, timezone_name="UTC", clock=clock)
    assert quota.used() == [] and "errors=1" in cli._habr_outcome_line(result)
    _, cards = cycle(adapter, analyzer, storage, monkeypatch)
    assert len(cards) == 1 and analyzer.calls == 1 and quota.used() == ["habr:1000000001"]


def test_lost_send_claim_releases_the_reserved_slot(tmp_path, storage, monkeypatch):
    clock = Clock()
    adapter = service(tmp_path, storage, items=[vacancy()], clock=clock, limit=1)
    assert storage.claim_send(source="habr", external_id="1000000001", chat_id="test")  # concurrent sender
    _, cards = cycle(adapter, Analyzer(evaluation()), storage, monkeypatch)
    assert not cards
    assert ManualReviewQuota(storage, limit=1, state_key=POTENTIAL_QUOTA_KEY, timezone_name="UTC",
                             clock=clock).used() == []


def test_global_potential_threshold_keeps_ordinary_path(tmp_path, storage, monkeypatch):
    clock = Clock()
    adapter = service(tmp_path, storage, items=[vacancy()], clock=clock, eligible="POTENTIAL")
    _, cards = cycle(adapter, Analyzer(evaluation()), storage, monkeypatch, min_match="POTENTIAL")
    assert cards[0].employment_route == "CHECK_MANUALLY" and storage.get_state(POTENTIAL_QUOTA_KEY) is None


def test_collect_diagnostics_count_prefilter_cache_and_delivery_states(tmp_path, storage, monkeypatch):
    clock, logs = Clock(), []
    items = [vacancy("1000000001"), vacancy("1000000002", title="Senior Java Backend Developer"),
             vacancy("1000000003", title="Data Scientist"), vacancy("1000000004", title="Senior QA Engineer")]
    adapter = service(tmp_path, storage, items=items, clock=clock, logs=logs, initial_backlog_limit=5)
    analyzer = Analyzer(evaluation())
    cycle(adapter, analyzer, storage, monkeypatch)
    first = next(line for line in logs if line.startswith("Habr collect:"))
    assert "accepted=2" in first and "accepted_ai=1" in first and "accepted_jvm=1" in first
    assert "rejected=2" in first and "ml_research:1" in first and "qa:1" in first
    assert "uncached=2" in first
    clock.now += 3601
    logs.clear()
    cycle(adapter, analyzer, storage, monkeypatch)
    second = next(line for line in logs if line.startswith("Habr collect:"))
    # Both POTENTIAL results were delivered for review (limit 2): delivered is distinct from awaiting review.
    assert "already_delivered=2" in second and "cached_potential_review=0" in second
    assert not any("selected=1" in line for line in logs if line.startswith("Habr batch:"))


class BudgetDetails(FakeDetails):
    def fetch(self, url, *, allow_network=True):
        if not allow_network:
            return HabrDetail(status="budget_limit")
        return super().fetch(url)


def test_detail_wait_is_bounded_so_a_vacancy_is_never_starved(tmp_path, storage, monkeypatch):
    clock = Clock()
    adapter = service(tmp_path, storage, items=[vacancy()], clock=clock, max_detail_requests=0)
    adapter.detail_factory = BudgetDetails
    for _ in range(3):
        assert not adapter.collect() and adapter.state["awaiting_detail"] == ["1000000001"]
        clock.now += 3601
    selected = adapter.collect()  # after three polls: RSS-summary fallback, as before the wait existed
    assert [v.content_completeness for v in selected] == ["PARTIAL"]
    assert adapter.state["awaiting_detail"] == []


def test_activation_quota_and_cached_potential_survive_restart(tmp_path, storage, monkeypatch):
    clock = Clock()
    items = [vacancy("1000000001"), vacancy("1000000002")]
    first = service(tmp_path, storage, items=items, clock=clock, limit=1, initial_backlog_limit=5)
    analyzer = Analyzer(evaluation())
    _, cards = cycle(first, analyzer, storage, monkeypatch)
    assert len(cards) == 1 and analyzer.calls == 2
    activated = first.state[POTENTIAL_ACTIVATION_KEY]
    clock.now += 3601
    restarted = service(tmp_path, storage, items=items, clock=clock, limit=1, initial_backlog_limit=5)
    no_llm = Analyzer(None)
    no_llm.analyze = lambda *a, **k: pytest.fail("cached results must survive a restart")
    _, cards = cycle(restarted, no_llm, storage, monkeypatch)
    assert not cards  # today's single slot is still used after the restart
    assert restarted.state[POTENTIAL_ACTIVATION_KEY] == activated
    clock.now += 86400
    _, cards = cycle(restarted, no_llm, storage, monkeypatch)
    assert [c.external_id for c in cards] == ["1000000002"]  # the delivered one is never sent again
    clock.now += 86400
    _, cards = cycle(restarted, no_llm, storage, monkeypatch)
    assert not cards
