"""Tests for the NET snapshot job, using a recorded response and no network."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from final_foursight_data.net_snapshot import (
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

FIXTURE = Path(__file__).parent.parent / "fixtures" / "net_men_sample.json"
KEY = "raw/mbb/ncaa-api/net-rankings/2026/through-2026-04-06.json"
FIXED_NOW = datetime(2026, 11, 29, 15, 0, tzinfo=UTC)


def recorded() -> bytes:
    """The recorded response bytes."""
    return FIXTURE.read_bytes()


def test_first_run_stores_raw_bytes_and_metadata(tmp_path: Path) -> None:
    """A new snapshot is stored exactly as received, with its fetch time."""
    store = LocalStorage(tmp_path)
    result = ingest_net(Sport.MBB, store, lambda url: recorded(), lambda: FIXED_NOW)
    assert result.stored
    assert result.key == KEY
    assert store.read(KEY) == recorded()
    meta = json.loads(store.read(KEY.replace(".json", ".meta.json")))
    assert meta["fetched_at"] == FIXED_NOW.isoformat()
    assert meta["updated"] == "Through Games Apr. 06 2026"
    assert meta["url"] == net_url(Sport.MBB)


def test_second_run_with_same_updated_text_stores_nothing(tmp_path: Path) -> None:
    """A repeat of an already stored publication writes no new keys."""
    store = LocalStorage(tmp_path)
    ingest_net(Sport.MBB, store, lambda url: recorded())
    before = store.list_keys()
    result = ingest_net(Sport.MBB, store, lambda url: recorded())
    assert not result.stored
    assert store.list_keys() == before


def test_new_updated_text_is_a_new_snapshot(tmp_path: Path) -> None:
    """A later publication is stored next to the earlier one."""
    store = LocalStorage(tmp_path)
    ingest_net(Sport.MBB, store, lambda url: recorded())
    document = json.loads(recorded())
    document["updated"] = "Through Games Dec. 01 2026"
    ingest_net(Sport.MBB, store, lambda url: json.dumps(document).encode())
    assert "raw/mbb/ncaa-api/net-rankings/2027/through-2026-12-01.json" in (
        store.list_keys()
    )
    assert KEY in store.list_keys()


def test_crash_before_data_file_leaves_no_snapshot(tmp_path: Path) -> None:
    """A metadata file alone does not count as a stored snapshot."""
    store = LocalStorage(tmp_path)
    store.write(KEY.replace(".json", ".meta.json"), b"{}")
    assert ingest_net(Sport.MBB, store, lambda url: recorded()).stored


@pytest.mark.parametrize(
    "payload",
    [
        b"<html>blocked</html>",
        b'{"data": [{"Rank": "1"}]}',
        b'{"updated": "Through Games Apr. 06 2026", "data": []}',
        b'{"updated": "Last night", "data": [{"Rank": "1"}]}',
        b'{"updated": 5, "data": [{"Rank": "1"}]}',
    ],
)
def test_unexpected_response_is_rejected_and_not_stored(
    tmp_path: Path, payload: bytes
) -> None:
    """Anything that is not the expected table raises and stores nothing."""
    store = LocalStorage(tmp_path)
    with pytest.raises(UnrecognizedResponseError):
        ingest_net(Sport.MBB, store, lambda url: payload)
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
    assert snapshot_key(Sport.MBB, date(2026, 4, 6)) == KEY


def test_womens_is_not_built() -> None:
    """Only men's has a source path today, and others say so."""
    with pytest.raises(ValueError, match="wbb"):
        net_url(Sport.WBB)


def test_main_reports_stored_then_repeat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The command prints what it did and exits 0 both times."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(tmp_path))
    monkeypatch.setattr(
        "final_foursight_data.net_snapshot.fetch_bytes", lambda url, limiter: recorded()
    )
    assert main(["--sport", "mbb"]) == 0
    assert "stored:" in capsys.readouterr().out
    assert main(["--sport", "mbb"]) == 0
    assert "already stored:" in capsys.readouterr().out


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
