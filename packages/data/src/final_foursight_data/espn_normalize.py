"""Map ESPN scoreboard events and conference groups to canonical records.

Pure functions, with no network or storage, so they are tested on recorded
responses. Teams and conferences get our own ids from the reviewed identity
files. An id the files do not know raises `IdentityError` listing every missing
id, so a run never silently drops or invents a team.

Every game on a scoreboard is kept, including games against teams that are not
in Division I. Those teams have no conference id for the season, so they have
no `ConferenceMembership`, and a later filter can drop their games by checking
for one. A team's conference comes from its own `conferenceId` on each game, so
it is as of that game's season and realignment is kept as history.

Sample use:

    batch = normalize_scoreboard(events, Sport.MBB, 2026, "20260104", teams, confs)
"""

import hashlib
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any

from final_foursight_data.adapter import NormalizedBatch
from final_foursight_data.identity import IdentityRow, require_known
from final_foursight_schemas import (
    Conference,
    ConferenceMembership,
    Game,
    SeasonType,
    Sport,
    Team,
)

SOURCE = "espn"
# ESPN season types: 2 is the regular season, 3 the postseason.
REGULAR_SEASON_TYPE = 2
POSTSEASON_TYPE = 3
STAMP_FORMAT = "%Y%m%d"


def is_usable_event(event: object) -> bool:
    """Say whether a scoreboard event has the parts every reader needs.

    ESPN sometimes lists placeholder events with no id, season or
    competition. They are stored as received but never read as games.

    Args:
        event: One entry of a scoreboard's `events` list.

    Returns:
        True if it has an id, a season, and a first competition whose
        competitors each have a team with an id.
    """
    if not (isinstance(event, dict) and "id" in event and "season" in event):
        return False
    competitions = event.get("competitions")
    if not isinstance(competitions, list) or not competitions:
        return False
    competition = competitions[0]
    if not isinstance(competition, dict):
        return False
    competitors = competition.get("competitors")
    return isinstance(competitors, list) and all(
        isinstance(c, dict) and isinstance(c.get("team"), dict) and "id" in c["team"]
        for c in competitors
    )


def game_id(sport: Sport, day: date, team_a: str, team_b: str) -> str:
    """Build our permanent id for a game.

    The two teams are sorted, so the id does not depend on which one a source
    calls home. It is a hash of the sport, date and teams, so any source that
    reports the same game gets the same id.

    Args:
        sport: Which sport.
        day: The date the game was played.
        team_a: One team's id.
        team_b: The other team's id.

    Returns:
        An id such as "mbb-3f2a9c01b7d4e5f6".
    """
    first, second = sorted((team_a, team_b))
    text = f"{sport.value}|{day.isoformat()}|{first}|{second}"
    return f"{sport.value}-{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def season_type_of(event: Mapping[str, Any]) -> SeasonType:
    """Classify a game as regular season, conference tournament or postseason.

    ESPN files a conference tournament under the regular season, with a
    tournament id and a conference competition flag, so both are needed.

    Args:
        event: An ESPN scoreboard event.

    Returns:
        The game's season type.

    Raises:
        ValueError: If ESPN's season type is not the regular season or
            postseason.
    """
    kind = event["season"]["type"]
    competition = event["competitions"][0]
    if kind == POSTSEASON_TYPE:
        return SeasonType.POSTSEASON
    if kind != REGULAR_SEASON_TYPE:
        msg = f"event {event['id']} has unexpected season type {kind!r}"
        raise ValueError(msg)
    if competition.get("tournamentId") and competition.get("conferenceCompetition"):
        return SeasonType.CONFERENCE_TOURNAMENT
    return SeasonType.REGULAR


def normalize_scoreboard(
    events: Iterable[Mapping[str, Any]],
    sport: Sport,
    season: int,
    stamp: str,
    teams: Mapping[str, IdentityRow],
    conferences: Mapping[str, IdentityRow],
) -> NormalizedBatch:
    """Map one date's events to teams, games and conference memberships.

    The game date is the date the scoreboard was fetched for, not the event's
    own UTC timestamp, which can fall on the next day for a late game.

    Args:
        events: ESPN scoreboard events, as returned by `EspnAdapter.parse`.
        sport: Which sport.
        season: The year the season ends in.
        stamp: The scoreboard's date as `YYYYMMDD`.
        teams: Team identity rows keyed by ESPN id.
        conferences: Conference identity rows keyed by ESPN id.

    Returns:
        The teams, games and memberships found, each once.

    Raises:
        IdentityError: If a team or conference id is not in the identity files.
        ValueError: If an event has an unexpected shape.
    """
    day = datetime.strptime(stamp, STAMP_FORMAT).date()
    try:
        competitions = [(event, event["competitions"][0]) for event in events]
        seen = [
            competitor["team"]
            for _, competition in competitions
            for competitor in competition["competitors"]
        ]
    except (KeyError, TypeError, IndexError) as error:
        msg = f"a scoreboard event on {day} is not the expected shape: {error!r}"
        raise ValueError(msg) from error
    require_known(teams, (team["id"] for team in seen), "teams")
    require_known(
        conferences,
        (team["conferenceId"] for team in seen if team.get("conferenceId")),
        "conferences",
    )
    games = [
        build_game_checked(event, competition, sport, season, day, teams)
        for event, competition in competitions
    ]
    team_records = {
        team["id"]: build_team(teams[team["id"]], sport, team["id"]) for team in seen
    }
    memberships = {
        (teams[team["id"]].our_id, conferences[team["conferenceId"]].our_id): (
            ConferenceMembership(
                sport=sport,
                sources=frozenset({SOURCE}),
                season=season,
                team_id=teams[team["id"]].our_id,
                conference_id=conferences[team["conferenceId"]].our_id,
            )
        )
        for team in seen
        if team.get("conferenceId")
    }
    return NormalizedBatch(
        teams=tuple(team_records.values()),
        games=tuple(games),
        memberships=tuple(memberships.values()),
    )


