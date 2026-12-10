from __future__ import annotations

from sqlalchemy import select

from app.alerts.email import EmailSettingsInput, dispatch_email_events, email_settings, save_email_settings
from app.alerts.service import _alert_upsert, _resolve_alert
from app.db import db_session, utcnow
from app.db.models import AlertEmailEvent, SystemAlert


def test_email_settings_encrypt_password_and_normalize_recipients(isolated_env):
    saved = save_email_settings(EmailSettingsInput(
        enabled=True, host="smtp.example.com", port=465, security="ssl", username="mailer",
        password="mail-secret", sender_email="alerts@example.com", recipients=["Ops@example.com", "ops@example.com"],
    ))

    assert saved["recipients"] == ["ops@example.com"]
    assert saved["password"] == ""
    assert saved["password_configured"] is True
    assert email_settings()["host"] == "smtp.example.com"


def test_trigger_event_is_queued_once_and_dispatched(isolated_env, monkeypatch):
    from app.notifications import smtp as email_module

    save_email_settings(EmailSettingsInput(
        enabled=True, host="smtp.example.com", port=587, security="starttls", sender_email="alerts@example.com",
        recipients=["ops@example.com"],
    ))
    sent = []
    monkeypatch.setattr(email_module, "_deliver", lambda **kwargs: sent.append(kwargs))
    with db_session() as db:
        _alert_upsert(db, fingerprint="test:one", kind="test", title="Test alert", detail="Details")
    with db_session() as db:
        alert = db.scalar(select(SystemAlert).where(SystemAlert.fingerprint == "test:one"))
        _alert_upsert(db, fingerprint="test:one", kind="test", title="Test alert", detail="Updated details")
        assert len(db.scalars(select(AlertEmailEvent).where(AlertEmailEvent.alert_id == alert.id)).all()) == 1

    dispatch_email_events()

    assert len(sent) == 1
    assert sent[0]["recipients"] == ["ops@example.com"]
    with db_session() as db:
        event = db.scalar(select(AlertEmailEvent))
        assert event.status == "sent"
        assert event.attempts == 1


def test_failed_delivery_retries_and_recovery_gets_own_event(isolated_env, monkeypatch):
    from app.notifications import smtp as email_module

    save_email_settings(EmailSettingsInput(
        enabled=True, host="smtp.example.com", port=587, security="starttls", sender_email="alerts@example.com",
        recipients=["ops@example.com"],
    ))
    deliveries = []

    def fail_once(**kwargs):
        deliveries.append(kwargs)
        if len(deliveries) == 1:
            raise OSError("SMTP temporarily unavailable")

    monkeypatch.setattr(email_module, "_deliver", fail_once)
    with db_session() as db:
        _alert_upsert(db, fingerprint="test:retry", kind="test", title="Retry alert", detail="Details")

    dispatch_email_events()
    with db_session() as db:
        event = db.scalar(select(AlertEmailEvent))
        assert event.status == "pending"
        assert event.attempts == 1
        event.next_attempt_at = utcnow()
    dispatch_email_events()

    with db_session() as db:
        _resolve_alert(db, "test:retry")
        events = db.scalars(select(AlertEmailEvent).order_by(AlertEmailEvent.id)).all()
        assert [event.event_type for event in events] == ["triggered", "resolved"]
    dispatch_email_events()

    with db_session() as db:
        events = db.scalars(select(AlertEmailEvent).order_by(AlertEmailEvent.id)).all()
        assert [event.status for event in events] == ["sent", "sent"]
        assert [event.attempts for event in events] == [2, 1]
    assert len(deliveries) == 3
