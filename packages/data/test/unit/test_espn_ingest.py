"""Tests for the resumable ESPN ingestion job, using recorded responses."""

import gzip
import json
from datetime import UTC, date, datetime
from http.client import IncompleteRead
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError

import pytest

from final_foursight_data.espn import (
    GROUPS,
    SCOREBOARD,
    SCOREBOARD_LIMIT,
    SEASON,
    EspnAdapter,
    TruncatedResponseError,
)
from final_foursight_data.espn_ingest import (
    DEFAULT_REFETCH_DAYS,
    SeasonResult,
    ensure_season,
    expected_stamps,
    ingest_groups,
    ingest_season,
    main,
    make_adapter,
    raw_key,
    read_raw,
    season_dates,
)
from final_foursight_data.rate_limit import HardStopError, RateLimiter
from final_foursight_schemas import Sport
from final_foursight_storage import LocalStorage

FIXTURES = Path(__file__).parent.parent / "fixtures"
FIXED_NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
LONG_AFTER = date(2030, 1, 1)


def load_fixture(name: str) -> dict[str, Any]:
    """Read a recorded JSON response."""
    return dict(json.loads((FIXTURES / name).read_text()))


class FakeEspn:
    """Serves recorded responses by URL and counts every request.

    Attributes:
        season: The season resource to serve.
        failing: Dates answered with a server error.
        raising: An exception raised for every scoreboard, if set.
        urls: Every URL requested, in order.
    """

    def __init__(self, first: str = "2025-01-02", last: str = "2025-01-04") -> None:
        """Serve a season that runs from `first` to `last`."""
        season = json.loads((FIXTURES / "espn_season_2025.json").read_text())
        for item in season["types"]["items"]:
            if item["id"] == "2":
                item["startDate"] = f"{first}T08:00Z"
            if item["id"] == "3":
                item["endDate"] = f"{last}T06:59Z"
        self.season = season
        self.scoreboard = (FIXTURES / "espn_scoreboard_regular_2025.json").read_bytes()
        self.groups = load_fixture("espn_groups_children_2025.json")
        self.group = load_fixture("espn_group_2025.json")
        self.failing: set[str] = set()
        self.raising: Exception | None = None
        self.urls: list[str] = []

    def __call__(self, url: str, limiter: RateLimiter) -> bytes:
        """Return the body for a URL, or raise as ESPN would."""
        self.urls.append(url)
        if url.endswith("/children?limit=100"):
            return json.dumps(self.groups).encode()
        if "/groups/" in url:
            group_id = url.rsplit("/", 1)[1]
            return json.dumps({**self.group, "id": group_id}).encode()
        if "/seasons/" in url:
            return json.dumps(self.season).encode()
        if self.raising:
            raise self.raising
        if any(f"dates={stamp}" in url for stamp in self.failing):
            raise HTTPError(url, 504, "Gateway Timeout", None, None)  # type: ignore[arg-type]
        return self.scoreboard

    def group_urls(self) -> list[str]:
        """The single-conference URLs requested so far."""
        return [u for u in self.urls if "/groups/" in u and "/children" not in u]

    def scoreboard_urls(self) -> list[str]:
        """The scoreboard URLs requested so far."""
        return [u for u in self.urls if "/scoreboard" in u]


def run(
    store: LocalStorage,
    fake: FakeEspn,
    today: date = LONG_AFTER,
    refetch_days: int = DEFAULT_REFETCH_DAYS,
    fetched: datetime = FIXED_NOW,
) -> SeasonResult:
    """Run one season against the fake source, fetching at time `fetched`."""
    adapter = EspnAdapter(opener=fake, now=lambda: fetched)
    return ingest_season(Sport.MBB, 2025, store, adapter, today, refetch_days)


def test_season_dates_span_regular_season_to_postseason_end() -> None:
    """The range skips the preseason and offseason."""
    season = json.loads((FIXTURES / "espn_season_2025.json").read_text())
    assert season_dates(season) == (date(2024, 11, 4), date(2025, 4, 9))


