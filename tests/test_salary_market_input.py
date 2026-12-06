"""Salary market resolution and Telegram market input. Synthetic data; the LLM is mocked."""
from __future__ import annotations

import json
import sqlite3

import pytest

import app.cli as cli
from app.salary_estimates import SalaryRecommendation, parse_approximate
from app.salary_market import SalaryMarket, compensation_terms, parse_market_input, resolve_market
from app.telegram.client import map_source_to_code, parse_callback_data
from tests.test_standalone_cover_letter import CHAT, Env

SRC, VID = "linkedin-email", "v1"


# --- market resolution -------------------------------------------------------

def _market(**kw) -> SalaryMarket | None:
    return resolve_market(**{"location": None, **kw}).market


def test_structured_location_decides_the_market():
    market = _market(location="Berlin, Germany (Hybrid)")
    assert (market.code, market.currency, market.source) == ("DE", "EUR", "location")


def test_description_employment_statement_decides_when_location_is_vague():
    market = _market(location="Remote", descriptions=("We are a remote-first team. You must be based in Poland.",))
    assert (market.code, market.source) == ("PL", "description")


@pytest.mark.parametrize("text", [
    "We are headquartered in San Francisco with offices in London. This role is open to candidates in Spain.",
    "Our customers are in Germany and the United States. Location: Lisbon, Portugal.",
    "Founded in Berlin, we operate in 20 countries. Work remotely from Spain.",
])
def test_headquarters_customers_and_operations_never_decide_the_market(text):
    assert _market(location="Remote", descriptions=(text,)).code in {"ES", "PT"}


def test_incidental_country_mentions_alone_do_not_decide_the_market():
    assert _market(location="Remote", descriptions=("Our headquarters are in Germany and customers in the US.",)) is None


def test_remote_alone_is_not_worldwide_but_anywhere_in_the_world_is():
    assert _market(location="Remote", descriptions=("Join our remote team building payments.",)) is None
    market = _market(location="Remote", descriptions=("Work from anywhere in the world. Contractor role.",))
    assert (market.kind, market.currency, market.contract) == ("worldwide", "USD", "contractor")


def test_region_restricted_remote_is_a_region_not_worldwide():
    market = _market(location="Remote", descriptions=("This position is remote within Europe.",))
    assert (market.kind, market.label, market.currency) == ("region", "Europe remote", "EUR")


def test_several_countries_give_one_specific_question():
    resolution = resolve_market(location="Auckland, New Zealand; Melbourne, Australia")
    assert resolution.market is None and "New Zealand или Australia" in resolution.question


@pytest.mark.parametrize("text, code, contract, period", [
    ("Germany", "DE", None, None), ("Германия", "DE", None, None), ("Poland, B2B", "PL", "b2b", None),
    ("Казахстан", "KZ", None, None), ("NZ, contractor, hourly", "NZ", "contractor", "hour"),
    ("UK, permanent", "GB", "employment", None), ("Польша, B2B, в месяц", "PL", "b2b", "month"),
    ("США, почасово", "US", None, "hour"), ("Нидерланды", "NL", None, None),
])
def test_manual_input_aliases_contracts_and_periods(text, code, contract, period):
    market, question, description = parse_market_input(text)
    assert (market.code, market.contract, market.period, question, description) == (code, contract, period, None, False)


@pytest.mark.parametrize("text, kind, currency", [("Worldwide remote", "worldwide", "USD"),
                                                  ("Europe remote", "region", "EUR"), ("По всему миру", "worldwide", "USD")])
def test_manual_input_worldwide_and_regions(text, kind, currency):
    market, _, _ = parse_market_input(text)
    assert (market.kind, market.currency) == (kind, currency)


@pytest.mark.parametrize("text", ["remote", "xyz", "Польша или Германия"])
def test_unclear_manual_input_gets_one_short_question(text):
    market, question, _ = parse_market_input(text)
    assert market is None and question and len(question) < 160


