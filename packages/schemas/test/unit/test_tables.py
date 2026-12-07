"""Tests for the Parquet table layouts."""

from datetime import date

import pytest

from final_foursight_schemas import (
    CONFERENCE_MEMBERSHIPS,
    GAMES,
    TABLE_COLUMNS,
    TEAMS,
    Game,
    SeasonType,
    Sport,
    Team,
    row_of,
    table_key,
)
from final_foursight_schemas.tables import TABLE_RECORDS, cell

GAME = Game(
    sport=Sport.MBB,
    sources=frozenset({"espn"}),
    game_id="g1",
    season=2026,
    game_date=date(2026, 1, 4),
    home_team_id="illinois",
    away_team_id="indiana",
    neutral_site=False,
    home_score=80,
    away_score=70,
    completed=True,
    season_type=SeasonType.REGULAR,
)


def test_table_key_is_partitioned_by_season() -> None:
    """Each season of a table gets its own folder."""
    assert table_key(Sport.MBB, GAMES, 2026) == (
        "canonical/mbb/games/season=2026/part-0.parquet"
    )


def test_table_key_rejects_an_unknown_table() -> None:
    """A typo in a table name fails loudly."""
    with pytest.raises(KeyError):
        table_key(Sport.MBB, "gamez", 2026)


def test_game_row_follows_column_order() -> None:
    """Values line up with the declared columns, enums as text."""
    row = dict(zip(TABLE_COLUMNS[GAMES], row_of(GAMES, GAME), strict=True))
    assert row["sport"] == "mbb"
    assert row["game_date"] == date(2026, 1, 4)
    assert row["season_type"] == "regular"
    assert row["tournament_id"] is None
    assert row["sources"] == "espn"


def test_team_row_encodes_source_ids_as_sorted_json() -> None:
    """Maps and sets become stable text."""
    team = Team(
        sport=Sport.MBB,
        sources=frozenset({"ncaa", "espn"}),
        team_id="illinois",
        name="Illinois",
        source_ids={"ncaa": "193", "espn": "150"},
    )
    row = dict(zip(TABLE_COLUMNS[TEAMS], row_of(TEAMS, team), strict=True))
    assert row["source_ids"] == '{"espn": "150", "ncaa": "193"}'
    assert row["sources"] == "espn,ncaa"
    assert row["abbreviation"] is None


def test_row_of_rejects_the_wrong_record_type() -> None:
    """A game cannot be written to the memberships table."""
    with pytest.raises(TypeError, match="ConferenceMembership"):
        row_of(CONFERENCE_MEMBERSHIPS, GAME)


def test_every_column_is_a_field_of_its_record() -> None:
    """The table layouts cannot drift from the record definitions."""
    for table, record in TABLE_RECORDS.items():
        assert set(TABLE_COLUMNS[table]) <= set(record.model_fields)


def test_cell_passes_numbers_and_dates_through() -> None:
    """Only sets, maps and enums are converted."""
    assert cell(5) == 5
    assert cell(None) is None
    assert cell(date(2026, 1, 1)) == date(2026, 1, 1)