def test_season_dates_reject_a_season_with_no_games() -> None:
    """An old season without the needed types says why."""
    with pytest.raises(ValueError, match="no season type"):
        season_dates({"year": 1990, "types": {"items": [{"id": "1"}]}})


def test_first_run_stores_every_date_gzipped(tmp_path: Path) -> None:
    """Each date lands compressed, with a metadata file beside it."""
    store = LocalStorage(tmp_path)
    result = run(store, FakeEspn())
    assert result.stored == ["20250102", "20250103", "20250104"]
    key = raw_key(Sport.MBB, SCOREBOARD, 2025, "20250103")
    assert store.read(key)[:2] == b"\x1f\x8b"
    assert len(read_raw(store, key)["events"]) == 3
    meta = json.loads(store.read(key.replace(".json.gz", ".meta.json")))
    assert meta["fetched_at"] == FIXED_NOW.isoformat()
    assert "dates=20250103&groups=50&limit=400" in meta["url"]


def test_stored_bytes_are_exactly_what_was_received(tmp_path: Path) -> None:
    """Compression is lossless, so the raw response is kept as received."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    run(store, fake)
    key = raw_key(Sport.MBB, SCOREBOARD, 2025, "20250102")
    assert gzip.decompress(store.read(key)) == fake.scoreboard


def test_rerun_skips_completed_dates(tmp_path: Path) -> None:
    """A second run fetches nothing, not even the season resource."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    run(store, fake)
    requests_after_first = len(fake.urls)
    result = run(store, fake)
    assert result.stored == []
    assert result.skipped == ["20250102", "20250103", "20250104"]
    assert len(fake.urls) == requests_after_first


def test_recent_dates_are_fetched_again(tmp_path: Path) -> None:
    """Dates fetched too soon after the game are refreshed, later ones are not."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    run(store, fake, fetched=datetime(2025, 1, 4, 12, tzinfo=UTC))
    result = run(store, fake, today=date(2025, 1, 4), refetch_days=1)
    assert result.skipped == ["20250102"]
    assert result.stored == ["20250103", "20250104"]


def test_failed_refresh_is_retried_after_the_window_passes(tmp_path: Path) -> None:
    """A date whose refresh failed is not frozen at its early, stale fetch."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    run(store, fake, fetched=datetime(2025, 1, 2, 23, tzinfo=UTC))
    fake.failing = {"20250102"}
    failed = run(store, fake, today=date(2025, 2, 1))
    assert list(failed.failed) == ["20250102"]
    fake.failing = set()
    assert run(store, fake, today=date(2025, 2, 1)).stored == ["20250102"]


class FailingDataWrite(LocalStorage):
    """A store whose data writes fail, as a crash during a refresh would."""

    def write(self, key: str, data: bytes) -> None:
        """Fail on data files, accept metadata."""
        if key.endswith(".json.gz"):
            msg = "interrupted"
            raise OSError(msg)
        super().write(key, data)


def test_interrupted_refresh_leaves_no_old_data(tmp_path: Path) -> None:
    """A refresh that dies before the data write cannot look complete."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    run(store, fake, fetched=datetime(2025, 1, 2, 23, tzinfo=UTC))
    key = raw_key(Sport.MBB, SCOREBOARD, 2025, "20250102")
    assert store.exists(key)
    with pytest.raises(OSError, match="interrupted"):
        run(FailingDataWrite(tmp_path), fake)
    assert not store.exists(key)
    assert "20250102" in run(store, fake).stored


def test_missing_metadata_is_not_settled(tmp_path: Path) -> None:
    """Without a readable fetch time, a stored date is fetched again."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    run(store, fake)
    key = raw_key(Sport.MBB, SCOREBOARD, 2025, "20250103")
    store.write(key.replace(".json.gz", ".meta.json"), b"not json")
    assert run(store, fake).stored == ["20250103"]


