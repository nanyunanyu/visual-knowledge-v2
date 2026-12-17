"""Projects, delivery batches, and 7-column dataset ZIP import."""
from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import constants
from ..assets import quality as img_quality
from ..db import advisory_lock, db_session, utcnow
from ..db.models import Asset, AssetAnnotation, AssetEvent, AssetHash, DeliveryBatch, Project
from ..errors import BusinessError
from ..storage import get_storage
from ..storage.asset_images import next_image_position, write_asset_image

UNGROUPED_ID = "ungrouped"


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class DeliveryBatchCreateInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    project_id: str = Field(default=UNGROUPED_ID, min_length=1, max_length=80)
    description: str = Field(default="", max_length=1000)
    asset_ids: list[str] = Field(default_factory=list, max_length=5000)


def list_projects() -> list[dict[str, Any]]:
    with db_session() as db:
        rows = db.execute(
            select(Project, func.count(DeliveryBatch.id))
            .outerjoin(DeliveryBatch, DeliveryBatch.project_id == Project.id)
            .group_by(Project.id)
            .order_by((Project.id != UNGROUPED_ID), func.lower(Project.name))
        ).all()
        return [{"id": p.id, "name": p.name, "batch_count": cnt} for p, cnt in rows]


def create_project(payload: ProjectInput) -> dict[str, Any]:
    name = payload.name.strip()
    with db_session() as db:
        exists = db.scalar(select(Project.id).where(func.lower(Project.name) == name.lower()))
        if exists:
            raise BusinessError(409, "项目名称已存在")
        p = Project(id=str(uuid4()), name=name)
        db.add(p)
        db.flush()
        return {"id": p.id, "name": p.name, "batch_count": 0}


