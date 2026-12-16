"""Asset querying, adjacent review navigation, manual editing, and human review approval."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from .. import constants
from ..db import advisory_lock, db_session, utcnow
from ..db.models import Asset, AssetAnnotation, AssetEvent, AssetSourceContext, DeliveryBatch
from ..errors import BusinessError
from ..image_issues import normalize_image_issue
from ..source_context import context_payload
from ..storage import get_storage
from ..vision import service as vision_svc


class AssetFilters(BaseModel):
    site_id: str = ""
    delivery_batch_id: str = ""
    discipline: str = ""
    subfield: str = ""
    quality: str = ""
    review_status: str = ""
    ai_stage_state: str = ""
    audit_status: str = ""
    q: str = ""


class AssetEditInput(BaseModel):
    discipline: str = Field(min_length=1, max_length=100)
    subfield: str = Field(min_length=1, max_length=100)
    image_type: str = Field(min_length=1, max_length=100)
    knowledge_point: str = Field(min_length=1, max_length=300)
    description: str = Field(min_length=10, max_length=10000)


class AssetMetadataInput(BaseModel):
    source_url: str | None = Field(default=None, max_length=2000)
    source_name: str | None = Field(default=None, max_length=300)
    license: str | None = Field(default=None, max_length=500)
    attribution: str | None = Field(default=None, max_length=1000)
    license_verified: bool | None = None
    quality: Literal["pass", "review", "reject"] | None = None
    quality_note: str | None = Field(default=None, max_length=500)


class AssetReviewInput(BaseModel):
    review_status: Literal["approved", "rejected", "pending"]
    reviewer: str = Field(default="", max_length=120)
    review_note: str = Field(default="", max_length=2000)
    source_url: str = Field(default="", max_length=2000)
    source_name: str = Field(default="", max_length=300)
    license: str = Field(default="", max_length=500)
    attribution: str = Field(default="", max_length=1000)
    license_verified: bool = False
    quality_override_confirmed: bool = False


class AssignDeliveryInput(BaseModel):
    delivery_batch_id: str | None = None
    asset_ids: list[str] = Field(min_length=1, max_length=2000)


def _apply_filters(stmt, f: AssetFilters):
    if f.site_id:
        stmt = stmt.where(Asset.source_site_id == f.site_id)
    if f.delivery_batch_id:
        stmt = stmt.where(Asset.delivery_batch_id == f.delivery_batch_id)
    if f.quality:
        stmt = stmt.where(Asset.quality == f.quality)
    if f.discipline:
        stmt = stmt.where(AssetAnnotation.discipline == f.discipline)
    if f.subfield:
        stmt = stmt.where(AssetAnnotation.subfield == f.subfield)
    if f.review_status:
        stmt = stmt.where(AssetAnnotation.review_status == f.review_status)
    if f.ai_stage_state:
        if f.ai_stage_state == "failed":
            stmt = stmt.where(AssetAnnotation.ai_stage_state.in_(("recognition_failed", "generation_failed", "audit_failed")))
        else:
            stmt = stmt.where(AssetAnnotation.ai_stage_state == f.ai_stage_state)
    if f.audit_status:
        stmt = stmt.where(AssetAnnotation.audit_status == f.audit_status)
    if f.q.strip():
        pat = f"%{f.q.strip()}%"
        stmt = stmt.where(
            or_(
                Asset.id.ilike(pat),
                Asset.original_filename.ilike(pat),
                Asset.source_name.ilike(pat),
                AssetAnnotation.knowledge_point.ilike(pat),
                AssetAnnotation.description.ilike(pat),
            )
        )
    return stmt


def _serialize_row(asset: Asset, ann: AssetAnnotation, source_context: AssetSourceContext | None = None) -> dict[str, Any]:
    return {
        "id": asset.id,
        "original_filename": asset.original_filename,
        "mime_type": asset.mime_type,
        "width": asset.width,
        "height": asset.height,
        "byte_size": asset.byte_size,
        "quality": asset.quality,
        "quality_note": asset.quality_note,
        "source_site_id": asset.source_site_id,
        "source_scope_id": asset.source_scope_id,
        "source_run_id": asset.source_run_id,
        "delivery_batch_id": asset.delivery_batch_id,
        "source_url": asset.source_url,
        "page_url": asset.page_url,
        "source_name": asset.source_name,
        "license": asset.license,
        "attribution": asset.attribution,
        "license_verified": asset.license_verified,
        "raw_title": asset.raw_title,
        "raw_description": asset.raw_description,
        "source_context": context_payload(source_context, asset),
        "discipline": ann.discipline,
        "subfield": ann.subfield,
        "image_type": ann.image_type,
        "knowledge_point": ann.knowledge_point,
        "description": ann.description,
        "image_issue": normalize_image_issue(ann.image_issue),
        "review_status": ann.review_status,
        "reviewer": ann.reviewer,
        "review_note": ann.review_note,
        "ai_stage_state": ann.ai_stage_state,
        "ai_reason": ann.ai_reason,
        "ai_error": ann.ai_error,
        "suggestion": ann.suggestion_json,
        "audit_target": ann.audit_target,
        "audit_status": ann.audit_status,
        "audit_summary": ann.audit_summary,
        "audit_issues": ann.audit_issues_json,
        "audit_fix_instruction": ann.audit_fix_instruction,
        "audit_model": ann.audit_model,
        "audit_attempts": ann.audit_attempts,
        "audited_at": ann.audited_at.isoformat() if ann.audited_at else None,
        "active_job_id": ann.active_job_id,
        "created_at": asset.created_at.isoformat(),
        "updated_at": ann.updated_at.isoformat(),
    }


def list_assets(filters: AssetFilters, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    limit = min(max(limit, 1), 200)
    offset = max(offset, 0)
    base = select(Asset, AssetAnnotation).join(AssetAnnotation, AssetAnnotation.asset_id == Asset.id)
    filtered = _apply_filters(base, filters)
    with db_session() as db:
        total = db.scalar(select(func.count()).select_from(filtered.subquery())) or 0
        rows = db.execute(filtered.order_by(Asset.created_at.desc(), Asset.id).limit(limit).offset(offset)).all()
        contexts = {}
        if rows:
            contexts = {
                context.asset_id: context
                for context in db.scalars(
                    select(AssetSourceContext).where(AssetSourceContext.asset_id.in_([a.id for a, _ in rows]))
                ).all()
            }
        items = [_serialize_row(a, ann, contexts.get(a.id)) for a, ann in rows]
    return {"items": items, "total": total}


def get_asset_detail(asset_id: str) -> dict[str, Any]:
    with db_session() as db:
        asset = db.get(Asset, asset_id)
        ann = db.get(AssetAnnotation, asset_id)
        if not asset or not ann:
            raise BusinessError(404, "资产不存在")
        events = db.scalars(select(AssetEvent).where(AssetEvent.asset_id == asset_id).order_by(AssetEvent.id.desc()).limit(30)).all()
        source_context = db.get(AssetSourceContext, asset_id)
        data = _serialize_row(asset, ann, source_context)
        data["capture"] = asset.capture or {}
        data["events"] = [{"action": e.action, "detail": e.detail, "created_at": e.created_at.isoformat()} for e in events]
        return data


def adjacent_asset(asset_id: str, filters: AssetFilters) -> dict[str, Any]:
    base = select(Asset.id, Asset.created_at).join(AssetAnnotation, AssetAnnotation.asset_id == Asset.id)
    filtered = _apply_filters(base, filters)
    with db_session() as db:
        cur = db.get(Asset, asset_id)
        if not cur:
            raise BusinessError(404, "资产不存在")
        prev_row = db.execute(
            filtered.where((Asset.created_at > cur.created_at) | ((Asset.created_at == cur.created_at) & (Asset.id < cur.id)))
            .order_by(Asset.created_at.asc(), Asset.id.desc())
            .limit(1)
        ).first()
        next_row = db.execute(
            filtered.where((Asset.created_at < cur.created_at) | ((Asset.created_at == cur.created_at) & (Asset.id > cur.id)))
            .order_by(Asset.created_at.desc(), Asset.id.asc())
            .limit(1)
        ).first()
        total = db.scalar(select(func.count()).select_from(filtered.subquery())) or 0
        before_cnt = (
            db.scalar(
                select(func.count()).select_from(
                    filtered.where((Asset.created_at > cur.created_at) | ((Asset.created_at == cur.created_at) & (Asset.id < cur.id))).subquery()
                )
            )
            or 0
        )
        included = db.execute(filtered.where(Asset.id == asset_id).limit(1)).first() is not None
        return {
            "prev_id": prev_row[0] if prev_row else None,
            "next_id": next_row[0] if next_row else None,
            "index": (before_cnt + 1) if included else None,
            "total": total,
        }


def get_svg_original(asset_id: str) -> bytes:
    with db_session() as db:
        asset = db.get(Asset, asset_id)
        key = (asset.capture or {}).get("original_storage_key") if asset else None
        backend = asset.storage_backend if asset else None
        if not key or not key.endswith(".svg"):
            raise BusinessError(404, "未保存 SVG 原件")
    try:
        return get_storage(backend).read_bytes(key)
    except FileNotFoundError as exc:
        raise BusinessError(404, "SVG 原件缺失") from exc


def get_asset_image_bytes(asset_id: str) -> tuple[bytes, str, str]:
    with db_session() as db:
        asset = db.get(Asset, asset_id)
        if not asset:
            raise BusinessError(404, "资产不存在")
        key, mime, fname = asset.storage_key, asset.mime_type, asset.original_filename
    try:
        data = get_storage().read_bytes(key)
    except FileNotFoundError as exc:
        raise BusinessError(404, "图片存储文件缺失") from exc
    return data, mime, fname


def edit_annotation(asset_id: str, payload: AssetEditInput) -> dict[str, Any]:
    c_hash = vision_svc.annotation_hash(
        payload.discipline, payload.subfield, payload.image_type, payload.knowledge_point, payload.description
    )
    with db_session() as db:
        advisory_lock(db, f"asset:{asset_id}")
        ann = db.get(AssetAnnotation, asset_id)
        if not ann:
            raise BusinessError(404, "资产不存在")
        ann.discipline = payload.discipline.strip()
        ann.subfield = payload.subfield.strip()
        ann.image_type = payload.image_type.strip()
        ann.knowledge_point = payload.knowledge_point.strip()
        ann.description = payload.description.strip()
        ann.edited_by_human = True
        if ann.audited_content_hash == c_hash and ann.audit_status in {"passed", "blocked"}:
            ann.audit_target = "record"
        else:
            ann.audit_status = "pending"
            ann.audit_target = "record"
            ann.audit_summary = ""
            ann.audit_issues_json = []
            ann.audit_fix_instruction = ""
            ann.audited_content_hash = ""
        ann.updated_at = utcnow()
        db.add(AssetEvent(asset_id=asset_id, action="edited", detail="人工修改图文标注"))
    return get_asset_detail(asset_id)


def _apply_provenance(
    asset: Asset,
    *,
    source_url: str | None = None,
    source_name: str | None = None,
    license_val: str | None = None,
    attribution: str | None = None,
    license_verified: bool | None = None,
    only_nonempty_sources: bool = False,
) -> None:
    if source_url is not None and (not only_nonempty_sources or source_url.strip()):
        asset.source_url = source_url.strip()[:2000]
    if source_name is not None and (not only_nonempty_sources or source_name.strip()):
        asset.source_name = source_name.strip()[:300]
    if license_val is not None:
        asset.license = license_val.strip()[:500]
    if attribution is not None:
        asset.attribution = attribution.strip()[:1000]
    if license_verified is not None:
        asset.license_verified = license_verified


def update_asset_metadata(asset_id: str, payload: AssetMetadataInput) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, f"asset:{asset_id}")
        asset = db.get(Asset, asset_id)
        ann = db.get(AssetAnnotation, asset_id)
        if not asset or not ann:
            raise BusinessError(404, "资产不存在")
        _apply_provenance(
            asset,
            source_url=payload.source_url,
            source_name=payload.source_name,
            license_val=payload.license,
            attribution=payload.attribution,
            license_verified=payload.license_verified,
        )
        details: list[str] = ["更新来源元数据"]
        if payload.quality is not None and payload.quality != asset.quality:
            if payload.quality == "pass" and payload.quality_note is None:
                asset.quality_note = (asset.quality_note + "；经人工确认可用").lstrip("；")
            elif payload.quality == "reject" and payload.quality_note is None:
                asset.quality_note = (asset.quality_note + "；人工标记不可用").lstrip("；")
            asset.quality = payload.quality
            details.append(f"质量状态设为 {payload.quality}")
        if payload.quality_note is not None:
            asset.quality_note = payload.quality_note.strip()[:500]
        asset.updated_at = utcnow()
        db.add(AssetEvent(asset_id=asset_id, action="metadata_updated", detail="；".join(details)))
    return get_asset_detail(asset_id)


def review_asset(asset_id: str, payload: AssetReviewInput, *, default_reviewer: str = "") -> dict[str, Any]:
    if payload.review_status == "approved" and not (payload.source_name.strip() or payload.source_url.strip()):
        raise BusinessError(422, "通过审核前请填写来源名称或来源 URL")
    with db_session() as db:
        advisory_lock(db, f"asset:{asset_id}")
        asset = db.get(Asset, asset_id)
        ann = db.get(AssetAnnotation, asset_id)
        if not asset or not ann:
            raise BusinessError(404, "资产不存在")
        if payload.review_status == "approved" and asset.quality == "reject":
            raise BusinessError(422, "损坏的图片不能通过审核")
        if payload.review_status == "approved" and asset.quality != "pass" and not payload.quality_override_confirmed:
            raise BusinessError(422, "图片质量需人工确认；请勾选人工覆盖确认后再通过")

        _apply_provenance(
            asset,
            source_url=payload.source_url,
            source_name=payload.source_name,
            license_val=payload.license,
            attribution=payload.attribution,
            license_verified=payload.license_verified,
            only_nonempty_sources=True,
        )
        if payload.review_status == "approved" and asset.quality != "pass" and payload.quality_override_confirmed:
            asset.quality = "pass"
            asset.quality_note = (asset.quality_note + "；经人工确认可用").lstrip("；")
        asset.updated_at = utcnow()

        ann.review_status = payload.review_status
        ann.reviewer = payload.reviewer.strip() or default_reviewer
        ann.review_note = payload.review_note.strip()
        ann.reviewed_by_human = True
        ann.updated_at = utcnow()
        db.add(AssetEvent(asset_id=asset_id, action="reviewed", detail=f"{payload.review_status}: {ann.review_note}"))
    return get_asset_detail(asset_id)


def assign_delivery_batch(payload: AssignDeliveryInput) -> dict[str, Any]:
    with db_session() as db:
        if payload.delivery_batch_id:
            batch = db.get(DeliveryBatch, payload.delivery_batch_id)
            if not batch:
                raise BusinessError(404, "交付批次不存在")
        assets = db.scalars(select(Asset).where(Asset.id.in_(payload.asset_ids))).all()
        for a in assets:
            a.delivery_batch_id = payload.delivery_batch_id
            a.updated_at = utcnow()
        return {"updated": len(assets), "delivery_batch_id": payload.delivery_batch_id}
