"""Resumable ingestion of ESPN scoreboards into the raw area.

For one season the job reads ESPN's season resource to find the playing dates
(the regular season start through the postseason end), then stores one
scoreboard per date. Every response is kept as received, gzip-compressed, with
a small metadata file. The data file is written last, so its presence means
the date is complete.

A re-run skips every date already stored, except the most recent days, because
games finish and scores settle after the scoreboard is first fetched. A date
that fails for a reason other than a block is recorded and skipped, so one bad
date does not lose the rest of the season. A 403 or 429 stops the run at once.

Sample run commands:

    uv run ingest-espn --sport mbb --season 2025
    uv run ingest-espn --sport mbb --season 2026 --refetch-days 3
    FOURSIGHT_STORAGE_URL=file://./data uv run ingest-espn --sport mbb --season 2025
"""

import argparse
import gzip
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from http.client import IncompleteRead
from typing import Any

from loguru import logger

from final_foursight_data.adapter import FetchRequest, RawPayload
from final_foursight_data.espn import (
    DATE_PARAM,
    GROUP,
    GROUP_ID_PARAM,
    GROUPS,
    SCOREBOARD,
    SEASON,
    EspnAdapter,
    TruncatedResponseError,
)
from final_foursight_data.log_config import configure_logging
from final_foursight_data.rate_limit import HardStopError
from final_foursight_schemas import Sport
from final_foursight_storage import Storage, storage_from_env

log = logger.bind(source="espn")

# ESPN season type ids: 2 is the regular season and 3 the postseason. Only
# these two hold games.
REGULAR_SEASON_TYPE = "2"
POSTSEASON_TYPE = "3"
REJECTED = "rejected"
# A stored date counts as settled only if it was fetched more than this many
# days after the game date, because a late game can finish and a score can be
# corrected after the first fetch. Anything fetched sooner is fetched again on
# the next run, so a failed refresh cannot leave it looking complete.
# Placeholder: check it against how long ESPN takes to settle a final score.
DEFAULT_REFETCH_DAYS = 2
DATE_FORMAT = "%Y%m%d"

# Transport failures worth retrying on the next run: connection errors and
# timeouts (all OSError, which includes URLError) and a body cut short.
TRANSPORT_ERRORS = (OSError, IncompleteRead)

EXIT_OK = 0
EXIT_BAD_RESPONSE = 1
EXIT_BLOCKED = 2
EXIT_SOME_FAILED = 3


@dataclass
class SeasonResult:
    """What one run did for one season.

    Attributes:
        stored: Dates fetched and stored this run.
        skipped: Dates already stored and left alone.
        failed: Dates that could not be fetched, with the reason.
    """

    stored: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def make_adapter() -> EspnAdapter:
    """Build the adapter the command line uses. Replaceable in tests.

    Returns:
        An adapter that fetches from ESPN at the default pace.
    """
    return EspnAdapter()


def raw_key(sport: Sport, resource: str, season: int, name: str) -> str:
    """Build the storage key for a compressed raw response.

    Args:
        sport: Which sport the response is for.
        resource: The ESPN resource, such as "scoreboard".
        season: The year the season ends in.
        name: The file stem, such as a `YYYYMMDD` date.

    Returns:
        The key, ending in `.json.gz`.
    """
    return f"raw/{sport.value}/{EspnAdapter.name}/{resource}/{season}/{name}.json.gz"


def store_raw(store: Storage, key: str, payload: RawPayload) -> None:
    """Write a response and its metadata, replacing any earlier copy.

    The old data file is deleted first and the new one written last, so an
    interrupted refresh never leaves old data that looks complete.

    Args:
        store: Where raw data is kept.
        key: Where the compressed response goes.
        payload: The response to keep.
    """
    metadata = {
        "url": EspnAdapter.url(payload.request),
        "fetched_at": payload.fetched_at.isoformat(),
    }
    meta_key = key.removesuffix(".json.gz") + ".meta.json"
    # Remove any earlier copy first. A refresh that fails after this point
    # leaves no data file, so the date reads as incomplete and is fetched
    # again, never old data beside new metadata.
    # Skipped for a new key, so a first write needs no delete permission.
    if store.exists(key):
        store.delete(key)
    store.write(meta_key, json.dumps(metadata).encode())
    # mtime=0 keeps the bytes identical for identical content. The data file
    # goes last so its presence means the date is complete.
    store.write(key, gzip.compress(payload.content, mtime=0))


