"""Tests for the canonical records."""

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from final_foursight_schemas import (
    BidType,
    Conference,
    ConferenceMembership,
    Game,
    SeasonType,
    Sport,
    Team,
    TournamentEntry,
)


def make_game(**overrides: Any) -> Game:  # noqa: ANN401 - overrides are field values
    """Build a valid completed game, with any fields replaced.

    Args:
        **overrides: Field values to replace in the default game.

    Returns:
        A game built from the defaults and the overrides.
    """
    fields: dict[str, Any] = {
        "sport": Sport.MBB,
        "sources": frozenset({"espn"}),
        "game_id": "g1",
        "season": 2026,
        "game_date": date(2025, 11, 4),
        "home_team_id": "illinois",
        "away_team_id": "purdue",
        "neutral_site": False,
        "home_score": 80,
        "away_score": 75,
        "completed": True,
        "season_type": SeasonType.REGULAR,
    }
    fields.update(overrides)
    return Game(**fields)


def test_team_accepts_valid_record() -> None:
    """A team with matching sources and source ids is valid."""
    team = Team(
        sport=Sport.MBB,
        sources=frozenset({"espn", "sportsref"}),
        team_id="illinois",
        name="Illinois",
        source_ids={"espn": "356", "sportsref": "illinois"},
    )
    assert team.name == "Illinois"


def test_team_rejects_source_id_from_unlisted_source() -> None:
    """A source id is invalid if its source is not in the sources set."""
    with pytest.raises(ValidationError, match="not in sources"):
        Team(
            sport=Sport.MBB,
            sources=frozenset({"espn"}),
            team_id="illinois",
            name="Illinois",
            source_ids={"sportsref": "illinois"},
        )


def test_record_requires_at_least_one_source() -> None:
    """Provenance is mandatory, so an empty sources set is rejected."""
    with pytest.raises(ValidationError):
        Team(
            sport=Sport.MBB,
            sources=frozenset(),
            team_id="illinois",
            name="Illinois",
            source_ids={},
        )


def test_record_rejects_unknown_fields() -> None:
    """A misspelled field name fails instead of being dropped."""
    with pytest.raises(ValidationError):
        Team(
            sport=Sport.MBB,
            sources=frozenset({"espn"}),
            team_id="illinois",
            name="Illinois",
            source_ids={"espn": "356"},
            nickname="Illini",  # type: ignore[call-arg]
        )


def test_record_is_immutable() -> None:
    """Records cannot be changed after they are built."""
    game = make_game()
    with pytest.raises(ValidationError):
        game.home_score = 90  # type: ignore[misc]


def test_game_accepts_completed_game() -> None:
    """A game with both scores is valid."""
    game = make_game()
    assert (game.home_score, game.away_score) == (80, 75)


def test_game_accepts_scheduled_game() -> None:
    """A game with no scores yet is valid."""
    game = make_game(home_score=None, away_score=None, completed=False)
    assert game.home_score is None


def test_game_rejects_one_missing_score() -> None:
    """A game with only one score is invalid."""
    with pytest.raises(ValidationError, match="both be set or both be None"):
        make_game(away_score=None)


def test_game_rejects_same_team_on_both_sides() -> None:
    """A team cannot play itself."""
    with pytest.raises(ValidationError, match="must differ"):
        make_game(away_team_id="illinois")


def test_game_rejects_negative_score() -> None:
    """Scores cannot be negative."""
    with pytest.raises(ValidationError):
        make_game(home_score=-1)


def test_game_rejects_completed_without_scores() -> None:
    """A final game must report its scores."""
    with pytest.raises(ValidationError, match="must have scores"):
        make_game(home_score=None, away_score=None)


def test_game_accepts_scheduled_game_not_completed() -> None:
    """A scheduled game has no scores and is not completed."""
    game = make_game(home_score=None, away_score=None, completed=False)
    assert not game.completed


def test_conference_rejects_source_id_from_unlisted_source() -> None:
    """Conference source ids follow the same provenance rule as teams."""
    with pytest.raises(ValidationError, match="not in sources"):
        Conference(
            sport=Sport.MBB,
            sources=frozenset({"espn"}),
            conference_id="big-ten",
            name="Big Ten",
            source_ids={"sportsref": "big-ten"},
        )


def test_membership_is_per_season() -> None:
    """The same team can have a different conference in another season."""
    fields = {"sport": Sport.MBB, "sources": frozenset({"espn"})}
    old = ConferenceMembership(
        **fields, season=2012, team_id="maryland", conference_id="acc"
    )
    new = ConferenceMembership(
        **fields, season=2015, team_id="maryland", conference_id="big-ten"
    )
    assert old.conference_id != new.conference_id


def make_entry(**overrides: Any) -> TournamentEntry:  # noqa: ANN401 - field values
    """Build a valid tournament entry, with any fields replaced.

    Args:
        **overrides: Field values to replace in the default entry.

    Returns:
        An entry built from the defaults and the overrides.
    """
    fields: dict[str, Any] = {
        "sport": Sport.MBB,
        "sources": frozenset({"espn"}),
        "season": 2025,
        "team_id": "illinois",
        "seed": 1,
        "region": "East",
    }
    fields.update(overrides)
    return TournamentEntry(**fields)


def test_entry_defaults_leave_wikipedia_fields_empty() -> None:
    """Overall seed and bid type are unknown until another source reports."""
    entry = make_entry()
    assert entry.overall_seed is None
    assert entry.bid_type is None
    assert not entry.first_four


def test_entry_accepts_full_record() -> None:
    """An entry with every field is valid."""
    entry = make_entry(overall_seed=2, bid_type=BidType.AT_LARGE, first_four=False)
    assert entry.bid_type is BidType.AT_LARGE


@pytest.mark.parametrize(
    "overrides",
    [{"seed": 0}, {"seed": 17}, {"overall_seed": 0}, {"overall_seed": 69}],
)
def test_entry_rejects_out_of_range_seeds(overrides: dict[str, int]) -> None:
    """Seeds are 1 to 16 and overall seeds are 1 to 68."""
    with pytest.raises(ValidationError):
        make_entry(**overrides)
