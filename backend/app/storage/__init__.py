"""Storage factory."""
from __future__ import annotations

import os

from .base import BlobStorage
from .local import LocalBucketStorage
from .s3 import S3BlobStorage


def get_storage(backend: str | None = None) -> BlobStorage:
    kind = (backend or os.getenv("STORAGE_BACKEND", "local")).strip().lower()
    if kind == "s3":
        return S3BlobStorage()
    return LocalBucketStorage()


__all__ = ["BlobStorage", "LocalBucketStorage", "S3BlobStorage", "get_storage"]
