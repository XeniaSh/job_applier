"""HH saved-search email discovery: parser, read-only IMAP, backlog, title-only route."""
from __future__ import annotations

import json
from email import message_from_bytes
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.cli as cli
from app.collectors.email_imap_client import (
    FETCH_MARKING,
    FETCH_PEEK,
    MESSAGE_KIND_HH,
    EmailIMAPClient,
    RawEmailMessage,
    classify_hh_message,
)
from app.collectors.hh_email_collector import HHEmailCollector
from app.collectors.hh_email_parser import (
    HHEmailParseError,
    parse_hh_email,
    parse_salary,
    split_employer_location,
)
from app.company_watch.candidate_constraints import CandidateConstraints
from app.company_watch.domain_policy import DomainPolicy
from app.company_watch.hh_route import (
    HH_CHECK_MANUALLY,
    HH_INFO,
    HH_ROUTE,
    hh_seniority,
    hh_title_decision,
    route_hh_vacancy,
)
from app.company_watch.manual_review import QUOTA_STATE_KEY, assess_manual_review
from app.company_watch.selection_policy import is_priority_market
from app.storage.imap_checkpoint import ImapCheckpointStorage, ReadOnlyImapCheckpointStorage
from app.storage.pending_vacancies import PendingVacancyStorage
from app.storage.seen_jobs import SeenJobsStorage
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import build_action_buttons, map_code_to_source, map_source_to_code

FIXTURES = Path(__file__).parent / "fixtures" / "hh_email"
FIXTURE_FILES = {
    "kz": "hh_kz_java_kotlin.sanitized-eml",
    "cis": "hh_ru_java_kotlin_cis.sanitized-eml",
    "backend": "hh_ru_backend_jvm_description.sanitized-eml",
    "moscow": "hh_ru_java_kotlin_moscow.sanitized-eml",
    "ai": "hh_ru_ai_llm.sanitized-eml",
}
SOURCE = "hh-email"
CONSTRAINTS = CandidateConstraints(
    known_languages=["english", "russian"], requires_visa_sponsorship=True, open_to_relocation=True,
    open_to_remote_worldwide=True, target_seniority=["MID", "SENIOR"], stretch_seniority=["STAFF_PLUS"],
    excluded_seniority=["INTERN", "JUNIOR", "LEAD_MANAGER"])


def _raw(name: str, uid: str = "1") -> RawEmailMessage:
    message = message_from_bytes((FIXTURES / FIXTURE_FILES[name]).read_bytes())
    return RawEmailMessage(uid=uid, message_id=str(message["Message-ID"]), from_address=str(message["From"]),
                           subject=str(message["Subject"]), received_at=parsedate_to_datetime(message["Date"]),
                           email_message=message)


def _synthetic(*, sender="noreply@hh.ru", unsubscribe=None, body="<p>code 123456</p>") -> RawEmailMessage:
    message = EmailMessage()
    message["From"] = f'"hh.ru" <{sender}>'
    message["Subject"] = "Код подтверждения"
    message["Date"] = "Tue, 1 Dec 2026 08:01:24 +0300"
    if unsubscribe:
        message["List-Unsubscribe"] = unsubscribe
    message.set_content(body, subtype="html")
    parsed = message_from_bytes(bytes(message))
    return RawEmailMessage(uid="9", message_id="m", from_address=str(parsed["From"]), subject="s",
                           received_at=None, email_message=parsed)


# --------------------------------------------------------------------- parser


def test_hh_kz_template_parses_single_vacancy_with_usd_range_and_clean_url():
    result = parse_hh_email(_raw("kz"))
    assert result.site == "hh.kz" and result.saved_search_query == "Java OR Kotlin"
    assert result.saved_search_id == "900000001"
    (vacancy,) = result.vacancies
    assert (vacancy.vacancy_id, vacancy.title, vacancy.employer, vacancy.city) == (
        "139026565", "Senior AQA Engineer (Java)", "COMTEK Inc.", "Almaty")
    assert vacancy.url == "https://hh.kz/vacancy/139026565"
    assert (vacancy.salary.minimum, vacancy.salary.maximum, vacancy.salary.currency_code) == (5500, 6000, "USD")


def test_hh_ru_templates_extract_all_entries_metro_and_query():
    counts = {name: len(parse_hh_email(_raw(name)).vacancies) for name in FIXTURE_FILES}
    assert counts == {"kz": 1, "cis": 5, "backend": 3, "moscow": 9, "ai": 12}
    moscow = parse_hh_email(_raw("moscow"))
    x5 = next(v for v in moscow.vacancies if v.vacancy_id == "139977361")
    assert x5.employer == "X5 Tech" and x5.city == "Moscow" and x5.metro[0] == "Oktyabr'skaya"
    backend = parse_hh_email(_raw("backend"))
    assert backend.saved_search_query == "NAME:(Backend OR Бэкенд) AND DESCRIPTION:(Java OR Kotlin OR Spring)"