def test_part_time_workload_and_rates():
    assert compensation_terms("Part-time, 20 hours per week.") == {
        "contract": None, "period": None, "hours_per_week": 20, "part_time": True}
    assert compensation_terms("Part-time role")["period"] == "hour"  # unknown workload: a rate
    assert compensation_terms("Contract role, daily rate")["period"] == "day"


# --- fallback request and validation -----------------------------------------

def _request(market: SalaryMarket) -> dict:
    from datetime import date

    from app.salary_estimates import approximate_request, estimate_salary, load_benchmarks
    estimate = estimate_salary(title="Senior Backend Engineer", company="X", location=None, registry=load_benchmarks(),
                               today=date(2026, 12, 6), salary_market=market)
    return approximate_request(estimate, title="Senior Backend Engineer", company="X", location=None,
                               description="", market=market)


def test_worldwide_contractor_is_monthly_usd_and_permanent_is_annual():
    contractor = _request(parse_market_input("Worldwide remote, contractor")[0])
    assert (contractor["currency"], contractor["period"], contractor["market_kind"]) == ("USD", "month", "worldwide")
    rec = parse_approximate('{"amount": 5000, "currency": "USD", "period": "month", "basis": "unknown"}',
                            request=contractor)
    assert rec.line() == "5,000 USD/month, contractor rate" and "estimation convention" in rec.note
    assert _request(parse_market_input("Worldwide remote, permanent")[0])["period"] == "year"


def test_hourly_and_daily_contractor_rates():
    hourly = _request(parse_market_input("NZ, contractor, hourly")[0])
    assert (hourly["currency"], hourly["period"]) == ("NZD", "hour")
    rec = parse_approximate('{"amount": 118, "currency": "NZD", "period": "hour", "basis": "unknown"}', request=hourly)
    assert rec.line() == "120 NZD/hour, contractor rate" and rec.note == "Approximate market estimate — New Zealand."
    daily = _request(parse_market_input("UK, contractor, daily rate")[0])
    assert daily["period"] == "day"
    with pytest.raises(ValueError):  # a requested rate period is enforced
        parse_approximate('{"amount": 90000, "currency": "GBP", "period": "year", "basis": "gross"}', request=daily)


def test_part_time_with_known_workload_gives_a_monthly_figure_from_the_rate():
    request = _request(parse_market_input("Netherlands, part-time 20 hours per week")[0])
    assert request["period"] == "hour" and request["hours_per_week"] == 20
    rec = parse_approximate('{"amount": 50, "currency": "EUR", "period": "hour", "basis": "gross"}', request=request)
    assert rec.period == "month" and rec.amount == 4350 and "20 h/week" in rec.note


def test_b2b_invoice_is_never_shown_as_take_home():
    request = _request(parse_market_input("Germany, B2B")[0])
    rec = parse_approximate('{"amount": 7000, "currency": "EUR", "period": "month", "basis": "net"}', request=request)
    assert rec.line() == "7,000 EUR/month, B2B invoice excl. VAT"


def test_wrong_currency_is_rejected():
    request = _request(parse_market_input("Germany")[0])
    with pytest.raises(ValueError):
        parse_approximate('{"amount": 80000, "currency": "USD", "period": "year", "basis": "gross"}', request=request)


def test_old_cached_recommendations_stay_readable():
    old = json.dumps({"amount": 25000, "currency": "PLN", "period": "month", "basis": "net B2B invoice",
                      "source": "approximate", "note": "n"})
    assert SalaryRecommendation.from_json(old).line() == "25,000 PLN/month, B2B invoice excl. VAT"


# --- Telegram flow -------------------------------------------------------------