def test_rejected_body_is_kept_apart(tmp_path: Path) -> None:
    """A body that fails parsing is archived under 'rejected', not 'scoreboard'."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    fake.scoreboard = b'{"events": "oops"}'
    result = run(store, fake)
    assert sorted(result.failed) == ["20250102", "20250103", "20250104"]
    assert store.exists(raw_key(Sport.MBB, "rejected", 2025, "20250103"))
    assert not store.exists(raw_key(Sport.MBB, SCOREBOARD, 2025, "20250103"))


def test_truncated_scoreboard_stops_the_run(tmp_path: Path) -> None:
    """A possibly cut-off scoreboard is never stored or skipped past."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    event = {"id": "1", "season": {}, "competitions": []}
    events = [event] * SCOREBOARD_LIMIT
    fake.scoreboard = json.dumps({"events": events}).encode()
    with pytest.raises(TruncatedResponseError):
        run(store, fake)
    assert not store.exists(raw_key(Sport.MBB, SCOREBOARD, 2025, "20250102"))


def test_main_accepts_a_zero_refetch_window(patched_main: FakeEspn) -> None:
    """Zero means only dates fetched on their own day are refreshed."""
    assert main(["--sport", "mbb", "--season", "2025", "--refetch-days", "0"]) == 0


def test_future_dates_are_not_requested(tmp_path: Path) -> None:
    """A season still in progress stops at today."""
    fake = FakeEspn(last="2025-04-09")
    result = run(LocalStorage(tmp_path), fake, today=date(2025, 1, 3))
    assert result.stored == ["20250102", "20250103"]
    requested = [u.split("dates=")[1][:8] for u in fake.scoreboard_urls()]
    assert requested == ["20250102", "20250103"]


def test_failed_date_is_recorded_and_the_rest_continue(tmp_path: Path) -> None:
    """A server error on one date does not lose the season."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    fake.failing = {"20250103"}
    result = run(store, fake)
    assert result.stored == ["20250102", "20250104"]
    assert list(result.failed) == ["20250103"]
    assert not store.exists(raw_key(Sport.MBB, SCOREBOARD, 2025, "20250103"))
    fake.failing = set()
    assert run(store, fake).stored == ["20250103"]


def test_a_block_stops_the_run(tmp_path: Path) -> None:
    """A 403 or 429 is never retried and never recorded as one more failure."""
    fake = FakeEspn()
    fake.raising = HardStopError("429")
    with pytest.raises(HardStopError):
        run(LocalStorage(tmp_path), fake)
    assert len(fake.scoreboard_urls()) == 1


def test_connection_error_is_a_failed_date(tmp_path: Path) -> None:
    """A dropped connection is retried on the next run, not fatal."""
    fake = FakeEspn()
    fake.raising = URLError("connection reset")
    result = run(LocalStorage(tmp_path), fake)
    assert sorted(result.failed) == ["20250102", "20250103", "20250104"]


def test_timeout_is_a_failed_date(tmp_path: Path) -> None:
    """A stalled response is retried on the next run, not fatal."""
    fake = FakeEspn()
    fake.raising = TimeoutError("timed out")
    result = run(LocalStorage(tmp_path), fake)
    assert sorted(result.failed) == ["20250102", "20250103", "20250104"]


def test_cut_short_body_is_a_failed_date(tmp_path: Path) -> None:
    """A body closed before its full length is retried, not fatal."""
    fake = FakeEspn()
    fake.raising = IncompleteRead(b"partial", 100)
    result = run(LocalStorage(tmp_path), fake)
    assert sorted(result.failed) == ["20250102", "20250103", "20250104"]


def test_season_is_fetched_again_while_in_progress(tmp_path: Path) -> None:
    """A season whose postseason has not ended may change, so it is refreshed."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    ensure_season(adapter, store, Sport.MBB, 2025, date(2025, 1, 3))
    ensure_season(adapter, store, Sport.MBB, 2025, date(2025, 1, 3))
    assert len([u for u in fake.urls if "/seasons/" in u]) == 2


@pytest.mark.parametrize(
    "season",
    [{}, {"types": {}}, {"types": {"items": [{}]}}, {"types": {"items": [None]}}],
)
def test_malformed_season_is_a_value_error(season: dict[str, object]) -> None:
    """Missing or wrongly shaped fields raise the documented error."""
    with pytest.raises(ValueError, match="expected shape"):
        season_dates(season)


