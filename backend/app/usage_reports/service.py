"""Schedule summaries and freeze their content before handing them to delivery."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..billing.settings import billing_settings
from ..billing.statistics import summarize_usage
from ..db import advisory_lock, db_session, utcnow
from ..db.models import UsageReportDelivery
from ..errors import BusinessError
from ..notifications.smtp import smtp_ready
from .settings import SCHEDULE_LOCK, read_settings, write_settings


def _cost_label(period: dict[str, Any], currency: str) -> str:
    costs = period["costs"]
    if not costs:
        return "待定价" if period["unknown_cost_calls"] else f"0.00000000 {currency}"
    return " / ".join(f"{Decimal(amount):.8f} {code}" for code, amount in sorted(costs.items()))


def _create_delivery(db: Session, *, kind: str, key: str, scheduled_for: datetime, now: datetime) -> UsageReportDelivery:
    snapshot = summarize_usage(db, as_of=now)
    selected = read_settings(db)["selected_periods"]
    currency = billing_settings()["currency"]
    snapshot["billing_currency"] = currency
    snapshot["selected_periods"] = selected
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    labels = {"today": "当天", "month": "本月", "total": "累计"}
    lines = [f"统计截止时间：{local:%Y-%m-%d %H:%M:%S}（北京时间）"]
    lines.append("统计范围：" + "、".join(labels[period] for period in selected) + "。")
    for period in selected:
        label = labels[period]
        values = snapshot[period]
        lines.append(f"{label}消耗 token：{values['tokens']:,}")
        lines.append(f"{label}费用：{_cost_label(values, currency)}")
    for period in selected:
        label = labels[period]
        values = snapshot[period]
        if values["unknown_usage_calls"]:
            lines.append(f"{label}另有 {values['unknown_usage_calls']} 次调用用量未知，token 统计不完整。")
        if values["unknown_cost_calls"]:
            lines.append(f"{label}另有 {values['unknown_cost_calls']} 次调用缺少用量或费率，费用仅含已知金额。")
    lines.append("费用根据调用时保存的费率估算，多币种分别统计。")
    row = UsageReportDelivery(dedupe_key=key, kind=kind, scheduled_for=scheduled_for, snapshot=snapshot,
                              subject=f"[用量汇总] {local:%Y-%m-%d %H:%M}", body="\n".join(lines), next_attempt_at=now)
    db.add(row)
    db.flush()
    return row


def enqueue_due_report() -> None:
    now = utcnow()
    with db_session() as db:
        advisory_lock(db, SCHEDULE_LOCK)
        values = read_settings(db)
        if not values["enabled"] or not values["next_run_at"]:
            return
        due = datetime.fromisoformat(values["next_run_at"])
        if due > now:
            return
        # One current snapshot on recovery, rather than a backlog of missed intervals.
        key = f"periodic:{values['revision']}:{due.isoformat()}"
        if not db.scalar(select(UsageReportDelivery.id).where(UsageReportDelivery.dedupe_key == key)):
            _create_delivery(db, kind="periodic", key=key, scheduled_for=due, now=now)
        values["next_run_at"] = (now + timedelta(minutes=values["interval_minutes"])).isoformat()
        write_settings(db, values)


def enqueue_manual_report() -> dict[str, Any]:
    if not smtp_ready():
        raise BusinessError(422, "请先在邮件通知设置中保存完整 SMTP 配置和收件人")
    now = utcnow()
    with db_session() as db:
        row = _create_delivery(db, kind="manual", key=f"manual:{uuid4().hex}", scheduled_for=now, now=now)
        return {"id": row.id, "status": row.status}
