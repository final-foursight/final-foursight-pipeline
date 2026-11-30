"""Canonical table definitions and published output formats.

Every other pipeline package depends on this one, and it depends on none of
them. It holds the shared vocabulary: which sports exist, and the shape of the
canonical records that sit between the source adapters and the models.
"""

from final_foursight_schemas.canonical import (
    BidType,
    CanonicalRecord,
    Conference,
    ConferenceMembership,
    Game,
    SeasonType,
    Team,
    TournamentEntry,
)
from final_foursight_schemas.sport import Sport
from final_foursight_schemas.tables import (
    CONFERENCE_MEMBERSHIPS,
    CONFERENCES,
    GAMES,
    TABLE_COLUMNS,
    TEAMS,
    row_of,
    table_key,
)

__all__ = [
    "CONFERENCES",
    "CONFERENCE_MEMBERSHIPS",
    "GAMES",
    "TABLE_COLUMNS",
    "TEAMS",
    "BidType",
    "CanonicalRecord",
    "Conference",
    "ConferenceMembership",
    "Game",
    "SeasonType",
    "Sport",
    "Team",
    "TournamentEntry",
    "row_of",
    "table_key",
]
