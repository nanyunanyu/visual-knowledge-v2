"""Read-only model call listing and detail, without loading large bodies in lists."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from ..db import db_session
from ..db.models import ModelCallLog as Call, Site
from ..errors import BusinessError

SUMMARY_FIELDS = (
    "id", "logical_call_id", "attempt_no", "parent_call_id", "provider", "provider_connection_id",
    "provider_connection_name", "model", "endpoint", "action", "stage",
    "site_id", "asset_id", "job_id", "status", "started_at", "finished_at", "duration_ms", "http_status",
    "input_tokens", "cache_read_tokens", "output_tokens", "usage_known", "cost", "currency",
)
DETAIL_FIELDS = ("request_payload", "response_payload", "raw_response", "error_type", "error_detail", "image_metadata",
                 "input_price_per_million", "cache_read_price_per_million", "output_price_per_million")


def _serialize(row: Any) -> dict[str, Any]:
    result = dict(row)
    for field in ("started_at", "finished_at"):
        if result.get(field):
            result[field] = result[field].isoformat()
    for field in ("cost", "input_price_per_million", "cache_read_price_per_million", "output_price_per_million"):
        if result.get(field) is not None:
            result[field] = str(result[field])
    return result


def _summary():
    return select(*(getattr(Call, name) for name in SUMMARY_FIELDS), Site.name.label("site_name")).outerjoin(Site, Site.id == Call.site_id)


def list_calls(*, start: datetime | None = None, end: datetime | None = None, provider: str = "", model: str = "",
               provider_connection_id: str = "",
               stage: str = "", status: str = "", site_id: str = "", q: str = "", limit: int = 20, offset: int = 0,
               order: str = "desc") -> dict[str, Any]:
    if start and end and start >= end:
        raise BusinessError(422, "开始时间必须早于结束时间")
    predicates = []
    if start:
        predicates.append(Call.started_at >= start)
    if end:
        predicates.append(Call.started_at < end)
    for name, value in (("provider", provider), ("provider_connection_id", provider_connection_id),
                        ("model", model), ("stage", stage), ("status", status), ("site_id", site_id)):
        if value:
            predicates.append(getattr(Call, name) == value)
    if q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        predicates.append(Call.search_text.ilike(f"%{escaped}%", escape="\\"))
    sort = (Call.started_at.asc(), Call.id.asc()) if order == "asc" else (Call.started_at.desc(), Call.id.desc())
    with db_session() as db:
        total = db.scalar(select(func.count()).select_from(Call).where(*predicates)) or 0
        rows = db.execute(_summary().where(*predicates).order_by(*sort).limit(limit).offset(offset)).mappings().all()
        logical_ids = {row["logical_call_id"] for row in rows}
        counts = dict(db.execute(select(Call.logical_call_id, func.count()).where(Call.logical_call_id.in_(logical_ids)).group_by(Call.logical_call_id)).all()) if logical_ids else {}
        return {"items": [{**_serialize(row), "attempt_count": counts[row["logical_call_id"]]} for row in rows], "total": total, "limit": limit, "offset": offset}


def get_call(call_id: int) -> dict[str, Any]:
    with db_session() as db:
        row = db.execute(_summary().add_columns(*(getattr(Call, name) for name in DETAIL_FIELDS)).where(Call.id == call_id)).mappings().first()
        if row is None:
            raise BusinessError(404, "模型调用记录不存在")
        attempts = db.execute(_summary().where(Call.logical_call_id == row["logical_call_id"]).order_by(Call.attempt_no, Call.id)).mappings().all()
        return {**_serialize(row), "has_request_body": bool(row["request_payload"]),
                "has_response_body": bool(row["response_payload"] or row["raw_response"]),
                "attempt_count": len(attempts), "attempts": [_serialize(item) for item in attempts]}


def filter_options() -> dict[str, Any]:
    with db_session() as db:
        result: dict[str, Any] = {}
        for field in ("provider", "model", "stage"):
            column = getattr(Call, field)
            result[field + "s"] = list(db.scalars(select(column).distinct().where(column != "").order_by(column)).all())
        latest_connections = db.execute(
            select(Call.provider_connection_id, Call.provider_connection_name)
            .where(Call.provider_connection_id.is_not(None))
            .distinct(Call.provider_connection_id)
            .order_by(Call.provider_connection_id, Call.started_at.desc(), Call.id.desc())
        )
        result["connections"] = sorted(
            ({"id": cid, "name": name or cid} for cid, name in latest_connections),
            key=lambda item: (item["name"].casefold(), item["id"]),
        )
        result["sites"] = [{"id": row[0], "name": row[1] or row[0]} for row in db.execute(select(Call.site_id, Site.name).outerjoin(Site, Site.id == Call.site_id).where(Call.site_id != "").distinct().order_by(Site.name, Call.site_id))]
        return result
