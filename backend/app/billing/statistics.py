"""Read-only usage aggregation with one UTC cutoff and Beijing calendar boundaries."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, true
from sqlalchemy.orm import Session

from ..db import utcnow
from ..db.models import ModelUsage

_billing_zone = ZoneInfo("Asia/Shanghai")


def budget_periods(now: datetime | None = None) -> tuple[datetime, datetime, str, str]:
    local_now = (now or utcnow()).astimezone(_billing_zone)
    local_day = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    local_month = local_day.replace(day=1)
    return (
        local_day.astimezone(timezone.utc),
        local_month.astimezone(timezone.utc),
        local_day.strftime("%Y-%m-%d"),
        local_month.strftime("%Y-%m"),
    )


def summarize_usage(db: Session, *, as_of: datetime) -> dict[str, Any]:
    day_start, month_start, _, _ = budget_periods(as_of)
    predicates = {"today": ModelUsage.created_at >= day_start, "month": ModelUsage.created_at >= month_start, "total": true()}
    columns = [ModelUsage.currency]
    for period, predicate in predicates.items():
        columns.extend([
            func.count(ModelUsage.id).filter(predicate).label(f"{period}_calls"),
            func.coalesce(func.sum(ModelUsage.input_tokens + ModelUsage.output_tokens).filter(predicate & ModelUsage.usage_known.is_(True)), 0).label(f"{period}_tokens"),
            func.count(ModelUsage.id).filter(predicate & ModelUsage.usage_known.is_(False)).label(f"{period}_unknown_usage_calls"),
            func.count(ModelUsage.id).filter(predicate & ModelUsage.cost.is_(None)).label(f"{period}_unknown_cost_calls"),
            func.sum(ModelUsage.cost).filter(predicate & ModelUsage.cost.is_not(None)).label(f"{period}_cost"),
        ])
    rows = db.execute(select(*columns).where(ModelUsage.created_at < as_of).group_by(ModelUsage.currency)).mappings().all()
    result: dict[str, Any] = {"as_of": as_of.isoformat(), "timezone": "Asia/Shanghai"}
    for period in predicates:
        values: dict[str, Any] = {"calls": 0, "tokens": 0, "unknown_usage_calls": 0, "unknown_cost_calls": 0, "costs": {}}
        for row in rows:
            for field in ("calls", "tokens", "unknown_usage_calls", "unknown_cost_calls"):
                values[field] += int(row[f"{period}_{field}"])
            cost = row[f"{period}_cost"]
            if cost is not None:
                values["costs"][row["currency"]] = format(Decimal(cost), "f")
        result[period] = values
    return result
