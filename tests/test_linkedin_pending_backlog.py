"""Durable LinkedIn backlog: no extracted vacancy is lost past the analysis limit."""
from __future__ import annotations

from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import pytest

import app.cli as cli
from app.collectors.email_imap_client import EmailIMAPClient, RawEmailMessage
from app.collectors.linkedin_email_collector import LinkedInEmailCollector
from app.collectors.linkedin_models import ContentCompleteness, LinkedInEmailVacancy
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.domain_policy import DomainPolicy
from app.models import Decision, RecommendedCoverTemplate, RecommendedResume, VacancyEvaluation, VacancyExtraction
from app.skills_profile_loader import CandidateSkillsProfile
from app.storage.imap_checkpoint import ImapCheckpointStorage
from app.storage.pending_vacancies import RETRY_BASE_SECONDS, PendingVacancyStorage
from app.storage.seen_jobs import SeenJobsStorage
from app.vacancy_analyzer import VacancyAnalyzer

SOURCE = "linkedin-email"


class _Mailbox:
    """Fake IMAP adapter; each UID is one alert email with listed cards."""

    def __init__(self, emails: dict[int, list[tuple[str, str]]]) -> None:
        self.emails = emails
        self.search_calls: list[str] = []
        self.fetch_calls: list[str] = []

    def login(self, username, password):
        return ("OK", [b"ok"])

    def select(self, mailbox):
        return ("OK", [b"1"])

    def uid(self, command, *args):
        command = command.lower()
        uids = sorted(self.emails)
        if command == "search":
            self.search_calls.append(" ".join(str(a) for a in args))
            if len(args) >= 2 and str(args[0]).upper() == "UID":
                # Like real providers, an open/closed range may return extra UIDs.
                start = int(str(args[1]).split(":")[0])
                uids = [uid for uid in uids if uid >= start]
            return ("OK", [" ".join(map(str, uids)).encode()])
        if command == "fetch":
            self.fetch_calls.append(str(args[0]))
            message = EmailMessage()
            message["From"] = "jobs-noreply@linkedin.com"
            message["Subject"] = "Job alert"
            message["Message-ID"] = f"<{args[0]}>"
            message.set_content("https://www.linkedin.com/jobs/view/1/")
            return ("OK", [(b"RFC822", message.as_bytes())])
        return ("OK", [b""])

    def response(self, code):
        return ("UIDVALIDITY", [b"7"]) if code == "UIDVALIDITY" else (code, [])

    def close(self):
        return ("OK", [])

    def logout(self):
        return ("BYE", [])


class _Analyzer:
    def __init__(self, fail_ids: set[str] | None = None) -> None:
        self.calls: list[str] = []
        self.completeness: list[str] = []
        self.fail_ids = set(fail_ids or ())

    def analyze(self, text: str, content_completeness: str = "FULL") -> VacancyEvaluation:
        external_id = text.split("/jobs/view/")[1].split("/")[0]
        self.calls.append(external_id)
        self.completeness.append(content_completeness)
        if external_id in self.fail_ids:
            raise RuntimeError("synthetic LLM outage")
        return VacancyEvaluation(
            decision=Decision.POTENTIAL_MATCH, summary="s", matched_points=[], gaps=[], nuances=[],
            match_percentage=None, matched_score=0.0, total_possible_score=0.0,
            recommended_resume=RecommendedResume.JAVA, recommended_cover_template=RecommendedCoverTemplate.GENERIC,
        )


