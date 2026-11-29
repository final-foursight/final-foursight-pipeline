"""Read and write Parquet tables through a `Storage`, using DuckDB.

DuckDB works on local files, so each call copies the Parquet data between the
store and a temporary folder. That keeps every backend, including object
stores, behind the one storage interface.
"""

import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import duckdb

from final_foursight_storage.base import Storage

TABLE_NAME = "data"


def quote_identifier(name: str) -> str:
    """Quote a column name for use in SQL.

    Args:
        name: The column name.

    Returns:
        The name in double quotes, with embedded quotes doubled.
    """
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def quote_literal(text: str) -> str:
    """Quote a string as a SQL literal.

    Args:
        text: The string to quote.

    Returns:
        The text in single quotes, with embedded quotes doubled.
    """
    escaped = text.replace("'", "''")
    return f"'{escaped}'"


def write_parquet(
    store: Storage,
    key: str,
    columns: Mapping[str, str],
    rows: Sequence[Sequence[Any]],
) -> None:
    """Write rows as one Parquet file.

    Args:
        store: Where to write.
        key: Storage key for the file, usually ending in `.parquet`.
        columns: Column names mapped to DuckDB type names, such as
            `{"team_id": "VARCHAR", "season": "INTEGER"}`. Types are trusted
            input from code, never from users.
        rows: One sequence of values per row, in column order.
    """
    definition = ", ".join(
        f"{quote_identifier(name)} {kind}" for name, kind in columns.items()
    )
    placeholders = ", ".join("?" for _ in columns)
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "out.parquet"
        connection = duckdb.connect()
        try:
            connection.execute(f"CREATE TABLE {TABLE_NAME} ({definition})")
            if rows:
                connection.executemany(
                    # Only a constant and "?" marks are interpolated here.
                    f"INSERT INTO {TABLE_NAME} VALUES ({placeholders})",  # noqa: S608  # nosec B608
                    [list(row) for row in rows],
                )
            # COPY cannot take a bound parameter for its target, so the path,
            # which this function made itself, goes in as a quoted literal.
            literal = str(target).replace("'", "''")
            connection.execute(f"COPY {TABLE_NAME} TO '{literal}' (FORMAT PARQUET)")
        finally:
            connection.close()
        store.write(key, target.read_bytes())


def query_parquet(
    store: Storage, keys: Sequence[str], sql: str
) -> list[tuple[Any, ...]]:
    """Run SQL over one or more Parquet files.

    The files appear as a single table named `data`. Files with different
    columns are combined by column name, with missing values as null.

    Args:
        store: Where the files live.
        keys: Storage keys of the Parquet files.
        sql: A query that reads from `data`, such as
            `SELECT count(*) FROM data`.

    Returns:
        The result rows.

    Raises:
        ValueError: If no keys are given.
    """
    if not keys:
        msg = "query_parquet needs at least one key"
        raise ValueError(msg)
    with tempfile.TemporaryDirectory() as folder:
        paths: list[str] = []
        for index, key in enumerate(keys):
            path = Path(folder) / f"{index}.parquet"
            path.write_bytes(store.read(key))
            paths.append(str(path))
        connection = duckdb.connect()
        try:
            # A view cannot take bound parameters, so the temporary file paths,
            # which this function made itself, go in as quoted literals.
            listing = ", ".join(quote_literal(path) for path in paths)
            # The listing holds only quoted temporary file paths.
            connection.execute(
                f"CREATE VIEW {TABLE_NAME} AS "  # noqa: S608  # nosec B608
                f"SELECT * FROM read_parquet([{listing}], union_by_name = true)"
            )
            return connection.execute(sql).fetchall()
        finally:
            connection.close()