@pytest.mark.parametrize("meta", [b"[]", b'{"fetched_at": 5}', b'{"x": 1}'])
def test_odd_metadata_is_not_settled(tmp_path: Path, meta: bytes) -> None:
    """Metadata of the wrong shape means fetch the date again."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    run(store, fake)
    key = raw_key(Sport.MBB, SCOREBOARD, 2025, "20250103")
    store.write(key.replace(".json.gz", ".meta.json"), meta)
    assert run(store, fake).stored == ["20250103"]


def test_first_write_does_not_call_delete(tmp_path: Path) -> None:
    """A new key needs no delete permission on the object store."""

    class NoDelete(LocalStorage):
        """Fails if anything is deleted."""

        def delete(self, key: str) -> None:
            """Refuse."""
            msg = "delete was called"
            raise AssertionError(msg)

    assert run(NoDelete(tmp_path), FakeEspn()).stored == [
        "20250102",
        "20250103",
        "20250104",
    ]


def test_season_with_reversed_dates_is_rejected() -> None:
    """A start after the end would otherwise mean zero requests and success."""
    season = {
        "types": {
            "items": [
                {"id": "2", "startDate": "2025-04-01T00:00Z"},
                {"id": "3", "endDate": "2024-11-01T00:00Z"},
            ]
        }
    }
    with pytest.raises(ValueError, match="after it ends"):
        season_dates(season)


@pytest.mark.parametrize("damage", [b"not gzip", gzip.compress(b"not json")])
def test_damaged_cached_season_is_fetched_again(tmp_path: Path, damage: bytes) -> None:
    """An unreadable stored season is replaced, not a permanent failure."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    key = raw_key(Sport.MBB, SEASON, 2025, "2025")
    store.write(key, damage)
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    record = ensure_season(adapter, store, Sport.MBB, 2025, LONG_AFTER)
    assert record == fake.season
    assert read_raw(store, key) == fake.season


def test_groups_are_stored_once_and_resumed(tmp_path: Path) -> None:
    """The conference list and each conference are fetched once, then skipped."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    first = ingest_groups(Sport.MBB, 2025, store, adapter)
    assert len(first.stored) == 32
    assert first.stored[0] == "groups"
    assert len(fake.group_urls()) == 31
    listing = read_raw(store, raw_key(Sport.MBB, GROUPS, 2025, "children"))
    assert len(listing["items"]) == 31
    assert read_raw(store, raw_key(Sport.MBB, GROUPS, 2025, "7"))["id"] == "7"
    again = ingest_groups(Sport.MBB, 2025, store, adapter)
    assert again.stored == []
    assert len(again.skipped) == 32
    assert len(fake.group_urls()) == 31


def test_failed_group_is_recorded_and_the_rest_continue(tmp_path: Path) -> None:
    """One conference that cannot be fetched does not lose the others."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    real = fake.__call__

    def flaky(url: str, limiter: RateLimiter) -> bytes:
        if url.endswith("/groups/7"):
            raise TimeoutError("timed out")
        return real(url, limiter)

    adapter = EspnAdapter(opener=flaky, now=lambda: FIXED_NOW)
    result = ingest_groups(Sport.MBB, 2025, store, adapter)
    assert list(result.failed) == ["7"]
    assert len(result.stored) == 31
    assert not store.exists(raw_key(Sport.MBB, GROUPS, 2025, "7"))


def test_failed_group_list_is_recorded(tmp_path: Path) -> None:
    """If the conference list cannot be fetched, nothing else is attempted."""
    requested: list[str] = []

    def down(url: str, limiter: RateLimiter) -> bytes:
        requested.append(url)
        raise URLError("down")

    adapter = EspnAdapter(opener=down, now=lambda: FIXED_NOW)
    result = ingest_groups(Sport.MBB, 2025, LocalStorage(tmp_path), adapter)
    assert list(result.failed) == ["groups"]
    assert len(requested) == 1
    assert requested[0].endswith("/children?limit=100")