class _Env:
    def __init__(self, tmp_path: Path, mailbox: _Mailbox) -> None:
        self.tmp_path = tmp_path
        self.mailbox = mailbox
        self.now = [1_000_000.0]
        self.restart()

    def restart(self, mailbox: _Mailbox | None = None) -> None:
        """Fresh process objects over the same SQLite file."""
        if mailbox is not None:
            self.mailbox = mailbox
        db = self.tmp_path / "jobs.db"
        self.seen = SeenJobsStorage(db_path=db)
        self.store = PendingVacancyStorage(db_path=db, clock=lambda: self.now[0])
        self.checkpoints = ImapCheckpointStorage(db_path=db)
        client = EmailIMAPClient(host="imap.example.com", port=993, username="person@example.com",
                                 password="synthetic", folder="INBOX", search_days=7, mark_as_read=False,
                                 adapter=self.mailbox)
        self.collector = LinkedInEmailCollector(
            email_client=client, analyzer=_Analyzer(), seen_jobs=self.seen, checkpoint_storage=self.checkpoints,
            incremental_enabled=True, bootstrap_message_limit=500, bootstrap_lookback_days=7, batch_size=200,
            pending_store=self.store,
        )

    def checkpoint(self) -> int | None:
        saved = self.checkpoints.get(source=SOURCE, account_key=self.collector._account_key(), folder="INBOX")  # noqa: SLF001
        return saved.last_uid if saved else None

    def pending_ids(self) -> list[str]:
        self.now[0] += 10 ** 9  # include entries in backoff
        try:
            return [v.external_id for v in self.store.due(SOURCE)]
        finally:
            self.now[0] -= 10 ** 9

    def cycle(self, analyzer: _Analyzer, limit: int = 20) -> cli.PipelineResult:
        pipeline = cli._collect_pipeline_items(  # noqa: SLF001
            collectors=[cli.RuntimeCollector(name=SOURCE, collect_fn=self.collector.collect)],
            safe_error_formatter=lambda source, exc: f"{source}: {type(exc).__name__}",
        )
        cli._analyze_pipeline_items(  # noqa: SLF001
            analyzer=analyzer, seen_jobs=self.seen, pipeline=pipeline, limit=limit,
            skip_seen=True, mark_seen=True, domain_policy=DomainPolicy(),
        )
        cli._settle_pending_items(pipeline=pipeline, pending_store=self.store)  # noqa: SLF001
        return pipeline


def _cards(prefix: str, count: int, location: str = "London") -> list[tuple[str, str]]:
    return [(f"{prefix}{i}", location) for i in range(count)]


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def parser(raw: RawEmailMessage) -> list[LinkedInEmailVacancy]:
        mailbox = parser.mailbox
        return [
            LinkedInEmailVacancy(
                external_id=external_id, title=f"Senior Java Engineer {external_id}", company="Acme",
                location=location, url=f"https://www.linkedin.com/jobs/view/{external_id}/", snippet=None,
                email_message_id=raw.message_id, received_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                content_completeness=ContentCompleteness.PARTIAL,
            )
            for external_id, location in mailbox.emails[int(raw.uid)]
        ]

    def no_diagnostics(raw):
        raise ValueError("diagnostics not needed")

    monkeypatch.setattr("app.collectors.linkedin_email_collector.parse_linkedin_email", parser)
    monkeypatch.setattr("app.collectors.linkedin_email_collector.parse_linkedin_email_with_diagnostics", no_diagnostics)
    monkeypatch.setattr(cli, "_priority_companies", lambda: {})
    accept = type("Gate", (), {"accepted": True, "reason": "ok", "normalized_title": "t", "positive_rules": [],
                               "negative_rules": [], "decision": "PASS"})()
    monkeypatch.setattr(cli, "evaluate_title", lambda title: accept)
    return parser


@pytest.fixture
def env(tmp_path, _offline):
    def make(emails):
        mailbox = _Mailbox(emails)
        _offline.mailbox = mailbox
        environment = _Env(tmp_path, mailbox)
        original = environment.restart

        def restart(mailbox=None):
            if mailbox is not None:
                _offline.mailbox = mailbox
            original(mailbox)

        environment.restart = restart
        return environment
    return make


def test_batch_over_limit_is_persisted_and_drained_in_later_cycles(env):
    environment = env({100: _cards("a", 30), 101: _cards("b", 21)})
    analyzer = _Analyzer()

    first = environment.cycle(analyzer)
    assert environment.checkpoint() == 101
    assert len(analyzer.calls) == 20
    assert sum(1 for item in first.items if item.vacancy and not item.considered) == 31
    assert len(environment.pending_ids()) == 31

    environment.cycle(analyzer)
    environment.cycle(analyzer)
    assert environment.pending_ids() == []
    assert sorted(analyzer.calls) == sorted([f"a{i}" for i in range(30)] + [f"b{i}" for i in range(21)])
    assert len(analyzer.calls) == len(set(analyzer.calls)) == 51  # nothing analyzed twice


