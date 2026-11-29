"""Choose a storage backend from the environment.

Jobs never hard-code where data lives. They call `storage_from_env`, so the same
command runs locally, in GitHub Actions, or on another cloud by changing one
environment variable.
"""

import os
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

from final_foursight_storage.base import Storage
from final_foursight_storage.local import LocalStorage
from final_foursight_storage.s3 import S3Storage

ENDPOINT_VARIABLE = "FOURSIGHT_S3_ENDPOINT_URL"
STORAGE_URL_VARIABLE = "FOURSIGHT_STORAGE_URL"
DEFAULT_STORAGE_URL = "file://./data"


def storage_from_env(env: Mapping[str, str] | None = None) -> Storage:
    """Build the storage backend named by `FOURSIGHT_STORAGE_URL`.

    Supported values are `file:///absolute/path`, `file://./relative/path`, a
    plain folder path, or `s3://bucket/optional/prefix`. For S3 the standard
    `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` variables hold the
    credentials, and `FOURSIGHT_S3_ENDPOINT_URL` points at a non-AWS service
    such as Cloudflare R2 (`https://<account>.r2.cloudflarestorage.com`).
    `AWS_REGION` defaults to `auto`, which R2 expects.

    Args:
        env: Environment to read. Defaults to the real process environment.

    Returns:
        The configured storage backend.

    Raises:
        ValueError: If the URL uses a scheme with no backend.
    """
    source = os.environ if env is None else env
    # An unset GitHub secret arrives as an empty string, which must mean
    # "use the default", not "use the current folder".
    url = source.get(STORAGE_URL_VARIABLE) or DEFAULT_STORAGE_URL
    parsed = urlparse(url)
    if parsed.scheme in {"", "file"}:
        # "file://./data" parses with "." as the host, so rejoin host and path.
        path = f"{parsed.netloc}{parsed.path}" if parsed.scheme else url
        return LocalStorage(Path(path))
    if parsed.scheme == "s3":
        return s3_from_url(parsed.netloc, parsed.path, source)
    msg = f"no storage backend for scheme {parsed.scheme!r} in {url!r}"
    raise ValueError(msg)


def s3_from_url(bucket: str, path: str, env: Mapping[str, str]) -> S3Storage:
    """Build an S3 backend, creating the boto3 client.

    Args:
        bucket: Bucket name from the URL.
        path: Prefix path from the URL.
        env: Environment holding the endpoint and region.

    Returns:
        The configured backend.

    Raises:
        ValueError: If the URL has no bucket.
    """
    if not bucket:
        msg = "an s3:// storage URL needs a bucket name"
        raise ValueError(msg)
    # Imported here so local-only runs never load boto3.
    import boto3

    client = boto3.client(
        "s3",
        endpoint_url=env.get(ENDPOINT_VARIABLE),
        region_name=env.get("AWS_REGION", "auto"),
    )
    return S3Storage(client, bucket, path)
