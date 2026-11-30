"""Storage backed by a folder on the local disk."""

import os
import tempfile
from pathlib import Path

from final_foursight_storage.base import Storage, validate_key


class LocalStorage(Storage):
    """Stores each key as a file under a root folder.

    Attributes:
        root: The folder all keys live under.
    """

    def __init__(self, root: Path) -> None:
        """Create a store.

        Args:
            root: The folder to store files in. It is created on first write.
        """
        self.root = root

    def path_for(self, key: str) -> Path:
        """Map a key to its file path under the root.

        Args:
            key: The key to map.

        Returns:
            The file path for the key.

        Raises:
            InvalidKeyError: If the key is not a safe relative path.
        """
        return self.root / validate_key(key)

    def read(self, key: str) -> bytes:
        """Return the bytes stored at a key.

        Args:
            key: Where the data was written.

        Returns:
            The stored bytes.

        Raises:
            FileNotFoundError: If nothing is stored at the key.
        """
        return self.path_for(key).read_bytes()

    def write(self, key: str, data: bytes) -> None:
        """Store bytes at a key, replacing anything already there.

        The data goes to a temporary file in the same folder first and is then
        renamed over the target, which is atomic on one filesystem.

        Args:
            key: Where to store the data.
            data: The bytes to store.
        """
        path = self.path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            Path(temp_name).replace(path)
        except BaseException:
            # Never leave a half-written temporary file behind.
            Path(temp_name).unlink(missing_ok=True)
            raise

    def delete(self, key: str) -> None:
        """Remove a key. Removing a key that is not stored is not an error.

        Args:
            key: The key to remove.
        """
        path = self.path_for(key)
        # A folder is not a stored key, even when keys exist beneath it, so it
        # counts as absent. Unlinking one would raise an operating-system error.
        if not path.is_dir():
            path.unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        """Say whether a key holds data.

        Args:
            key: The key to look for.

        Returns:
            True if a file is stored at the key.
        """
        return self.path_for(key).is_file()

    def list_keys(self, prefix: str = "") -> list[str]:
        """List stored keys under a prefix.

        Args:
            prefix: A directory-style prefix. Empty means everything.

        Returns:
            Matching keys, sorted.
        """
        base = self.path_for(prefix) if prefix else self.root
        if not base.is_dir():
            return []
        # Keys are POSIX-style whatever the operating system, and temporary
        # files from an in-flight write are not real keys.
        return sorted(
            path.relative_to(self.root).as_posix()
            for path in base.rglob("*")
            if path.is_file() and path.suffix != ".tmp"
        )