def test_pending_backlog_survives_restart_without_new_email(env):
    environment = env({100: _cards("a", 25)})
    environment.cycle(_Analyzer())
    assert len(environment.pending_ids()) == 5

    environment.restart()  # same DB, new process objects; IMAP has nothing newer
    analyzer = _Analyzer()
    environment.cycle(analyzer)
    assert sorted(analyzer.calls) == [f"a{i}" for i in range(20, 25)]
    assert environment.mailbox.fetch_calls == ["100"]  # checkpoint respected, email not re-read
    assert environment.pending_ids() == []


def test_crash_after_checkpoint_before_analysis_keeps_vacancies(env):
    environment = env({100: _cards("a", 3)})
    environment.collector.collect()  # collection + checkpoint advance, then the process dies
    assert environment.checkpoint() == 100

    environment.restart()
    analyzer = _Analyzer()
    environment.cycle(analyzer)
    assert sorted(analyzer.calls) == ["a0", "a1", "a2"]
    assert environment.pending_ids() == []


def test_persist_failure_leaves_checkpoint_unchanged(env, monkeypatch):
    environment = env({100: _cards("a", 3)})

    def broken(vacancies):
        raise OSError("disk full")

    monkeypatch.setattr(environment.store, "enqueue_many", broken)
    with pytest.raises(OSError):
        environment.collector.collect()
    assert environment.checkpoint() is None

    environment.restart()
    analyzer = _Analyzer()
    environment.cycle(analyzer)
    assert environment.checkpoint() == 100
    assert sorted(analyzer.calls) == ["a0", "a1", "a2"]


def test_analysis_failure_is_retried_with_backoff_and_never_dropped(env):
    environment = env({100: _cards("a", 3)})
    failing = _Analyzer(fail_ids={"a1"})
    environment.cycle(failing)
    assert environment.pending_ids() == ["a1"]
    assert environment.store.counts(SOURCE).retrying == 1
    assert not environment.seen.is_seen(SOURCE, "a1")

    still_failing = _Analyzer(fail_ids={"a1"})
    environment.cycle(still_failing)
    assert still_failing.calls == []  # in backoff: no repeated LLM call

    environment.now[0] += RETRY_BASE_SECONDS
    environment.cycle(still_failing)
    assert still_failing.calls == ["a1"]
    assert environment.pending_ids() == ["a1"]  # second failure: kept, longer backoff

    environment.now[0] += RETRY_BASE_SECONDS  # first delay no longer enough
    recovered = _Analyzer()
    environment.cycle(recovered)
    assert recovered.calls == []
    environment.now[0] += RETRY_BASE_SECONDS
    environment.cycle(recovered)
    assert recovered.calls == ["a1"]
    assert environment.pending_ids() == []


def test_duplicate_identities_are_queued_once_and_handled_once(env):
    environment = env({100: [("x", "London"), ("y", "London")], 101: [("x", "London")]})
    analyzer = _Analyzer()
    environment.cycle(analyzer)
    assert sorted(analyzer.calls) == ["x", "y"]

    # The same job arrives again in a later alert email after being handled.
    environment.restart(_Mailbox({100: [], 101: [], 102: [("x", "London")]}))
    again = _Analyzer()
    pipeline = environment.cycle(again)
    assert again.calls == []
    assert [item.preanalysis_outcome for item in pipeline.items if item.vacancy] == ["already_seen"]
    assert environment.pending_ids() == []


def test_oldest_backlog_is_not_starved_by_new_email(env):
    environment = env({100: _cards("old", 25)})
    environment.cycle(_Analyzer())
    assert environment.pending_ids() == [f"old{i}" for i in range(20, 25)]

    environment.restart(_Mailbox({100: _cards("old", 25), 101: _cards("new", 25)}))
    analyzer = _Analyzer()
    environment.cycle(analyzer)
    assert analyzer.calls[:5] == [f"old{i}" for i in range(20, 25)]
    assert len(analyzer.calls) == 20


