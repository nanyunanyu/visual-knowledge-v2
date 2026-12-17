"""Abstract blob storage protocol for asset images."""
from __future__ import annotations

from typing import Protocol


class BlobStorage(Protocol):
    backend_name: str

    def put_bytes(self, sha256: str, ext: str, data: bytes) -> str:
        """Persist bytes idempotently and return storage_key."""

    def write_bytes(self, storage_key: str, data: bytes) -> None:
        """Publish bytes at an assigned key, replacing any previous copy."""

    def read_bytes(self, storage_key: str) -> bytes:
        """Load image bytes for the given storage_key."""

    def exists(self, storage_key: str) -> bool:
        """Return True if the object exists in storage."""

    def delete(self, storage_key: str) -> None:
        """Delete an object if present."""