@pytest.mark.parametrize("text, expected", [
    ("от 5,500 до 6,000 $ per month", (5500, 6000, "$", "USD")),
    ("от 100,000 som per month", (100000, None, "som", None)),  # Kyrgyz vs Uzbek som: no guessed code
    ("до 350,000 ₽ per month", (None, 350000, "₽", "RUB")),
    ("от 250 000 до 300 000 ₽ в месяц", (250000, 300000, "₽", "RUB")),
])
def test_salary_variants(text, expected):
    salary = parse_salary(text)
    assert (salary.minimum, salary.maximum, salary.currency, salary.currency_code) == expected


def test_non_salary_lines_are_not_salaries_and_employer_commas_survive():
    assert parse_salary("MBANK, Bishkek") is None
    assert split_employer_location("Ромашка, ООО, Moscow, м. Begovaya, Sokol") == (
        "Ромашка, ООО", "Moscow", ("Begovaya", "Sokol"))


def test_tracking_tokens_never_reach_snapshot_analysis_or_card():
    report = HHEmailCollector(_ReplayClient([_raw(n) for n in FIXTURE_FILES]),
                              ReadOnlyImapCheckpointStorage(Path("/nonexistent.db")), None).preview()
    for vacancy in report.vacancies:
        blob = json.dumps(vacancy.__dict__, ensure_ascii=False) + vacancy.to_analysis_text()
        for token in ("email_hash", "hash=", "utm_", "REDACTED", "vss=", "?"):
            assert token not in vacancy.url
        assert "email_hash" not in blob and "utm_" not in blob and "REDACTED" not in blob
        assert vacancy.published_at is None  # notification time is not a publication date
        meta = json.loads(vacancy.raw_text_preview)
        assert meta["publication_date"] is None and meta["remote_status"] == "unknown"
        assert meta["notified_at"].startswith("2026-12-01")


# ------------------------------------------------------------- message types


def test_confirmation_code_and_employer_reply_are_rejected_before_parsing():
    code = _synthetic()
    reply = _synthetic(unsubscribe="<null/unsubscribe/x?t=hhapplicant_resume_status_update>",
                       body='<a href="https://hh.ru/vacancy/123456">Vacancy</a>')
    assert classify_hh_message(code) == (False, "rejected_hh_not_saved_search")
    assert classify_hh_message(reply) == (False, "rejected_hh_not_saved_search")
    with pytest.raises(HHEmailParseError):
        parse_hh_email(reply)
    assert classify_hh_message(_synthetic(sender="noreply@hh.ru.evil.example")) == (False, "rejected_sender")
    assert classify_hh_message(_raw("ai")) == (True, "accepted_hh_saved_search")


# ------------------------------------------------------------ IMAP read state


class _Adapter:
    def __init__(self, messages: dict[int, bytes], uidvalidity: str = "77"):
        self.messages = messages
        self.uidvalidity = uidvalidity
        self.calls: list[tuple] = []

    def login(self, username, password):
        return ("OK", [b""])

    def select(self, mailbox, readonly=False):
        self.calls.append(("select", mailbox, readonly))
        return ("OK", [b"1"])

    def response(self, code):
        return (code, [self.uidvalidity.encode()])

    def uid(self, command, *args):
        self.calls.append((command.lower(), *args))
        if command.lower() == "search":
            return ("OK", [" ".join(str(u) for u in sorted(self.messages)).encode()])
        if command.lower() == "fetch":
            return ("OK", [(f"{args[0]} (UID {args[0]} BODY[] {{1}}".encode(), self.messages[int(args[0])]), b")"])
        return ("OK", [b""])

    def close(self):
        return ("OK", [])

    def logout(self):
        return ("BYE", [])

    def fetch_specs(self):
        return [c[2] for c in self.calls if c[0] == "fetch"]


def _client(adapter, *, kind=MESSAGE_KIND_HH, mark_as_read=False, folder="HH Jobs"):
    return EmailIMAPClient(host="imap.example.com", port=993, username="person@example.com", password="synthetic",
                           folder=folder, search_days=2, mark_as_read=mark_as_read, adapter=adapter,
                           message_kind=kind)


def _sync(client, checkpoint_uid=None, checkpoint_uidvalidity=None):
    return client.fetch_linkedin_messages_sync(
        checkpoint_uid=checkpoint_uid, checkpoint_uidvalidity=checkpoint_uidvalidity, incremental_enabled=True,
        bootstrap_lookback_days=2, bootstrap_message_limit=50, batch_size=100, rescan=False)


def _linkedin_bytes() -> bytes:
    message = EmailMessage()
    message["From"] = "LinkedIn <jobs-noreply@linkedin.com>"
    message["Subject"] = "Java Developer at Acme"
    message.set_content('<a href="https://www.linkedin.com/jobs/view/123/">Java Developer</a>', subtype="html")
    return bytes(message)


def test_disabled_mark_as_read_uses_examine_and_peek_and_never_stores_flags():
    adapter = _Adapter({5: _linkedin_bytes()})
    _sync(_client(adapter, kind="linkedin", mark_as_read=False, folder="LinkedIn Jobs"))
    assert ("select", '"LinkedIn Jobs"', True) in adapter.calls
    assert adapter.fetch_specs() == [FETCH_PEEK]
    assert not [c for c in adapter.calls if c[0] == "store"]


