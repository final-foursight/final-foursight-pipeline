"""Tests that only apply to the local-folder backend."""

from pathlib import Path

import pytest

from final_foursight_storage import LocalStorage

KEY = "raw/mbb/espn/scoreboard/2026/20260301.json"


def test_failed_write_leaves_old_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the final rename fails, the last good file stays and no temp remains."""
    store = LocalStorage(tmp_path)
    store.write(KEY, b"good")

    def fail_replace(self: Path, target: Path) -> Path:
        msg = "disk error"
        raise OSError(msg)

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="disk error"):
        store.write(KEY, b"bad")
    monkeypatch.undo()
    assert store.read(KEY) == b"good"
    assert store.list_keys() == [KEY]
