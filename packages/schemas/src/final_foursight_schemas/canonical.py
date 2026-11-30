"""Canonical records: one reconciled version of each entity across sources.

This is a draft that covers what the ESPN men's port needs: teams,
conferences, per-season conference membership, games and tournament entries.
Expect it to change as real data exercises it. Every record carries
its provenance, so a disagreement between sources stays visible instead of
being silently overwritten.
"""

from datetime import date
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from final_foursight_schemas.sport import Sport


class SeasonType(StrEnum):
    """Which part of the season a game belongs to."""

    REGULAR = "regular"
    CONFERENCE_TOURNAMENT = "conference_tournament"
    POSTSEASON = "postseason"


class BidType(StrEnum):
    """How a team earned its place in the NCAA Tournament field."""

    AUTOMATIC = "automatic"
    AT_LARGE = "at_large"


class CanonicalRecord(BaseModel):
    """Base class for every canonical record.

    Records are immutable and reject unknown fields, so a typo in a field name
    fails loudly instead of being dropped.

    Attributes:
        sport: Which sport the record belongs to.
        sources: Names of every source that reported this record.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    sport: Sport
    sources: frozenset[str] = Field(min_length=1)


def check_source_ids_listed[T: CanonicalRecord](record: T) -> T:
    """Require that every source with an id is also listed as a source.

    Args:
        record: A record with `source_ids` and `sources` fields.

    Returns:
        The same record, if valid.

    Raises:
        ValueError: If `source_ids` names a source missing from `sources`.
    """
    unknown = set(record.source_ids) - record.sources  # type: ignore[attr-defined]
    if unknown:
        msg = f"source_ids has sources not in sources: {sorted(unknown)}"
        raise ValueError(msg)
    return record


class Team(CanonicalRecord):
    """A team with its identity mapped across sources.

    Attributes:
        team_id: Our own permanent identifier for the team.
        name: Display name.
        source_ids: Each reporting source's own identifier for the team, keyed
            by source name. Every key must also appear in `sources`.
    """

    team_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    abbreviation: str | None = None
    source_ids: dict[str, str]

    @model_validator(mode="after")
    def check_source_ids(self) -> Self:
        """Require that every source with an id is listed as a source.

        Returns:
            The validated record.
        """
        return check_source_ids_listed(self)


class Conference(CanonicalRecord):
    """A conference, with its identity mapped across sources.

    Attributes:
        conference_id: Our own permanent identifier for the conference.
        name: Display name.
        abbreviation: Short name such as "SEC", if the source has one.
        source_ids: Each reporting source's own identifier, keyed by source.
    """

    conference_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    abbreviation: str | None = None
    source_ids: dict[str, str]

    @model_validator(mode="after")
    def check_source_ids(self) -> Self:
        """Require that every source with an id is listed as a source.

        Returns:
            The validated record.
        """
        return check_source_ids_listed(self)


class ConferenceMembership(CanonicalRecord):
    """Which conference a team belongs to in one season.

    One record per team per season, so realignment is history and not an
    overwrite.

    Attributes:
        season: The year the season ends in, so 2026 means 2025-26.
        team_id: `Team.team_id`.
        conference_id: `Conference.conference_id`.
    """

    season: int = Field(ge=1900)
    team_id: str = Field(min_length=1)
    conference_id: str = Field(min_length=1)


class TournamentEntry(CanonicalRecord):
    """One team's place in one season's NCAA Tournament field.

    ESPN supplies seed and region. The overall seed and bid type come from
    other sources, so they are None until one of them reports.

    Attributes:
        season: The year the season ends in, so 2026 means 2025-26.
        team_id: `Team.team_id`.
        seed: Seed within the region, 1 to 16.
        region: Region name as the source reports it.
        overall_seed: Committee's overall rank of the field, 1 to 68.
        bid_type: Automatic or at-large.
        first_four: Whether the team played in the First Four.
    """

    season: int = Field(ge=1900)
    team_id: str = Field(min_length=1)
    seed: int = Field(ge=1, le=16)
    region: str = Field(min_length=1)
    overall_seed: int | None = Field(default=None, ge=1, le=68)
    bid_type: BidType | None = None
    first_four: bool = False


class Game(CanonicalRecord):
    """A single game, scheduled or completed.

    Attributes:
        game_id: Our own permanent identifier for the game.
        season: The year the season ends in, so 2026 means 2025-26.
        game_date: The calendar date the game is played on.
        home_team_id: `Team.team_id` of the home team. At a neutral site, the
            team designated as home.
        away_team_id: `Team.team_id` of the away team.
        neutral_site: Whether the game is at a neutral site, which matters for
            quadrant classification.
        home_score: Home team's final score, or None until the game is final.
        away_score: Away team's final score, or None until the game is final.
        completed: Whether the game is final.
        season_type: Regular season, conference tournament or postseason.
        tournament_id: The source's tournament id for tournament games, such
            as the NCAA Tournament, or None for other games.
    """

    game_id: str = Field(min_length=1)
    season: int = Field(ge=1900)
    game_date: date
    home_team_id: str = Field(min_length=1)
    away_team_id: str = Field(min_length=1)
    neutral_site: bool
    home_score: int | None = Field(default=None, ge=0)
    away_score: int | None = Field(default=None, ge=0)
    completed: bool
    season_type: SeasonType
    tournament_id: str | None = None

    @model_validator(mode="after")
    def check_game(self) -> Self:
        """Require two different teams and either both scores or neither.

        Returns:
            The validated record.

        Raises:
            ValueError: If both sides are the same team, only one score is
                set, or a completed game has no scores.
        """
        if self.home_team_id == self.away_team_id:
            msg = "home_team_id and away_team_id must differ"
            raise ValueError(msg)
        if (self.home_score is None) != (self.away_score is None):
            msg = "home_score and away_score must both be set or both be None"
            raise ValueError(msg)
        if self.completed and self.home_score is None:
            msg = "a completed game must have scores"
            raise ValueError(msg)
        return self
