"""Tests for mapping ESPN events to canonical records."""

import copy
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest

from final_foursight_data.espn_normalize import (
    game_id,
    normalize_conferences,
    normalize_scoreboard,
    season_type_of,
)
from final_foursight_data.identity import IdentityError, IdentityRow
from final_foursight_schemas import SeasonType, Sport

EventReader = Callable[[str], list[dict[str, Any]]]
REGULAR = "espn_scoreboard_regular_2025.json"
FIRST_FOUR = "espn_scoreboard_first_four_2025.json"


def run(
    events: list[dict[str, Any]],
    teams: dict[str, IdentityRow],
    conferences: dict[str, IdentityRow],
    stamp: str = "20250104",
) -> Any:  # noqa: ANN401 - a NormalizedBatch
    """Normalize events for 2025."""
    return normalize_scoreboard(events, Sport.MBB, 2025, stamp, teams, conferences)


def test_game_id_ignores_home_and_away_but_not_the_date() -> None:
    """The same game gets the same id from any source."""
    one = game_id(Sport.MBB, date(2025, 1, 4), "illinois", "indiana")
    assert one == game_id(Sport.MBB, date(2025, 1, 4), "indiana", "illinois")
    assert one != game_id(Sport.MBB, date(2025, 1, 5), "illinois", "indiana")
    assert one.startswith("mbb-")


def test_regular_season_games(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Scores, sides and flags come through, and the date is the request's."""
    batch = run(recorded_events(REGULAR), team_rows, conference_rows)
    assert len(batch.games) == 3
    game = batch.games[0]
    assert (game.home_score, game.away_score) == (76, 52)
    assert game.home_team_id == team_rows["2633"].our_id
    assert game.away_team_id == team_rows["8"].our_id
    assert game.completed
    assert not game.neutral_site
    assert game.season_type is SeasonType.REGULAR
    assert game.tournament_id is None
    assert game.game_date == date(2025, 1, 4)
    assert game.sources == {"espn"}


def test_teams_and_memberships_are_unique(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Each team and each team's conference appears once."""
    batch = run(recorded_events(REGULAR), team_rows, conference_rows)
    assert len(batch.teams) == 6
    assert len(batch.memberships) == 6
    team = next(t for t in batch.teams if t.source_ids["espn"] == "2633")
    assert team.team_id == team_rows["2633"].our_id
    membership = next(m for m in batch.memberships if m.team_id == team.team_id)
    assert membership.season == 2025
    assert membership.conference_id == "conf-23"


def test_first_four_is_postseason_at_a_neutral_site(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """NCAA tournament games carry the tournament id."""
    batch = run(recorded_events(FIRST_FOUR), team_rows, conference_rows, "20250318")
    assert {g.season_type for g in batch.games} == {SeasonType.POSTSEASON}
    assert {g.tournament_id for g in batch.games} == {"22"}
    assert all(g.neutral_site for g in batch.games)


def test_conference_tournament_needs_the_tournament_and_the_flag(
    recorded_events: EventReader,
) -> None:
    """A regular-season event is a conference tournament only with both."""
    event = copy.deepcopy(recorded_events(REGULAR)[0])
    assert season_type_of(event) is SeasonType.REGULAR
    event["competitions"][0]["tournamentId"] = 5
    assert season_type_of(event) is SeasonType.CONFERENCE_TOURNAMENT
    event["competitions"][0]["conferenceCompetition"] = False
    assert season_type_of(event) is SeasonType.REGULAR


def test_unexpected_season_type_fails(
    recorded_events: EventReader,
) -> None:
    """A preseason or offseason event is not guessed at."""
    event = copy.deepcopy(recorded_events(REGULAR)[0])
    event["season"]["type"] = 1
    with pytest.raises(ValueError, match="unexpected season type"):
        season_type_of(event)


def test_unfinished_game_has_no_scores(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A running score is not a final score."""
    events = copy.deepcopy(recorded_events(REGULAR))
    events[0]["competitions"][0]["status"]["type"]["completed"] = False
    game = run(events, team_rows, conference_rows).games[0]
    assert not game.completed
    assert game.home_score is None
    assert game.away_score is None


def test_a_team_without_a_conference_has_no_membership(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A non-Division I opponent keeps its game but gets no membership."""
    events = copy.deepcopy(recorded_events(REGULAR))
    del events[0]["competitions"][0]["competitors"][1]["team"]["conferenceId"]
    batch = run(events, team_rows, conference_rows)
    assert len(batch.games) == 3
    assert len(batch.memberships) == 5
    assert team_rows["8"].our_id not in {m.team_id for m in batch.memberships}


def test_missing_identities_are_all_reported(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Unknown teams and conferences stop the run, listing every one."""
    teams = {k: v for k, v in team_rows.items() if k not in {"2633", "8"}}
    with pytest.raises(IdentityError, match=r"\['8', '2633'\]"):
        run(recorded_events(REGULAR), teams, conference_rows)
    with pytest.raises(IdentityError, match="conferences"):
        run(recorded_events(REGULAR), team_rows, {})


def test_event_without_both_sides_fails(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Two home teams cannot become a game."""
    events = copy.deepcopy(recorded_events(REGULAR))
    events[0]["competitions"][0]["competitors"][1]["homeAway"] = "home"
    with pytest.raises(ValueError, match="one home and one away"):
        run(events, team_rows, conference_rows)


def test_normalize_conferences_names_come_from_the_identity_file() -> None:
    """One conference per group, with our id and ESPN's id."""
    rows = {"7": IdentityRow("big-ten", "Big Ten", "B10")}
    conferences = normalize_conferences(Sport.MBB, rows, [{"id": "7"}])
    assert len(conferences) == 1
    assert conferences[0].conference_id == "big-ten"
    assert conferences[0].source_ids == {"espn": "7"}
    assert conferences[0].name == "Big Ten"
    assert conferences[0].abbreviation == "B10"
    with pytest.raises(IdentityError):
        normalize_conferences(Sport.MBB, rows, [{"id": "7"}, {"id": "8"}])


def test_wrongly_shaped_event_is_a_value_error(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """A missing score or status names the event instead of a traceback."""
    events = copy.deepcopy(recorded_events(REGULAR))
    del events[1]["competitions"][0]["competitors"][0]["score"]
    with pytest.raises(ValueError, match=f"event {events[1]['id']}"):
        run(events, team_rows, conference_rows)
    events = copy.deepcopy(recorded_events(REGULAR))
    del events[0]["competitions"][0]["status"]
    with pytest.raises(ValueError, match="not the expected shape"):
        run(events, team_rows, conference_rows)


def test_event_missing_its_competitors_is_a_value_error(
    recorded_events: EventReader,
    team_rows: dict[str, IdentityRow],
    conference_rows: dict[str, IdentityRow],
) -> None:
    """Called directly, a wrongly shaped event is still the documented error."""
    events = copy.deepcopy(recorded_events(REGULAR))
    del events[0]["competitions"][0]["competitors"]
    with pytest.raises(ValueError, match="not the expected shape"):
        run(events, team_rows, conference_rows)
