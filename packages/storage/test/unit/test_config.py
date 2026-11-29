"""Tests for choosing a backend from the environment."""

from pathlib import Path

import pytest

from final_foursight_storage import LocalStorage, S3Storage, storage_from_env


def test_defaults_to_local_data_folder() -> None:
    """With nothing set, jobs write under ./data."""
    store = storage_from_env({})
    assert isinstance(store, LocalStorage)
    assert store.root == Path("data")


def test_empty_url_means_default() -> None:
    """An empty variable, as an unset CI secret gives, is treated as unset."""
    store = storage_from_env({"FOURSIGHT_STORAGE_URL": ""})
    assert isinstance(store, LocalStorage)
    assert store.root == Path("data")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("file:///var/ff", Path("/var/ff")),
        ("file://./rel/dir", Path("rel/dir")),
        ("/plain/path", Path("/plain/path")),
        ("plain/relative", Path("plain/relative")),
    ],
)
def test_local_url_forms(url: str, expected: Path) -> None:
    """File URLs and plain paths all select the local backend."""
    store = storage_from_env({"FOURSIGHT_STORAGE_URL": url})
    assert isinstance(store, LocalStorage)
    assert store.root == expected


def test_unsupported_scheme_fails_loudly() -> None:
    """A scheme with no backend errors instead of guessing."""
    with pytest.raises(ValueError, match="gs"):
        storage_from_env({"FOURSIGHT_STORAGE_URL": "gs://bucket/prefix"})


def test_s3_url_builds_s3_backend() -> None:
    """An s3 URL gives an S3 store with the bucket, prefix and endpoint."""
    env = {
        "FOURSIGHT_STORAGE_URL": "s3://bkt/some/prefix",
        "FOURSIGHT_S3_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
        "AWS_ACCESS_KEY_ID": "test",
        "AWS_SECRET_ACCESS_KEY": "test",
    }
    store = storage_from_env(env)
    assert isinstance(store, S3Storage)
    assert (store.bucket, store.prefix) == ("bkt", "some/prefix")


def test_s3_url_needs_a_bucket() -> None:
    """An s3 URL with no bucket is rejected."""
    with pytest.raises(ValueError, match="bucket"):
        storage_from_env({"FOURSIGHT_STORAGE_URL": "s3:///x"})


def test_reads_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no mapping passed, the real environment is used."""
    monkeypatch.setenv("FOURSIGHT_STORAGE_URL", "/from/env")
    store = storage_from_env()
    assert isinstance(store, LocalStorage)
    assert store.root == Path("/from/env")