def test_priority_market_vacancies_are_analyzed_before_the_cap(env):
    environment = env({100: _cards("eu", 22), 101: [("nz1", "Auckland, New Zealand"), ("nz2", "Wellington")]})
    analyzer = _Analyzer()
    pipeline = environment.cycle(analyzer)
    assert analyzer.calls[:2] == ["nz1", "nz2"]
    assert len(analyzer.calls) == 20
    nz = next(item for item in pipeline.items if item.vacancy and item.vacancy.external_id == "nz1")
    # Ordering only: the NZ card's eligibility still follows min_match/selection.
    assert nz.analysis_result.decision == Decision.POTENTIAL_MATCH and nz.telegram_eligible is False


def test_pipeline_passes_actual_content_completeness(monkeypatch):
    def vacancy(external_id, completeness):
        return NormalizedVacancy(source=SOURCE, external_id=external_id, title="Senior Java Engineer",
                                 company="Acme", location="London", employment=None, description="",
                                 url=f"https://www.linkedin.com/jobs/view/{external_id}/", published_at=None,
                                 content_completeness=completeness)
    vacancies = [vacancy("p", "PARTIAL"), vacancy("m", "minimal"), vacancy("f", "FULL"),
                 vacancy("n", None), vacancy("x", "bogus")]
    pipeline = cli._collect_pipeline_items(  # noqa: SLF001
        collectors=[cli.RuntimeCollector(name=SOURCE, collect_fn=lambda: vacancies)],
        safe_error_formatter=lambda source, exc: "error",
    )
    seen = type("S", (), {"is_seen": lambda self, s, e: False, "mark_seen": lambda self, s, e: None})()
    analyzer = _Analyzer()
    cli._analyze_pipeline_items(analyzer=analyzer, seen_jobs=seen, pipeline=pipeline, limit=20,  # noqa: SLF001
                                skip_seen=True, mark_seen=True, domain_policy=DomainPolicy())
    assert dict(zip(analyzer.calls, analyzer.completeness)) == {
        "p": "PARTIAL", "m": "MINIMAL", "f": "FULL", "n": "FULL", "x": "FULL"}


def test_partial_card_missing_stack_is_not_reported_as_candidate_skill_gaps():
    class LLM:
        def extract_vacancy(self, prompt, vacancy):
            return VacancyExtraction(
                mandatory_skills=["Kubernetes", "Terraform", "GraphQL"], optional_skills=[],
                minimum_experience_years=None, seniority="Senior", responsibilities=[], employment_conditions=[],
                location_restrictions=[], uncertainties=[], role_type="Senior Backend Developer",
                short_summary="s")

    analyzer = VacancyAnalyzer(
        llm_client=LLM(), prompt_loader=lambda: "PROMPT",
        skills_loader=lambda: CandidateSkillsProfile(
            strong_skills=["java", "spring boot"], practical_skills=["kafka"], absent_skills=[], aliases={},
            experience_years=6, core_skills=["java", "spring boot"], skill_weights={"java": 10, "spring boot": 9}),
    )

    def run(completeness):
        vacancy = NormalizedVacancy(source=SOURCE, external_id=completeness, title="Senior Backend Developer",
                                    company="Acme", location="London", employment=None, description="",
                                    url=f"https://www.linkedin.com/jobs/view/{completeness}/", published_at=None,
                                    content_completeness=completeness)
        pipeline = cli._collect_pipeline_items(  # noqa: SLF001
            collectors=[cli.RuntimeCollector(name=SOURCE, collect_fn=lambda: [vacancy])],
            safe_error_formatter=lambda source, exc: "error",
        )
        seen = type("S", (), {"is_seen": lambda self, s, e: False, "mark_seen": lambda self, s, e: None})()
        cli._analyze_pipeline_items(analyzer=analyzer, seen_jobs=seen, pipeline=pipeline, limit=20,  # noqa: SLF001
                                    skip_seen=True, mark_seen=True, domain_policy=DomainPolicy())
        return next(item.analysis_result for item in pipeline.items if item.vacancy)

    partial, full = run("PARTIAL"), run("FULL")
    assert partial.gaps == []
    assert "missing" not in (partial.decision_reason or "").lower()
    assert set(full.gaps) & {"kubernetes", "terraform", "graphql"}  # complete descriptions keep gap scoring


