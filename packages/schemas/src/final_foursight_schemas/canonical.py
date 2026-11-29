"""Canonical records: one reconciled version of each entity across sources.

This is a first draft that covers only what the ESPN men's port needs (teams
and games). Expect it to change as real data exercises it. Every record carries
its provenance, so a disagreement between sources stays visible instead of
being silently overwritten.
"""

from datetime import date
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from final_foursight_schemas.sport import Sport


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
    source_ids: dict[str, str]

    @model_validator(mode="after")
    def check_source_ids(self) -> Self:
        """Require that every source with an id is listed as a source.

        Returns:
            The validated record.

        Raises:
            ValueError: If `source_ids` names a source missing from `sources`.
        """
        unknown = set(self.source_ids) - self.sources
        if unknown:
            msg = f"source_ids has sources not in sources: {sorted(unknown)}"
            raise ValueError(msg)
        return self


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
    """

    game_id: str = Field(min_length=1)
    season: int = Field(ge=1900)
    game_date: date
    home_team_id: str = Field(min_length=1)
    away_team_id: str = Field(min_length=1)
    neutral_site: bool
    home_score: int | None = Field(default=None, ge=0)
    away_score: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def check_game(self) -> Self:
        """Require two different teams and either both scores or neither.

        Returns:
            The validated record.

        Raises:
            ValueError: If both sides are the same team, or only one score is
                set.
        """
        if self.home_team_id == self.away_team_id:
            msg = "home_team_id and away_team_id must differ"
            raise ValueError(msg)
        if (self.home_score is None) != (self.away_score is None):
            msg = "home_score and away_score must both be set or both be None"
            raise ValueError(msg)
        return self
