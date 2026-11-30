"""Storage backed by an S3-compatible object store such as Cloudflare R2."""

from typing import Any, Protocol

from botocore.exceptions import ClientError

from final_foursight_storage.base import Storage, validate_key

MISSING_CODES: frozenset[str] = frozenset({"404", "NoSuchKey", "NotFound"})


class S3Client(Protocol):
    """The few boto3 client methods this backend uses.

    Tests pass a fake that implements them, so no network or account is needed.
    """

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        """Fetch an object. The result's `Body` has a `read` method."""
        ...

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> object:  # noqa: N803
        """Store an object."""
        ...

    def delete_object(self, *, Bucket: str, Key: str) -> object:  # noqa: N803
        """Remove an object. S3 does not complain if it is already gone."""
        ...

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        """Fetch object metadata, raising `ClientError` if it is missing."""
        ...

    def list_objects_v2(
        self,
        *,
        Bucket: str,  # noqa: N803
        Prefix: str,  # noqa: N803
        ContinuationToken: str | None = None,  # noqa: N803
    ) -> dict[str, Any]:
        """List one page of objects, continuing from a token if given.

        The token must be left out on the first page: R2 and S3 reject an
        empty one.
        """
        ...


def is_missing(error: ClientError) -> bool:
    """Say whether a client error means the object does not exist.

    Args:
        error: The error raised by the client.

    Returns:
        True for a not-found error, False for anything else such as access
        denied.
    """
    return str(error.response.get("Error", {}).get("Code")) in MISSING_CODES


class S3Storage(Storage):
    """Stores each key as an object in a bucket, under an optional prefix.

    Attributes:
        client: The S3 client.
        bucket: Bucket name.
        prefix: Folder-style prefix inside the bucket, without slashes at the
            ends. Empty means the bucket root.
    """

    def __init__(self, client: S3Client, bucket: str, prefix: str = "") -> None:
        """Create a store.

        Args:
            client: An S3 client, usually from `boto3.client("s3")`.
            bucket: Bucket name.
            prefix: Folder-style prefix inside the bucket.
        """
        self.client = client
        self.bucket = bucket
        self.prefix = prefix.strip("/")

    def object_key(self, key: str) -> str:
        """Map a storage key to the object key in the bucket.

        Args:
            key: The storage key.

        Returns:
            The key with the bucket prefix added.

        Raises:
            InvalidKeyError: If the key is not a safe relative path.
        """
        safe = validate_key(key)
        return f"{self.prefix}/{safe}" if self.prefix else safe

    def read(self, key: str) -> bytes:
        """Return the bytes stored at a key.

        Args:
            key: Where the data was written.

        Returns:
            The stored bytes.

        Raises:
            FileNotFoundError: If nothing is stored at the key.
        """
        try:
            response = self.client.get_object(
                Bucket=self.bucket, Key=self.object_key(key)
            )
        except ClientError as error:
            if is_missing(error):
                raise FileNotFoundError(key) from error
            raise
        body: bytes = response["Body"].read()
        return body

    def write(self, key: str, data: bytes) -> None:
        """Store bytes at a key, replacing anything already there.

        A single object upload is atomic: readers see the old or new object.

        Args:
            key: Where to store the data.
            data: The bytes to store.
        """
        self.client.put_object(Bucket=self.bucket, Key=self.object_key(key), Body=data)

    def delete(self, key: str) -> None:
        """Remove a key. Removing a key that is not stored is not an error.

        Args:
            key: The key to remove.
        """
        self.client.delete_object(Bucket=self.bucket, Key=self.object_key(key))

    def exists(self, key: str) -> bool:
        """Say whether a key holds data.

        Args:
            key: The key to look for.

        Returns:
            True if an object is stored at the key.
        """
        try:
            self.client.head_object(Bucket=self.bucket, Key=self.object_key(key))
        except ClientError as error:
            if is_missing(error):
                return False
            raise
        return True

    def list_keys(self, prefix: str = "") -> list[str]:
        """List stored keys under a prefix.

        Args:
            prefix: A directory-style prefix. Empty means everything.

        Returns:
            Matching keys, sorted, without the bucket prefix.
        """
        # The trailing slash stops "raw/mbb" from also matching "raw/mbb2".
        search = self.object_key(prefix) + "/" if prefix else self.prefix
        if search and not search.endswith("/"):
            search += "/"
        strip = len(self.prefix) + 1 if self.prefix else 0
        keys: list[str] = []
        token: str | None = None
        while True:
            # Each page holds at most 1000 keys, so follow the token.
            # The token is left out of the first request, because an empty
            # token is rejected as invalid by R2.
            page = (
                self.client.list_objects_v2(
                    Bucket=self.bucket, Prefix=search, ContinuationToken=token
                )
                if token
                else self.client.list_objects_v2(Bucket=self.bucket, Prefix=search)
            )
            keys.extend(item["Key"][strip:] for item in page.get("Contents", []))
            if not page.get("IsTruncated"):
                return sorted(keys)
            token = page["NextContinuationToken"]
