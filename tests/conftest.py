"""Shared test isolation."""
import pytest


@pytest.fixture(autouse=True)
def _no_private_candidate_facts(monkeypatch, tmp_path_factory):
    """Matching never reads a private candidate facts file from the working directory in tests.

    Tests that need verified experience pass fictional facts explicitly. No app module is imported here.
    """
    monkeypatch.setenv("CANDIDATE_FACTS_PATH", str(tmp_path_factory.getbasetemp() / "no-candidate-facts.yaml"))
