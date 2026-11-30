"""Read stored ESPN raw data and draft identity file rows from it.

The drafting tool looks at every stored scoreboard (for teams) or conference
group (for conferences) of a season, finds the ids the reviewed identity file
does not know yet, and prints proposed rows. It changes no file. A person
reviews the rows and appends them to the CSV.

Sample run commands:

    uv run draft-identity --sport mbb --season 2026 --kind teams
    uv run draft-identity --sport mbb --season 2026 --kind conferences
"""

import argparse
from collections.abc import Sequence
from typing import Any

from loguru import logger

from final_foursight_data.espn import GROUPS
from final_foursight_data.espn_ingest import raw_key, read_raw
from final_foursight_data.espn_normalize import is_usable_event
from final_foursight_data.identity import (
    KINDS,
    IdentityError,
    draft_rows,
    format_rows,
    load_identity,
)
from final_foursight_data.log_config import configure_logging
from final_foursight_schemas import Sport
from final_foursight_storage import Storage, storage_from_env

log = logger.bind(source="espn")
SCOREBOARD_FOLDER = "raw/{sport}/espn/scoreboard/{season}"
GROUPS_LISTING = "children"


def read_scoreboards(
    store: Storage, sport: Sport, season: int
) -> dict[str, list[dict[str, Any]]]:
    """Read every stored scoreboard of a season.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.

    Returns:
        The events of each date, keyed by the `YYYYMMDD` date, in date order.
    """
    folder = SCOREBOARD_FOLDER.format(sport=sport.value, season=season)
    scoreboards: dict[str, list[dict[str, Any]]] = {}
    for key in store.list_keys(folder):
        if key.endswith(".json.gz"):
            stamp = key.rsplit("/", 1)[1].removesuffix(".json.gz")
            events = read_raw(store, key)["events"]
            # Placeholder events are stored as received but are never games.
            scoreboards[stamp] = [e for e in events if is_usable_event(e)]
    return scoreboards


def read_groups(store: Storage, sport: Sport, season: int) -> list[dict[str, Any]]:
    """Read every stored conference group of a season.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.

    Returns:
        ESPN's group objects, which are the conferences, in id order.
    """
    folder = raw_key(sport, GROUPS, season, "x").rsplit("/", 1)[0]
    groups = []
    for key in store.list_keys(folder):
        name = key.rsplit("/", 1)[1]
        if key.endswith(".json.gz") and name != f"{GROUPS_LISTING}.json.gz":
            groups.append(read_raw(store, key))
    return sorted(groups, key=lambda group: int(group["id"]))


def team_candidates(
    store: Storage, sport: Sport, season: int
) -> set[tuple[str, str, str]]:
    """Find every team on a season's stored scoreboards.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.

    Returns:
        (ESPN id, short display name, abbreviation) for each team.
    """
    teams = set()
    for events in read_scoreboards(store, sport, season).values():
        for event in events:
            for competitor in event["competitions"][0]["competitors"]:
                team = competitor["team"]
                teams.add(
                    (
                        team["id"],
                        team["shortDisplayName"],
                        team.get("abbreviation", ""),
                    )
                )
    return teams


def conference_candidates(
    store: Storage, sport: Sport, season: int
) -> set[tuple[str, str, str]]:
    """Find every conference stored for a season.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.

    Returns:
        (ESPN id, mid-size name, short name) for each conference. The mid-size
        name, such as "Big Ten", is what the slug is made from.
    """
    return {
        (
            group["id"],
            group.get("midsizeName") or group["name"],
            group.get("shortName", ""),
        )
        for group in read_groups(store, sport, season)
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Print draft identity rows for ids the identity file lacks.

    Args:
        argv: Arguments, defaulting to the process arguments.

    Returns:
        0, whether or not there is anything to add, or 1 if the sport has no
        identity file.
    """
    parser = argparse.ArgumentParser(description="Draft identity file rows.")
    parser.add_argument("--sport", required=True, choices=[s.value for s in Sport])
    parser.add_argument("--season", required=True, type=int)
    parser.add_argument("--kind", required=True, choices=KINDS)
    args = parser.parse_args(argv)
    configure_logging()
    sport, store = Sport(args.sport), storage_from_env()
    try:
        known = load_identity(sport, args.kind)
    except IdentityError as error:
        log.error("{}", error)
        return 1
    find = team_candidates if args.kind == "teams" else conference_candidates
    rows = draft_rows(find(store, sport, args.season), known)
    print(format_rows(rows), end="")
    return 0