def list_delivery_batches(
    *,
    archived: bool = False,
    project_id: str = "",
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    limit = min(max(limit, 1), 500)
    offset = max(offset, 0)
    with db_session() as db:
        stmt = select(DeliveryBatch, Project.name).join(Project, Project.id == DeliveryBatch.project_id)
        if archived:
            stmt = stmt.where(DeliveryBatch.archived_at.is_not(None))
        else:
            stmt = stmt.where(DeliveryBatch.archived_at.is_(None))
        if project_id:
            stmt = stmt.where(DeliveryBatch.project_id == project_id)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        batches = db.execute(stmt.order_by(DeliveryBatch.created_at.desc()).limit(limit).offset(offset)).all()
        ids = [b.id for b, _ in batches]
        counts_map: dict[str, dict[str, int]] = {}
        if ids:
            for bid, rev_status, aud_status, qual, cnt in db.execute(
                select(
                    Asset.delivery_batch_id,
                    AssetAnnotation.review_status,
                    AssetAnnotation.audit_status,
                    Asset.quality,
                    func.count(),
                )
                .join(AssetAnnotation, AssetAnnotation.asset_id == Asset.id)
                .where(Asset.delivery_batch_id.in_(ids))
                .group_by(
                    Asset.delivery_batch_id,
                    AssetAnnotation.review_status,
                    AssetAnnotation.audit_status,
                    Asset.quality,
                )
            ).all():
                bucket = counts_map.setdefault(
                    bid,
                    {"total": 0, "approved": 0, "pending": 0, "rejected": 0, "audit_passed": 0, "exportable": 0},
                )
                bucket["total"] += cnt
                bucket[rev_status] = bucket.get(rev_status, 0) + cnt
                if aud_status == "passed":
                    bucket["audit_passed"] += cnt
                if aud_status == "passed" and qual == "pass":
                    bucket["exportable"] += cnt
        items = [
            {
                "id": b.id,
                "project_id": b.project_id,
                "project_name": pname,
                "name": b.name,
                "kind": b.kind,
                "description": b.description,
                "archived_at": b.archived_at.isoformat() if b.archived_at else None,
                "created_at": b.created_at.isoformat(),
                **counts_map.get(
                    b.id,
                    {"total": 0, "approved": 0, "pending": 0, "rejected": 0, "audit_passed": 0, "exportable": 0},
                ),
            }
            for b, pname in batches
        ]
        return {"items": items, "total": total}


def create_delivery_batch(payload: DeliveryBatchCreateInput) -> dict[str, Any]:
    with db_session() as db:
        proj = db.get(Project, payload.project_id)
        if not proj:
            raise BusinessError(422, "项目不存在")
        bid = str(uuid4())
        b = DeliveryBatch(id=bid, project_id=proj.id, name=payload.name.strip(), kind="delivery", description=payload.description.strip())
        db.add(b)
        db.flush()
        if payload.asset_ids:
            for a in db.scalars(select(Asset).where(Asset.id.in_(payload.asset_ids))).all():
                a.delivery_batch_id = bid
                a.updated_at = utcnow()
        return {"id": bid, "name": b.name, "project_id": proj.id}


def archive_delivery_batch(batch_id: str, *, archive: bool = True) -> dict[str, Any]:
    with db_session() as db:
        b = db.get(DeliveryBatch, batch_id)
        if not b:
            raise BusinessError(404, "交付批次不存在")
        b.archived_at = utcnow() if archive else None
        b.updated_at = utcnow()
        return {"ok": True, "archived": archive}


async def import_dataset_zip(file) -> dict[str, Any]:
    filename = file.filename or "dataset.zip"
    if not filename.lower().endswith(".zip"):
        raise BusinessError(400, "请选择 ZIP 压缩包")
    raw = await file.read(constants.MAX_ARCHIVE_BYTES + 1)
    if len(raw) > constants.MAX_ARCHIVE_BYTES:
        raise BusinessError(413, "ZIP 超过 100 MB 上限")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise BusinessError(400, "ZIP 文件损坏") from exc

    names: dict[str, zipfile.ZipInfo] = {}
    for info in zf.infolist():
        if info.is_dir():
            continue
        base = PurePosixPath(info.filename.replace("\\", "/")).name
        if base in names:
            raise BusinessError(400, f"ZIP 中存在重名文件：{base}")
        names[base] = info
    csv_items = [info for info in names.values() if info.filename.lower().endswith(".csv")]
    if len(csv_items) != 1:
        raise BusinessError(400, "ZIP 必须且仅包含一份 CSV")

    decoded = zf.read(csv_items[0]).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(decoded))
    if reader.fieldnames != constants.CSV_FIELDS:
        raise BusinessError(400, f"CSV 列必须严格为：{', '.join(constants.CSV_FIELDS)}")
    rows = list(reader)
    if not rows or len(rows) > 5000:
        raise BusinessError(400, "CSV 行数需在 1–5000 之间")

    storage = get_storage()
    parsed = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(rows, 2):
        if not all((row.get(k) or "").strip() for k in constants.CSV_FIELDS):
            raise BusinessError(400, f"CSV 第 {idx} 行存在空字段")
        rid = row["id"].strip()
        if rid in seen_ids:
            raise BusinessError(400, f"CSV id 重复：{rid}")
        seen_ids.add(rid)
        fname = PurePosixPath(row["file"].strip().replace("\\", "/")).name
        info = names.get(fname)
        if not info:
            raise BusinessError(400, f"ZIP 中找不到图片：{fname}")
        blob = zf.read(info)
        chk = img_quality.inspect_image(blob)
        parsed.append((row, fname, blob, chk))

    with db_session() as db:
        advisory_lock(db, "dataset-zip-import")
        existing = set(db.scalars(select(Asset.id).where(Asset.id.in_(seen_ids))).all())
        if existing:
            raise BusinessError(409, "以下 ID 已存在：" + ", ".join(sorted(existing)[:10]))
        bid = str(uuid4())
        b = DeliveryBatch(id=bid, project_id=UNGROUPED_ID, name=Path(filename).stem, kind="imported")
        db.add(b)
        db.flush()
        first_position = next_image_position(db)
        for position, (row, fname, blob, chk) in enumerate(parsed, first_position):
            rid = row["id"].strip()
            mime = chk.mime_type or "image/jpeg"
            skey = write_asset_image(storage, position, mime, blob)
            dup = db.get(AssetHash, chk.sha256)
            qual = "review" if dup and chk.quality == "pass" else chk.quality
            qnote = "工作区内存在完全相同图片，请确认是否重复" if dup and chk.quality == "pass" else chk.note
            asset = Asset(
                id=rid,
                storage_backend=storage.backend_name,
                storage_key=skey,
                image_position=position,
                original_filename=fname,
                mime_type=mime,
                sha256=chk.sha256,
                pixel_sha256=chk.pixel_sha256,
                width=chk.width,
                height=chk.height,
                byte_size=len(blob),
                quality=qual,
                quality_note=qnote,
                delivery_batch_id=bid,
                source_name=f"导入包 {filename}",
            )
            db.add(asset)
            db.flush()
            if not dup:
                db.add(AssetHash(sha256=chk.sha256, pixel_sha256=chk.pixel_sha256, first_asset_id=rid))
            db.add(
                AssetAnnotation(
                    asset_id=rid,
                    discipline=row["discipline"].strip(),
                    subfield=row["subfield"].strip(),
                    image_type=row["image_type"].strip(),
                    knowledge_point=row["knowledge_point"].strip(),
                    description=row["description"].strip(),
                    ai_stage_state="not_applicable",
                )
            )
            db.add(AssetEvent(asset_id=rid, action="imported", detail=f"来自导入包 {filename}"))
    return {"id": bid, "name": Path(filename).stem, "records": len(parsed)}
