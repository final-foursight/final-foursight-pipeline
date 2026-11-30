"""Daily snapshot of the NCAA NET rankings.

The NET is not published year-round and cannot be recovered for a day that was
missed, so this job runs daily and keeps every distinct publication. The
response says which games it is "Through", for example "Through Games Apr. 06
2026". That text is the identity of a snapshot: if it matches one already
stored, nothing is written.

The default source is the NCAA's own rankings page, fetched directly. The
public `henrygd/ncaa-api` instance is kept as a switchable fallback with
`--source ncaa-api`. Each snapshot is stored exactly as received, plus a small
metadata file with the fetch time. The data file is written last, so its
presence means the snapshot is complete.

Sample run commands:

    uv run ingest-net --sport mbb
    uv run ingest-net --sport mbb --source ncaa-api
    FOURSIGHT_STORAGE_URL=file://./data uv run ingest-net --sport mbb
"""

import argparse
import calendar
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html.parser import HTMLParser

from loguru import logger

from final_foursight_data.http import fetch_bytes
from final_foursight_data.log_config import configure_logging
from final_foursight_data.rate_limit import HardStopError, RateLimiter
from final_foursight_schemas import Sport
from final_foursight_storage import Storage, storage_from_env

# Each source gets its own raw area. Neither states a limit for a single daily
# request. henrygd/ncaa-api asks for at most 3 requests per second on its own
# public instance, and we make one request a day.
MIN_INTERVAL_SECONDS = 1.0

log = logger.bind(source="net")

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


class RowCounter(HTMLParser):
    """Counts the data rows of the rankings table in an HTML page.

    Attributes:
        rows: Number of table rows that hold at least one data cell.
    """

    def __init__(self) -> None:
        """Start with no rows seen."""
        super().__init__()
        self.rows = 0
        self.in_row = False
        self.row_has_cell = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Track entering a row or a data cell."""
        if tag == "tr":
            self.in_row = True
            self.row_has_cell = False
        elif tag == "td" and self.in_row:
            self.row_has_cell = True

    def handle_endtag(self, tag: str) -> None:
        """Count a finished row if it had data cells."""
        if tag == "tr":
            self.rows += self.row_has_cell
            self.in_row = False


def find_updated_text(text: str) -> str:
    """Find the "Through Games ..." text in a page or response.

    Args:
        text: The decoded response body.

    Returns:
        The matched text, such as "Through Games Apr. 06 2026".

    Raises:
        UnrecognizedResponseError: If the text is not present.
    """
    match = UPDATED_PATTERN.search(text)
    if match is None:
        msg = "no 'Through Games' text found in the response"
        raise UnrecognizedResponseError(msg)
    return match.group(0)


def read_updated_html(payload: bytes) -> str:
    """Pull the `updated` text out of the ncaa.com page and sanity-check it.

    Args:
        payload: The page bytes.

    Returns:
        The "Through Games ..." text.

    Raises:
        UnrecognizedResponseError: If the page has no such text or no table
            rows, as when a block page or a changed layout comes back.
    """
    text = payload.decode("utf-8", errors="replace")
    updated = find_updated_text(text)
    counter = RowCounter()
    counter.feed(text)
    if counter.rows == 0:
        msg = "page has no ranking table rows"
        raise UnrecognizedResponseError(msg)
    return updated


def read_updated_json(payload: bytes) -> str:
    """Pull the `updated` text out of an ncaa-api response and sanity-check it.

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


@dataclass(frozen=True)
class NetSource:
    """Where the NET comes from and how to read it.

    Attributes:
        name: Used in storage keys, so each source has its own raw area.
        urls: The request URL for each sport built so far.
        extension: File extension of the raw response.
        read_updated: Validates a response and returns its "Through" text.
    """

    name: str
    urls: dict[Sport, str]
    extension: str
    read_updated: Callable[[bytes], str]


NCAA_COM = NetSource(
    name="ncaa-com",
    urls={
        Sport.MBB: "https://www.ncaa.com/rankings/basketball-men/d1/ncaa-mens-basketball-net-rankings"
    },
    extension="html",
    read_updated=read_updated_html,
)
NCAA_API = NetSource(
    name="ncaa-api",
    urls={
        Sport.MBB: "https://ncaa-api.henrygd.me/rankings/basketball-men/d1/ncaa-mens-basketball-net-rankings"
    },
    extension="json",
    read_updated=read_updated_json,
)
SOURCES: dict[str, NetSource] = {NCAA_COM.name: NCAA_COM, NCAA_API.name: NCAA_API}
DEFAULT_SOURCE = NCAA_COM.name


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


def net_url(source: NetSource, sport: Sport) -> str:
    """Find the request URL for a source and sport.

    Args:
        source: Which source to use.
        sport: Which sport to fetch.

    Returns:
        The full URL.

    Raises:
        ValueError: If no URL is configured for the sport yet.
    """
    if sport not in source.urls:
        msg = f"NET snapshots are not built for sport {sport.value!r}"
        raise ValueError(msg)
    return source.urls[sport]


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


def snapshot_key(source: NetSource, sport: Sport, through: date) -> str:
    """Build the storage key of a snapshot's data file.

    Args:
        source: Which source the snapshot came from.
        sport: Which sport the snapshot is for.
        through: The date of the last games included.

    Returns:
        A key such as
        `raw/mbb/ncaa-com/net-rankings/2026/through-2026-04-06.html`.
    """
    season = season_for(through)
    folder = f"raw/{sport.value}/{source.name}/net-rankings/{season}"
    return f"{folder}/through-{through}.{source.extension}"


def ingest_net(
    sport: Sport,
    store: Storage,
    fetch: Callable[[str], bytes],
    source: NetSource = NCAA_COM,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> SnapshotResult:
    """Fetch the current NET and store it if it is new.

    Args:
        sport: Which sport to fetch.
        store: Where snapshots are kept.
        fetch: Returns the body for a URL. Replaceable in tests.
        source: Where to fetch from. Defaults to ncaa.com.
        now: Returns the current time, timezone-aware. Replaceable in tests.

    Returns:
        Whether a snapshot was stored, and where.

    Raises:
        UnrecognizedResponseError: If the response is not the expected table.
        HardStopError: If the source blocks the request.
    """
    url = net_url(source, sport)
    fetched_at = now()
    payload = fetch(url)
    updated = source.read_updated(payload)
    key = snapshot_key(source, sport, parse_through_date(updated))
    if store.exists(key):
        return SnapshotResult(stored=False, key=key, updated=updated)
    metadata = {"url": url, "fetched_at": fetched_at.isoformat(), "updated": updated}
    meta_key = key.removesuffix("." + source.extension) + ".meta.json"
    store.write(meta_key, json.dumps(metadata).encode())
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
    parser.add_argument("--source", default=DEFAULT_SOURCE, choices=sorted(SOURCES))
    args = parser.parse_args(argv)
    configure_logging()
    limiter = RateLimiter(MIN_INTERVAL_SECONDS)
    try:
        result = ingest_net(
            Sport(args.sport),
            storage_from_env(),
            lambda url: fetch_bytes(url, limiter),
            SOURCES[args.source],
        )
    except HardStopError as error:
        log.error("stopped: {}", error)
        return 2
    except (UnrecognizedResponseError, ValueError) as error:
        log.error("{}", error)
        return 1
    status = "stored" if result.stored else "already stored"
    log.info("{}: {} ({})", status, result.key, result.updated)
    return 0
