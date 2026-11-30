"""The ESPN source adapter.

ESPN's public site API serves one scoreboard per date. Each scoreboard event
carries the final score, the neutral-site flag, both teams with their
conference id, and for NCAA Tournament games the seed (`curatedRank.current`)
and the region and round (in the event note headline).

Two details found against real responses, and why they matter:

- A plain `?dates=YYYYMMDD` request returns only a featured subset of games
  (13 of 139 on 2025-01-04). Adding `groups=50&limit=400` returns every
  Division I game, so every scoreboard request sends both.
- A response with as many events as the limit may be cut off, so `parse` fails
  loudly instead of quietly dropping games.

`normalize` is not built yet. It waits on the canonical records for
conferences and tournament entries.
"""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, ClassVar

from loguru import logger

from final_foursight_data.adapter import (
    FetchRequest,
    NormalizedBatch,
    RawPayload,
    SourceAdapter,
)
from final_foursight_data.espn_normalize import (
    normalize_conferences,
    normalize_scoreboard,
)
from final_foursight_data.http import fetch_bytes
from final_foursight_data.identity import load_identity
from final_foursight_data.rate_limit import RateLimiter
from final_foursight_schemas import Sport

log = logger.bind(source="espn")

SITE_API = "https://site.api.espn.com/apis/site/v2/sports/basketball"
CORE_API = "https://sports.core.api.espn.com/v2/sports/basketball/leagues"
SPORT_PATHS: dict[Sport, str] = {
    Sport.MBB: "mens-college-basketball",
    Sport.WBB: "womens-college-basketball",
}
# ESPN's group id for all of NCAA Division I.
DIVISION_I_GROUP = 50
SCOREBOARD_LIMIT = 400
# ESPN states no limit for this API. This is a courteous placeholder, to be
# raised if ESPN ever answers 429, and lowered only with evidence it is safe.
MIN_INTERVAL_SECONDS = 2.0
SCOREBOARD = "scoreboard"
SEASON = "season"
# The list of conference groups under Division I for a season, and one group.
GROUPS = "groups"
GROUP = "group"
DATE_PARAM = "date"
GROUP_ID_PARAM = "group_id"
# ESPN season type 2 is the regular season, whose groups list every conference
# for the season.
GROUPS_SEASON_TYPE = 2


class TruncatedResponseError(ValueError):
    """Raised when a scoreboard has as many events as the request limit.

    Such a response may have been cut off, so the run stops and the limit must
    be raised before any date is stored.
    """