def test_settlement_rules():
    store_calls = []

    class Store:
        def acknowledge(self, source, external_id):
            store_calls.append(("ack", external_id))

        def record_failure(self, source, external_id, error):
            store_calls.append(("fail", external_id))

    def item(external_id, **fields):
        vacancy = NormalizedVacancy(source=SOURCE, external_id=external_id, title="t", company=None, location=None,
                                    employment=None, description="", url=f"https://x/{external_id}", published_at=None)
        return cli.PipelineItem(source=SOURCE, vacancy=vacancy, **fields)

    evaluation = _Analyzer().analyze("https://www.linkedin.com/jobs/view/z/")
    pipeline = cli.PipelineResult(items=[
        item("seen", preanalysis_outcome="already_seen"),
        item("filtered", preanalysis_outcome="prefiltered", title_filtered=True),
        item("invalid", preanalysis_outcome="invalid_identity", invalid_identity=True),
        item("dup", duplicate=True),
        item("done", preanalysis_outcome="new", considered=True, analysis_result=evaluation),
        item("llm", preanalysis_outcome="new", considered=True, error="x", error_stage="analyze"),
        item("send", preanalysis_outcome="new", considered=True, analysis_result=evaluation,
             error="x", error_stage="telegram"),
        item("db", preanalysis_outcome="error", error="x", error_stage="seen"),
        item("overflow", preanalysis_outcome="new"),
        cli.PipelineItem(source=SOURCE, error="collector failed", error_stage="collect"),
        cli.PipelineItem(source="greenhouse", vacancy=NormalizedVacancy(
            source="greenhouse", external_id="gh", title="t", company=None, location=None, employment=None,
            description="", url="https://x/gh", published_at=None), preanalysis_outcome="already_seen"),
    ])
    cli._settle_pending_items(pipeline=pipeline, pending_store=Store())  # noqa: SLF001
    assert store_calls == [("ack", "seen"), ("ack", "filtered"), ("ack", "invalid"), ("ack", "dup"),
                           ("ack", "done"), ("fail", "llm"), ("fail", "send"), ("fail", "db")]


def test_store_keeps_queue_position_and_refreshes_snapshot(tmp_path):
    store = PendingVacancyStorage(db_path=tmp_path / "jobs.db")

    def vacancy(external_id, title):
        return NormalizedVacancy(source=SOURCE, external_id=external_id, title=title, company=None, location=None,
                                 employment=None, description="", url=f"https://x/{external_id}", published_at=None)

    assert store.enqueue_many([vacancy("1", "old"), vacancy("2", "two")]) == 2
    store.record_failure(SOURCE, "1", "boom")
    assert store.enqueue_many([vacancy("1", "new"), vacancy("3", "three")]) == 1
    reopened = PendingVacancyStorage(db_path=tmp_path / "jobs.db", clock=lambda: 10 ** 12)
    assert [(v.external_id, v.title) for v in reopened.due(SOURCE)] == [("1", "new"), ("2", "two"), ("3", "three")]
    assert reopened.counts(SOURCE).retrying == 1  # refresh does not reset retry state
    reopened.acknowledge(SOURCE, "2")
    assert [v.external_id for v in reopened.due(SOURCE)] == ["1", "3"]

    import sqlite3
    with sqlite3.connect(tmp_path / "jobs.db") as conn:
        conn.execute("update pending_vacancies set vacancy_json = '{not json' where external_id = '1'")
    assert [v.external_id for v in reopened.due(SOURCE)] == ["3"]  # bad row skipped, source not blocked
    assert reopened.contains(SOURCE, "1")  # and not silently deleted