def is_settled(store: Storage, key: str, game_date: date, refetch_days: int) -> bool:
    """Say whether a stored date was fetched late enough to be left alone.

    Args:
        store: Where raw data is kept.
        key: Where the compressed response is stored.
        game_date: The date the scoreboard is for.
        refetch_days: How many days after the game date a fetch must be made.

    Returns:
        True if the data file exists and its metadata shows it was fetched
        more than `refetch_days` after `game_date`. A missing or unreadable
        metadata file counts as not settled.
    """
    if not store.exists(key):
        return False
    meta_key = key.removesuffix(".json.gz") + ".meta.json"
    try:
        meta = json.loads(store.read(meta_key))
        fetched_at = datetime.fromisoformat(meta["fetched_at"])
    except (FileNotFoundError, KeyError, TypeError, ValueError):
        return False
    return fetched_at.date() > game_date + timedelta(days=refetch_days)


def read_raw(store: Storage, key: str) -> Any:  # noqa: ANN401 - decoded JSON
    """Read a compressed raw response back as JSON.

    Args:
        store: Where raw data is kept.
        key: Where the compressed response was written.

    Returns:
        The decoded JSON body.
    """
    return json.loads(gzip.decompress(store.read(key)))


def season_dates(season: dict[str, Any]) -> tuple[date, date]:
    """Find the first and last playing dates in a season resource.

    Uses the regular season start through the postseason end, not the
    resource's own top-level dates, which span July to April and are mostly
    empty.

    Args:
        season: ESPN's season resource.

    Returns:
        The first and last date, inclusive.

    Raises:
        ValueError: If the regular season or postseason is missing, as in
            seasons before about 2002, or the resource has the wrong shape.
    """
    try:
        by_id = {item["id"]: item for item in season["types"]["items"]}
        missing = [t for t in (REGULAR_SEASON_TYPE, POSTSEASON_TYPE) if t not in by_id]
        if missing:
            msg = f"season {season.get('year')} has no season type(s) {missing}"
            raise ValueError(msg)
        start = by_id[REGULAR_SEASON_TYPE]["startDate"]
        end = by_id[POSTSEASON_TYPE]["endDate"]
        first, last = date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
    except (KeyError, TypeError) as error:
        # Missing or wrongly shaped fields are an unexpected response, not a bug.
        msg = f"season resource is not the expected shape: {error!r}"
        raise ValueError(msg) from error
    if first > last:
        msg = f"season {season.get('year')} starts {first} after it ends {last}"
        raise ValueError(msg)
    return first, last


def ensure_season(
    adapter: EspnAdapter, store: Storage, sport: Sport, season: int, today: date
) -> dict[str, Any]:
    """Return the season resource, fetching it when it is missing or may change.

    A stored copy is reused only once its postseason has ended, because ESPN
    can move the dates of a season still in progress.

    Args:
        adapter: Fetches from ESPN.
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.
        today: The current date.

    Returns:
        ESPN's season resource.
    """
    key = raw_key(sport, SEASON, season, str(season))
    if store.exists(key):
        try:
            cached = dict(read_raw(store, key))
            if season_dates(cached)[1] < today:
                return cached
        except (OSError, EOFError, ValueError) as error:
            # A damaged cached copy is treated as missing and fetched again.
            log.warning("{} {}: stored season unusable: {}", sport.value, season, error)
    payload = adapter.fetch(FetchRequest(sport, season, SEASON))
    record = adapter.parse(payload)[0]
    # Checked before storing, so an unusable response is not cached for later runs.
    season_dates(record)
    store_raw(store, key, payload)
    return record


def ingest_season(
    sport: Sport,
    season: int,
    store: Storage,
    adapter: EspnAdapter,
    today: date,
    refetch_days: int = DEFAULT_REFETCH_DAYS,
) -> SeasonResult:
    """Store every missing scoreboard for one season.

    Args:
        sport: Which sport.
        season: The year the season ends in, so 2026 means 2025-26.
        store: Where raw data is kept.
        adapter: Fetches from ESPN.
        today: The current date. Dates after it are not requested.
        refetch_days: A stored date is fetched again unless it was fetched
            more than this many days after the game date.

    Returns:
        Which dates were stored, skipped and failed.

    Raises:
        HardStopError: If ESPN blocks a request. The run stops there.
        TruncatedResponseError: If a scoreboard may be cut off.
    """
    first, last = season_dates(ensure_season(adapter, store, sport, season, today))
    last = min(last, today)
    result = SeasonResult()
    current = first
    while current <= last:
        stamp = current.strftime(DATE_FORMAT)
        key = raw_key(sport, SCOREBOARD, season, stamp)
        if is_settled(store, key, current, refetch_days):
            result.skipped.append(stamp)
        else:
            fetch_one_day(adapter, store, sport, season, stamp, key, result)
        current += timedelta(days=1)
    log.info(
        "{} {} done: {} stored, {} skipped, {} failed",
        sport.value,
        season,
        len(result.stored),
        len(result.skipped),
        len(result.failed),
    )
    return result


