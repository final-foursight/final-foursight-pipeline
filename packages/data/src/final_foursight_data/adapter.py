"""The interface every data source implements.

Adding a source means writing one `SourceAdapter` subclass. Nothing downstream
changes. Each adapter does three separate jobs so each can be tested alone:

1. `fetch` talks to the source and returns the bytes exactly as received.
2. `parse` turns those bytes into plain records in the source's own shape.
3. `normalize` maps those records into canonical `Team` and `Game` records.

The caller stores the raw payload before normalizing, so a parsing bug can be
fixed and replayed without fetching again.
"""

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

from final_foursight_schemas import Conference, ConferenceMembership, Game, Sport, Team


@dataclass(frozen=True)
class FetchRequest:
    """What to fetch from a source.

    Attributes:
        sport: Which sport to fetch.
        season: The year the season ends in, so 2026 means 2025-26.
        resource: The source's own name for the thing fetched, such as
            "scoreboard". Meaning is defined by each adapter.
        params: Extra query parameters the adapter understands.
    """

    sport: Sport
    season: int
    resource: str
    params: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RawPayload:
    """A response stored exactly as the source returned it.

    Attributes:
        source: Name of the adapter that fetched it.
        request: The request that produced it.
        fetched_at: When the response was received, timezone-aware.
        content: The raw response bytes.
    """

    source: str
    request: FetchRequest
    fetched_at: datetime
    content: bytes


@dataclass(frozen=True)
class NormalizedBatch:
    """Canonical records produced from one payload.

    Attributes:
        teams: Canonical teams found in the payload.
        games: Canonical games found in the payload.
        conferences: Canonical conferences found in the payload.
        memberships: Which conference each team was in, by season.
    """

    teams: tuple[Team, ...] = ()
    games: tuple[Game, ...] = ()
    conferences: tuple[Conference, ...] = ()
    memberships: tuple[ConferenceMembership, ...] = ()


class SourceAdapter(ABC):
    """Base class for a data source.

    Attributes:
        name: Short, stable source name, used in provenance and storage paths.
    """

    name: ClassVar[str]

    @abstractmethod
    def fetch(self, request: FetchRequest) -> RawPayload:
        """Fetch one resource from the source.

        Implementations must respect the source's rate limits and must stop
        immediately on a 429 or 403 response.

        Args:
            request: What to fetch.

        Returns:
            The response, unmodified.
        """

    @abstractmethod
    def parse(self, payload: RawPayload) -> list[dict[str, Any]]:
        """Turn a raw payload into records in the source's own shape.

        Args:
            payload: A payload returned by `fetch`.

        Returns:
            One dict per record, with the source's own field names.
        """

    @abstractmethod
    def normalize(
        self, records: list[dict[str, Any]], request: FetchRequest
    ) -> NormalizedBatch:
        """Map parsed records into canonical records.

        Args:
            records: Records returned by `parse`.
            request: The request that produced them, for sport and season.

        Returns:
            The canonical teams and games found in the records.
        """

    def ingest(self, request: FetchRequest) -> tuple[RawPayload, NormalizedBatch]:
        """Run fetch, parse and normalize in order.

        Args:
            request: What to fetch.

        Returns:
            The raw payload, for the caller to store, and the normalized batch.
        """
        payload = self.fetch(request)
        records = self.parse(payload)
        return payload, self.normalize(records, request)