def test_enabled_mark_as_read_keeps_existing_marking_behavior():
    adapter = _Adapter({5: _linkedin_bytes()})
    _sync(_client(adapter, kind="linkedin", mark_as_read=True, folder="LinkedIn Jobs"))
    assert ("select", '"LinkedIn Jobs"', False) in adapter.calls
    assert adapter.fetch_specs() == [FETCH_MARKING]
    assert ("store", "5", "+FLAGS", "(\\Seen)") in adapter.calls


def test_hh_client_is_read_only_even_if_marking_is_requested_and_filters_sender_server_side():
    adapter = _Adapter({7: (FIXTURES / FIXTURE_FILES["ai"]).read_bytes(), 8: bytes(_synthetic().email_message)})
    result = _sync(_client(adapter, mark_as_read=True))
    assert ("select", '"HH Jobs"', True) in adapter.calls and adapter.fetch_specs() == [FETCH_PEEK, FETCH_PEEK]
    assert not [c for c in adapter.calls if c[0] in {"store", "copy", "move", "expunge"}]
    search = next(c for c in adapter.calls if c[0] == "search")
    assert search[-5:] == ("OR", "FROM", '"hh.ru"', "FROM", '"hh.kz"')
    assert [m.uid for m in result.messages] == ["7"]
    assert result.classification_counts == {"accepted_hh_saved_search": 1, "rejected_hh_not_saved_search": 1}


# ------------------------------------------------- checkpoint and backlog


class _ReplayClient:
    folder = "HH Jobs"
    username = "person@example.com"

    def __init__(self, messages, checkpoint_after=None, uidvalidity="77", mark_error=None, on_mark=None):
        self.messages = messages
        self.checkpoint_after = checkpoint_after
        self.uidvalidity = uidvalidity
        self.requests: list[dict] = []
        self.marked: list[tuple[list[str], str | None]] = []
        self.mark_error = mark_error
        self.on_mark = on_mark

    def mark_messages_seen(self, uids, *, expected_uidvalidity):
        if self.on_mark is not None:
            self.on_mark()
        if self.mark_error is not None:
            raise self.mark_error
        self.marked.append((list(uids), expected_uidvalidity))
        return len(uids)

    def fetch_linkedin_messages_sync(self, **kwargs):
        from app.collectors.email_imap_client import ImapSyncResult
        self.requests.append(kwargs)
        changed = kwargs["checkpoint_uidvalidity"] not in (None, self.uidvalidity)
        mode = "bootstrap" if kwargs["checkpoint_uid"] is None or changed else "incremental"
        return ImapSyncResult(
            mode=mode, checkpoint_before=kwargs["checkpoint_uid"], checkpoint_after=self.checkpoint_after,
            highest_uid_seen=self.checkpoint_after, uidvalidity=self.uidvalidity, uidvalidity_changed=changed,
            searched_uids=len(self.messages), fetch_attempted=0, fetch_succeeded=0, decode_succeeded=0,
            rejected_sender=0, rejected_subject=0, messages_matched=len(self.messages), messages_fetched=0,
            search_criteria="synthetic", rejection_events=[], classification_counts={}, classification_events=[],
            timings_ms={}, messages=list(self.messages))


def _collector(tmp_path, client):
    db = tmp_path / "jobs.db"
    return HHEmailCollector(client, ImapCheckpointStorage(db_path=db), PendingVacancyStorage(db_path=db))


def _checkpoint(tmp_path, folder="HH Jobs"):
    collector = HHEmailCollector(_ReplayClient([]), ImapCheckpointStorage(db_path=tmp_path / "jobs.db"), None)
    return ImapCheckpointStorage(db_path=tmp_path / "jobs.db").get(
        source=SOURCE, account_key=collector._account_key(), folder=folder)  # noqa: SLF001


def test_vacancies_are_durable_before_checkpoint_and_dedupe_across_saved_searches(tmp_path):
    client = _ReplayClient([_raw(n) for n in FIXTURE_FILES], checkpoint_after=46)
    collector = _collector(tmp_path, client)
    due = collector.collect()
    report = collector.last_report
    assert (report.extracted, report.duplicates, report.unique, report.newly_pending) == (30, 1, 29, 29)
    assert len(due) == 29 and _checkpoint(tmp_path).last_uid == 46
    shared = next(v for v in due if v.external_id == "ru-139930707")
    searches = json.loads(shared.raw_text_preview)["saved_searches"]
    assert sorted(s["id"] for s in searches) == ["900000003", "900000004"]
    # Restart: same mail again adds nothing new and keeps every entry.
    again = _collector(tmp_path, _ReplayClient([_raw("moscow")], checkpoint_after=46))
    assert len(again.collect()) == 29 and again.last_report.newly_pending == 0


def test_backlog_failure_leaves_checkpoint_unchanged(tmp_path):
    collector = _collector(tmp_path, _ReplayClient([_raw("cis")], checkpoint_after=50))

    def broken(_vacancies):
        raise RuntimeError("disk full")

    collector._pending.enqueue_many = broken  # noqa: SLF001
    with pytest.raises(RuntimeError):
        collector.collect()
    assert _checkpoint(tmp_path) is None


