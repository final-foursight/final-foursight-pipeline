"""The storage interface every backend implements.

Jobs read and write files only through `Storage`, so the same job runs against
a local folder on a laptop and an object store in CI. A key is a relative,
slash-separated path such as `raw/mbb/espn/scoreboard/2026/20260301.json`.
"""

from abc import ABC, abstractmethod
from pathlib import PurePosixPath


class InvalidKeyError(ValueError):
    """Raised when a key could escape the storage root or is empty."""


def validate_key(key: str) -> str:
    """Check that a key is a safe relative path.

    Args:
        key: The key to check.

    Returns:
        The key, unchanged, so the call can be used inline.

    Raises:
        InvalidKeyError: If the key is empty, absolute, has a backslash, or
            contains an empty, `.` or `..` part.
    """
    parts = key.split("/")
    # Any empty, "." or ".." part would let a key point outside the root or
    # name the same file two ways.
    if not key or key.startswith("/") or "\\" in key:
        msg = f"invalid storage key: {key!r}"
        raise InvalidKeyError(msg)
    if any(part in {"", ".", ".."} for part in parts):
        msg = f"invalid storage key: {key!r}"
        raise InvalidKeyError(msg)
    return str(PurePosixPath(key))


class Storage(ABC):
    """A flat store of byte blobs addressed by slash-separated keys."""

    @abstractmethod
    def read(self, key: str) -> bytes:
        """Return the bytes stored at a key.

        Args:
            key: Where the data was written.

        Returns:
            The stored bytes.

        Raises:
            FileNotFoundError: If nothing is stored at the key.
            InvalidKeyError: If the key is not a safe relative path.
        """

    @abstractmethod
    def write(self, key: str, data: bytes) -> None:
        """Store bytes at a key, replacing anything already there.

        A reader must see either the old data or the new data, never a
        partial write, so a failed job leaves the last good file in place.

        Args:
            key: Where to store the data.
            data: The bytes to store.

        Raises:
            InvalidKeyError: If the key is not a safe relative path.
        """

    @abstractmethod
    def delete(self, key: str) -> None:
        """Remove a key. Removing a key that is not stored is not an error.

        Args:
            key: The key to remove.

        Raises:
            InvalidKeyError: If the key is not a safe relative path.
        """

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Say whether a key holds data.

        Args:
            key: The key to look for.

        Returns:
            True if data is stored at the key.

        Raises:
            InvalidKeyError: If the key is not a safe relative path.
        """

    @abstractmethod
    def list_keys(self, prefix: str = "") -> list[str]:
        """List stored keys under a prefix.

        Args:
            prefix: A directory-style prefix such as `raw/mbb/espn`. Empty
                means everything.

        Returns:
            Matching keys, sorted. Empty if nothing matches.

        Raises:
            InvalidKeyError: If a non-empty prefix is not a safe relative path.
        """
