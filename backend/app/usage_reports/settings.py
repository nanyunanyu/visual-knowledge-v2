"""Transactional, persisted summary configuration and delivery status."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..db import advisory_lock, db_session, utcnow
from ..db.models import AppSetting, UsageReportDelivery
from ..errors import BusinessError
from ..notifications.smtp import smtp_ready

SETTINGS_KEY = "usage_reports.settings"
SCHEDULE_LOCK = "usage-report-schedule"


class UsageReportSettingsInput(BaseModel):
    enabled: bool = False
    interval_minutes: int = Field(default=60, ge=1, le=525600, strict=True)
    selected_periods: list[Literal["today", "month", "total"]] = Field(default_factory=lambda: ["today", "total"], min_length=1, max_length=3)
    next_run_at: datetime | None = None

    @field_validator("selected_periods")
    @classmethod
    def unique_periods(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("统计范围不能重复")
        return value

    @model_validator(mode="after")
    def require_aware_schedule(self):
        if self.next_run_at is not None and self.next_run_at.tzinfo is None:
            raise ValueError("下次发送时间必须包含时区")
        return self


def read_settings(db: Session) -> dict[str, Any]:
    row = db.get(AppSetting, SETTINGS_KEY)
    if row:
        values = json.loads(row.value)
        return {"enabled": False, "interval_minutes": 60, "revision": 0, "next_run_at": None,
                "selected_periods": ["today", "total"], **values}
    return {"enabled": False, "interval_minutes": 60, "revision": 0, "next_run_at": None,
            "selected_periods": ["today", "total"]}


def write_settings(db: Session, values: dict[str, Any]) -> None:
    row = db.get(AppSetting, SETTINGS_KEY)
    if row:
        row.value = json.dumps(values)
    else:
        db.add(AppSetting(key=SETTINGS_KEY, value=json.dumps(values)))


def report_settings() -> dict[str, Any]:
    with db_session() as db:
        values = read_settings(db)
        latest = db.scalar(select(UsageReportDelivery).order_by(UsageReportDelivery.id.desc()).limit(1))
        last_sent = db.scalar(select(UsageReportDelivery.sent_at).where(UsageReportDelivery.status == "sent").order_by(UsageReportDelivery.sent_at.desc()).limit(1))
        return {"enabled": values["enabled"], "interval_minutes": values["interval_minutes"],
                "selected_periods": values["selected_periods"], "next_run_at": values["next_run_at"], "smtp_ready": smtp_ready(),
                "last_sent_at": last_sent.isoformat() if last_sent else None,
                "last_delivery_id": latest.id if latest else None,
                "last_status": latest.status if latest else None,
                "last_error": latest.last_error if latest else "",
                "attempts": latest.attempts if latest else 0}


def save_report_settings(payload: UsageReportSettingsInput) -> dict[str, Any]:
    if payload.enabled and not smtp_ready():
        raise BusinessError(422, "请先在邮件通知设置中保存完整 SMTP 配置和收件人")
    now = utcnow()
    with db_session() as db:
        advisory_lock(db, SCHEDULE_LOCK)
        previous = read_settings(db)
        if payload.enabled:
            if payload.next_run_at is not None:
                next_run = payload.next_run_at
                if next_run <= now:
                    raise BusinessError(422, "下次发送时间必须晚于当前时间")
                next_run_at = next_run.isoformat()
            elif (previous["enabled"] and previous["next_run_at"]
                  and previous["interval_minutes"] == payload.interval_minutes):
                next_run_at = previous["next_run_at"]
            else:
                next_run_at = (now + timedelta(minutes=payload.interval_minutes)).isoformat()
        else:
            next_run_at = None
        changed = (previous["enabled"] != payload.enabled
                   or previous["interval_minutes"] != payload.interval_minutes
                   or previous["selected_periods"] != payload.selected_periods
                   or previous["next_run_at"] != next_run_at)
        if changed:
            values = {**payload.model_dump(), "revision": previous["revision"] + 1,
                      "next_run_at": next_run_at}
            write_settings(db, values)
            db.execute(update(UsageReportDelivery).where(UsageReportDelivery.kind == "periodic", UsageReportDelivery.status == "pending").values(status="cancelled"))
    return report_settings()