def test_a_conference_list_without_items_is_not_cached(tmp_path: Path) -> None:
    """A malformed list is a failure and is fetched again next time."""
    fake = FakeEspn()
    fake.groups = {"count": 0}
    store = LocalStorage(tmp_path)
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    result = ingest_groups(Sport.MBB, 2025, store, adapter)
    assert list(result.failed) == ["groups"]
    assert not store.exists(raw_key(Sport.MBB, GROUPS, 2025, "children"))


def test_a_group_with_the_wrong_id_is_not_cached(tmp_path: Path) -> None:
    """ESPN answering for another conference is a failure, not stored data."""
    fake = FakeEspn()
    real = fake.__call__

    def wrong(url: str, limiter: RateLimiter) -> bytes:
        if url.endswith("/groups/7"):
            return json.dumps({"id": "99"}).encode()
        return real(url, limiter)

    store = LocalStorage(tmp_path)
    adapter = EspnAdapter(opener=wrong, now=lambda: FIXED_NOW)
    result = ingest_groups(Sport.MBB, 2025, store, adapter)
    assert list(result.failed) == ["7"]
    assert not store.exists(raw_key(Sport.MBB, GROUPS, 2025, "7"))


def test_a_block_on_groups_stops_the_run(tmp_path: Path) -> None:
    """A 403 or 429 while fetching conferences is fatal, as for scoreboards."""
    fake = FakeEspn()
    fake.raising = None

    def blocked(url: str, limiter: RateLimiter) -> bytes:
        raise HardStopError("429")

    adapter = EspnAdapter(opener=blocked, now=lambda: FIXED_NOW)
    with pytest.raises(HardStopError):
        ingest_groups(Sport.MBB, 2025, LocalStorage(tmp_path), adapter)


def test_a_list_item_without_a_link_is_not_cached(tmp_path: Path) -> None:
    """A list entry with no `$ref` makes the whole list unusable."""
    fake = FakeEspn()
    fake.groups = {"items": [{"name": "no link"}]}
    store = LocalStorage(tmp_path)
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    result = ingest_groups(Sport.MBB, 2025, store, adapter)
    assert list(result.failed) == ["groups"]
    assert not store.exists(raw_key(Sport.MBB, GROUPS, 2025, "children"))


def test_a_damaged_stored_list_or_group_is_fetched_again(tmp_path: Path) -> None:
    """Stored copies are checked like fresh ones, and replaced if unusable."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    ingest_groups(Sport.MBB, 2025, store, adapter)
    listing_key = raw_key(Sport.MBB, GROUPS, 2025, "children")
    group_key = raw_key(Sport.MBB, GROUPS, 2025, "7")
    store.write(listing_key, gzip.compress(b'{"items": "oops"}'))
    store.write(group_key, gzip.compress(b'{"id": "99"}'))
    other_key = raw_key(Sport.MBB, GROUPS, 2025, "8")
    store.write(other_key, b"not gzip at all")
    again = ingest_groups(Sport.MBB, 2025, store, adapter)
    assert set(again.stored) == {"groups", "7", "8"}
    assert read_raw(store, other_key)["id"] == "8"
    assert read_raw(store, group_key)["id"] == "7"
    assert len(read_raw(store, listing_key)["items"]) == 31


def test_expected_stamps_stop_at_today(tmp_path: Path) -> None:
    """Dates after today are not expected, and the season resource is needed."""
    store = LocalStorage(tmp_path)
    with pytest.raises(ValueError, match="no stored season resource"):
        expected_stamps(store, Sport.MBB, 2025, LONG_AFTER)
    fake = FakeEspn()
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    ensure_season(adapter, store, Sport.MBB, 2025, LONG_AFTER)
    assert expected_stamps(store, Sport.MBB, 2025, LONG_AFTER) == [
        "20250102",
        "20250103",
        "20250104",
    ]
    assert expected_stamps(store, Sport.MBB, 2025, date(2025, 1, 3)) == [
        "20250102",
        "20250103",
    ]


def test_a_block_on_one_group_stops_the_run(tmp_path: Path) -> None:
    """A block after the list was fetched still stops the run at once."""
    fake = FakeEspn()

    def blocks_groups(url: str, limiter: RateLimiter) -> bytes:
        if url.endswith("/groups/1"):
            raise HardStopError("429")
        return fake(url, limiter)

    adapter = EspnAdapter(opener=blocks_groups, now=lambda: FIXED_NOW)
    with pytest.raises(HardStopError):
        ingest_groups(Sport.MBB, 2025, LocalStorage(tmp_path), adapter)


def test_unusable_season_is_not_cached(tmp_path: Path) -> None:
    """A season response that cannot give dates is not kept for later runs."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    fake.season = {"year": 1990, "types": {"items": []}}
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    with pytest.raises(ValueError, match="no season type"):
        ensure_season(adapter, store, Sport.MBB, 1990, LONG_AFTER)
    assert not store.exists(raw_key(Sport.MBB, SEASON, 1990, "1990"))