class SalaryEnv(Env):
    def __init__(self, tmp_path, monkeypatch, *, llm_answers=None):
        super().__init__(tmp_path, monkeypatch)
        self.llm_calls: list[dict] = []
        answers = list(llm_answers or [])

        def fake_llm(request):
            self.llm_calls.append(request)
            if answers:
                return answers.pop(0)
            return json.dumps({"amount": 80000, "currency": request["currency"],
                               "period": request["period"] or "year", "basis": "gross"})

        monkeypatch.setattr(cli, "_approximate_salary_with_llm", fake_llm)
        real = cli._salary_input_handler
        monkeypatch.setattr(cli, "_salary_input_handler",
                            lambda **kw: real(**{**kw, "schedule": lambda delay, job: self.timers.append(job)}))
        self.db = tmp_path / "db.sqlite"

    def add(self, *, location="Remote", description="Backend services in Java.", title="Senior Java Developer"):
        self.vacancy(SRC, VID, title=title, company="Synthetic", location=location, completeness="PARTIAL",
                     analysis_text=f"Title: {title}\nDescription:\n{description}\n")

    def salary(self, op=None, *, sender=CHAT):
        data = f"sal:{map_source_to_code(SRC)}:{VID}" + (f":{op}" if op else "")
        cli._process_callback_update(
            update={"callback_query": {"id": "cb", "data": data, "from": {"id": sender},
                                       "message": {"message_id": 42, "chat": {"id": CHAT}, "text": "card"}}},
            client=self.client, storage=self.storage, configured_chat_id=CHAT, application_prepare_cache=None,
            application_prepare_service=None)

    def results(self):
        return [t for t, _ in self.client.messages if t.startswith("💰")]

    def keys(self, prefix):
        with sqlite3.connect(self.db) as conn:
            return [k for (k,) in conn.execute("select key from telegram_state where key like ? and value != ''",
                                               (prefix + "%",))]


def test_salary_callbacks_accept_only_cancel_and_change_market():
    code = map_source_to_code(SRC)
    assert parse_callback_data(f"sal:{code}:v1:x")[3] == "x" and parse_callback_data(f"sal:{code}:v1:m")[3] == "m"
    assert parse_callback_data(f"sal:{code}:v1")[3] is None  # cards sent before this change keep working
    with pytest.raises(ValueError):
        parse_callback_data(f"sal:{code}:v1:go")


