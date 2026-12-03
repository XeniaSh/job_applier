"""deliver-stored-vacancy: one stored vacancy, current safeguards, normal delivery path (synthetic, mocked Telegram)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import app.cli as cli
import app.stored_delivery as sd
from app.collectors.vacancy_collector import NormalizedVacancy
from app.company_watch.analysis_cache import vacancy_description_hash
from app.models import Decision
from app.storage.imap_checkpoint import ImapCheckpointStorage
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import _CONNECTION_FAILED_DESCRIPTION, TelegramRequestError
from tests.test_hh_email_discovery import _hh_vacancy
from tests.test_linkedin_manual_review import _evaluation

CHAT = "chat-1"
QUOTA = '{"day": "2026-12-04", "identities": ["linkedin-email:x"], "carryover": []}'


def _habr(external_id="1000163829", title="Разработчик на Java в команду B2B-платформы"):
    return NormalizedVacancy(source="habr", external_id=external_id, title=title, company="Яндекс",
                             location="Москва (Россия)", employment="Полный рабочий день",
                             description="RSS summary:\nJava, Spring, PostgreSQL. Опыт от 3 лет.",
                             url=f"https://career.habr.com/vacancies/{external_id}",
                             published_at="2026-11-23T07:27:09+00:00", content_completeness="FULL")


def _linkedin(external_id, title, location):
    return NormalizedVacancy(source="linkedin-email", external_id=external_id, title=title, company="Datacom",
                             location=location, employment=None, description="",
                             url=f"https://www.linkedin.com/jobs/view/{external_id}/",
                             published_at="2026-11-26T00:13:55+00:00", content_completeness="PARTIAL")


class _World:
    def __init__(self, tmp_path, monkeypatch):
        self.db = tmp_path / "jobs.db"
        self.storage = TelegramDeliveryStorage(db_path=self.db)
        ImapCheckpointStorage(db_path=self.db).save(source="linkedin-email", account_key="a", folder="LinkedIn Jobs",
                                                    last_uid=1760, uidvalidity="7")
        self.storage.set_state("linkedin_manual_review_quota", QUOTA)
        self.sent, self.error, self.calls = [], None, 0
        monkeypatch.setattr(cli, "TelegramDeliveryStorage", lambda *a, **k: TelegramDeliveryStorage(db_path=self.db))
        monkeypatch.setattr(cli, "_priority_companies", lambda: {})
        monkeypatch.setattr(cli, "Settings", lambda *a, **k: SimpleNamespace())
        monkeypatch.setattr(cli, "_telegram_destination_chat_id", lambda settings, *a: CHAT)
        world = self

        class Client:
            def send_vacancy_card(self, card):
                world.calls += 1
                if world.error is not None:
                    raise world.error
                world.sent.append(card)
                return SimpleNamespace(message_id=77)

        monkeypatch.setattr(cli, "_telegram_client_for", lambda settings, *a: Client())

    def seed(self, vacancy, evaluation, *, status=None):
        snapshot = {"external_id": vacancy.external_id, "description_hash": vacancy_description_hash(vacancy)}
        self.storage.save_prepare_cache(
            source=vacancy.source, external_id=vacancy.external_id, evaluation_json=evaluation.model_dump_json(),
            analysis_text=vacancy.to_analysis_text(), title=vacancy.title, company=vacancy.company,
            location=vacancy.location, url=vacancy.url, content_completeness=vacancy.content_completeness,
            snippet=vacancy.snippet, alert_query=vacancy.alert_query, visible_text=vacancy.raw_text_preview,
            vacancy_json=json.dumps(snapshot))
        self.storage.upsert_application_history(source=vacancy.source, external_id=vacancy.external_id,
                                                title=vacancy.title, company=vacancy.company,
                                                location=vacancy.location, url=vacancy.url,
                                                decision=evaluation.decision.value, decision_reason="r",
                                                recommended_resume="java")
        if status:
            self.storage.mark_history_status(source=vacancy.source, external_id=vacancy.external_id, status=status,
                                             timestamp_field="applied_at" if status == "APPLIED" else "skipped_at")

    def run(self, *args):
        return CliRunner().invoke(cli.app, ["deliver-stored-vacancy", "--db", str(self.db), *args])

    def digest(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()

    def delivery(self, source, external_id):
        with sqlite3.connect(self.db) as conn:
            return conn.execute("select message_id, status from telegram_deliveries where source=? and external_id=?",
                                (source, external_id)).fetchall()

    def untouched(self):
        with sqlite3.connect(self.db) as conn:
            checkpoint = conn.execute("select last_uid, uidvalidity from imap_checkpoints").fetchall()
        return checkpoint == [(1760, "7")] and self.storage.get_state("linkedin_manual_review_quota") == QUOTA


HH_TITLE = "Java Spring (Финтех)"


def _seed_hh(world, title=HH_TITLE, external_id="ru-140014326", **kw):
    vacancy = _hh_vacancy(title, external_id=external_id, company="Decart IT-production",
                          location="Saint Petersburg")
    world.seed(vacancy, _evaluation(Decision.POTENTIAL_MATCH, "title-only"), **kw)
    return vacancy


def test_dry_run_is_strictly_read_only_and_reports_unknowns(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world)
    before = world.digest()
    result = world.run("--source", "hh-email", "--id", "ru-140014326")  # dry run is the default
    assert result.exit_code == 0, result.output
    assert "ELIGIBLE" in result.output and "publication date unknown" in result.output
    assert "availability: unknown" in result.output and "Dry run: nothing was written or sent." in result.output
    assert world.digest() == before and world.calls == 0


def test_reconstruction_from_stored_state_and_tamper_refusal(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    original = _seed_hh(world)
    stored = sd.load_stored_vacancy(world.db, "hh-email", "ru-140014326")
    assert (stored.vacancy.title, stored.vacancy.company, stored.vacancy.location, stored.vacancy.url) == \
        (original.title, original.company, original.location, original.url)
    assert stored.vacancy.raw_text_preview == original.raw_text_preview and stored.first_seen_at
    with sqlite3.connect(world.db) as conn:
        conn.execute("update vacancy_prepare_cache set title = 'Changed' where external_id = 'ru-140014326'")
    result = world.run("--source", "hh-email", "--id", "ru-140014326")
    assert result.exit_code == 2 and "does not reproduce" in result.output
    assert world.run("--source", "uzum", "--id", "1").exit_code == 2


@pytest.mark.parametrize("title,reason", [
    ("Auto QA-инженер (Java)", "current HH route is SKIP"),
    ("Java-разработчик (Japanese speaking)", "language exclusion"),
])
def test_current_safeguards_are_reapplied(tmp_path, monkeypatch, title, reason):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world, title=title)
    result = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert result.exit_code == 1 and reason in result.output and world.calls == 0


@pytest.mark.parametrize("status,delivered", [(None, True), ("APPLIED", False), ("SKIPPED", False)])
def test_delivered_applied_and_skipped_are_rejected(tmp_path, monkeypatch, status, delivered):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world, status=status)
    if delivered:
        world.storage.save_sent(source="hh-email", external_id="ru-140014326", chat_id=CHAT, message_id=5)
    result = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert result.exit_code == 1 and "NOT ELIGIBLE" in result.output and world.calls == 0


def test_concurrent_delivery_is_prevented_by_the_claim(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world)
    assert sd.claim_delivery(world.db, "hh-email", "ru-140014326", CHAT) is True
    # The running service now sees the identity as delivered and will not send it.
    assert world.storage.get_message_ref(source="hh-email", external_id="ru-140014326", chat_id=CHAT) is not None
    assert sd.claim_delivery(world.db, "hh-email", "ru-140014326", CHAT) is False
    sd.release_claim(world.db, "hh-email", "ru-140014326", CHAT)

    original = sd.claim_delivery

    def service_wins(db, source, external_id, chat):  # the service delivers between assessment and claim
        world.storage.save_sent(source=source, external_id=external_id, chat_id=chat, message_id=9)
        return original(db, source, external_id, chat)

    monkeypatch.setattr(sd, "claim_delivery", service_wins)
    result = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert result.exit_code == 1 and "already delivered" in result.output and world.calls == 0
    assert world.delivery("hh-email", "ru-140014326") == [(9, "SENT")]


def test_successful_send_is_recorded_through_the_normal_path(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world)
    result = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert result.exit_code == 0, result.output
    assert world.delivery("hh-email", "ru-140014326") == [(77, "SENT")]
    assert world.storage.get_history_status("hh-email", "ru-140014326") == "SENT"
    assert world.sent[0].employment_route == cli.HH_ROUTE and world.untouched()
    assert any("current availability is unconfirmed" in i for i in world.sent[0].info_items)
    again = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert again.exit_code == 1 and world.calls == 1  # never re-sent


def test_definite_failure_releases_the_claim(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world)
    world.error = TelegramRequestError("bad request", method="sendMessage", http_status=400, error_code=400)
    result = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert result.exit_code == 1 and "claim released" in result.output
    assert world.delivery("hh-email", "ru-140014326") == [] and world.untouched()
    world.error = TelegramRequestError("x", method="sendMessage", description=_CONNECTION_FAILED_DESCRIPTION)
    assert world.run("--source", "hh-email", "--id", "ru-140014326", "--send").exit_code == 1
    assert world.delivery("hh-email", "ru-140014326") == []


@pytest.mark.parametrize("description", ["timeout", "network failure"])
def test_ambiguous_send_keeps_the_claim_and_is_never_retried(tmp_path, monkeypatch, description):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world)
    world.error = TelegramRequestError("x", method="sendMessage", description=description)
    result = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert result.exit_code == 3 and "AMBIGUOUS" in result.output and world.calls == 1
    assert world.delivery("hh-email", "ru-140014326") == [(0, sd.STATUS_UNCERTAIN)]
    world.error = None
    assert world.run("--source", "hh-email", "--id", "ru-140014326", "--send").exit_code == 1
    assert world.calls == 1 and world.untouched()


def test_habr_potential_needs_a_vacancy_specific_override(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    world.seed(_habr(), _evaluation(Decision.POTENTIAL_MATCH, "Backend role matches partially."))
    blocked = world.run("--source", "habr", "--id", "1000163829")
    assert blocked.exit_code == 1 and "below the STRONG delivery threshold" in blocked.output
    assert world.run("--source", "habr", "--id", "1000163829", "--allow-potential-for", "999").exit_code == 2
    result = world.run("--source", "habr", "--id", "1000163829", "--allow-potential-for", "1000163829", "--send")
    assert result.exit_code == 0, result.output
    card = world.sent[0]
    assert "user-approved recovery (POTENTIAL below the STRONG threshold)" in card.employment_route
    assert any("publication date (Habr RSS): 2026-11-23" in i and "availability is unconfirmed" in i
               for i in card.info_items)


def test_closed_or_expired_habr_vacancy_is_rejected(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    world.seed(_habr(), _evaluation(Decision.POTENTIAL_MATCH, "partial"))
    (tmp_path / "habr").mkdir()
    (tmp_path / "habr" / "details.json").write_text(json.dumps({"entries": {
        "https://career.habr.com/vacancies/1000163829": {"expired": True, "completeness": "UNAVAILABLE"}}}))
    result = world.run("--source", "habr", "--id", "1000163829", "--allow-potential-for", "1000163829", "--send")
    assert result.exit_code == 1 and "closed or expired" in result.output and world.calls == 0


def test_lead_override_is_vacancy_specific_and_junior_is_never_overridable(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    title = "CONTRACT - Technical Lead - Java / Spring Boot | Auckland | 12 Months"
    world.seed(_linkedin("4494482053", title, "Auckland (Hybrid)"),
               _evaluation(Decision.POTENTIAL_MATCH, "Backend signal is present, but the stack is unclear."))
    no_override = world.run("--source", "linkedin-email", "--id", "4494482053")
    assert no_override.exit_code == 1 and "lead/manager role" in no_override.output
    lead_only = world.run("--source", "linkedin-email", "--id", "4494482053", "--allow-lead-for", "4494482053")
    assert lead_only.exit_code == 1 and "below the STRONG delivery threshold" in lead_only.output
    both = world.run("--source", "linkedin-email", "--id", "4494482053", "--allow-lead-for", "4494482053",
                     "--allow-potential-for", "4494482053")
    assert both.exit_code == 0 and "Lead/Tech Lead title accepted for this vacancy only" in both.output
    assert "publication date unknown (LinkedIn alert email received 2026-11-26)" in both.output

    world.seed(_linkedin("j1", "Junior Java Developer", "Auckland"), _evaluation(Decision.STRONG_MATCH, "Java"))
    junior = world.run("--source", "linkedin-email", "--id", "j1", "--allow-lead-for", "j1")
    assert junior.exit_code == 1 and "JUNIOR" in junior.output


def test_language_guard_cannot_be_overridden(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    world.seed(_linkedin("m1", "Java Backend Engineer - Mandarin Speaking", "Auckland, New Zealand (On-site)"),
               _evaluation(Decision.STRONG_MATCH, "Explicit Java + backend signals in title"))
    result = world.run("--source", "linkedin-email", "--id", "m1", "--allow-potential-for", "m1", "--send")
    assert result.exit_code == 1 and "Mandarin" in result.output and world.calls == 0


def _strip_hash(world, external_id, **changes):
    with sqlite3.connect(world.db) as conn:
        raw = conn.execute("select vacancy_json from vacancy_prepare_cache where external_id = ?",
                           (external_id,)).fetchone()[0]
        snapshot = {k: v for k, v in json.loads(raw).items() if k != "description_hash"}
        snapshot.update(changes)
        conn.execute("update vacancy_prepare_cache set vacancy_json = ? where external_id = ?",
                     (json.dumps(snapshot), external_id))


def test_legacy_snapshot_without_hash_needs_agreeing_fields(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    vacancy = _linkedin("4494482053", "CONTRACT - Technical Lead - Java / Spring Boot | Auckland | 12 Months",
                        "Auckland (Hybrid)")
    world.seed(vacancy, _evaluation(Decision.POTENTIAL_MATCH, "Backend signal is present."))
    _strip_hash(world, "4494482053", title=vacancy.title, company=vacancy.company, location=vacancy.location,
                url=vacancy.url)
    args = ("--source", "linkedin-email", "--id", "4494482053", "--allow-lead-for", "4494482053",
            "--allow-potential-for", "4494482053")
    ok = world.run(*args)
    assert ok.exit_code == 0 and "legacy snapshot without hash" in ok.output
    _strip_hash(world, "4494482053", location="Wellington")  # disagreeing legacy snapshot
    refused = world.run(*args)
    assert refused.exit_code == 2 and "does not match its stored fields" in refused.output


# --- Shared send ownership between the normal delivery path and recovery ------------

def _pipeline_item(world, external_id="ru-140014326"):
    from app.company_watch.hh_route import route_hh_vacancy
    from tests.test_hh_email_discovery import CONSTRAINTS

    vacancy = _seed_hh(world, external_id=external_id)
    route = route_hh_vacancy(vacancy, constraints=CONSTRAINTS)
    item = cli.PipelineItem(source="hh-email", vacancy=vacancy, identity=f"hh-email:{external_id}",
                            storage_source="hh-email", storage_external_id=external_id,
                            analysis_result=route.evaluation, feasibility=route.feasibility,
                            recommendation=route.recommendation, delivery_selection=route.selection,
                            telegram_eligible=True, manual_review=True)
    return item


class _ServiceClient:
    def __init__(self, on_send=None, error=None):
        self.cards, self.on_send, self.error = [], on_send, error

    def send_vacancy_card(self, card):
        if self.on_send:
            self.on_send()
        if self.error:
            raise self.error
        self.cards.append(card)
        return SimpleNamespace(message_id=88)


def test_normal_path_claims_before_sending_so_recovery_cannot_duplicate(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    item = _pipeline_item(world)
    seen = {}
    # While the service is inside its Telegram call, recovery tries to reserve the same identity.
    client = _ServiceClient(on_send=lambda: seen.setdefault(
        "recovery_claim", sd.claim_delivery(world.db, "hh-email", "ru-140014326", CHAT)))
    cli._deliver_pipeline_items(pipeline=cli.PipelineResult(items=[item]), deliveries=world.storage,  # noqa: SLF001
                                telegram_client=client, chat_id=CHAT)
    assert seen["recovery_claim"] is False and item.telegram_delivered and len(client.cards) == 1
    assert world.delivery("hh-email", "ru-140014326") == [(88, "SENT")]
    result = world.run("--source", "hh-email", "--id", "ru-140014326", "--send")
    assert result.exit_code == 1 and world.calls == 0  # a stale eligibility check cannot send again


def test_recovery_claim_makes_the_normal_path_skip(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    item = _pipeline_item(world)
    assert sd.claim_delivery(world.db, "hh-email", "ru-140014326", CHAT)
    client = _ServiceClient()
    cli._deliver_pipeline_items(pipeline=cli.PipelineResult(items=[item]), deliveries=world.storage,  # noqa: SLF001
                                telegram_client=client, chat_id=CHAT)
    assert client.cards == [] and item.telegram_already_delivered and not item.telegram_delivered
    assert world.delivery("hh-email", "ru-140014326") == [(0, sd.STATUS_PENDING)]


def test_normal_path_failure_releases_its_claim_for_a_later_cycle(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    item = _pipeline_item(world)
    failing = _ServiceClient(error=TelegramRequestError("x", method="sendMessage", http_status=502, error_code=502))
    cli._deliver_pipeline_items(pipeline=cli.PipelineResult(items=[item]), deliveries=world.storage,  # noqa: SLF001
                                telegram_client=failing, chat_id=CHAT)
    assert world.delivery("hh-email", "ru-140014326") == []
    retry = _pipeline_item(world)
    cli._deliver_pipeline_items(pipeline=cli.PipelineResult(items=[retry]), deliveries=world.storage,  # noqa: SLF001
                                telegram_client=_ServiceClient(), chat_id=CHAT)
    assert retry.telegram_delivered and world.delivery("hh-email", "ru-140014326") == [(88, "SENT")]


def test_only_stale_normal_claims_are_taken_over(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world)
    old = "2026-01-01T00:00:00+00:00"
    for status, expected in (("SEND_PENDING", True), (sd.STATUS_PENDING, False), (sd.STATUS_UNCERTAIN, False)):
        with sqlite3.connect(world.db) as conn:
            conn.execute("delete from telegram_deliveries")
            conn.execute("insert into telegram_deliveries (source, external_id, chat_id, message_id, sent_at, status) "
                         "values ('hh-email', 'ru-140014326', ?, 0, ?, ?)", (CHAT, old, status))
        assert world.storage.claim_send(source="hh-email", external_id="ru-140014326", chat_id=CHAT) is expected
    fresh = world.storage
    fresh.release_send_claim(source="hh-email", external_id="ru-140014326", chat_id=CHAT)
    assert world.delivery("hh-email", "ru-140014326") == [(0, sd.STATUS_UNCERTAIN)]  # never released by the service
    with sqlite3.connect(world.db) as conn:
        conn.execute("delete from telegram_deliveries")
    assert fresh.claim_send(source="hh-email", external_id="ru-140014326", chat_id=CHAT)
    assert not fresh.claim_send(source="hh-email", external_id="ru-140014326", chat_id=CHAT)  # recent: kept


def test_claims_are_not_counted_as_sent_in_history(tmp_path, monkeypatch):
    world = _World(tmp_path, monkeypatch)
    _seed_hh(world)
    world.error = TelegramRequestError("x", method="sendMessage", description="timeout")
    assert world.run("--source", "hh-email", "--id", "ru-140014326", "--send").exit_code == 3
    with sqlite3.connect(world.db) as conn:
        history = conn.execute("select current_status, sent_at from application_history "
                               "where external_id = 'ru-140014326'").fetchone()
    assert history == ("FOUND", None)  # application statistics read history: not a delivery
    assert world.delivery("hh-email", "ru-140014326") == [(0, sd.STATUS_UNCERTAIN)]