@pytest.mark.parametrize("value", ["-1", "two"])
def test_main_rejects_a_bad_refetch_window(value: str) -> None:
    """A negative or non-numeric window is refused at the command line."""
    with pytest.raises(SystemExit):
        main(["--sport", "mbb", "--season", "2025", "--refetch-days", value])


def test_season_resource_is_stored_once(tmp_path: Path) -> None:
    """The season resource is fetched on first use and read back after."""
    store = LocalStorage(tmp_path)
    fake = FakeEspn()
    adapter = EspnAdapter(opener=fake, now=lambda: FIXED_NOW)
    first = ensure_season(adapter, store, Sport.MBB, 2025, LONG_AFTER)
    second = ensure_season(adapter, store, Sport.MBB, 2025, LONG_AFTER)
    assert first == second
    assert len([u for u in fake.urls if "/seasons/" in u]) == 1
    assert store.exists(raw_key(Sport.MBB, SEASON, 2025, "2025"))


@pytest.fixture
def patched_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeEspn:
    """Point `main` at a local folder and a fake ESPN."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(tmp_path))
    fake = FakeEspn()
    monkeypatch.setattr(
        "final_foursight_data.espn_ingest.make_adapter",
        lambda: EspnAdapter(opener=fake, now=lambda: FIXED_NOW),
    )
    return fake


def test_main_exit_zero_then_logs_to_stderr(
    patched_main: FakeEspn, capsys: pytest.CaptureFixture[str]
) -> None:
    """A clean run exits 0 and logs its summary to stderr, not stdout."""
    assert main(["--sport", "mbb", "--season", "2025"]) == 0
    captured = capsys.readouterr()
    assert "3 stored, 0 skipped, 0 failed" in captured.err
    assert captured.out == ""


def test_main_exit_three_when_some_dates_failed(patched_main: FakeEspn) -> None:
    """Failed dates are retryable, so they get their own exit code."""
    patched_main.failing = {"20250103"}
    assert main(["--sport", "mbb", "--season", "2025"]) == 3


@pytest.mark.parametrize(
    ("raised", "code"),
    [(HardStopError("429"), 2), (URLError("down"), 3)],
)
def test_main_block_exits_two(
    patched_main: FakeEspn, raised: Exception, code: int
) -> None:
    """A block exits 2. Other scoreboard errors are failed dates."""
    patched_main.raising = raised
    assert main(["--sport", "mbb", "--season", "2025"]) == code


def test_main_bad_season_exits_one(
    patched_main: FakeEspn, capsys: pytest.CaptureFixture[str]
) -> None:
    """A season with no usable dates is an unexpected response."""
    patched_main.season = {"year": 1990, "types": {"items": []}}
    assert main(["--sport", "mbb", "--season", "1990"]) == 1
    assert "no season type" in capsys.readouterr().err


def test_make_adapter_builds_the_real_adapter() -> None:
    """The command line's adapter is the ESPN adapter at its default pace."""
    adapter = make_adapter()
    assert isinstance(adapter, EspnAdapter)
    assert adapter.limiter.min_interval_seconds > 0
