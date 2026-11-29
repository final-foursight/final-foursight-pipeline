"""Tests for the source adapter interface, using a fake in-memory source."""

from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest

from final_foursight_data.adapter import (
    FetchRequest,
    NormalizedBatch,
    RawPayload,
    SourceAdapter,
)
from final_foursight_schemas import Sport, Team


class FakeAdapter(SourceAdapter):
    """A source that returns two fixed team names, with no network."""

    name: ClassVar[str] = "fake"

    def fetch(self, request: FetchRequest) -> RawPayload:
        """Return a fixed payload for any request."""
        return RawPayload(
            source=self.name,
            request=request,
            fetched_at=datetime(2025, 11, 4, tzinfo=UTC),
            content=b"illinois,purdue",
        )

    def parse(self, payload: RawPayload) -> list[dict[str, Any]]:
        """Split the comma-separated names into one record each."""
        return [{"name": n} for n in payload.content.decode().split(",")]

    def normalize(
        self, records: list[dict[str, Any]], request: FetchRequest
    ) -> NormalizedBatch:
        """Turn each record into a canonical team."""
        teams = tuple(
            Team(
                sport=request.sport,
                sources=frozenset({self.name}),
                team_id=r["name"],
                name=r["name"].title(),
                source_ids={self.name: r["name"]},
            )
            for r in records
        )
        return NormalizedBatch(teams=teams)


def test_ingest_runs_fetch_parse_and_normalize_in_order() -> None:
    """Ingest returns the raw payload and the normalized records."""
    request = FetchRequest(sport=Sport.MBB, season=2026, resource="teams")

    payload, batch = FakeAdapter().ingest(request)

    assert payload.content == b"illinois,purdue"
    assert [team.name for team in batch.teams] == ["Illinois", "Purdue"]
    assert batch.games == ()


def test_adapter_cannot_be_used_without_implementing_every_step() -> None:
    """A subclass missing a step fails at construction, not mid-run."""

    class Incomplete(SourceAdapter):
        """An adapter that only implements fetch."""

        name: ClassVar[str] = "incomplete"

        def fetch(self, request: FetchRequest) -> RawPayload:
            """Never called."""
            raise NotImplementedError

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]
