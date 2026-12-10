"""Durable production-alert delivery, using the shared SMTP transport."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from ..db import db_session, utcnow
from ..db.models import AlertEmailEvent
from ..notifications import smtp
from ..notifications.smtp import EmailSettingsInput, email_settings, save_email_settings, send_test_email


def dispatch_email_events(limit: int = 10) -> None:
    settings = email_settings()
    with db_session() as db:
        stale = db.scalars(select(AlertEmailEvent).where(AlertEmailEvent.status == "sending", AlertEmailEvent.created_at < utcnow() - timedelta(minutes=5))).all()
        for event in stale:
            event.status = "pending"
            event.next_attempt_at = utcnow()
        rows = db.scalars(select(AlertEmailEvent).where(AlertEmailEvent.status == "pending", AlertEmailEvent.next_attempt_at <= utcnow()).order_by(AlertEmailEvent.id).limit(limit).with_for_update(skip_locked=True)).all()
        if not rows:
            return
        ids = [row.id for row in rows]
        for row in rows:
            row.status = "sending"

    for event_id in ids:
        with db_session() as db:
            event = db.get(AlertEmailEvent, event_id)
            if not event:
                continue
            payload = dict(event.payload)
        if not settings.get("enabled") or not settings.get("recipients") or not settings.get("host"):
            with db_session() as db:
                row = db.get(AlertEmailEvent, event_id)
                if row and row.status == "sending":
                    row.status = "suppressed"
            continue
        try:
            subject = payload["subject"]
            body = payload["body"]
            smtp.send_email(subject=subject, body=body)
        except Exception as exc:
            with db_session() as db:
                row = db.get(AlertEmailEvent, event_id)
                if row:
                    row.attempts += 1
                    row.status = "pending"
                    row.last_error = str(exc)[:2000]
                    row.next_attempt_at = utcnow() + timedelta(seconds=min(3600, 30 * (2 ** min(row.attempts, 7))))
        else:
            with db_session() as db:
                row = db.get(AlertEmailEvent, event_id)
                if row:
                    row.attempts += 1
                    row.status = "sent"
                    row.sent_at = utcnow()
                    row.last_error = ""
