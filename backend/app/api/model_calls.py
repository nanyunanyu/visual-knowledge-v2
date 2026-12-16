"""Authenticated model call audit queries."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Query

from ..model_calls import queries

router = APIRouter(prefix="/api/v1/model-calls")


@router.get("")
def list_calls(
    start: datetime | None = None, end: datetime | None = None,
    provider: str = "", provider_connection_id: str = "", model: str = "", stage: str = "", site_id: str = "",
    status: Literal["", "started", "succeeded", "failed", "interrupted", "incomplete"] = "",
    q: str = Query("", max_length=2000), limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
    order: Literal["asc", "desc"] = "desc",
):
    return queries.list_calls(start=start.replace(tzinfo=timezone.utc) if start and start.tzinfo is None else start,
                              end=end.replace(tzinfo=timezone.utc) if end and end.tzinfo is None else end,
                              provider=provider, provider_connection_id=provider_connection_id,
                              model=model, stage=stage, status=status, site_id=site_id,
                              q=q, limit=limit, offset=offset, order=order)


@router.get("/filters")
def filter_options():
    return queries.filter_options()


@router.get("/{call_id}")
def get_call(call_id: int):
    return queries.get_call(call_id)
