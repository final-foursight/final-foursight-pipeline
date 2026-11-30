"""Tests for reading stored ESPN data and drafting identity rows."""

import gzip
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from final_foursight_data.espn import GROUPS, SCOREBOARD
from final_foursight_data.espn_identity import (
    conference_candidates,
    main,
    read_groups,
    read_scoreboards,
    team_candidates,
)
from final_foursight_data.espn_ingest import raw_key
from final_foursight_schemas import Sport
from final_foursight_storage import LocalStorage

EventReader = Callable[[str], list[dict[str, Any]]]


def put(store: LocalStorage, key: str, body: Any) -> None:  # noqa: ANN401
    """Store a JSON body the way the ingest job does."""
    store.write(key, gzip.compress(json.dumps(body).encode()))


def put_group(store: LocalStorage, group: dict[str, str]) -> None:
    """Store one conference group."""
    put(store, raw_key(Sport.MBB, GROUPS, 2025, group["id"]), group)


@pytest.fixture
def store(recorded_events: EventReader, tmp_path: Path) -> LocalStorage:
    """A store with two scoreboards, a conference list and two conferences."""
    store = LocalStorage(tmp_path)
    events = recorded_events("espn_scoreboard_regular_2025.json")
    put(store, raw_key(Sport.MBB, SCOREBOARD, 2025, "20250105"), {"events": events})
    put(store, raw_key(Sport.MBB, SCOREBOARD, 2025, "20250104"), {"events": events[:1]})
    meta = raw_key(Sport.MBB, SCOREBOARD, 2025, "20250104")
    store.write(meta.replace(".json.gz", ".meta.json"), b"{}")
    put(store, raw_key(Sport.MBB, GROUPS, 2025, "children"), {"items": []})
    put_group(
        store,
        {
            "id": "23",
            "name": "Southeastern Conference",
            "midsizeName": "SEC",
            "shortName": "SEC",
        },
    )
    put_group(store, {"id": "8", "name": "Big 12 Conference", "shortName": "Big 12"})
    return store


def test_read_scoreboards_returns_dates_in_order(store: LocalStorage) -> None:
    """Only the data files are read, keyed by date."""
    scoreboards = read_scoreboards(store, Sport.MBB, 2025)
    assert list(scoreboards) == ["20250104", "20250105"]
    assert len(scoreboards["20250105"]) == 3


def test_read_groups_skips_the_listing_and_sorts_by_id(store: LocalStorage) -> None:
    """Conferences come back by numeric id, without the children list."""
    assert [g["id"] for g in read_groups(store, Sport.MBB, 2025)] == ["8", "23"]


def test_team_candidates_are_unique(store: LocalStorage) -> None:
    """A team on two dates is one candidate."""
    candidates = team_candidates(store, Sport.MBB, 2025)
    assert len(candidates) == 6
    assert ("2633", "Tennessee", "TENN") in candidates


def test_conference_candidates_prefer_the_mid_size_name(store: LocalStorage) -> None:
    """The slug comes from the mid-size name when there is one."""
    assert conference_candidates(store, Sport.MBB, 2025) == {
        ("23", "SEC", "SEC"),
        ("8", "Big 12 Conference", "Big 12"),
    }


def test_main_prints_rows_for_unknown_ids(
    store: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Drafting prints appendable rows and changes no file."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(store.root))
    monkeypatch.setattr(
        "final_foursight_data.espn_identity.load_identity", lambda sport, kind: {}
    )
    before = store.list_keys()
    assert main(["--sport", "mbb", "--season", "2025", "--kind", "conferences"]) == 0
    out = capsys.readouterr().out
    assert "sec,SEC,SEC,23" in out
    assert store.list_keys() == before
    assert main(["--sport", "mbb", "--season", "2025", "--kind", "teams"]) == 0
    assert "tennessee,Tennessee,TENN,2633" in capsys.readouterr().out


def test_main_reports_a_sport_without_identity_files(
    store: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Drafting for women's data exits 1 with a message, not a traceback."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", str(store.root))
    assert main(["--sport", "wbb", "--season", "2025", "--kind", "teams"]) == 1
    assert "no teams identity file for wbb" in capsys.readouterr().err
