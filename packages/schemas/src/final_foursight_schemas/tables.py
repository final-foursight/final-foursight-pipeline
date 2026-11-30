"""Parquet table layouts for the canonical records.

Each canonical record type is stored as one table. A table's columns and their
DuckDB types are defined here, so every job that writes or reads a table agrees
on its shape. Tables are stored per season at
`canonical/{sport}/{table}/season={season}/part-0.parquet`.
"""

import json
from collections.abc import Mapping
from datetime import date
from typing import Any

from final_foursight_schemas.canonical import (
    CanonicalRecord,
    Conference,
    ConferenceMembership,
    Game,
    Team,
)
from final_foursight_schemas.sport import Sport

TEAMS = "teams"
CONFERENCES = "conferences"
CONFERENCE_MEMBERSHIPS = "conference_memberships"
GAMES = "games"

# Column name to DuckDB type, in file order. The set of sources and the map of
# source ids are stored as text: sources as a sorted comma-separated list and
# source ids as JSON with sorted keys.
TABLE_COLUMNS: Mapping[str, Mapping[str, str]] = {
    TEAMS: {
        "sport": "VARCHAR",
        "team_id": "VARCHAR",
        "name": "VARCHAR",
        "abbreviation": "VARCHAR",
        "source_ids": "VARCHAR",
        "sources": "VARCHAR",
    },
    CONFERENCES: {
        "sport": "VARCHAR",
        "conference_id": "VARCHAR",
        "name": "VARCHAR",
        "abbreviation": "VARCHAR",
        "source_ids": "VARCHAR",
        "sources": "VARCHAR",
    },
    CONFERENCE_MEMBERSHIPS: {
        "sport": "VARCHAR",
        "season": "INTEGER",
        "team_id": "VARCHAR",
        "conference_id": "VARCHAR",
        "sources": "VARCHAR",
    },
    GAMES: {
        "sport": "VARCHAR",
        "game_id": "VARCHAR",
        "season": "INTEGER",
        "game_date": "DATE",
        "home_team_id": "VARCHAR",
        "away_team_id": "VARCHAR",
        "neutral_site": "BOOLEAN",
        "home_score": "INTEGER",
        "away_score": "INTEGER",
        "completed": "BOOLEAN",
        "season_type": "VARCHAR",
        "tournament_id": "VARCHAR",
        "sources": "VARCHAR",
    },
}

# The record type each table holds.
TABLE_RECORDS: Mapping[str, type[CanonicalRecord]] = {
    TEAMS: Team,
    CONFERENCES: Conference,
    CONFERENCE_MEMBERSHIPS: ConferenceMembership,
    GAMES: Game,
}


def table_key(sport: Sport, table: str, season: int) -> str:
    """Build the storage key for one season of a table.

    Args:
        sport: Which sport.
        table: A table name such as "games".
        season: The year the season ends in.

    Returns:
        The key, ending in `.parquet`.

    Raises:
        KeyError: If the table is unknown.
    """
    if table not in TABLE_COLUMNS:
        raise KeyError(table)
    return f"canonical/{sport.value}/{table}/season={season}/part-0.parquet"


def cell(value: Any) -> Any:  # noqa: ANN401 - any record field value
    """Convert one record field to a value DuckDB can store.

    Args:
        value: A field value from a canonical record.

    Returns:
        Text for sets, maps and enums, and the value itself for the rest.
    """
    if isinstance(value, frozenset):
        return ",".join(sorted(value))
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    if isinstance(value, date | int | float | bool | type(None)):
        return value
    # Enums such as Sport and SeasonType are strings, so str() gives the value.
    return str(value)


def row_of(table: str, record: CanonicalRecord) -> list[Any]:
    """Turn a record into one table row, in column order.

    Args:
        table: Which table the row is for.
        record: A record of that table's type.

    Returns:
        The cell values for the row.

    Raises:
        TypeError: If the record is not the table's record type.
    """
    expected = TABLE_RECORDS[table]
    if not isinstance(record, expected):
        msg = f"table {table!r} holds {expected.__name__}, got {type(record).__name__}"
        raise TypeError(msg)
    return [cell(getattr(record, name)) for name in TABLE_COLUMNS[table]]
