"""Tests for building canonical tables from stored ESPN raw data."""

import copy
import gzip
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from final_foursight_data.espn import GROUPS, SCOREBOARD
from final_foursight_data.espn_canonical import build_season, main, write_tables
from final_foursight_data.espn_ingest import raw_key
from final_foursight_data.identity import IdentityError, IdentityRow
from final_foursight_schemas import Sport, table_key
from final_foursight_storage import LocalStorage, query_parquet

EventReader = Callable[[str], list[dict[str, Any]]]
REGULAR = "espn_scoreboard_regular_2025.json"
FIRST_FOUR = "espn_scoreboard_first_four_2025.json"


def put(store: LocalStorage, key: str, body: Any) -> None:  # noqa: ANN401
    """Store a JSON body the way the ingest job does."""
    store.write(key, gzip.compress(json.dumps(body).encode()))


def put_scoreboard(store: LocalStorage, stamp: str, events: list[Any]) -> None:
    """Store one date's scoreboard."""
    put(store, raw_key(Sport.MBB, SCOREBOARD, 2025, stamp), {"events": events})


@pytest.fixture
def raw_store(
    recorded_events: EventReader,
    tmp_path: Path,
    conference_rows: dict[str, IdentityRow],
) -> LocalStorage:
    """A store holding two scoreboards and every conference group."""
    store = LocalStorage(tmp_path)
    put_scoreboard(store, "20250104", recorded_events(REGULAR))
    put_scoreboard(store, "20250318", recorded_events(FIRST_FOUR))
    put(store, raw_key(Sport.MBB, GROUPS, 2025, "children"), {"items": []})
    for espn_id in conference_rows:
        put(store, raw_key(Sport.MBB, GROUPS, 2025, espn_id), {"id": espn_id})
    return store


def test_build_season_collects_every_table(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Two dates give five games, their teams, conferences and memberships."""
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)
    assert len(tables.batch.games) == 5
    assert len(tables.batch.teams) == 10
    assert len(tables.batch.conferences) == len(conference_rows)
    assert len(tables.batch.memberships) == 10
    assert tables.non_division_i_games == 0
    assert tables.split_teams == ()
    dates = [g.game_date for g in tables.batch.games]
    assert dates == sorted(dates)


def test_non_division_i_games_are_kept_and_counted(
    recorded_events: EventReader,
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A team with no conference leaves its game in, flagged by the count."""
    events = copy.deepcopy(recorded_events(REGULAR))
    del events[0]["competitions"][0]["competitors"][1]["team"]["conferenceId"]
    put_scoreboard(raw_store, "20250104", events)
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)
    assert len(tables.batch.games) == 5
    assert tables.non_division_i_games == 1


def test_a_team_in_two_conferences_is_reported(
    recorded_events: EventReader,
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A conference change inside one season is flagged, not hidden."""
    events = copy.deepcopy(recorded_events(REGULAR))
    events[0]["competitions"][0]["competitors"][0]["team"]["conferenceId"] = "8"
    # The same team plays again a day later, now listed in another conference.
    put_scoreboard(raw_store, "20250105", events[:1])
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)
    assert tables.split_teams == (team_rows["2633"].our_id,)


def test_the_same_game_twice_is_an_error(
    recorded_events: EventReader,
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A repeated event cannot become two games."""
    events = recorded_events(REGULAR)
    put_scoreboard(raw_store, "20250104", events + events[:1])
    with pytest.raises(ValueError, match="share the id"):
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)


def test_write_tables_round_trips_through_parquet(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Each table lands under its season folder with the right values."""
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)
    write_tables(raw_store, Sport.MBB, 2025, tables)
    games = query_parquet(
        raw_store,
        [table_key(Sport.MBB, "games", 2025)],
        "SELECT season_type, count(*) FROM data GROUP BY 1 ORDER BY 1",
    )
    assert games == [("postseason", 2), ("regular", 3)]
    assert raw_store.exists(table_key(Sport.MBB, "conference_memberships", 2025))
    assert raw_store.exists(table_key(Sport.MBB, "teams", 2025))
    assert raw_store.exists(table_key(Sport.MBB, "conferences", 2025))


def test_main_stops_on_a_missing_identity(
    raw_store: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With teams missing from the identity file, exit 1 and write nothing."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(raw_store.root))
    monkeypatch.setattr(
        "final_foursight_data.espn_canonical.load_identity", lambda sport, kind: {}
    )
    assert main(["--sport", "mbb", "--season", "2025"]) == 1
    assert "missing from the identity file" in capsys.readouterr().err
    assert not raw_store.exists(table_key(Sport.MBB, "games", 2025))


def test_main_writes_tables_when_identities_are_known(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A clean run exits 0 and reports the games it wrote."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(raw_store.root))
    rows = {"teams": team_rows, "conferences": conference_rows}
    monkeypatch.setattr(
        "final_foursight_data.espn_canonical.load_identity",
        lambda sport, kind: rows[kind],
    )
    assert main(["--sport", "mbb", "--season", "2025"]) == 0
    assert "5 games, 0 against non-Division I" in capsys.readouterr().err
    assert raw_store.exists(table_key(Sport.MBB, "games", 2025))


def test_main_warns_about_split_teams(
    recorded_events: EventReader,
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A team in two conferences is a warning, and the run still finishes."""
    events = copy.deepcopy(recorded_events(REGULAR))
    events[0]["competitions"][0]["competitors"][0]["team"]["conferenceId"] = "8"
    # The same team plays again a day later, now listed in another conference.
    put_scoreboard(raw_store, "20250105", events[:1])
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(raw_store.root))
    rows = {"teams": team_rows, "conferences": conference_rows}
    monkeypatch.setattr(
        "final_foursight_data.espn_canonical.load_identity",
        lambda sport, kind: rows[kind],
    )
    assert main(["--sport", "mbb", "--season", "2025"]) == 0
    assert "more than one conference" in capsys.readouterr().err


def test_identity_error_is_a_value_error() -> None:
    """The job catches missing identities as bad data."""
    assert issubclass(IdentityError, ValueError)


def test_build_refuses_a_season_with_no_raw_data(
    tmp_path: Path,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """An empty store cannot produce tables that overwrite good ones."""
    with pytest.raises(ValueError, match="Run ingest-espn"):
        build_season(
            LocalStorage(tmp_path), Sport.MBB, 2025, team_rows, conference_rows
        )


def test_build_refuses_a_season_with_no_conferences(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Scoreboards alone are not a complete season."""
    for key in raw_store.list_keys(f"raw/mbb/espn/{GROUPS}"):
        raw_store.delete(key)
    with pytest.raises(ValueError, match="0 conferences"):
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)


def test_placeholder_events_are_ignored(
    recorded_events: EventReader,
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Stored placeholders are skipped, as the adapter skips them."""
    events = recorded_events(REGULAR)
    junk = [{"uid": "x"}, {"id": "1", "season": {}, "competitions": []}]
    put_scoreboard(raw_store, "20250104", [*events, *junk])
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)
    assert len(tables.batch.games) == 5


def test_membership_needs_a_stored_conference_group(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A team cannot point at a conference the season has no group for."""
    raw_store.delete(raw_key(Sport.MBB, GROUPS, 2025, "23"))
    with pytest.raises(ValueError, match="no stored group"):
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows)
