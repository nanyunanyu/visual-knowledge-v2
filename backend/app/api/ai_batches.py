"""Bulk AI task history and detail routes."""
from __future__ import annotations

from fastapi import APIRouter, Query

from ..vision import batches as batches_svc

router = APIRouter(prefix="/api/v1")


@router.get("/assets/ai/jobs")
def list_ai_jobs(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    return batches_svc.list_ai_batches(limit=limit, offset=offset)


@router.get("/assets/ai/jobs/{ai_batch_id}")
def get_ai_job(
    ai_batch_id: str,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    return batches_svc.get_ai_batch(ai_batch_id, limit=limit, offset=offset)


@router.post("/assets/ai/jobs/{ai_batch_id}/cancel")
def cancel_ai_job(ai_batch_id: str):
    return batches_svc.cancel_ai_batch(ai_batch_id)
