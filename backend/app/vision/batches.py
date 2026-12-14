"""Submission, history, and execution for bulk vision jobs."""
from __future__ import annotations

from typing import Any, Callable, Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from .. import config, jobs
from ..db import advisory_lock, db_session, utcnow
from ..db.models import AiBatchItem, AiBatchJob, Asset, AssetAnnotation
from ..errors import BusinessError


class AiBatchInput(BaseModel):
    mode: Literal["pipeline", "generate", "audit"] = "pipeline"
    asset_ids: list[str] | None = Field(default=None, max_length=1000)
    site_id: str = ""
    delivery_batch_id: str = ""
    discipline: str = ""
    subfield: str = ""
    ai_stage_state: str = ""
    limit: int = Field(default=500, ge=1, le=2000)


def _batch_payload(row: AiBatchJob) -> dict[str, Any]:
    return {
        "id": row.id,
        "mode": row.mode,
        "status": row.status,
        "site_id": row.site_id,
        "total": row.total,
        "processed": row.processed,
        "succeeded": row.succeeded,
        "unrelated": row.unrelated,
        "uncertain": row.uncertain,
        "audit_passed": row.audit_passed,
        "audit_blocked": row.audit_blocked,
        "failed": row.failed,
        "skipped": row.skipped,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def submit_bulk_ai(payload: AiBatchInput, validate_settings: Callable[[], None]) -> dict[str, Any]:
    validate_settings()
    with db_session() as db:
        advisory_lock(db, "ai-batch-submit")
        stmt = select(Asset.id).join(AssetAnnotation, AssetAnnotation.asset_id == Asset.id).where(
            Asset.quality != "reject",
            AssetAnnotation.active_job_id.is_(None),
        )
        if payload.asset_ids:
            stmt = stmt.where(Asset.id.in_(payload.asset_ids))
        else:
            if payload.site_id:
                stmt = stmt.where(Asset.source_site_id == payload.site_id)
            if payload.delivery_batch_id:
                stmt = stmt.where(Asset.delivery_batch_id == payload.delivery_batch_id)
            if payload.discipline:
                stmt = stmt.where(AssetAnnotation.discipline == payload.discipline)
            if payload.subfield:
                stmt = stmt.where(AssetAnnotation.subfield == payload.subfield)
            if payload.ai_stage_state:
                if payload.ai_stage_state == "failed":
                    stmt = stmt.where(AssetAnnotation.ai_stage_state.in_(("recognition_failed", "generation_failed", "audit_failed")))
                else:
                    stmt = stmt.where(AssetAnnotation.ai_stage_state == payload.ai_stage_state)
            elif payload.mode in {"pipeline", "generate"}:
                stmt = stmt.where(
                    AssetAnnotation.ai_stage_state.in_(("raw_collected", "recognition_pending", "recognition_failed", "generation_failed", "audit_failed")),
                    AssetAnnotation.edited_by_human.is_(False),
                )
            else:
                stmt = stmt.where(AssetAnnotation.knowledge_point != "待生成")

        asset_ids = list(db.scalars(stmt.order_by(Asset.created_at.desc()).limit(payload.limit)).all())
        if not asset_ids:
            raise BusinessError(409, "当前筛选下没有可提交 AI 处理的资产")

        batch_id = str(uuid4())
        db.add(AiBatchJob(id=batch_id, mode=payload.mode, status="running", site_id=payload.site_id or None, total=len(asset_ids)))
        db.flush()
        db.add_all(AiBatchItem(batch_id=batch_id, asset_id=asset_id) for asset_id in asset_ids)
        job_id = jobs.submit(
            db,
            "vision_batch",
            scope=f"ai-batch:{batch_id}",
            site_id=payload.site_id or None,
            total=len(asset_ids),
            payload={"ai_batch_id": batch_id, "asset_ids": asset_ids, "mode": payload.mode},
        )
        return {"ai_batch_id": batch_id, "job_id": job_id, "total": len(asset_ids), "status": "running"}


def cancel_ai_batch(batch_id: str) -> dict[str, Any]:
    with db_session() as db:
        batch = db.get(AiBatchJob, batch_id)
        if not batch:
            raise BusinessError(404, "批量 AI 任务不存在")
        if batch.status in {"queued", "running"}:
            batch.status = "cancelled"
            batch.updated_at = utcnow()
            db.execute(
                update(AiBatchItem)
                .where(AiBatchItem.batch_id == batch_id, AiBatchItem.status == "queued")
                .values(status="cancelled", updated_at=utcnow())
            )
        return {"ok": True, "status": batch.status}


def list_ai_batches(*, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    limit = min(max(limit, 1), 100)
    offset = max(offset, 0)
    with db_session() as db:
        total = db.scalar(select(func.count()).select_from(AiBatchJob)) or 0
        rows = db.scalars(
            select(AiBatchJob).order_by(AiBatchJob.created_at.desc(), AiBatchJob.id.desc()).limit(limit).offset(offset)
        ).all()
        return {"items": [_batch_payload(row) for row in rows], "total": total, "limit": limit, "offset": offset}


def get_ai_batch(batch_id: str, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    limit = min(max(limit, 1), 100)
    offset = max(offset, 0)
    with db_session() as db:
        batch = db.get(AiBatchJob, batch_id)
        if not batch:
            raise BusinessError(404, "批量 AI 任务不存在")
        item_stmt = (
            select(AiBatchItem, Asset)
            .outerjoin(Asset, Asset.id == AiBatchItem.asset_id)
            .where(AiBatchItem.batch_id == batch_id)
        )
        total = db.scalar(select(func.count()).select_from(AiBatchItem).where(AiBatchItem.batch_id == batch_id)) or 0
        rows = db.execute(
            item_stmt.order_by(AiBatchItem.created_at, AiBatchItem.asset_id).limit(limit).offset(offset)
        ).all()
        items = [
            {
                "asset_id": item.asset_id,
                "status": item.status,
                "result_state": item.result_state,
                "detail": item.detail,
                "filename": asset.original_filename if asset else "",
                "image_url": f"/api/v1/assets/{item.asset_id}/image" if asset else "",
                "asset_exists": asset is not None,
                "created_at": item.created_at.isoformat() if item.created_at else None,
                "updated_at": item.updated_at.isoformat() if item.updated_at else None,
            }
            for item, asset in rows
        ]
        return {
            "batch": _batch_payload(batch),
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
        }


def _safe_detail(result: dict[str, Any] | None, exc: Exception | None) -> str:
    if exc is not None:
        raw = str(exc.detail) if isinstance(exc, BusinessError) else f"{type(exc).__name__}: {exc}"
    elif result:
        raw = str(result.get("summary") or result.get("reason") or "")
    else:
        raw = ""
    return config.redact_secrets(raw)[:1000]


def handle_vision_batch(
    job: dict[str, Any],
    process_asset: Callable[..., dict[str, Any]],
    report_progress: Callable[[int], None],
) -> tuple[str, str, dict[str, Any] | None]:
    batch_id = job["payload"]["ai_batch_id"]
    asset_ids = job["payload"]["asset_ids"]
    mode = job["payload"].get("mode", "pipeline")

    for index, asset_id in enumerate(asset_ids, 1):
        with db_session() as db:
            batch = db.get(AiBatchJob, batch_id)
            if not batch or batch.status == "cancelled":
                db.execute(
                    update(AiBatchItem)
                    .where(AiBatchItem.batch_id == batch_id, AiBatchItem.status == "queued")
                    .values(status="cancelled", updated_at=utcnow())
                )
                return "cancelled", "已停止批量 AI 任务", None
            item = db.get(AiBatchItem, (batch_id, asset_id))
            if item:
                item.status = "running"
                item.updated_at = utcnow()

        result: dict[str, Any] | None = None
        error: Exception | None = None
        try:
            result = process_asset(asset_id, mode=mode, job_id=job["id"])
        except Exception as exc:  # Per-image failure should not abort the rest of the batch.
            error = exc

        state = str((result or {}).get("ai_stage_state") or (result or {}).get("audit_status") or "")
        if error:
            status = "failed"
            counter = "failed"
        elif state in {"unrelated", "uncertain"}:
            status = state
            counter = state
        elif state in {"audit_blocked", "blocked"}:
            status = "audit_blocked"
            counter = "audit_blocked"
        elif not result:
            status = "skipped"
            counter = "skipped"
        else:
            status = "succeeded"
            counter = "succeeded"

        with db_session() as db:
            batch = db.get(AiBatchJob, batch_id)
            item = db.get(AiBatchItem, (batch_id, asset_id))
            if item:
                item.status = status
                item.result_state = state
                item.detail = _safe_detail(result, error)
                item.updated_at = utcnow()
            if batch:
                batch.processed += 1
                setattr(batch, counter, getattr(batch, counter) + 1)
                if state in {"audit_passed", "passed"}:
                    batch.audit_passed += 1
                batch.updated_at = utcnow()
        report_progress(index)

    with db_session() as db:
        batch = db.get(AiBatchJob, batch_id)
        if batch and batch.status == "running":
            batch.status = "completed"
            batch.updated_at = utcnow()
    return "completed", "", {"ai_batch_id": batch_id}