def test_unknown_market_opens_input_at_once_and_country_reply_computes(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    prompt = env.client._next
    text, kw = env.last()
    assert text.startswith("Укажите страну") and [b.text for r in kw["buttons"] for b in r] == ["✖️ Отмена"]
    assert env.llm_calls == [] and env.results() == []
    env.reply(None, "Poland, B2B", message_id=901)  # plain message, no reply or button needed
    env.fire()
    (result,) = env.results()
    assert env.llm_calls == []  # Poland B2B has a verified benchmark
    assert "PLN/month, B2B invoice excl. VAT" in result and "verified market benchmark" in result
    assert env.client.deleted == [901, prompt]  # input and prompt removed; the result stays


def test_benchmark_market_needs_no_llm_and_no_input(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add(location="Warsaw, Poland")
    env.salary()
    assert env.llm_calls == [] and "<code>27,000 PLN gross/month</code>" in env.results()[0]
    assert "verified market benchmark" in env.results()[0]


def test_stored_description_and_cover_letter_description_are_reused(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add(description="Backend services. You must be based in Germany.")
    env.salary()
    assert env.llm_calls[0]["country"] == "Germany" and not any(t.startswith("Укажите") for t, _ in env.client.messages)
    env2 = SalaryEnv(tmp_path / "b", monkeypatch)
    (tmp_path / "b").mkdir(exist_ok=True)
    env2.add(description="")
    env2.storage.set_state(f"cover_letter:{SRC}:{VID}", json.dumps({"description": "Location: Tallinn, Estonia. Hybrid."}))
    env2.salary()
    assert env2.llm_calls[0]["country"] == "Estonia"  # no request to paste the description again


def test_multipart_description_with_replies_to_the_prompt(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    prompt = env.client._next
    env.reply(prompt, "Senior Backend Engineer. We build payment systems for merchants across many markets. " * 3,
              message_id=901)
    env.reply(prompt, "This role is open to candidates in Spain. Permanent employment, full time, hybrid office.",
              message_id=902)
    assert env.llm_calls == []  # nothing before the debounce
    env.fire()
    (call,) = env.llm_calls
    assert call["country"] == "Spain" and call["contract_type"] == "employment"
    assert env.client.deleted[:2] == [901, 902]
    assert "Spain" in json.loads(env.storage.get_state(f"salary_input:{SRC}:{VID}"))["description"]


def test_description_without_country_asks_once_and_keeps_the_description(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    prompt = env.client._next
    env.reply(None, "We build payments. " * 15 + "Contractor role, hourly rate.", message_id=901)
    env.fire()
    assert env.llm_calls == [] and "не указана страна" in env.client.edits[-1][1]
    env.reply(None, "New Zealand", message_id=902)
    env.fire()
    (call,) = env.llm_calls
    assert (call["currency"], call["contract_type"], call["period"]) == ("NZD", "contractor", "hour")  # from the description
    assert prompt in env.client.deleted


def test_cancel_closes_input_and_keeps_messages(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    prompt = env.client._next
    env.salary("x")
    assert env.client.answers[-1] == "Ввод отменён" and env.client.edits[-1][0] == prompt
    env.reply(None, "Germany", message_id=901)
    env.fire()
    assert env.llm_calls == [] and env.client.deleted == []


def test_restart_recovery_finishes_the_stored_input(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    env.reply(None, "Germany", message_id=901)
    env.timers.clear()  # restart: the debounce timer is lost
    env.now[0] += 10
    env.salary()  # the next press finishes the stored input
    assert env.llm_calls[0]["country"] == "Germany" and 901 in env.client.deleted


def test_salary_and_cover_letter_inputs_never_consume_each_other(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.click(SRC, VID)  # Cover letter opens its description input
    cl_prompt = env.client._next
    env.now[0] += 1
    env.salary()  # Salary opens later: plain text now goes to Salary only
    env.reply(None, "Germany", message_id=901)
    env.fire()
    assert env.llm_calls[0]["country"] == "Germany" and env.calls == []  # no cover letter generated
    env.reply(cl_prompt, "Мы ищем Java-разработчика. Требования: Java 17, Spring Boot, PostgreSQL, микросервисы.",
              message_id=902)  # a reply to the Cover letter prompt goes to Cover letter
    env.fire()
    assert len(env.calls) == 1 and len(env.llm_calls) == 1


def test_reply_to_another_card_is_never_salary_input(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    env.reply(777, "Germany", message_id=901)
    assert env.timers == [] and env.llm_calls == []


def test_input_is_persisted_before_deletion_and_kept_when_storage_fails(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    real_set = env.storage.set_state

    def failing(key, value):
        if key.startswith("salary_input:"):
            raise OSError("disk full")
        return real_set(key, value)

    monkeypatch.setattr(env.storage, "set_state", failing)
    env.reply(None, "Germany", message_id=901)
    env.fire()
    assert env.client.deleted == [] and env.llm_calls == []


def test_failed_deletion_does_not_break_the_result(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()
    env.salary()
    env.client.fail_delete = True
    env.reply(None, "Germany", message_id=901)
    env.fire()
    assert len(env.results()) == 1


def test_failed_estimate_keeps_input_and_retries_without_pasting(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch, llm_answers=["not json"])
    env.add()
    env.salary()
    env.reply(None, "Germany", message_id=901)
    env.fire()
    assert env.results() == [] and "сохранены" in env.client.edits[-1][1]
    env.salary()  # retry: uses the saved market, no new input needed
    assert len(env.llm_calls) == 2 and "EUR" in env.results()[0]


def test_one_request_cache_reuse_and_market_correction(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add(location="Berlin, Germany")
    env.salary()
    env.salary()  # cached
    assert len(env.llm_calls) == 1 and env.results()[0] == env.results()[1]
    env.salary("m")  # change market
    env.reply(None, "Spain, B2B", message_id=901)
    env.fire()
    assert len(env.llm_calls) == 2 and env.llm_calls[1]["currency"] == "EUR"
    assert env.llm_calls[1]["contract_type"] == "b2b" and "B2B invoice excl. VAT" in env.results()[-1]
    assert len(env.keys("salary_estimate:")) == 2  # the German estimate is never reused for Spain B2B
    env.salary("m")
    env.reply(None, "Germany", message_id=902)
    env.fire()
    assert len(env.llm_calls) == 2 and env.results()[-1] == env.results()[0]  # back to Germany: cached


def test_employer_salary_takes_precedence_over_any_market(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add(location="Berlin, Germany", description="Salary: €70,000 - €80,000 per year gross. Backend services.")
    env.salary()
    assert env.llm_calls == [] and "employer's stated salary" in env.results()[0]


def test_salary_never_changes_delivery_routing_or_application_state(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add()

    def snapshot():
        with sqlite3.connect(env.db) as conn:
            return [conn.execute(f"select * from {t} order by 1").fetchall()
                    for t in ("telegram_deliveries", "application_history")]

    before = snapshot()
    env.salary()
    env.reply(None, "Worldwide remote", message_id=901)
    env.fire()
    assert snapshot() == before and env.llm_calls[0]["market_kind"] == "worldwide"


def test_employer_salary_is_shown_even_when_the_market_is_unknown(tmp_path, monkeypatch):
    env = SalaryEnv(tmp_path, monkeypatch)
    env.add(location="Remote", description="Compensation: $8,000 - $10,000 per month. Backend services.")
    env.salary()
    (result,) = env.results()
    assert env.llm_calls == [] and "employer's stated salary" in result
    assert not any(t.startswith("Укажите") for t, _ in env.client.messages)  # no market question needed


def test_concurrent_presses_make_one_llm_request(tmp_path, monkeypatch):
    import threading

    env = SalaryEnv(tmp_path, monkeypatch)
    env.add(location="Berlin, Germany")
    started, release = threading.Event(), threading.Event()

    def slow_llm(request):
        env.llm_calls.append(request)
        started.set()
        release.wait(timeout=5)
        return json.dumps({"amount": 80000, "currency": "EUR", "period": "year", "basis": "gross"})

    monkeypatch.setattr(cli, "_approximate_salary_with_llm", slow_llm)
    first = threading.Thread(target=env.salary)
    first.start()
    assert started.wait(timeout=5)
    env.salary()  # a second press while the first request is running
    assert env.client.answers[-1] == "Оценка уже рассчитывается."
    release.set()
    first.join(timeout=5)
    assert len(env.llm_calls) == 1 and len(env.results()) == 1


@pytest.mark.parametrize("text", [
    "We build a B2B SaaS platform with 2M monthly active users. Smart contracts experience is a plus.",
    "Our annual revenue doubled. Permanent residents and visa holders welcome.",
    "Contract testing with Pact; monthly releases.",
])
def test_business_model_and_product_wording_is_not_compensation(text):
    terms = compensation_terms(text)
    assert (terms["contract"], terms["period"]) == (None, None)


@pytest.mark.parametrize("text, contract, period", [
    ("Cooperation on a B2B contract, paid monthly.", "b2b", "month"),
    ("Umowa B2B lub UoP.", "b2b", None),
    ("CONTRACT - Senior Java Developer | 6 Month Contract. Daily rate negotiable.", "contractor", "day"),
    ("Permanent position, salary up to 90,000 per year.", "employment", "year"),
    ("Оформление через ИП, оплата в месяц.", "b2b", "month"),
    ("Hourly rate: NZ$110-130 per hour.", "contractor", "hour"),
])
def test_explicit_compensation_wording_in_descriptions(text, contract, period):
    terms = compensation_terms(text)
    assert (terms["contract"], terms["period"]) == (contract, period)
