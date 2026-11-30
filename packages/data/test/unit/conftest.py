"""Fixtures shared by the data package's unit tests."""

import pytest


@pytest.fixture(autouse=True)
def default_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test from the default log level.

    A developer's own `FOURSIGHT_LOG_LEVEL` would otherwise hide the INFO lines
    that tests look for. Tests that need a level set it themselves.

    Args:
        monkeypatch: Removes the variable for the length of the test.
    """
    monkeypatch.delenv("FOURSIGHT_LOG_LEVEL", raising=False)
