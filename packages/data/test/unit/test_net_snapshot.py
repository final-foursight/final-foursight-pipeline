"""Tests for the NET snapshot job, using a recorded response and no network."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from final_foursight_data.net_snapshot import (
    NCAA_API,
    NCAA_COM,
    NetSource,
    UnrecognizedResponseError,
    ingest_net,
    main,
    net_url,
    parse_through_date,
    season_for,
    snapshot_key,
)
from final_foursight_data.rate_limit import HardStopError
from final_foursight_schemas import Sport
from final_foursight_storage import LocalStorage

FIXTURES = Path(__file__).parent.parent / "fixtures"
FIXED_NOW = datetime(2026, 11, 29, 15, 0, tzinfo=UTC)
SOURCE_PARAMS = pytest.mark.parametrize(
    "source", [NCAA_COM, NCAA_API], ids=lambda source: source.name
)


def recorded(source: NetSource = NCAA_COM) -> bytes:
    """The recorded response bytes for a source."""
    return (FIXTURES / f"net_men_sample.{source.extension}").read_bytes()


def key_for(source: NetSource, meta: bool = False) -> str:
    """The key the recorded snapshot is stored at."""
    suffix = "meta.json" if meta else source.extension
    return f"raw/mbb/{source.name}/net-rankings/2026/through-2026-04-06.{suffix}"


@SOURCE_PARAMS
def test_first_run_stores_raw_bytes_and_metadata(
    tmp_path: Path, source: NetSource
) -> None:
    """A new snapshot is stored exactly as received, with its fetch time."""
    store = LocalStorage(tmp_path)
    result = ingest_net(
        Sport.MBB, store, lambda url: recorded(source), source, lambda: FIXED_NOW
    )
    assert result.stored
    assert result.key == key_for(source)
    assert store.read(key_for(source)) == recorded(source)
    meta = json.loads(store.read(key_for(source, meta=True)))
    assert meta["fetched_at"] == FIXED_NOW.isoformat()
    assert meta["updated"] == "Through Games Apr. 06 2026"
    assert meta["url"] == net_url(source, Sport.MBB)


@SOURCE_PARAMS
def test_second_run_with_same_updated_text_stores_nothing(
    tmp_path: Path, source: NetSource
) -> None:
    """A repeat of an already stored publication writes no new keys."""
    store = LocalStorage(tmp_path)
    ingest_net(Sport.MBB, store, lambda url: recorded(source), source)
    before = store.list_keys()
    result = ingest_net(Sport.MBB, store, lambda url: recorded(source), source)
    assert not result.stored
    assert store.list_keys() == before


def test_new_updated_text_is_a_new_snapshot(tmp_path: Path) -> None:
    """A later publication is stored next to the earlier one."""
    store = LocalStorage(tmp_path)
    ingest_net(Sport.MBB, store, lambda url: recorded())
    later = recorded().replace(b"Apr. 06 2026", b"Dec. 01 2026")
    ingest_net(Sport.MBB, store, lambda url: later)
    keys = store.list_keys()
    assert "raw/mbb/ncaa-com/net-rankings/2027/through-2026-12-01.html" in keys
    assert key_for(NCAA_COM) in keys


def test_crash_before_data_file_leaves_no_snapshot(tmp_path: Path) -> None:
    """A metadata file alone does not count as a stored snapshot."""
    store = LocalStorage(tmp_path)
    store.write(key_for(NCAA_COM, meta=True), b"{}")
    assert ingest_net(Sport.MBB, store, lambda url: recorded()).stored


@pytest.mark.parametrize(
    ("source", "payload"),
    [
        (NCAA_COM, b"<html><body>Access denied</body></html>"),
        (NCAA_COM, b"<figure>Through Games Apr. 06 2026</figure><table></table>"),
        (NCAA_COM, b"<table><tr><td>1</td></tr></table>"),
        (NCAA_API, b"<html>blocked</html>"),
        (NCAA_API, b'{"data": [{"Rank": "1"}]}'),
        (NCAA_API, b'{"updated": "Through Games Apr. 06 2026", "data": []}'),
        (NCAA_API, b'{"updated": "Last night", "data": [{"Rank": "1"}]}'),
        (NCAA_API, b'{"updated": 5, "data": [{"Rank": "1"}]}'),
    ],
)
def test_unexpected_response_is_rejected_and_not_stored(
    tmp_path: Path, source: NetSource, payload: bytes
) -> None:
    """Anything that is not the expected table raises and stores nothing."""
    store = LocalStorage(tmp_path)
    with pytest.raises(UnrecognizedResponseError):
        ingest_net(Sport.MBB, store, lambda url: payload, source)
    assert store.list_keys() == []


def test_block_stops_the_job_and_stores_nothing(tmp_path: Path) -> None:
    """A hard stop from the fetch propagates untouched."""
    store = LocalStorage(tmp_path)

    def blocked(url: str) -> bytes:
        msg = "HTTP 429"
        raise HardStopError(msg)

    with pytest.raises(HardStopError):
        ingest_net(Sport.MBB, store, blocked)
    assert store.list_keys() == []


def test_parse_through_date_variants() -> None:
    """Month names and abbreviations with or without a period both parse."""
    assert parse_through_date("Through Games Apr. 06 2026") == date(2026, 4, 6)
    assert parse_through_date("Through Games Sept. 3 2026") == date(2026, 9, 3)
    assert parse_through_date("Through Games Dec 12 2026") == date(2026, 12, 12)


def test_season_and_key_use_the_ending_year() -> None:
    """August onward belongs to the season ending next year."""
    assert season_for(date(2026, 4, 6)) == 2026
    assert season_for(date(2026, 12, 1)) == 2027
    assert snapshot_key(NCAA_COM, Sport.MBB, date(2026, 4, 6)) == key_for(NCAA_COM)
    assert snapshot_key(NCAA_API, Sport.MBB, date(2026, 4, 6)) == key_for(NCAA_API)


def test_womens_is_not_built() -> None:
    """Only men's has a source path today, and others say so."""
    with pytest.raises(ValueError, match="wbb"):
        net_url(NCAA_COM, Sport.WBB)