def test_hh_checkpoint_is_independent_of_linkedin_and_other_folders(tmp_path):
    db = tmp_path / "jobs.db"
    storage = ImapCheckpointStorage(db_path=db)
    key = HHEmailCollector(_ReplayClient([]), storage, None)._account_key()  # noqa: SLF001
    storage.save(source=SOURCE, account_key=key, folder="INBOX", last_uid=1546, uidvalidity="1")
    storage.save(source="linkedin-email", account_key=key, folder="HH Jobs", last_uid=9999, uidvalidity="13")
    client = _ReplayClient([_raw("cis")], checkpoint_after=12, uidvalidity="55")
    _collector(tmp_path, client).collect()
    assert client.requests[0]["checkpoint_uid"] is None  # bounded bootstrap, INBOX values not reused
    assert client.requests[0]["bootstrap_lookback_days"] == 2
    assert _checkpoint(tmp_path).last_uid == 12 and _checkpoint(tmp_path).uidvalidity == "55"
    assert _checkpoint(tmp_path, folder="INBOX").last_uid == 1546


def test_uidvalidity_change_bootstraps_without_duplicates(tmp_path):
    _collector(tmp_path, _ReplayClient([_raw("cis")], checkpoint_after=30, uidvalidity="55")).collect()
    client = _ReplayClient([_raw("cis")], checkpoint_after=3, uidvalidity="56")
    collector = _collector(tmp_path, client)
    assert len(collector.collect()) == 5 and collector.last_report.newly_pending == 0
    assert _checkpoint(tmp_path).uidvalidity == "56" and _checkpoint(tmp_path).last_uid == 3


def test_preview_writes_nothing(tmp_path):
    db = tmp_path / "jobs.db"
    ImapCheckpointStorage(db_path=db)
    collector = HHEmailCollector(_ReplayClient([_raw("ai")], checkpoint_after=99),
                                 ReadOnlyImapCheckpointStorage(db_path=db), None)
    report = collector.preview()
    assert report.unique == 12 and not report.checkpoint_advanced
    assert _checkpoint(tmp_path) is None
    with pytest.raises(RuntimeError):
        ReadOnlyImapCheckpointStorage(db_path=db).save(source=SOURCE, account_key="k", folder="f", last_uid=1,
                                                       uidvalidity="1")


def test_cross_site_ids_merge_only_with_matching_title_and_employer():
    kz = _raw("kz")
    ru_html = (FIXTURES / FIXTURE_FILES["kz"]).read_bytes().replace(b"hh.kz", b"hh.ru")
    ru = RawEmailMessage(uid="2", message_id="r", from_address='"hh.ru" <noreply@hh.ru>', subject="s",
                         received_at=None, email_message=message_from_bytes(ru_html))
    merged = HHEmailCollector(_ReplayClient([kz, ru]), ReadOnlyImapCheckpointStorage(Path("/x.db")), None).preview()
    assert merged.unique == 1 and merged.cross_site_merged == 1
    other_html = ru_html.replace(b"Senior AQA Engineer (Java)", b"Senior Java Developer")
    other = RawEmailMessage(uid="3", message_id="o", from_address='"hh.ru" <noreply@hh.ru>', subject="s",
                            received_at=None, email_message=message_from_bytes(other_html))
    separate = HHEmailCollector(_ReplayClient([kz, other]), ReadOnlyImapCheckpointStorage(Path("/x.db")),
                                None).preview()
    assert sorted(v.external_id for v in separate.vacancies) == ["kz-139026565", "ru-139026565"]


def test_source_floor_keeps_other_sources_moving_with_a_large_hh_backlog():
    def item(source, index):
        return cli.PipelineItem(source=source, vacancy=SimpleNamespace(source=source, external_id=str(index)))
    ordered = [item(SOURCE, i) for i in range(30)] + [item("linkedin-email", 99)]
    selected = cli._select_with_source_floor(ordered, 20)  # noqa: SLF001
    assert len(selected) == 20 and any(i.source == "linkedin-email" for i in selected)


# --------------------------------------------------- seniority and filtering


@pytest.mark.parametrize("title, label", [
    ("Ведущий разработчик Java", "SENIOR"),
    ("Ведущий программист Senior Java Developer (Trading)", "SENIOR"),
    ("Старший Java-разработчик", "SENIOR"),
    ("Руководитель группы разработки Java", "LEAD_MANAGER"),
    ("Тимлид Java", "LEAD_MANAGER"),
    ("Младший Java-разработчик", "JUNIOR"),
    ("Стажёр Java", "INTERN"),
    ("Middle Java Developer", "UNKNOWN"),
])
def test_russian_seniority(title, label):
    assert hh_seniority(title).label == label


