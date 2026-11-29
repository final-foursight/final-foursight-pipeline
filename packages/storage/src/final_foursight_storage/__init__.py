"""One storage interface over a local folder or an object store.

Every package that reads or writes files depends on this one and goes through
`Storage`, so the backend can change without touching job code.
"""

from final_foursight_storage.base import InvalidKeyError, Storage, validate_key
from final_foursight_storage.config import storage_from_env
from final_foursight_storage.local import LocalStorage
from final_foursight_storage.parquet import query_parquet, write_parquet
from final_foursight_storage.s3 import S3Client, S3Storage

__all__ = [
    "InvalidKeyError",
    "LocalStorage",
    "S3Client",
    "S3Storage",
    "Storage",
    "query_parquet",
    "storage_from_env",
    "validate_key",
    "write_parquet",
]
