"""Daily snapshot of the NCAA NET rankings.

The NET is not published year-round and cannot be recovered for a day that was
missed, so this job runs daily and keeps every distinct publication. The
response says which games it is "Through", for example "Through Games Apr. 06
2026". That text is the identity of a snapshot: if it matches one already
stored, nothing is written.

Each snapshot is stored exactly as received, plus a small metadata file with
the fetch time. The data file is written last, so its presence means the
snapshot is complete.

Sample run commands:

    uv run ingest-net --sport mbb
    FOURSIGHT_STORAGE_URL=file://./data uv run ingest-net --sport mbb
"""

import argparse
import calendar
import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from final_foursight_data.http import fetch_bytes
from final_foursight_data.rate_limit import HardStopError, RateLimiter
from final_foursight_schemas import Sport
from final_foursight_storage import Storage, storage_from_env

SOURCE = "ncaa-api"
BASE_URL = "https://ncaa-api.henrygd.me/rankings/"
# The source asks for at most 3 requests per second. A daily job makes one.
MIN_INTERVAL_SECONDS = 1.0

NET_PATHS: dict[Sport, str] = {
    Sport.MBB: "basketball-men/d1/ncaa-mens-basketball-net-rankings",
}

# calendar.month_abbr[0] is empty, so numbering starts at the second entry.
MONTHS: dict[str, int] = {
    name.lower(): number for number, name in enumerate(calendar.month_abbr) if name
}
# Matches "Through Games Apr. 06 2026" and long forms such as "Sept. 3 2026".
UPDATED_PATTERN = re.compile(
    r"Through Games\s+([A-Za-z]{3})[A-Za-z]*\.?\s+(\d{1,2})\s+(\d{4})"
)
# The season ends in the spring, so August onward belongs to the next year.
LAST_SPRING_MONTH = 7


class UnrecognizedResponseError(ValueError):
    """Raised when a response is not the NET table we expect.

    The job stops instead of guessing, so a changed page is noticed at once and
    nothing malformed is stored.
    """


@dataclass(frozen=True)
class SnapshotResult:
    """What one run of the job did.

    Attributes:
        stored: True if a new snapshot was written, False if it was a repeat.
        key: Storage key of the snapshot's data file.
        updated: The response's own "Through Games ..." text.
    """

    stored: bool
    key: str
    updated: str


def net_url(sport: Sport) -> str:
    """Build the request URL for a sport's NET rankings.

    Args:
        sport: Which sport to fetch.

    Returns:
        The full URL.

    Raises:
        ValueError: If no source path is configured for the sport yet.
    """
    if sport not in NET_PATHS:
        msg = f"NET snapshots are not built for sport {sport.value!r}"
        raise ValueError(msg)
    return BASE_URL + NET_PATHS[sport]


def parse_through_date(updated: str) -> date:
    """Read the date out of a "Through Games Apr. 06 2026" text.

    Args:
        updated: The response's `updated` field.

    Returns:
        The date of the last games included.

    Raises:
        UnrecognizedResponseError: If the text does not have that shape.
    """
    match = UPDATED_PATTERN.search(updated)
    month = MONTHS.get(match.group(1).lower()) if match else None
    if match is None or month is None:
        msg = f"cannot read a date from updated text {updated!r}"
        raise UnrecognizedResponseError(msg)
    return date(int(match.group(3)), month, int(match.group(2)))


def season_for(through: date) -> int:
    """Name the season a date falls in, by the year the season ends.

    Args:
        through: Any date in the season.

    Returns:
        The ending year, so 2026 means 2025-26.
    """
    return through.year if through.month <= LAST_SPRING_MONTH else through.year + 1


def snapshot_key(sport: Sport, through: date) -> str:
    """Build the storage key of a snapshot's data file.

    Args:
        sport: Which sport the snapshot is for.
        through: The date of the last games included.

    Returns:
        A key such as `raw/mbb/ncaa-api/net-rankings/2026/through-2026-04-06.json`.
    """
    season = season_for(through)
    return f"raw/{sport.value}/{SOURCE}/net-rankings/{season}/through-{through}.json"


def read_updated(payload: bytes) -> str:
    """Pull the `updated` text out of a response and sanity-check it.

    Args:
        payload: The response body.

    Returns:
        The `updated` text.

    Raises:
        UnrecognizedResponseError: If the body is not JSON, has no `updated`
            text, or has no ranking rows.
    """
    try:
        document = json.loads(payload)
        updated = document["updated"]
        rows = document["data"]
    except (ValueError, KeyError, TypeError) as error:
        msg = "response is not the expected NET JSON"
        raise UnrecognizedResponseError(msg) from error
    if not isinstance(updated, str) or not isinstance(rows, list) or not rows:
        msg = "response has no updated text or no ranking rows"
        raise UnrecognizedResponseError(msg)
    return updated


def ingest_net(
    sport: Sport,
    store: Storage,
    fetch: Callable[[str], bytes],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> SnapshotResult:
    """Fetch the current NET and store it if it is new.

    Args:
        sport: Which sport to fetch.
        store: Where snapshots are kept.
        fetch: Returns the body for a URL. Replaceable in tests.
        now: Returns the current time, timezone-aware. Replaceable in tests.

    Returns:
        Whether a snapshot was stored, and where.

    Raises:
        UnrecognizedResponseError: If the response is not the expected table.
        HardStopError: If the source blocks the request.
    """
    url = net_url(sport)
    fetched_at = now()
    payload = fetch(url)
    updated = read_updated(payload)
    key = snapshot_key(sport, parse_through_date(updated))
    if store.exists(key):
        return SnapshotResult(stored=False, key=key, updated=updated)
    metadata = {"url": url, "fetched_at": fetched_at.isoformat(), "updated": updated}
    store.write(key.removesuffix(".json") + ".meta.json", json.dumps(metadata).encode())
    # Last, so a crash above leaves no data file and the next run retries.
    store.write(key, payload)
    return SnapshotResult(stored=True, key=key, updated=updated)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the job from the command line.

    Args:
        argv: Arguments, defaulting to the process arguments.

    Returns:
        Exit code: 0 on success, 2 if the source blocked us, 1 if the response
        was not the expected table.
    """
    parser = argparse.ArgumentParser(description="Snapshot the NCAA NET rankings.")
    parser.add_argument("--sport", required=True, choices=[s.value for s in Sport])
    args = parser.parse_args(argv)
    limiter = RateLimiter(MIN_INTERVAL_SECONDS)
    try:
        result = ingest_net(
            Sport(args.sport),
            storage_from_env(),
            lambda url: fetch_bytes(url, limiter),
        )
    except HardStopError as error:
        print(f"stopped: {error}", file=sys.stderr)
        return 2
    except (UnrecognizedResponseError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    status = "stored" if result.stored else "already stored"
    print(f"{status}: {result.key} ({result.updated})")
    return 0
