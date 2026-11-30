"""Tests for reading NET school names and matching them to our teams."""

from pathlib import Path

import pytest

from final_foursight_data.identity import IdentityRow
from final_foursight_data.net_identity import (
    latest_schools,
    match_key,
    match_schools,
    schools_from_html,
    schools_from_json,
)
from final_foursight_data.net_snapshot import UnrecognizedResponseError
from final_foursight_schemas import Sport
from final_foursight_storage import LocalStorage

FIXTURES = Path(__file__).parent.parent / "fixtures"
SAMPLE_SCHOOLS = ["Michigan", "Duke", "Arizona"]


def test_schools_are_read_from_the_html_page() -> None:
    """The School column of each row, in rank order."""
    page = (FIXTURES / "net_men_sample.html").read_bytes()
    assert schools_from_html(page) == SAMPLE_SCHOOLS


def test_schools_are_read_from_the_json_response() -> None:
    """The same names come from the API response."""
    payload = (FIXTURES / "net_men_sample.json").read_bytes()
    assert schools_from_json(payload) == SAMPLE_SCHOOLS


def test_a_page_without_a_school_column_is_unrecognized() -> None:
    """A changed layout stops the run instead of returning nothing."""
    page = b"<table><tr><th>Rank</th></tr><tr><td>1</td></tr></table>"
    with pytest.raises(UnrecognizedResponseError, match="no school names"):
        schools_from_html(page)


@pytest.mark.parametrize(
    "payload", [b"[]", b'{"data": []}', b'{"data": [{"x": 1}]}', b"x"]
)
def test_a_response_without_schools_is_unrecognized(payload: bytes) -> None:
    """Missing, empty or wrongly shaped data is an error."""
    with pytest.raises(UnrecognizedResponseError):
        schools_from_json(payload)


def test_the_latest_snapshot_of_any_source_is_used(tmp_path: Path) -> None:
    """The newest through-date wins, whichever source stored it."""
    store = LocalStorage(tmp_path)
    old = "raw/mbb/ncaa-com/net-rankings/2026/through-2026-03-01.html"
    new = "raw/mbb/ncaa-api/net-rankings/2026/through-2026-04-06.json"
    store.write(old, b"<table><tr><th>School</th></tr><tr><td>Old U</td></tr></table>")
    store.write(new, (FIXTURES / "net_men_sample.json").read_bytes())
    store.write(old.replace(".html", ".meta.json"), b"{}")
    assert latest_schools(store, Sport.MBB, 2026) == SAMPLE_SCHOOLS


def test_the_html_snapshot_is_read_when_it_is_the_latest(tmp_path: Path) -> None:
    """An ncaa.com snapshot is parsed as a page."""
    store = LocalStorage(tmp_path)
    key = "raw/mbb/ncaa-com/net-rankings/2026/through-2026-04-06.html"
    store.write(key, (FIXTURES / "net_men_sample.html").read_bytes())
    assert latest_schools(store, Sport.MBB, 2026) == SAMPLE_SCHOOLS


def test_no_snapshot_is_an_error(tmp_path: Path) -> None:
    """Drafting says to ingest first."""
    with pytest.raises(ValueError, match="Run ingest-net"):
        latest_schools(LocalStorage(tmp_path), Sport.MBB, 2026)


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("Illinois St.", "illinois state"),
        ("Illinois State", "illinois state"),
        ("St. John's", "saint johns"),
        ("Saint John's", "saint johns"),
        ("Texas A&M", "texas a and m"),
        ("San José St", "san jose state"),
        ("UConn", "uconn"),
    ],
)
def test_match_key(name: str, key: str) -> None:
    """Spelling differences reduce to one key."""
    assert match_key(name) == key


TEAMS = {
    "illinois-st": IdentityRow("illinois-st", "Illinois St", "ILST"),
    "illinois": IdentityRow("illinois", "Illinois", "ILL"),
    "illinois-b": IdentityRow("illinois-b", "Illinois", "ILL2"),
    "uic": IdentityRow("uic", "Illinois Chicago", "UIC"),
}


def test_exact_names_match_and_others_get_suggestions() -> None:
    """A normalized exact match is proposed, the rest need a decision."""
    matches = match_schools(
        ["Illinois St.", "Illinois Chicago", "Ill. Chicago", "Zzz"], TEAMS
    )
    assert [(m.our_id, m.source, m.source_key) for m in matches.matched] == [
        ("illinois-st", "ncaa-net", "Illinois St."),
        ("uic", "ncaa-net", "Illinois Chicago"),
    ]
    names = dict(matches.unmatched)
    assert set(names) == {"Ill. Chicago", "Zzz"}
    assert [i for i, _ in names["Ill. Chicago"]] == ["uic"]
    assert names["Zzz"] == ()


def test_an_ambiguous_name_is_never_guessed() -> None:
    """Two teams with the same normalized name leave the school unmatched."""
    matches = match_schools(["Illinois"], TEAMS)
    assert matches.matched == ()
    assert matches.unmatched[0][0] == "Illinois"
    assert {"illinois", "illinois-b"} <= {i for i, _ in matches.unmatched[0][1]}


def test_already_mapped_and_repeated_names_are_skipped() -> None:
    """Known names are not proposed again, and repeats count once."""
    matches = match_schools(
        ["Illinois St.", "Illinois St.", "Illinois Chicago"],
        TEAMS,
        known=["Illinois St."],
    )
    assert [m.source_key for m in matches.matched] == ["Illinois Chicago"]
