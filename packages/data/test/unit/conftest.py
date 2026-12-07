"""Fixtures shared by the data package's unit tests."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from final_foursight_data.identity import IdentityRow, draft_rows


@pytest.fixture(autouse=True)
def default_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start every test from the default log level.

    A developer's own `FOURSIGHT_LOG_LEVEL` would otherwise hide the INFO lines
    that tests look for. Tests that need a level set it themselves.

    Args:
        monkeypatch: Removes the variable for the length of the test.
    """
    monkeypatch.delenv("FOURSIGHT_LOG_LEVEL", raising=False)


FIXTURES = Path(__file__).parent.parent / "fixtures"
SCOREBOARD_FIXTURES = (
    "espn_scoreboard_regular_2025.json",
    "espn_scoreboard_first_four_2025.json",
)


def read_events(name: str) -> list[dict[str, Any]]:
    """Read the events of a recorded scoreboard.

    Args:
        name: The fixture file name.

    Returns:
        The scoreboard's events.
    """
    events: list[dict[str, Any]] = json.loads((FIXTURES / name).read_text())["events"]
    return events


@pytest.fixture
def recorded_events() -> Callable[[str], list[dict[str, Any]]]:
    """Give tests a reader for the recorded scoreboards."""
    return read_events


@pytest.fixture
def team_rows() -> dict[str, IdentityRow]:
    """Identity rows for every team in the recorded scoreboards, drafted."""
    seen = {
        (c["team"]["id"], c["team"]["shortDisplayName"], c["team"]["abbreviation"])
        for name in SCOREBOARD_FIXTURES
        for event in read_events(name)
        for c in event["competitions"][0]["competitors"]
    }
    return {draft.source_key: draft.row for draft in draft_rows(seen, {})}


@pytest.fixture
def conference_rows() -> dict[str, IdentityRow]:
    """Identity rows for every conference id in the recorded scoreboards."""
    ids = {
        c["team"]["conferenceId"]
        for name in SCOREBOARD_FIXTURES
        for event in read_events(name)
        for c in event["competitions"][0]["competitors"]
    }
    return {i: IdentityRow(f"conf-{i}", f"Conference {i}", f"c{i}") for i in ids}
