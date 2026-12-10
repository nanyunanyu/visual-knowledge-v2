"""Leased, bounded retry delivery of immutable report snapshots."""
from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from ..db import db_session, utcnow
from ..db.models import UsageReportDelivery
from ..notifications import smtp
from .settings import read_settings

MAX_ATTEMPTS = 5
LEASE_SECONDS = 180


def _periodic_is_current(row: UsageReportDelivery, db) -> bool:
    settings = read_settings(db)
    return settings["enabled"] and row.dedupe_key.startswith(f"periodic:{settings['revision']}:")


def dispatch_usage_reports() -> None:
    now = utcnow()
    with db_session() as db:
        stale = db.scalars(select(UsageReportDelivery).where(UsageReportDelivery.status == "sending", UsageReportDelivery.lease_until <= now).with_for_update(skip_locked=True)).all()
        for row in stale:
            row.status = "failed" if row.attempts >= MAX_ATTEMPTS else "pending"
            row.claim_token = ""
            row.lease_until = None
            row.last_error = "发送任务中断，租约已过期"
            row.next_attempt_at = now
        db.flush()
        row = db.scalar(select(UsageReportDelivery).where(UsageReportDelivery.status == "pending", UsageReportDelivery.next_attempt_at <= now).order_by(UsageReportDelivery.next_attempt_at, UsageReportDelivery.id).limit(1).with_for_update(skip_locked=True))
        if not row:
            return
        if row.kind == "periodic" and not _periodic_is_current(row, db):
            row.status = "cancelled"
            return
        token = uuid4().hex
        row.status, row.claim_token = "sending", token
        row.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        row.attempts += 1
        event_id, subject, body = row.id, row.subject, row.body
    error = ""
    try:
        smtp.send_email(subject=subject, body=body)
    except Exception as exc:
        # SMTP errors may contain authentication data; expose an error class, not credentials.
        error = f"邮件发送失败（{type(exc).__name__}），请检查 SMTP 配置和网络"
    with db_session() as db:
        row = db.scalar(select(UsageReportDelivery).where(UsageReportDelivery.id == event_id).with_for_update())
        if not row or row.status != "sending" or row.claim_token != token:
            return
        row.lease_until, row.claim_token = None, ""
        row.last_error = error
        if error:
            row.status = "failed" if row.attempts >= MAX_ATTEMPTS else "pending"
            row.next_attempt_at = utcnow() + timedelta(seconds=30 * 2 ** (row.attempts - 1))
            if row.kind == "periodic" and not _periodic_is_current(row, db):
                row.status = "cancelled"
        else:
            row.status, row.sent_at = "sent", utcnow()