def record_failure(
    result: SeasonResult, sport: Sport, season: int, stamp: str, error: Exception
) -> None:
    """Log a failed date and note it in the result.

    Args:
        result: Updated in place.
        sport: Which sport.
        season: The year the season ends in.
        stamp: The date as `YYYYMMDD`.
        error: What went wrong.
    """
    log.warning("{} {} {}: failed ({})", sport.value, season, stamp, error)
    result.failed[stamp] = str(error)


def fetch_one_day(
    adapter: EspnAdapter,
    store: Storage,
    sport: Sport,
    season: int,
    stamp: str,
    key: str,
    result: SeasonResult,
) -> None:
    """Fetch and store one date, recording a failure instead of raising.

    A block and a possibly truncated response still raise, because both mean
    the whole run must stop.

    Args:
        adapter: Fetches from ESPN.
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.
        stamp: The date as `YYYYMMDD`.
        key: Where the response is stored.
        result: Updated in place with the outcome.
    """
    request = FetchRequest(sport, season, SCOREBOARD, {DATE_PARAM: stamp})
    try:
        payload = adapter.fetch(request)
    except HardStopError:
        raise
    except TRANSPORT_ERRORS as error:
        # An HTTPError is a URLError, so a 5xx lands here. The date is left
        # unstored and tried again on the next run.
        record_failure(result, sport, season, stamp, error)
        return
    try:
        events = adapter.parse(payload)
    except TruncatedResponseError:
        raise
    except (ValueError, KeyError) as error:
        # Keep the rejected body apart from the scoreboards so it can be
        # inspected, and so it is never mistaken for a completed date.
        store_raw(store, raw_key(sport, REJECTED, season, stamp), payload)
        record_failure(result, sport, season, stamp, error)
        return
    store_raw(store, key, payload)
    result.stored.append(stamp)
    log.info("{} {} {}: {} games stored", sport.value, season, stamp, len(events))


GROUP_ID_IN_REF = re.compile(r"/groups/(\d+)")


def valid_listing(listing: object) -> bool:
    """Say whether a conference list has items that each carry a link.

    Args:
        listing: The decoded list response.

    Returns:
        True if it has an `items` list whose entries each have a text `$ref`.
    """
    items = listing.get("items") if isinstance(listing, dict) else None
    return isinstance(items, list) and all(
        isinstance(item, dict) and isinstance(item.get("$ref"), str) for item in items
    )


def read_valid(store: Storage, key: str, check: Callable[[Any], bool]) -> Any:  # noqa: ANN401 - decoded JSON
    """Read a stored response, or None if it is missing or unusable.

    Args:
        store: Where raw data is kept.
        key: Where the compressed response was written.
        check: Says whether the decoded body is usable.

    Returns:
        The decoded body, or None, so the caller fetches it again.
    """
    if not store.exists(key):
        return None
    try:
        body = read_raw(store, key)
    except (OSError, EOFError, ValueError) as error:
        log.warning("{}: stored copy unreadable, fetching again ({})", key, error)
        return None
    if not check(body):
        log.warning("{}: stored copy is not usable, fetching again", key)
        return None
    return body


def ingest_groups(
    sport: Sport, season: int, store: Storage, adapter: EspnAdapter
) -> SeasonResult:
    """Store the conference list and every conference for one season.

    Each resource is stored once and then left alone, since the conferences of
    a season do not change after it starts. A stored copy that cannot be read
    or fails the same checks as a fresh one is fetched again. A failed group is
    recorded and the rest continue. A block stops the run.

    Args:
        sport: Which sport.
        season: The year the season ends in.
        store: Where raw data is kept.
        adapter: Fetches from ESPN.

    Returns:
        Which resources were stored, skipped and failed. The names are
        "groups" for the list and the group id for each conference.

    Raises:
        HardStopError: If ESPN blocks a request.
    """
    result = SeasonResult()
    listing_key = raw_key(sport, GROUPS, season, "children")
    listing = read_valid(store, listing_key, valid_listing)
    if listing is None:
        request = FetchRequest(sport, season, GROUPS)
        try:
            payload = adapter.fetch(request)
            listing = adapter.parse(payload)[0]
            # Checked before storing, so a bad list is not cached for later runs.
            if not valid_listing(listing):
                msg = "the conference list has no usable items"
                raise ValueError(msg)
        except HardStopError:
            raise
        except (*TRANSPORT_ERRORS, ValueError) as error:
            record_failure(result, sport, season, GROUPS, error)
            return result
        store_raw(store, listing_key, payload)
        result.stored.append(GROUPS)
    else:
        result.skipped.append(GROUPS)
    for ref in listing["items"]:
        match = GROUP_ID_IN_REF.search(ref["$ref"])
        if match:
            fetch_group(adapter, store, sport, season, match.group(1), result)
    log.info(
        "{} {} groups: {} stored, {} skipped, {} failed",
        sport.value,
        season,
        len(result.stored),
        len(result.skipped),
        len(result.failed),
    )
    return result


