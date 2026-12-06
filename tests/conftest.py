"""Shared test isolation."""
import pytest


@pytest.fixture(autouse=True)
def _no_private_candidate_facts(monkeypatch):
    """Matching never reads a private candidate facts file from the working directory in tests.

    Tests that need verified experience pass fictional facts explicitly.
    """
    import app.candidate_experience as candidate_experience

    monkeypatch.setattr(candidate_experience, "load_candidate_experience", lambda *args, **kwargs: None)
