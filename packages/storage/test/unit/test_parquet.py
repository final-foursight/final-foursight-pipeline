"""Tests for reading and writing Parquet through a storage backend."""

from pathlib import Path

import pytest

from final_foursight_storage import LocalStorage, query_parquet, write_parquet

COLUMNS = {"team_id": "VARCHAR", "season": "INTEGER"}


def test_round_trip_through_storage(tmp_path: Path) -> None:
    """Rows written as Parquet come back through a SQL query."""
    store = LocalStorage(tmp_path)
    write_parquet(
        store, "t/a.parquet", COLUMNS, [("illinois", 2026), ("indiana", 2026)]
    )
    rows = query_parquet(store, ["t/a.parquet"], "SELECT * FROM data ORDER BY team_id")
    assert rows == [("illinois", 2026), ("indiana", 2026)]


def test_query_combines_files_by_column_name(tmp_path: Path) -> None:
    """Files with different columns union, with nulls for the gaps."""
    store = LocalStorage(tmp_path)
    write_parquet(store, "a.parquet", COLUMNS, [("illinois", 2026)])
    write_parquet(store, "b.parquet", {"team_id": "VARCHAR"}, [("indiana",)])
    rows = query_parquet(
        store, ["a.parquet", "b.parquet"], "SELECT * FROM data ORDER BY team_id"
    )
    assert rows == [("illinois", 2026), ("indiana", None)]


def test_empty_table_and_odd_column_names(tmp_path: Path) -> None:
    """Zero rows is valid, and column names are quoted safely."""
    store = LocalStorage(tmp_path)
    write_parquet(store, "e.parquet", {'we"ird': "INTEGER"}, [])
    assert query_parquet(store, ["e.parquet"], "SELECT count(*) FROM data") == [(0,)]


def test_query_needs_keys(tmp_path: Path) -> None:
    """Querying no files is a clear error."""
    with pytest.raises(ValueError, match="at least one key"):
        query_parquet(LocalStorage(tmp_path), [], "SELECT 1")