@pytest.mark.parametrize("title, outcome, category", [
    ("Senior Java Developer", "CANDIDATE", "jvm_backend"),
    ("Senior Full-stack Developer (Java / Kotlin + React)", "CANDIDATE", "jvm_fullstack"),
    ("Ведущий инженер-программист (Java desкtop)", "RETAIN", "jvm_desktop"),
    ("System Architect (Java)", "CANDIDATE", "jvm_architect"),
    ("AI-инженер (NLP, поисковые системы) / Middle+ / Senior", "CANDIDATE", "ai_engineering"),
    ("Applied AI Engineer", "CANDIDATE", "ai_engineering"),
    ("LLM Engineer", "CANDIDATE", "ai_engineering"),
    ("Python Backend / AI Engineer", "REJECT", "incompatible_stack"),
    ("Senior AQA Engineer (Java)", "REJECT", "qa"),
    ("Старший инженер автоматизации тестирования (Java)", "REJECT", "qa"),
    ("Мобильный разработчик (Kotlin/Swift)", "REJECT", "mobile"),
    ("Product Owner / Product Manager (AI-агенты)", "REJECT", "non_engineering"),
    ("Менеджер по продажам обучения нейросетям (AI / GPT / ПРОМТы)", "REJECT", "non_engineering"),
    ("Middle+ Business/System Analyst (LLM)", "REJECT", "non_engineering"),
    ("Младший Java-разработчик", "REJECT", "seniority"),
    ("Руководитель отдела разработки (Java)", "REJECT", "seniority"),
    ("Backend Developer (gamedev)", "RETAIN", "generic_engineering"),
])
def test_title_gate(title, outcome, category):
    decision = hh_title_decision(title)
    assert (decision.outcome, decision.category) == (outcome, category)


def _hh_vacancy(title, company="Acme", external_id="ru-1", location="Moscow"):
    from app.collectors.vacancy_collector import NormalizedVacancy
    meta = {"kind": "hh_email", "salary": {"text": "от 250,000 ₽ per month"},
            "saved_searches": [{"id": "900000004", "query": "Java OR Kotlin"}]}
    return NormalizedVacancy(source=SOURCE, external_id=external_id, title=title, company=company, location=location,
                             employment=None, description="", url=f"https://hh.ru/vacancy/{external_id[3:]}",
                             published_at=None, snippet="от 250,000 ₽ per month", alert_query="Java OR Kotlin",
                             raw_text_preview=json.dumps(meta, ensure_ascii=False), content_completeness="MINIMAL")


def test_route_never_invents_scores_and_keeps_safeguards():
    result = route_hh_vacancy(_hh_vacancy("Senior Java Developer"), constraints=CONSTRAINTS)
    assert result.disposition == HH_CHECK_MANUALLY
    evaluation = result.evaluation
    assert evaluation.match_percentage is None and evaluation.gaps == [] and evaluation.matched_points == []
    assert evaluation.decision.value == "POTENTIAL_MATCH"  # never STRONG from a title
    assert any("Salary (HH notification)" in i for i in evaluation.info_items)
    assert any("not a stated requirement" in i for i in evaluation.info_items)
    assert route_hh_vacancy(_hh_vacancy("Senior Java Developer"), constraints=CONSTRAINTS,
                            domain_reason="gambling").disposition == "SKIP"
    assert route_hh_vacancy(_hh_vacancy("Backend Developer (gamedev)", company="MadOut Games"),
                            constraints=CONSTRAINTS).disposition == "RETAIN"
    # A city is not a restriction and the board domain is not a country.
    assert not result.feasibility.geographic_restriction_verified
    assert result.feasibility.remote_type == "unknown"


# ------------------------------------------- pipeline, delivery and isolation


class _Env:
    def __init__(self, tmp_path, monkeypatch):
        self.db = tmp_path / "jobs.db"
        monkeypatch.setattr(cli, "TelegramDeliveryStorage", lambda *a, **k: TelegramDeliveryStorage(db_path=self.db))
        monkeypatch.setattr(cli, "load_candidate_constraints", lambda *a, **k: CONSTRAINTS)
        monkeypatch.setattr(cli, "load_domain_policy", lambda *a, **k: DomainPolicy())
        monkeypatch.setattr(cli, "_priority_companies", lambda: {})
        self.deliveries = TelegramDeliveryStorage(db_path=self.db)
        self.seen = SeenJobsStorage(db_path=self.db)
        self.pending = PendingVacancyStorage(db_path=self.db)
        self.sent: list = []
        self.fail = False

    def send_vacancy_card(self, card):
        if self.fail:
            from app.telegram.client import TelegramRequestError
            raise TelegramRequestError("synthetic outage")
        self.sent.append(card)
        return SimpleNamespace(message_id=len(self.sent))

    def cycle(self, vacancies, limit=20):
        class NoLLM:
            def analyze(self, *_a, **_k):
                raise AssertionError("HH cards must not call the LLM analyzer")
        self.pending.enqueue_many(vacancies)
        pipeline = cli._collect_pipeline_items(  # noqa: SLF001
            collectors=[cli.RuntimeCollector(name=SOURCE, collect_fn=lambda: self.pending.due(SOURCE))],
            safe_error_formatter=lambda source, exc: type(exc).__name__)
        cli._analyze_pipeline_items(analyzer=NoLLM(), seen_jobs=self.seen, pipeline=pipeline, limit=limit,  # noqa: SLF001
                                    skip_seen=True, mark_seen=True, domain_policy=DomainPolicy(),
                                    analysis_lookup=self.deliveries.get_prepare_cache, pending_store=self.pending)
        cli._deliver_pipeline_items(pipeline=pipeline, deliveries=self.deliveries, telegram_client=self,  # noqa: SLF001
                                    chat_id="general-chat")
        cli._settle_pending_items(pipeline=pipeline, pending_store=self.pending)  # noqa: SLF001
        pipeline.validate_accounting()
        return pipeline


