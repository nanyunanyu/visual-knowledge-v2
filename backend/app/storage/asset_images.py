"""Numbered, 3,000-image batches for primary asset files."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import advisory_lock
from ..db.models import Asset
from .base import BlobStorage

IMAGES_PER_BATCH = 3_000


def next_image_position(db: Session) -> int:
    """Reserve positions under a lock held until the asset rows commit."""
    advisory_lock(db, "asset-image-position")
    return (db.scalar(select(func.max(Asset.image_position))) or 0) + 1


def image_batch_key(position: int, mime_type: str) -> str:
    batch = (position - 1) // IMAGES_PER_BATCH + 1
    ext = "png" if mime_type == "image/png" else "jpg"
    return f"batch_{batch}/{position:08d}.{ext}"


def write_asset_image(storage: BlobStorage, position: int, mime_type: str, data: bytes) -> str:
    key = image_batch_key(position, mime_type)
    storage.write_bytes(key, data)
    # A failed transaction can leave this position behind with the other suffix.
    other_mime = "image/jpeg" if mime_type == "image/png" else "image/png"
    other_key = image_batch_key(position, other_mime)
    if storage.exists(other_key):
        storage.delete(other_key)
    return key