def build_team(row: IdentityRow, sport: Sport, espn_id: str) -> Team:
    """Build a team record from an identity row.

    Args:
        row: The team's reviewed identity row.
        sport: Which sport.
        espn_id: ESPN's id for the team.

    Returns:
        The canonical team.
    """
    return Team(
        sport=sport,
        sources=frozenset({SOURCE}),
        team_id=row.our_id,
        name=row.name,
        abbreviation=row.abbreviation or None,
        source_ids={SOURCE: espn_id},
    )


def build_game_checked(
    event: Mapping[str, Any],
    competition: Mapping[str, Any],
    sport: Sport,
    season: int,
    day: date,
    teams: Mapping[str, IdentityRow],
) -> Game:
    """Build a game, turning a wrongly shaped event into a `ValueError`.

    Args:
        event: The ESPN event.
        competition: The event's single competition.
        sport: Which sport.
        season: The year the season ends in.
        day: The date the game is listed under.
        teams: Team identity rows keyed by ESPN id.

    Returns:
        The canonical game.

    Raises:
        ValueError: If the event is missing a field or has the wrong shape,
            naming the event.
    """
    try:
        return build_game(event, competition, sport, season, day, teams)
    except (KeyError, TypeError, AttributeError) as error:
        msg = f"event {event.get('id')} on {day} is not the expected shape: {error!r}"
        raise ValueError(msg) from error


def build_game(
    event: Mapping[str, Any],
    competition: Mapping[str, Any],
    sport: Sport,
    season: int,
    day: date,
    teams: Mapping[str, IdentityRow],
) -> Game:
    """Build a game record from one event.

    Scores are kept only for finished games, because ESPN also reports
    running scores for games in progress.

    Args:
        event: The ESPN event.
        competition: The event's single competition.
        sport: Which sport.
        season: The year the season ends in.
        day: The date the game is listed under.
        teams: Team identity rows keyed by ESPN id.

    Returns:
        The canonical game.

    Raises:
        ValueError: If the event lacks a home and away team.
    """
    by_side = {c["homeAway"]: c for c in competition["competitors"]}
    if set(by_side) != {"home", "away"}:
        msg = f"event {event['id']} does not have one home and one away team"
        raise ValueError(msg)
    home, away = by_side["home"], by_side["away"]
    home_id = teams[home["team"]["id"]].our_id
    away_id = teams[away["team"]["id"]].our_id
    completed = bool(competition["status"]["type"]["completed"])
    tournament = competition.get("tournamentId")
    return Game(
        sport=sport,
        sources=frozenset({SOURCE}),
        game_id=game_id(sport, day, home_id, away_id),
        season=season,
        game_date=day,
        home_team_id=home_id,
        away_team_id=away_id,
        neutral_site=bool(competition.get("neutralSite", False)),
        home_score=int(home["score"]) if completed else None,
        away_score=int(away["score"]) if completed else None,
        completed=completed,
        season_type=season_type_of(event),
        tournament_id=str(tournament) if tournament else None,
    )


def normalize_conferences(
    sport: Sport,
    conferences: Mapping[str, IdentityRow],
    groups: Iterable[Mapping[str, Any]],
) -> tuple[Conference, ...]:
    """Build the conferences that existed in a season.

    Args:
        sport: Which sport.
        conferences: Conference identity rows keyed by ESPN id.
        groups: ESPN's conference group objects for the season.

    Returns:
        One conference per group, named from the identity file.

    Raises:
        IdentityError: If a group is not in the identity file.
    """
    ids = [group["id"] for group in groups]
    require_known(conferences, ids, "conferences")
    return tuple(
        Conference(
            sport=sport,
            sources=frozenset({SOURCE}),
            conference_id=conferences[espn_id].our_id,
            name=conferences[espn_id].name,
            abbreviation=conferences[espn_id].abbreviation or None,
            source_ids={SOURCE: espn_id},
        )
        for espn_id in ids
    )
