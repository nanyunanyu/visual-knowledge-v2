"""Disk-backed streaming 7-column CSV + image ZIP export for delivery batches."""
from __future__ import annotations

import csv
import io
import tempfile
import zipfile
from typing import Iterator

from sqlalchemy import select

from .. import constants
from ..db import db_session
from ..db.models import Asset, AssetAnnotation, DeliveryBatch
from ..errors import BusinessError
from ..storage import get_storage


def export_delivery_zip_stream(batch_id: str) -> Iterator[bytes]:
    storage = get_storage()
    with db_session() as db:
        batch = db.get(DeliveryBatch, batch_id)
        if not batch:
            raise BusinessError(404, "交付批次不存在")
        rows = db.execute(
            select(Asset, AssetAnnotation)
            .join(AssetAnnotation, AssetAnnotation.asset_id == Asset.id)
            .where(
                Asset.delivery_batch_id == batch_id,
                Asset.quality == "pass",
                AssetAnnotation.review_status == "approved",
            )
            .order_by(Asset.id)
        ).all()
        if not rows:
            raise BusinessError(409, "该交付批次暂无已通过质检和人工审核的记录")
        items = [
            {
                "id": a.id,
                "file": a.original_filename,
                "storage_key": a.storage_key,
                "discipline": ann.discipline,
                "subfield": ann.subfield,
                "image_type": ann.image_type or "专业图像",
                "knowledge_point": ann.knowledge_point,
                "description": ann.description,
            }
            for a, ann in rows
        ]

    spool = tempfile.SpooledTemporaryFile(max_size=32 * constants.MIB)
    seen_files: set[str] = set()
    try:
        with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED) as zf:
            csv_buf = io.StringIO(newline="")
            writer = csv.DictWriter(csv_buf, fieldnames=constants.CSV_FIELDS, lineterminator="\n")
            writer.writeheader()
            for row in items:
                arc_name = row["file"]
                if arc_name.casefold() in seen_files:
                    arc_name = f"{row['id'][:8]}_{arc_name}"
                seen_files.add(arc_name.casefold())
                try:
                    blob = storage.read_bytes(row["storage_key"])
                except FileNotFoundError as exc:
                    raise BusinessError(409, f"导出失败，图片文件缺失：{row['file']}") from exc
                zf.writestr(arc_name, blob)
                writer.writerow(
                    {
                        "id": row["id"],
                        "file": arc_name,
                        "discipline": row["discipline"],
                        "subfield": row["subfield"],
                        "image_type": row["image_type"],
                        "knowledge_point": row["knowledge_point"],
                        "description": row["description"],
                    }
                )
            zf.writestr("knowledge_points.csv", csv_buf.getvalue().encode("utf-8"))
        spool.seek(0)
        while chunk := spool.read(65536):
            yield chunk
    finally:
        spool.close()
