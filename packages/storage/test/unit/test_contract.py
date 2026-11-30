"""Behavior every storage backend must share, run against each backend."""

from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from final_foursight_storage import InvalidKeyError, LocalStorage, S3Storage, Storage

KEY = "raw/mbb/espn/scoreboard/2026/20260301.json"


class FakeBody:
    """The `Body` of an S3 response."""

    def __init__(self, data: bytes) -> None:
        """Hold the bytes to return."""
        self.data = data

    def read(self) -> bytes:
        """Return the bytes."""
        return self.data


def missing_error(operation: str) -> ClientError:
    """Build the error S3 raises for an absent object."""
    return ClientError({"Error": {"Code": "404", "Message": "gone"}}, operation)


class FakeS3Client:
    """A dict-backed stand-in for the boto3 S3 client, 2 keys per page."""

    def __init__(self) -> None:
        """Start with an empty bucket."""
        self.objects: dict[str, bytes] = {}
        self.page_size = 2

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        """Return the object or raise a not-found error."""
        if Key not in self.objects:
            raise missing_error("GetObject")
        return {"Body": FakeBody(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:  # noqa: N803
        """Store the object."""
        self.objects[Key] = Body

    def delete_object(self, *, Bucket: str, Key: str) -> None:  # noqa: N803
        """Remove the object, as S3 does, without complaint if it is absent."""
        self.objects.pop(Key, None)

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        """Return empty metadata or raise a not-found error."""
        if Key not in self.objects:
            raise missing_error("HeadObject")
        return {}

    def list_objects_v2(
        self,
        *,
        Bucket: str,  # noqa: N803
        Prefix: str,  # noqa: N803
        ContinuationToken: str | None = None,  # noqa: N803
    ) -> dict[str, Any]:
        """Return one page of keys under the prefix.

        Like R2, it rejects an empty continuation token.
        """
        if ContinuationToken == "":
            raise ClientError(
                {"Error": {"Code": "InvalidContinuation", "Message": "bad token"}},
                "ListObjectsV2",
            )
        matching = sorted(k for k in self.objects if k.startswith(Prefix))
        start = int(ContinuationToken) if ContinuationToken else 0
        page = matching[start : start + self.page_size]
        more = start + self.page_size < len(matching)
        result: dict[str, Any] = {
            "Contents": [{"Key": key} for key in page],
            "IsTruncated": more,
        }
        if more:
            result["NextContinuationToken"] = str(start + self.page_size)
        return result


@pytest.fixture(params=["local", "s3", "s3-prefixed"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Storage:
    """Each backend in turn, so every test below runs against all of them."""
    if request.param == "local":
        return LocalStorage(tmp_path)
    prefix = "pre/fix" if request.param == "s3-prefixed" else ""
    return S3Storage(FakeS3Client(), "bucket", prefix)


def test_write_then_read_round_trips(store: Storage) -> None:
    """Bytes come back exactly as written, including in nested folders."""
    store.write(KEY, b'{"a": 1}')
    assert store.read(KEY) == b'{"a": 1}'


def test_write_replaces_existing_data(store: Storage) -> None:
    """A second write wins and leaves no extra key behind."""
    store.write(KEY, b"old")
    store.write(KEY, b"new")
    assert store.read(KEY) == b"new"
    assert store.list_keys() == [KEY]


def test_read_missing_key_raises(store: Storage) -> None:
    """Reading a key that was never written is a FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        store.read(KEY)


def test_exists(store: Storage) -> None:
    """Exists is false before a write, true after, and false for a folder."""
    assert not store.exists(KEY)
    store.write(KEY, b"x")
    assert store.exists(KEY)
    assert not store.exists("raw/mbb")


def test_delete_removes_only_that_key(store: Storage) -> None:
    """A deleted key is gone and its neighbours stay."""
    other = "raw/mbb/espn/scoreboard/2026/20260302.json"
    store.write(KEY, b"x")
    store.write(other, b"y")
    store.delete(KEY)
    assert not store.exists(KEY)
    assert store.list_keys() == [other]


def test_delete_missing_key_is_not_an_error(store: Storage) -> None:
    """Deleting twice, or deleting what was never written, is harmless."""
    store.delete(KEY)
    store.write(KEY, b"x")
    store.delete(KEY)
    store.delete(KEY)
    assert not store.exists(KEY)


def test_delete_of_a_folder_name_is_a_no_op(store: Storage) -> None:
    """A name that only has keys beneath it is not a key, so nothing happens."""
    store.write(KEY, b"x")
    store.delete("raw/mbb")
    assert store.list_keys() == [KEY]


def test_list_keys_by_prefix(store: Storage) -> None:
    """Listing returns sorted keys under the prefix only."""
    store.write("raw/mbb/espn/a.json", b"1")
    store.write("raw/mbb/ncaa/b.json", b"2")
    store.write("canonical/mbb/team/c.parquet", b"3")
    assert store.list_keys("raw/mbb") == ["raw/mbb/espn/a.json", "raw/mbb/ncaa/b.json"]
    assert len(store.list_keys()) == 3
    assert store.list_keys("raw/wbb") == []
    # A prefix names a folder, so "raw/mb" must not match "raw/mbb".
    assert store.list_keys("raw/mb") == []


@pytest.mark.parametrize(
    "key", ["", "/abs", "a/../b", "a//b", "./a", "a/.", "a\\b", "../x"]
)
def test_unsafe_keys_are_rejected(store: Storage, key: str) -> None:
    """Keys that could leave the root or alias another key are refused."""
    with pytest.raises(InvalidKeyError):
        store.write(key, b"x")
    with pytest.raises(InvalidKeyError):
        store.read(key)
    with pytest.raises(InvalidKeyError):
        store.exists(key)
    with pytest.raises(InvalidKeyError):
        store.delete(key)


def test_s3_read_reraises_other_errors() -> None:
    """Access errors are not mistaken for a missing key."""
    client = FakeS3Client()
    denied = ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")

    def deny(*, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        raise denied

    client.get_object = deny  # type: ignore[method-assign]
    client.head_object = deny  # type: ignore[method-assign]
    store = S3Storage(client, "bucket")
    with pytest.raises(ClientError):
        store.read("a")
    with pytest.raises(ClientError):
        store.exists("a")