def fetch_group(
    adapter: EspnAdapter,
    store: Storage,
    sport: Sport,
    season: int,
    group_id: str,
    result: SeasonResult,
) -> None:
    """Store one conference group unless a usable copy is already stored.

    Args:
        adapter: Fetches from ESPN.
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.
        group_id: ESPN's group id, which is the conference id.
        result: Updated in place with the outcome.
    """
    key = raw_key(sport, GROUPS, season, group_id)

    def is_this_group(record: Any) -> bool:  # noqa: ANN401 - decoded JSON
        """Say whether a decoded body is the group that was asked for."""
        return isinstance(record, dict) and str(record.get("id")) == group_id

    if read_valid(store, key, is_this_group) is not None:
        result.skipped.append(group_id)
        return
    try:
        payload = adapter.fetch(
            FetchRequest(sport, season, GROUP, {GROUP_ID_PARAM: group_id})
        )
        record = adapter.parse(payload)[0]
        # Checked before storing, so a wrong or empty group is not cached.
        if not is_this_group(record):
            msg = f"asked for group {group_id}, got {record.get('id')!r}"
            raise ValueError(msg)
    except HardStopError:
        raise
    except (*TRANSPORT_ERRORS, ValueError) as error:
        record_failure(result, sport, season, group_id, error)
        return
    store_raw(store, key, payload)
    result.stored.append(group_id)


def expected_stamps(
    store: Storage, sport: Sport, season: int, today: date
) -> list[str]:
    """List every scoreboard date a season should have by today.

    Args:
        store: Where raw data is kept.
        sport: Which sport.
        season: The year the season ends in.
        today: The current date. Later dates are not expected.

    Returns:
        The dates from the regular season start to the postseason end or
        today, whichever is first, as `YYYYMMDD`.

    Raises:
        ValueError: If the season resource is not stored or is unusable.
    """
    key = raw_key(sport, SEASON, season, str(season))
    record = read_valid(store, key, lambda body: isinstance(body, dict))
    if record is None:
        msg = (
            f"{sport.value} {season}: no stored season resource. Run ingest-espn first."
        )
        raise ValueError(msg)
    first, last = season_dates(record)
    days = (min(last, today) - first).days + 1
    return [(first + timedelta(days=n)).strftime(DATE_FORMAT) for n in range(days)]


def non_negative_int(text: str) -> int:
    """Parse a command-line count that cannot be negative.

    Args:
        text: The argument as typed.

    Returns:
        The number.

    Raises:
        argparse.ArgumentTypeError: If it is not a whole number of 0 or more.
    """
    try:
        value = int(text)
    except ValueError:
        value = -1
    if value < 0:
        msg = f"{text!r} is not a whole number of 0 or more"
        raise argparse.ArgumentTypeError(msg)
    return value


def main(argv: Sequence[str] | None = None) -> int:
    """Run the job from the command line.

    Args:
        argv: Arguments, defaulting to the process arguments.

    Returns:
        Exit code: 0 on success, 1 for an unexpected response, 2 if ESPN
        blocked us, 3 if some dates failed and can be retried.
    """
    parser = argparse.ArgumentParser(
        description="Ingest ESPN scoreboards and conferences."
    )
    parser.add_argument("--sport", required=True, choices=[s.value for s in Sport])
    parser.add_argument("--season", required=True, type=int)
    parser.add_argument(
        "--refetch-days", type=non_negative_int, default=DEFAULT_REFETCH_DAYS
    )
    args = parser.parse_args(argv)
    configure_logging()
    try:
        sport = Sport(args.sport)
        store, adapter = storage_from_env(), make_adapter()
        result = ingest_season(
            sport,
            args.season,
            store,
            adapter,
            datetime.now(UTC).date(),
            args.refetch_days,
        )
        groups = ingest_groups(sport, args.season, store, adapter)
    except HardStopError as error:
        log.error("stopped: {}", error)
        return EXIT_BLOCKED
    except (TruncatedResponseError, *TRANSPORT_ERRORS, ValueError) as error:
        log.error("{}", error)
        return EXIT_BAD_RESPONSE
    return EXIT_SOME_FAILED if result.failed or groups.failed else EXIT_OK
