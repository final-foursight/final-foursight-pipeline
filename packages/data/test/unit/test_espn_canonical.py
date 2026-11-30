"""Tests for building canonical tables from stored ESPN raw data."""

import copy
import gzip
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from final_foursight_data.espn import GROUPS, SCOREBOARD, SEASON
from final_foursight_data.espn_canonical import build_season, main, write_tables
from final_foursight_data.espn_ingest import raw_key
from final_foursight_data.identity import IdentityError, IdentityRow
from final_foursight_schemas import Sport, table_key
from final_foursight_storage import LocalStorage, query_parquet

EventReader = Callable[[str], list[dict[str, Any]]]
TODAY = date(2025, 6, 1)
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
    put_scoreboard(store, "20250105", recorded_events(FIRST_FOUR))
    season = {
        "types": {
            "items": [
                {"id": "2", "startDate": "2025-01-04T08:00Z"},
                {"id": "3", "endDate": "2025-01-05T06:59Z"},
            ]
        }
    }
    put(store, raw_key(Sport.MBB, SEASON, 2025, "2025"), season)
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
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)
    assert len(tables.batch.games) == 5
    assert len(tables.batch.teams) == 10
    assert len(tables.batch.conferences) == len(conference_rows)
    assert len(tables.batch.memberships) == 10
    assert tables.non_division_i_games == 0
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
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)
    assert len(tables.batch.games) == 5
    assert tables.non_division_i_games == 1


def test_a_team_in_two_conferences_is_an_error(
    recorded_events: EventReader,
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """One membership per team per season: a conflict stops the build."""
    events = copy.deepcopy(recorded_events(REGULAR))
    events[0]["competitions"][0]["competitors"][0]["team"]["conferenceId"] = "8"
    # The same team plays again a day later, now listed in another conference.
    put_scoreboard(raw_store, "20250105", events[:1])
    with pytest.raises(ValueError, match="more than one conference"):
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)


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
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)


def test_write_tables_round_trips_through_parquet(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Each table lands under its season folder with the right values."""
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)
    write_tables(raw_store, Sport.MBB, 2025, tables)
    games = query_parquet(
        raw_store,
        [table_key(Sport.MBB, "games", 2025)],
        "SELECT season_type, count(*) FROM data GROUP BY 1 ORDER BY 1",
    )
    assert games == [("postseason", 2), ("regular", 3)]
    for table, expected in (
        ("teams", 10),
        ("conferences", len(conference_rows)),
        ("conference_memberships", 10),
    ):
        count = query_parquet(
            raw_store, [table_key(Sport.MBB, table, 2025)], "SELECT count(*) FROM data"
        )
        assert count == [(expected,)], table
    names = query_parquet(
        raw_store,
        [table_key(Sport.MBB, "conferences", 2025)],
        "SELECT name FROM data WHERE conference_id = 'conf-23'",
    )
    assert names == [("Conference 23",)]
    teams = query_parquet(
        raw_store,
        [table_key(Sport.MBB, "teams", 2025)],
        "SELECT team_id, source_ids FROM data WHERE team_id = 'tennessee'",
    )
    assert teams == [("tennessee", '{"espn": "2633"}')]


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
            LocalStorage(tmp_path), Sport.MBB, 2025, team_rows, conference_rows, TODAY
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
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)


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
    tables = build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)
    assert len(tables.batch.games) == 5


def test_membership_needs_a_stored_conference_group(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A team cannot point at a conference the season has no group for."""
    raw_store.delete(raw_key(Sport.MBB, GROUPS, 2025, "23"))
    with pytest.raises(ValueError, match="no stored group"):
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)


def test_build_refuses_a_season_with_a_missing_date(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A date that was never stored cannot be silently left out."""
    raw_store.delete(raw_key(Sport.MBB, SCOREBOARD, 2025, "20250105"))
    with pytest.raises(
        ValueError, match=r"1 scoreboard dates are not stored.*20250105"
    ):
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)


def test_dates_after_today_are_not_expected(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A season in progress builds from the dates that have happened."""
    raw_store.delete(raw_key(Sport.MBB, SCOREBOARD, 2025, "20250105"))
    tables = build_season(
        raw_store, Sport.MBB, 2025, team_rows, conference_rows, date(2025, 1, 4)
    )
    assert len(tables.batch.games) == 3


def test_build_refuses_a_season_with_no_games(
    raw_store: LocalStorage,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Scoreboards with no usable events cannot replace a season with nothing."""
    put_scoreboard(raw_store, "20250104", [{"uid": "x"}])
    put_scoreboard(raw_store, "20250105", [])
    with pytest.raises(ValueError, match="hold no games"):
        build_season(raw_store, Sport.MBB, 2025, team_rows, conference_rows, TODAY)
