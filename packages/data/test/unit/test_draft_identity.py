"""Tests for the draft-identity command."""

import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from final_foursight_data.draft_identity import main
from final_foursight_data.espn import GROUPS, SCOREBOARD
from final_foursight_data.espn_ingest import raw_key
from final_foursight_data.identity import IdentityRow
from final_foursight_schemas import Sport
from final_foursight_storage import LocalStorage

FIXTURES = Path(__file__).parent.parent / "fixtures"
ARGS = ["--sport", "mbb", "--season", "2025", "--kind", "teams"]


def put(store: LocalStorage, key: str, body: Any) -> None:  # noqa: ANN401
    """Store a JSON body the way the ingest job does."""
    store.write(key, gzip.compress(json.dumps(body).encode()))


@pytest.fixture
def store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorded_events: Any,  # noqa: ANN401 - a fixture function
) -> LocalStorage:
    """A store with a scoreboard and a conference, and no known identities."""
    store = LocalStorage(tmp_path)
    events = recorded_events("espn_scoreboard_regular_2025.json")
    put(store, raw_key(Sport.MBB, SCOREBOARD, 2025, "20250104"), {"events": events})
    group = {"id": "23", "name": "Southeastern Conference", "midsizeName": "SEC"}
    put(store, raw_key(Sport.MBB, GROUPS, 2025, "23"), group)
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(tmp_path))
    monkeypatch.setattr(
        "final_foursight_data.draft_identity.load_identity",
        lambda sport, kind, source="espn": {},
    )
    monkeypatch.setattr(
        "final_foursight_data.draft_identity.load_identity_ids",
        lambda sport, kind: set(),
    )
    return store


def test_espn_teams_print_identity_rows(
    store: LocalStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """Unknown ESPN teams become rows for the identity file, changing nothing."""
    before = store.list_keys()
    assert main(ARGS) == 0
    assert "tennessee,Tennessee,TENN" in capsys.readouterr().out
    assert store.list_keys() == before


def test_espn_teams_print_source_key_rows(
    store: LocalStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """The same teams print as rows for the source key file."""
    assert main([*ARGS, "--file", "sources"]) == 0
    assert "tennessee,espn,2633" in capsys.readouterr().out


def test_espn_conferences_print_rows(
    store: LocalStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """Conferences are drafted from the stored groups."""
    args = ["--sport", "mbb", "--season", "2025", "--kind", "conferences"]
    assert main(args) == 0
    assert "sec,SEC," in capsys.readouterr().out


def test_net_names_print_matches_and_log_the_rest(
    store: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Matching names become source key rows and the rest are logged."""
    page = (FIXTURES / "net_men_sample.html").read_bytes()
    store.write("raw/mbb/ncaa-com/net-rankings/2025/through-2026-04-06.html", page)
    teams = {
        "duke": IdentityRow("duke", "Duke", "DUKE"),
        "michigan": IdentityRow("michigan", "Michigan", "MICH"),
    }
    monkeypatch.setattr(
        "final_foursight_data.draft_identity.load_identity",
        lambda sport, kind, source="espn": teams if source == "espn" else {},
    )
    assert main([*ARGS, "--source", "ncaa-net"]) == 0
    captured = capsys.readouterr()
    assert "duke,ncaa-net,Duke" in captured.out
    assert "michigan,ncaa-net,Michigan" in captured.out
    assert "no exact match for 'Arizona'" in captured.err
    assert "2 matched, 1 need a decision" in captured.err


def test_net_names_are_for_teams_only(
    store: LocalStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """Conferences have no NET name matching yet."""
    args = ["--sport", "mbb", "--season", "2025", "--kind", "conferences"]
    assert main([*args, "--source", "ncaa-net"]) == 1
    assert "teams only" in capsys.readouterr().err


def test_net_without_a_snapshot_exits_one(
    store: LocalStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """Drafting NET names needs a stored snapshot."""
    assert main([*ARGS, "--source", "ncaa-net"]) == 1
    assert "Run ingest-net" in capsys.readouterr().err


def test_a_sport_without_identity_files_exits_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Women's identity files do not exist yet, and the command says so."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(tmp_path))
    assert main(["--sport", "wbb", "--season", "2025", "--kind", "teams"]) == 1
    assert "no teams identity file for wbb" in capsys.readouterr().err
