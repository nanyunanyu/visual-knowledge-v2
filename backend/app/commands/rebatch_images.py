"""Move asset references to numbered batches after the new files are published."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import bindparam, select, update

from ..db import db_session
from ..db.models import Asset
from ..storage import get_storage
from ..storage.asset_images import image_batch_key, next_image_position


def rebatch_images() -> dict[str, int]:
    with db_session() as db:
        first_position = next_image_position(db)
        unnumbered = db.scalars(
            select(Asset).where(Asset.image_position.is_(None)).order_by(Asset.created_at, Asset.id)
        ).all()
        for position, asset in enumerate(unnumbered, first_position):
            asset.image_position = position
        db.flush()
        images = db.execute(
            select(Asset.id, Asset.storage_key, Asset.storage_backend, Asset.image_position, Asset.mime_type)
            .where(~Asset.storage_key.startswith("batch_", autoescape=True))
            .order_by(Asset.image_position)
        ).all()

    backends = {backend: get_storage(backend) for backend in {row.storage_backend for row in images}}

    def copy_image(row):
        storage = backends[row.storage_backend]
        new_key = image_batch_key(row.image_position, row.mime_type)
        storage.write_bytes(new_key, storage.read_bytes(row.storage_key))
        return {"asset_id": row.id, "old_key": row.storage_key, "new_key": new_key}

    set_key = (
        update(Asset.__table__)
        .where(Asset.id == bindparam("asset_id"), Asset.storage_key == bindparam("old_key"))
        .values(storage_key=bindparam("new_key"), updated_at=Asset.updated_at)
    )
    migrated = 0
    with ThreadPoolExecutor(max_workers=16) as executor:
        for start in range(0, len(images), 256):
            changes = list(executor.map(copy_image, images[start : start + 256]))
            with db_session() as db:
                migrated += db.connection().execute(set_key, changes).rowcount
    return {"migrated": migrated}