class EspnAdapter(SourceAdapter):
    """Fetches and parses ESPN scoreboards and season resources.

    Attributes:
        name: The source name used in provenance and storage paths.
        limiter: Spaces requests from each other.
        opener: Fetches a URL and returns the body. Replaceable in tests.
        now: Returns the current time. Replaceable in tests.
    """

    name: ClassVar[str] = "espn"

    def __init__(
        self,
        limiter: RateLimiter | None = None,
        opener: Callable[[str, RateLimiter], bytes] = fetch_bytes,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Create an adapter.

        Args:
            limiter: Request spacing. Defaults to `MIN_INTERVAL_SECONDS`.
            opener: Fetches a URL and returns the body bytes.
            now: Returns the current time, timezone-aware.
        """
        self.limiter = limiter or RateLimiter(MIN_INTERVAL_SECONDS)
        self.opener = opener
        self.now = now

    @staticmethod
    def url(request: FetchRequest) -> str:
        """Build the request URL.

        Args:
            request: A "scoreboard" request with a `date` parameter, a
                "season" request, a "groups" request for the conference list,
                or a "group" request with a `group_id` parameter.

        Returns:
            The full URL.

        Raises:
            ValueError: If the resource is unknown or the date is missing.
        """
        path = SPORT_PATHS[request.sport]
        if request.resource == SCOREBOARD:
            date = request.params.get(DATE_PARAM, "")
            # Exactly eight digits, so a date can never carry query delimiters
            # that would override the groups or limit parameters.
            if not re.fullmatch(r"\d{8}", date):
                msg = "a scoreboard request needs a 'date' parameter (YYYYMMDD)"
                raise ValueError(msg)
            try:
                # Rejects eight digits that are not a real calendar date.
                datetime.strptime(date, "%Y%m%d")
            except ValueError as error:
                msg = f"the 'date' parameter {date!r} is not a real date"
                raise ValueError(msg) from error
            return (
                f"{SITE_API}/{path}/scoreboard?dates={date}"
                f"&groups={DIVISION_I_GROUP}&limit={SCOREBOARD_LIMIT}"
            )
        if request.resource == SEASON:
            return f"{CORE_API}/{path}/seasons/{request.season}"
        groups = (
            f"{CORE_API}/{path}/seasons/{request.season}"
            f"/types/{GROUPS_SEASON_TYPE}/groups"
        )
        if request.resource == GROUPS:
            return f"{groups}/{DIVISION_I_GROUP}/children?limit=100"
        if request.resource == GROUP:
            group_id = request.params.get(GROUP_ID_PARAM, "")
            if not re.fullmatch(r"\d+", group_id):
                msg = "a group request needs a numeric 'group_id' parameter"
                raise ValueError(msg)
            return f"{groups}/{group_id}"
        msg = f"unknown ESPN resource: {request.resource!r}"
        raise ValueError(msg)

    def fetch(self, request: FetchRequest) -> RawPayload:
        """Fetch one ESPN resource.

        Args:
            request: What to fetch.

        Returns:
            The response bytes exactly as received.

        Raises:
            HardStopError: If ESPN answers 403 or 429.
        """
        url = self.url(request)
        content = self.opener(url, self.limiter)
        # Taken after the response arrives, so it records when we received it.
        fetched_at = self.now()
        return RawPayload(
            source=self.name, request=request, fetched_at=fetched_at, content=content
        )

    def parse(self, payload: RawPayload) -> list[dict[str, Any]]:
        """Turn a payload into ESPN's own records.

        A scoreboard becomes one record per event. Every other resource becomes
        a single record. Events missing an id, season or competition are skipped
        with a warning, because ESPN sometimes lists empty placeholders. A body
        that is not the expected shape is an error, not an empty scoreboard.

        Args:
            payload: A payload returned by `fetch`.

        Returns:
            The records, in ESPN's own shape.

        Raises:
            TruncatedResponseError: If a scoreboard reached the request limit.
            ValueError: If the body is not the expected JSON.
        """
        body = json.loads(payload.content)
        if not isinstance(body, dict):
            msg = f"expected a JSON object, got {type(body).__name__}"
            raise ValueError(msg)
        if payload.request.resource in {SEASON, GROUPS, GROUP}:
            return [body]
        events = body.get("events")
        if not isinstance(events, list):
            msg = "scoreboard has no list of events"
            raise ValueError(msg)
        if len(events) >= SCOREBOARD_LIMIT:
            msg = (
                f"scoreboard has {len(events)} events, at the limit of "
                f"{SCOREBOARD_LIMIT}: it may be cut off"
            )
            raise TruncatedResponseError(msg)
        complete = [
            event
            for event in events
            if isinstance(event, dict)
            and "id" in event
            and "season" in event
            and "competitions" in event
        ]
        if skipped := len(events) - len(complete):
            log.warning("skipped {} malformed event(s)", skipped)
        return complete

    def normalize(
        self, records: list[dict[str, Any]], request: FetchRequest
    ) -> NormalizedBatch:
        """Map parsed records to canonical records.

        A scoreboard becomes teams, games and conference memberships. A
        conference group becomes a conference. Other resources hold nothing
        canonical and give an empty batch.

        Args:
            records: Records returned by `parse`.
            request: The request that produced them.

        Returns:
            The canonical records found.

        Raises:
            IdentityError: If a team or conference is missing from its
                reviewed identity file.
        """
        sport = request.sport
        if request.resource == SCOREBOARD:
            return normalize_scoreboard(
                records,
                sport,
                request.season,
                request.params[DATE_PARAM],
                load_identity(sport, "teams"),
                load_identity(sport, "conferences"),
            )
        if request.resource == GROUP:
            conferences = normalize_conferences(
                sport, load_identity(sport, "conferences"), records
            )
            return NormalizedBatch(conferences=conferences)
        return NormalizedBatch()
