"""Build one season of canonical tables from the stored ESPN raw data.

Reads every stored scoreboard and conference group of a season, maps them to
canonical records with the reviewed identity files, and writes four Parquet
tables: teams, conferences, conference_memberships and games. The raw data is
never changed. A team or conference missing from an identity file stops the run
and lists every missing id, so nothing is dropped or invented.

Games against teams that are not in Division I are kept. Such a team has no
conference membership for the season, which is how a later filter finds them.

Sample run commands:

    uv run normalize-espn --sport mbb --season 2026
    FOURSIGHT_STORAGE_URL=file://./data uv run normalize-espn --sport mbb --season 2026
"""

import argparse
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from loguru import logger

from final_foursight_data.adapter import NormalizedBatch
from final_foursight_data.espn_identity import read_groups, read_scoreboards
from final_foursight_data.espn_ingest import expected_stamps
from final_foursight_data.espn_normalize import (
    normalize_conferences,
    normalize_scoreboard,
)
from final_foursight_data.identity import IdentityRow, load_identity
from final_foursight_data.log_config import configure_logging
from final_foursight_schemas import (
    CONFERENCE_MEMBERSHIPS,
    CONFERENCES,
    GAMES,
    TABLE_COLUMNS,
    TEAMS,
    CanonicalRecord,
    Sport,
    row_of,
    table_key,
)
from final_foursight_storage import Storage, storage_from_env, write_parquet

log = logger.bind(source="espn")

EXIT_OK = 0
EXIT_BAD_DATA = 1


@dataclass(frozen=True)
class SeasonTables:
    """The canonical records of one season.

    Attributes:
        batch: Teams, games, conferences and memberships, each once.
        non_division_i_games: How many games involve a team with no
            conference membership this season.
    """

    batch: NormalizedBatch
    non_division_i_games: int


def build_season(
    store: Storage,
    sport: Sport,
    season: int,
    teams: dict[str, IdentityRow],
    conferences: dict[str, IdentityRow],
    today: date,
) -> SeasonTables:
    """Map a season's stored raw data to canonical records.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.
        teams: Team identity rows keyed by ESPN id.
        conferences: Conference identity rows keyed by ESPN id.
        today: The current date. Scoreboard dates after it are not expected.

    Returns:
        The season's records.

    Raises:
        IdentityError: If a team or conference is missing from an identity file.
        ValueError: If raw data is missing for the season (no conferences, a
            scoreboard date, or any games), two games get the same id, a team
            is in two conferences, or a scoreboard is unusable.
    """
    # The season resource says which dates to expect, and is checked first so
    # an empty store fails with the clearest message.
    expected = expected_stamps(store, sport, season, today)
    scoreboards = read_scoreboards(store, sport, season)
    groups = read_groups(store, sport, season)
    # Refuse to build from nothing, so a wrong storage target or a run before
    # ingestion cannot overwrite a good season with empty tables.
    if not scoreboards or not groups:
        msg = (
            f"{sport.value} {season}: found {len(scoreboards)} stored scoreboards "
            f"and {len(groups)} conferences. Run ingest-espn for this season first."
        )
        raise ValueError(msg)
    missing = [stamp for stamp in expected if stamp not in scoreboards]
    if missing:
        msg = (
            f"{sport.value} {season}: {len(missing)} scoreboard dates are not stored, "
            f"starting {missing[:3]}. "
            "Run ingest-espn again for this season."
        )
        raise ValueError(msg)
    games, team_records, memberships = {}, {}, {}
    for stamp, events in scoreboards.items():
        batch = normalize_scoreboard(events, sport, season, stamp, teams, conferences)
        for game in batch.games:
            if game.game_id in games:
                msg = f"two games share the id {game.game_id} on {stamp}"
                raise ValueError(msg)
            games[game.game_id] = game
        team_records.update({team.team_id: team for team in batch.teams})
        memberships.update({(m.team_id, m.conference_id): m for m in batch.memberships})
    if not games:
        msg = f"{sport.value} {season}: the stored scoreboards hold no games"
        raise ValueError(msg)
    conference_records = normalize_conferences(sport, conferences, groups)
    listed = {conference.conference_id for conference in conference_records}
    unlisted = sorted({c for _, c in memberships} - listed)
    if unlisted:
        msg = (
            f"{sport.value} {season}: teams are in conferences with no stored "
            f"group: {unlisted}. Run ingest-espn again for this season."
        )
        raise ValueError(msg)
    members = {team_id for team_id, _ in memberships}
    # One membership per team per season is the record's rule, and joins
    # downstream rely on it, so a team in two conferences is an error.
    per_team = Counter(team_id for team_id, _ in memberships)
    split = sorted(team_id for team_id, count in per_team.items() if count > 1)
    if split:
        msg = f"{sport.value} {season}: teams in more than one conference: {split}"
        raise ValueError(msg)
    non_division_i = sum(
        1
        for game in games.values()
        if game.home_team_id not in members or game.away_team_id not in members
    )
    return SeasonTables(
        batch=NormalizedBatch(
            teams=tuple(sorted(team_records.values(), key=lambda t: t.team_id)),
            games=tuple(sorted(games.values(), key=lambda g: (g.game_date, g.game_id))),
            conferences=conference_records,
            memberships=tuple(memberships.values()),
        ),
        non_division_i_games=non_division_i,
    )


def write_tables(
    store: Storage, sport: Sport, season: int, tables: SeasonTables
) -> None:
    """Write a season's canonical tables as Parquet.

    Args:
        store: Where to write.
        sport: Which sport.
        season: The year the season ends in.
        tables: The records to write.
    """
    records: dict[str, Sequence[CanonicalRecord]] = {
        TEAMS: tables.batch.teams,
        CONFERENCES: tables.batch.conferences,
        CONFERENCE_MEMBERSHIPS: tables.batch.memberships,
        GAMES: tables.batch.games,
    }
    for table, rows in records.items():
        write_parquet(
            store,
            table_key(sport, table, season),
            TABLE_COLUMNS[table],
            [row_of(table, record) for record in rows],
        )
        log.info("{} {} {}: {} rows written", sport.value, season, table, len(rows))


def main(argv: Sequence[str] | None = None) -> int:
    """Run the job from the command line.

    Args:
        argv: Arguments, defaulting to the process arguments.

    Returns:
        Exit code: 0 on success, 1 if an identity is missing or the stored
        data is unusable.
    """
    parser = argparse.ArgumentParser(description="Build canonical ESPN tables.")
    parser.add_argument("--sport", required=True, choices=[s.value for s in Sport])
    parser.add_argument("--season", required=True, type=int)
    args = parser.parse_args(argv)
    configure_logging()
    sport, store = Sport(args.sport), storage_from_env()
    try:
        tables = build_season(
            store,
            sport,
            args.season,
            load_identity(sport, "teams"),
            load_identity(sport, "conferences"),
            datetime.now(UTC).date(),
        )
    except ValueError as error:
        # IdentityError is a ValueError, and its message lists every missing id.
        log.error("{}", error)
        return EXIT_BAD_DATA
    log.info(
        "{} {}: {} games, {} against non-Division I teams",
        sport.value,
        args.season,
        len(tables.batch.games),
        tables.non_division_i_games,
    )
    write_tables(store, sport, args.season, tables)
    return EXIT_OK
