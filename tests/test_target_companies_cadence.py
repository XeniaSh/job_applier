"""Independent Target Companies cadence: at most one run per interval, never overlapping."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import app.cli as cli
from app.config import Settings
from app.storage.telegram_delivery import TelegramDeliveryStorage

KEY = cli.TARGET_COMPANIES_LAST_ATTEMPT_KEY


class _Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def world(tmp_path, monkeypatch):
    storage = TelegramDeliveryStorage(tmp_path / "jobs.db")
    calls: list[dict] = []

    def fake_cycle(**kwargs):
        calls.append(kwargs)
        return "ran"

    monkeypatch.setattr(cli, "_run_target_companies_cycle", fake_cycle)
    clock = _Clock()
    settings = SimpleNamespace(target_companies_enabled=True, target_companies_interval_seconds=3600)

    def run(**overrides):
        return cli._maybe_run_target_companies_cycle(  # noqa: SLF001
            settings=overrides.get("settings", settings), analyzer=object(), deliveries=storage, clock=clock)

    return SimpleNamespace(storage=storage, calls=calls, clock=clock, settings=settings, run=run)


def test_runs_once_per_interval_instead_of_every_email_cycle(world):
    assert world.run() == "ran"
    for _ in range(11):  # eleven further 5-minute email cycles within the hour
        world.clock.now += 300
        assert world.run() is None
    assert len(world.calls) == 1
    world.clock.now += 300  # 60 minutes after the first attempt
    assert world.run() == "ran" and len(world.calls) == 2


def test_interval_is_persisted_across_restarts(world, tmp_path):
    world.run()
    world.clock.now += 1200
    restarted = TelegramDeliveryStorage(tmp_path / "jobs.db")  # new process, same database
    assert not cli._target_companies_due(restarted, interval=3600, now=world.clock.now)  # noqa: SLF001
    assert world.run() is None and len(world.calls) == 1


def test_failed_run_is_not_retried_on_every_email_cycle(world, monkeypatch):
    def boom(**kwargs):
        world.calls.append(kwargs)
        raise RuntimeError("job board down")

    monkeypatch.setattr(cli, "_run_target_companies_cycle", boom)
    with pytest.raises(RuntimeError):
        world.run()
    world.clock.now += 300
    assert world.run() is None and len(world.calls) == 1


def test_overlapping_run_is_skipped(world, monkeypatch):
    nested: list[object] = []
    started, release = threading.Event(), threading.Event()

    def slow_cycle(**kwargs):
        world.calls.append(kwargs)
        started.set()
        release.wait(timeout=5)
        return "ran"

    monkeypatch.setattr(cli, "_run_target_companies_cycle", slow_cycle)
    worker = threading.Thread(target=lambda: nested.append(world.run()))
    worker.start()
    assert started.wait(timeout=5)
    world.storage.set_state(KEY, "0")  # pretend the interval elapsed while the first run is still going
    assert world.run() is None  # the lock refuses a second concurrent run
    release.set()
    worker.join(timeout=5)
    assert nested == ["ran"] and len(world.calls) == 1


def test_disabled_never_runs_or_touches_state(world):
    disabled = SimpleNamespace(target_companies_enabled=False, target_companies_interval_seconds=3600)
    assert world.run(settings=disabled) is None
    assert world.calls == [] and world.storage.get_state(KEY) is None


def test_unusable_or_future_attempt_time_is_due(world):
    for raw in ("not-a-number", str(world.clock.now + 7200)):
        world.storage.set_state(KEY, raw)
        assert cli._target_companies_due(world.storage, interval=3600, now=world.clock.now)  # noqa: SLF001


def test_existing_analysis_limits_and_other_state_are_unchanged(world):
    world.storage.set_state("linkedin_manual_review_quota", '{"day": "2026-12-05", "identities": ["a"]}')
    world.storage.set_state("send_reservation:linkedin-email:1", "SEND_PENDING")
    world.run()
    (kwargs,) = world.calls
    assert "analyze_limit" not in kwargs and "analyze_limit_per_company" not in kwargs  # defaults apply
    assert cli._RUN_TARGET_COMPANY_ANALYZE_LIMIT == 30  # noqa: SLF001
    assert cli._RUN_TARGET_COMPANY_ANALYZE_LIMIT_PER_COMPANY == 10  # noqa: SLF001
    assert world.storage.get_state("linkedin_manual_review_quota") == '{"day": "2026-12-05", "identities": ["a"]}'
    assert world.storage.get_state("send_reservation:linkedin-email:1") == "SEND_PENDING"


def test_interval_setting_default_and_bounds(monkeypatch):
    for key in ("LLM_API_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.setenv(key, "x")
    monkeypatch.delenv("TARGET_COMPANIES_INTERVAL_SECONDS", raising=False)
    settings = Settings(_env_file=None)
    assert settings.target_companies_interval_seconds == 3600
    assert settings.pipeline_interval_seconds == 300  # email polling cadence unchanged
    monkeypatch.setenv("TARGET_COMPANIES_INTERVAL_SECONDS", "60")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_pipeline_loop_uses_the_cadence_gate():
    import inspect

    source = inspect.getsource(cli)
    loop = source[source.index("def _pipeline_worker_loop"):]
    loop = loop[:loop.index("pipeline_stop_event = threading.Event()")]
    assert "_maybe_run_target_companies_cycle(" in loop and "_run_target_companies_cycle(" not in loop.replace(
        "_maybe_run_target_companies_cycle(", "")
