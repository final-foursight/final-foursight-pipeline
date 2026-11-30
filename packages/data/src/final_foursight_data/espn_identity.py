"""Read stored ESPN raw data for a season.

The readers return the scoreboards and conference groups the canonical build
uses, and the teams and conferences found in them, which the `draft-identity`
command uses to propose identity rows.
"""

from typing import Any

from final_foursight_data.espn import GROUPS
from final_foursight_data.espn_ingest import raw_key, read_raw
from final_foursight_data.espn_normalize import is_usable_event
from final_foursight_schemas import Sport
from final_foursight_storage import Storage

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