def test_uid_range_recovery_queues_only_unseen_and_keeps_checkpoint(env):
    environment = env({1683: [("lost1", "London"), ("done1", "London")], 1700: [("lost2", "Auckland")],
                       1718: [("lost3", "Sydney")], 1719: [("later", "London")], 1720: []})
    environment.checkpoints.save(source=SOURCE, account_key=environment.collector._account_key(),  # noqa: SLF001
                                 folder="INBOX", last_uid=1720, uidvalidity="7")
    environment.seen.mark_seen(SOURCE, "done1")

    dry = environment.collector.recover_uid_range(1683, 1718, dry_run=True)
    assert dry["enqueued"] == 0 and environment.pending_ids() == []

    report = environment.collector.recover_uid_range(1683, 1718)
    assert report["unique"] == 4 and report["already_seen"] == 1 and report["enqueued"] == 3
    assert environment.mailbox.search_calls[-1] == "UID 1683:1718"
    assert "1719" not in environment.mailbox.fetch_calls and "1720" not in environment.mailbox.fetch_calls
    assert environment.checkpoint() == 1720
    assert sorted(environment.pending_ids()) == ["lost1", "lost2", "lost3"]

    repeat = environment.collector.recover_uid_range(1683, 1718)
    assert repeat["enqueued"] == 0 and repeat["already_pending"] == 3

    analyzer = _Analyzer()
    environment.cycle(analyzer)  # regular run: nothing newer than 1720, drains recovered entries
    assert sorted(analyzer.calls) == ["lost1", "lost2", "lost3"]
    assert analyzer.calls[0] == "lost2"  # NZ first
    assert environment.checkpoint() == 1720
    assert environment.pending_ids() == []


def test_uid_range_recovery_rejects_invalid_range(env):
    environment = env({})
    with pytest.raises(ValueError):
        environment.collector.recover_uid_range(1718, 1683)


def _recovery_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for key, value in {"LLM_API_URL": "https://llm.local", "LLM_API_KEY": "k", "LLM_MODEL": "m",
                       "LINKEDIN_EMAIL_IMAP_USERNAME": "mail@example.com", "LINKEDIN_EMAIL_IMAP_PASSWORD": "p",
                       "TELEGRAM__BOT_TOKEN": "t", "TELEGRAM__CHAT_ID": "1"}.items():
        monkeypatch.setenv(key, value)
    calls = []

    class Collector:
        SOURCE = SOURCE

        def recover_uid_range(self, first, last, *, dry_run=False):
            calls.append((first, last, dry_run))
            return {"unique": 4, "already_seen": 1, "enqueued": 0 if dry_run else 3}

    def build(**kwargs):
        assert kwargs["pending_store"] is not None
        return Collector()

    monkeypatch.setattr(cli, "_build_linkedin_email_collector", build)
    monkeypatch.setattr(cli, "_build_email_client", lambda settings: object())
    monkeypatch.setattr(cli, "build_analyzer", lambda settings: object())
    return calls


def test_recovery_command_queues_without_running_pipeline(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    calls = _recovery_env(monkeypatch, tmp_path)
    runner = CliRunner()
    dry = runner.invoke(cli.app, ["recover-linkedin-email-uids", "--first-uid", "1683", "--last-uid", "1718", "--dry-run"])
    assert dry.exit_code == 0 and "DRY RUN" in dry.output and "enqueued=0" in dry.output
    real = runner.invoke(cli.app, ["recover-linkedin-email-uids", "--first-uid", "1683", "--last-uid", "1718"])
    assert real.exit_code == 0 and "enqueued=3" in real.output
    assert calls == [(1683, 1718, True), (1683, 1718, False)]
    assert not (tmp_path / "data" / "job_applier.lock").exists()  # lock released

    bad = runner.invoke(cli.app, ["recover-linkedin-email-uids", "--first-uid", "1718", "--last-uid", "1683"])
    assert bad.exit_code == 2 and len(calls) == 2


def test_recovery_command_refuses_while_job_applier_runs(monkeypatch, tmp_path):
    import os
    from typer.testing import CliRunner

    calls = _recovery_env(monkeypatch, tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "job_applier.lock").write_text(str(os.getpid()))
    result = CliRunner().invoke(cli.app, ["recover-linkedin-email-uids", "--first-uid", "1", "--last-uid", "2"])
    assert result.exit_code == 1 and "stop it before recovery" in result.output
    assert calls == []