@pytest.mark.parametrize(
    ("args", "source"),
    [
        (["--sport", "mbb"], NCAA_COM),
        (["--sport", "mbb", "--source", "ncaa-api"], NCAA_API),
    ],
    ids=["default-is-ncaa-com", "fallback-ncaa-api"],
)
def test_main_reports_stored_then_repeat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    source: NetSource,
) -> None:
    """The command uses the right source, prints what it did, and exits 0."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(tmp_path))
    requested: list[str] = []

    def fake_fetch(url: str, limiter: object) -> bytes:
        requested.append(url)
        return recorded(source)

    monkeypatch.setattr("final_foursight_data.net_snapshot.fetch_bytes", fake_fetch)
    assert main(args) == 0
    first = capsys.readouterr()
    # The source tag in front rules out a match inside "already stored:".
    assert "net: stored: " in first.err
    assert first.out == ""
    assert requested == [net_url(source, Sport.MBB)]
    assert main(args) == 0
    second = capsys.readouterr()
    assert "net: already stored: " in second.err
    assert second.out == ""


@pytest.mark.parametrize(
    ("raised", "code"),
    [(HardStopError("429"), 2), (UnrecognizedResponseError("odd"), 1)],
)
def test_main_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: Exception,
    code: int,
) -> None:
    """A block exits 2 and a changed page exits 1, each with a message."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(tmp_path))

    def fail(url: str, limiter: object) -> bytes:
        raise raised

    monkeypatch.setattr("final_foursight_data.net_snapshot.fetch_bytes", fail)
    assert main(["--sport", "mbb"]) == code