def test_check_manually_card_goes_to_general_chat_without_llm_or_linkedin_quota(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    pipeline = env.cycle([_hh_vacancy("Senior Java Developer", external_id="ru-1"),
                          _hh_vacancy("Senior AQA Engineer (Java)", external_id="ru-2"),
                          _hh_vacancy("Backend Developer (gamedev)", external_id="ru-3")])
    (card,) = env.sent
    assert card.source == "he" and card.employment_route == HH_ROUTE and card.match_percentage is None
    assert HH_INFO in card.info_items and any("Salary" in i for i in card.info_items)
    assert env.deliveries.get_message_ref(source=SOURCE, external_id="ru-1", chat_id="general-chat")
    decisions = {i.vacancy.external_id: cli._final_delivery_decision(i, None)[0] for i in pipeline.items}  # noqa: SLF001
    assert decisions == {"ru-1": HH_CHECK_MANUALLY, "ru-2": "SKIP", "ru-3": "RETAIN"}
    assert env.deliveries.get_state(QUOTA_STATE_KEY) is None  # LinkedIn quota untouched
    assert env.pending.counts(SOURCE).total == 0
    counts = cli._hh_cycle_counts(pipeline)  # noqa: SLF001
    assert (counts["check_manually"], counts["prefiltered"], counts["retain"], counts["sent"]) == (1, 1, 1, 1)


def test_telegram_failure_keeps_entry_and_retries_without_duplicate(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.fail = True
    env.cycle([_hh_vacancy("Senior Java Developer")])
    assert env.seen.is_seen(SOURCE, "ru-1") and env.pending.counts(SOURCE).retrying == 1
    env.fail = False
    env.pending._clock = lambda: 10 ** 12  # noqa: SLF001 - past the backoff
    env.cycle([])
    env.cycle([])
    assert len(env.sent) == 1 and env.pending.counts(SOURCE).total == 0


def test_hh_never_uses_linkedin_manual_review_path():
    vacancy = _hh_vacancy("Senior Java Developer")
    result = route_hh_vacancy(vacancy, constraints=CONSTRAINTS)
    assessment = assess_manual_review(vacancy=vacancy, evaluation=result.evaluation, feasibility=result.feasibility,
                                      selection=result.selection, recommendation=result.recommendation)
    assert assessment.outcome == "NOT_APPLICABLE"


def test_hh_is_a_priority_lane_and_discovery_only_in_telegram():
    assert is_priority_market(_hh_vacancy("Senior Java Developer"))
    assert map_source_to_code(SOURCE) == "he" and map_code_to_source("he") == SOURCE
    buttons = [b.text for row in build_action_buttons(SOURCE, "ru-1", "https://hh.ru/vacancy/1") for b in row]
    assert not any("Prepare" in text for text in buttons) and "📎 Get resume" in buttons


def test_disabled_source_is_not_built_and_enabled_source_builds_without_network(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ImapCheckpointStorage", lambda *a, **k: ImapCheckpointStorage(db_path=tmp_path / "j.db"))
    settings = SimpleNamespace(
        linkedin_email_enabled=False, greenhouse_boards=[], habr_discovery_enabled=False, uzum_discovery_enabled=False,
        hh_email_enabled=False, hh_email_folder="HH Jobs", hh_email_bootstrap_lookback_days=2,
        hh_email_bootstrap_message_limit=50, hh_email_batch_size=100, linkedin_email_imap_host="imap.example.com",
        linkedin_email_imap_port=993, linkedin_email_username="person@example.com", linkedin_email_password="x",
        linkedin_email_imap_timeout_seconds=30.0, linkedin_email_collection_timeout_seconds=75.0)
    monkeypatch.setattr(cli, "_run_log", lambda *a, **k: None)
    pending = PendingVacancyStorage(db_path=tmp_path / "j.db")
    build = lambda: cli._build_runtime_collectors(settings=settings, analyzer=None, seen_jobs=None,  # noqa: SLF001
                                                  email_client=None, pending_store=pending)
    assert [c.name for c in build()] == []
    settings.hh_email_enabled = True
    (collector,) = build()
    assert collector.name == SOURCE and collector.hh_email is not None
    assert collector.hh_email._email_client.folder == "HH Jobs"  # noqa: SLF001


def test_replay_of_observed_alerts_matches_accepted_routing():
    from app.company_watch.domain_policy import excluded_domain_reason, load_domain_policy
    policy = load_domain_policy()  # repository config/discovery_policy.yaml
    report = HHEmailCollector(_ReplayClient([_raw(n) for n in FIXTURE_FILES]),
                              ReadOnlyImapCheckpointStorage(Path("/nonexistent.db")), None).preview()
    routed = {v.external_id: route_hh_vacancy(
        v, constraints=CONSTRAINTS,
        domain_reason=excluded_domain_reason(company=v.company or "", source=v.source, policy=policy)).disposition
        for v in report.vacancies}
    totals = {d: list(routed.values()).count(d) for d in set(routed.values())}
    assert (report.extracted, report.unique, totals) == (30, 29, {HH_CHECK_MANUALLY: 11, "RETAIN": 2, "SKIP": 16})
    assert routed["ru-139997487"] == "RETAIN"  # gamedev backend: generic, not gambling
    assert routed["ru-138797233"] == "RETAIN"  # Пеленг Java desktop: secondary, not delivered
    assert routed["ru-139991288"] == "SKIP"  # WHITEBIRD / Уайт Бёрд: crypto exchange
    assert routed["ru-139972923"] == HH_CHECK_MANUALLY  # System Architect (Java)


def test_whitebird_aliases_are_exact_and_trading_is_not_a_keyword_ban():
    from app.company_watch.domain_policy import excluded_domain_reason, load_domain_policy
    policy = load_domain_policy()
    for name in ("Уайт Бёрд", "Уайт Берд", "WHITEBIRD", "White Bird", "whitebird"):
        assert excluded_domain_reason(company=name, source=SOURCE, policy=policy)
    assert excluded_domain_reason(company="Пеленг", source=SOURCE, policy=policy) is None
    assert excluded_domain_reason(company="Acme Trading Systems", source=SOURCE, policy=policy) is None
    assert hh_title_decision("Senior Java Developer (Trading)").outcome == "CANDIDATE"


def test_hh_exception_does_not_lower_strong_threshold_for_other_sources(tmp_path, monkeypatch):
    from app.collectors.vacancy_collector import NormalizedVacancy
    from app.models import Decision, RecommendedCoverTemplate, RecommendedResume, VacancyEvaluation
    env = _Env(tmp_path, monkeypatch)

    class Potential:
        def analyze(self, *_a, **_k):
            return VacancyEvaluation(decision=Decision.POTENTIAL_MATCH, summary="s",
                                     recommended_resume=RecommendedResume.JAVA,
                                     recommended_cover_template=RecommendedCoverTemplate.GENERIC)

    nz = NormalizedVacancy(source="linkedin-email", external_id="li-1", title="Senior Java Developer",
                           company="Acme", location="Auckland, New Zealand", employment=None, description="",
                           url="https://www.linkedin.com/jobs/view/1/", published_at=None,
                           content_completeness="PARTIAL")
    pipeline = cli._collect_pipeline_items(  # noqa: SLF001
        collectors=[cli.RuntimeCollector(name="linkedin-email", collect_fn=lambda: [nz])],
        safe_error_formatter=lambda source, exc: type(exc).__name__)
    cli._analyze_pipeline_items(analyzer=Potential(), seen_jobs=env.seen, pipeline=pipeline, limit=20,  # noqa: SLF001
                                skip_seen=True, mark_seen=False, domain_policy=DomainPolicy(),
                                telegram_min_match="STRONG")
    (item,) = [i for i in pipeline.items if i.vacancy]
    assert item.delivery_selection.disposition == "ROUTINE" and not item.telegram_eligible
    assert not item.manual_review
    assert cli._final_delivery_decision(item, None)[0] == "BELOW_MIN_MATCH"  # noqa: SLF001


# ------------------------------------------------------- HH mark-as-read


def _alerts():
    return [_raw(name, uid=str(uid)) for uid, name in enumerate(FIXTURE_FILES, start=11)]


def _marking_collector(tmp_path, client, mark_as_read=True):
    db = tmp_path / "jobs.db"
    return HHEmailCollector(client, ImapCheckpointStorage(db_path=db), PendingVacancyStorage(db_path=db),
                            mark_as_read=mark_as_read)


def test_mark_as_read_defaults_to_false(tmp_path):
    client = _ReplayClient(_alerts(), checkpoint_after=15)
    _collector(tmp_path, client).collect()
    assert client.marked == []
    from app.config import Settings
    assert Settings.model_fields["hh_email_mark_as_read"].default is False


def test_enabled_marks_processed_alerts_only_after_backlog_and_checkpoint(tmp_path):
    db = tmp_path / "jobs.db"
    state = {}

    def on_mark():
        state["pending"] = PendingVacancyStorage(db_path=db).counts(SOURCE).total
        state["checkpoint"] = _checkpoint(tmp_path).last_uid

    client = _ReplayClient(_alerts(), checkpoint_after=15, on_mark=on_mark)
    collector = _marking_collector(tmp_path, client)
    collector.collect()
    assert client.marked == [(["11", "12", "13", "14", "15"], "77")]
    assert state == {"pending": 29, "checkpoint": 15}
    assert collector.last_report.marked_read == 5


def test_duplicate_only_notification_is_marked(tmp_path):
    _marking_collector(tmp_path, _ReplayClient(_alerts(), checkpoint_after=15)).collect()
    client = _ReplayClient([_raw("moscow", uid="16")], checkpoint_after=16)
    collector = _marking_collector(tmp_path, client)
    collector.collect()
    assert collector.last_report.newly_pending == 0 and client.marked == [(["16"], "77")]


def test_parse_failure_is_not_marked_and_persistence_failure_marks_nothing(tmp_path):
    broken = _synthetic(unsubscribe="<null/applicant/autosearch-unsubscribe.xml?vss=1>", body="<p>no vacancies</p>")
    client = _ReplayClient([_raw("cis", uid="21"), broken], checkpoint_after=22)
    _marking_collector(tmp_path, client).collect()
    assert client.marked == [(["21"], "77")]  # the email without parsed vacancies stays unread

    client = _ReplayClient([_raw("ai", uid="31")], checkpoint_after=31)
    (tmp_path / "second").mkdir()
    collector = _marking_collector(tmp_path / "second", client)

    def fail(_vacancies):
        raise RuntimeError("disk full")

    collector._pending.enqueue_many = fail  # noqa: SLF001
    with pytest.raises(RuntimeError):
        collector.collect()
    assert client.marked == []


def test_flag_failure_keeps_vacancies_and_does_not_duplicate(tmp_path, caplog):
    from app.collectors.email_imap_client import EmailConnectionError
    client = _ReplayClient(_alerts(), checkpoint_after=15, mark_error=EmailConnectionError("IMAP connection failed."))
    collector = _marking_collector(tmp_path, client)
    with caplog.at_level("WARNING"):
        due = collector.collect()
    assert len(due) == 29 and _checkpoint(tmp_path).last_uid == 15
    assert collector.last_report.mark_read_failed == 5 and "HH mark-as-read failed" in caplog.text
    again = _marking_collector(tmp_path, _ReplayClient([], checkpoint_after=15))
    assert len(again.collect()) == 29 and again.last_report.newly_pending == 0


def test_preview_never_marks_even_when_enabled(tmp_path):
    client = _ReplayClient(_alerts(), checkpoint_after=15)
    collector = HHEmailCollector(client, ReadOnlyImapCheckpointStorage(db_path=tmp_path / "none.db"), None,
                                 mark_as_read=True)
    assert collector.preview().unique == 29 and client.marked == []


class _MarkAdapter(_Adapter):
    def close(self):
        self.calls.append(("close",))
        return ("OK", [])

    def logout(self):
        self.calls.append(("logout",))
        return ("BYE", [])


def test_real_client_flags_only_the_saved_search_alert_and_never_moves_or_expunges(tmp_path):
    adapter = _MarkAdapter({7: (FIXTURES / FIXTURE_FILES["ai"]).read_bytes(), 8: bytes(_synthetic().email_message)})
    db = tmp_path / "jobs.db"
    collector = HHEmailCollector(_client(adapter), ImapCheckpointStorage(db_path=db),
                                 PendingVacancyStorage(db_path=db), mark_as_read=True)
    collector.collect()
    stores = [c for c in adapter.calls if c[0] == "store"]
    assert stores == [("store", "7", "+FLAGS", "(\\Seen)")]  # confirmation code (UID 8) untouched
    after_store = adapter.calls[adapter.calls.index(stores[0]):]
    assert ("close",) not in after_store  # CLOSE on a read-write mailbox could expunge
    assert not [c for c in adapter.calls if c[0] in {"copy", "move", "expunge"}]
    assert adapter.fetch_specs() == [FETCH_PEEK, FETCH_PEEK]  # collection itself stays read-only


def test_uidvalidity_change_before_flagging_refuses(tmp_path):
    from app.collectors.email_imap_client import EmailMessageError
    adapter = _MarkAdapter({7: b""}, uidvalidity="78")
    with pytest.raises(EmailMessageError):
        _client(adapter).mark_messages_seen(["7"], expected_uidvalidity="77")
    assert not [c for c in adapter.calls if c[0] == "store"]


def test_hh_and_linkedin_mark_as_read_are_independent(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ImapCheckpointStorage", lambda *a, **k: ImapCheckpointStorage(db_path=tmp_path / "j.db"))
    base = dict(hh_email_folder="HH Jobs", hh_email_bootstrap_lookback_days=2, hh_email_bootstrap_message_limit=50,
                hh_email_batch_size=100, linkedin_email_imap_host="imap.example.com", linkedin_email_imap_port=993,
                linkedin_email_username="person@example.com", linkedin_email_password="x",
                linkedin_email_imap_timeout_seconds=30.0, linkedin_email_collection_timeout_seconds=75.0)
    hh_off = cli._build_hh_email_collector(  # noqa: SLF001
        settings=SimpleNamespace(**base, linkedin_email_mark_as_read=True, hh_email_mark_as_read=False),
        pending_store=None)
    hh_on = cli._build_hh_email_collector(  # noqa: SLF001
        settings=SimpleNamespace(**base, linkedin_email_mark_as_read=False, hh_email_mark_as_read=True),
        pending_store=None)
    assert hh_off._mark_as_read is False and hh_on._mark_as_read is True  # noqa: SLF001
    for collector in (hh_off, hh_on):  # the read path never marks, whatever either setting says
        assert collector._email_client._marks_read() is False  # noqa: SLF001
