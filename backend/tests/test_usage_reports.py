from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest
from sqlalchemy import select

from app.db import db_session
from app.db.models import ModelUsage, UsageReportDelivery
from app.notifications import smtp
from app.usage_reports import delivery, service, settings


def test_usage_report_settings_validate_periods_and_aware_time():
    payload = settings.UsageReportSettingsInput(enabled=True, selected_periods=["month"],
        next_run_at=datetime(2026, 12, 10, 3, tzinfo=timezone.utc))
    assert payload.selected_periods == ["month"]
    with pytest.raises(ValueError):
        settings.UsageReportSettingsInput(selected_periods=["today", "today"])
    with pytest.raises(ValueError):
        settings.UsageReportSettingsInput(next_run_at=datetime(2026, 12, 10, 3))


@pytest.fixture
def report_env(isolated_env, monkeypatch):
    clock = [datetime(2026, 12, 10, 1, tzinfo=timezone.utc)]
    for module in (settings, service, delivery):
        monkeypatch.setattr(module, "utcnow", lambda: clock[0])
    smtp.save_email_settings(smtp.EmailSettingsInput(enabled=False, host="smtp.example.com", port=587,
        sender_email="alerts@example.com", recipients=["ops@example.com"]))
    return clock


def events():
    with db_session() as db:
        return db.scalars(select(UsageReportDelivery).order_by(UsageReportDelivery.id)).all()


def test_wait_first_interval_reconfigure_disable_and_restart_catchup(report_env):
    clock = report_env
    assert settings.report_settings()["enabled"] is False
    saved = settings.save_report_settings(settings.UsageReportSettingsInput(enabled=True, interval_minutes=60))
    assert saved["next_run_at"] == (clock[0] + timedelta(hours=1)).isoformat()
    assert saved["selected_periods"] == ["today", "total"]
    service.enqueue_due_report()
    assert events() == []
    clock[0] += timedelta(hours=1)
    service.enqueue_due_report()
    service.enqueue_due_report()
    assert len(events()) == 1
    assert events()[0].snapshot["total"]["tokens"] == 0
    before = settings.report_settings()["next_run_at"]
    assert settings.save_report_settings(settings.UsageReportSettingsInput(enabled=True, interval_minutes=60))["next_run_at"] == before
    clock[0] += timedelta(days=4)
    service.enqueue_due_report()
    assert len(events()) == 2
    assert settings.report_settings()["next_run_at"] == (clock[0] + timedelta(hours=1)).isoformat()
    changed = settings.save_report_settings(settings.UsageReportSettingsInput(enabled=True, interval_minutes=2))
    assert changed["next_run_at"] == (clock[0] + timedelta(minutes=2)).isoformat()
    assert all(row.status == "cancelled" for row in events())
    manual = service.enqueue_manual_report()
    settings.save_report_settings(settings.UsageReportSettingsInput(enabled=False, interval_minutes=2))
    assert settings.report_settings()["next_run_at"] is None
    assert events()[-1].id == manual["id"]
    assert events()[-1].status == "pending"


def test_snapshot_and_retry_do_not_depend_on_alert_email_switch(report_env, monkeypatch):
    clock = report_env
    with db_session() as db:
        db.add_all([
            ModelUsage(model="m", input_tokens=100, output_tokens=50, usage_known=True, cost=2, currency="USD", status="succeeded", created_at=clock[0] - timedelta(minutes=1)),
            ModelUsage(model="m", usage_known=False, status="failed", created_at=clock[0] - timedelta(minutes=2)),
            ModelUsage(model="m", input_tokens=20, usage_known=True, cost=3, currency="CNY", status="succeeded", created_at=clock[0] - timedelta(days=1)),
        ])
    service.enqueue_manual_report()
    with db_session() as db:
        db.add(ModelUsage(model="later", input_tokens=999, usage_known=True, cost=100, status="succeeded", created_at=clock[0]))
    sent = []
    def fail_once(**kwargs):
        sent.append(kwargs)
        if len(sent) == 1:
            raise OSError("offline")
    monkeypatch.setattr(smtp, "_deliver", fail_once)
    delivery.dispatch_usage_reports()
    assert events()[0].status == "pending"
    assert events()[0].next_attempt_at == clock[0] + timedelta(seconds=30)
    delivery.dispatch_usage_reports()
    assert len(sent) == 1
    clock[0] += timedelta(seconds=30)
    delivery.dispatch_usage_reports()
    delivery.dispatch_usage_reports()
    row = events()[0]
    assert (row.status, row.attempts) == ("sent", 2)
    assert sent[0]["body"] == sent[1]["body"] == row.body
    assert sent[0]["recipients"] == ["ops@example.com"]
    assert "当天消耗 token：150" in row.body
    assert "累计消耗 token：170" in row.body
    assert "本月消耗 token" not in row.body
    assert "CNY" in row.body and "USD" in row.body
    assert "统计不完整" in row.body and "缺少用量或费率" in row.body
    assert "999" not in row.body
    assert settings.report_settings()["last_status"] == "sent"
    assert settings.report_settings()["last_sent_at"] == clock[0].isoformat()


def test_retry_stops_after_five_attempts_and_redacts_transport_error(report_env, monkeypatch):
    clock = report_env
    service.enqueue_manual_report()
    def fail(**kwargs):
        raise OSError("secret-password")
    monkeypatch.setattr(smtp, "_deliver", fail)
    for attempt in range(1, 6):
        delivery.dispatch_usage_reports()
        row = events()[0]
        assert row.attempts == attempt
        assert "secret-password" not in row.last_error
        if attempt < 5:
            assert row.status == "pending"
            assert row.next_attempt_at == clock[0] + timedelta(seconds=30 * 2 ** (attempt - 1))
            clock[0] = row.next_attempt_at
    delivery.dispatch_usage_reports()
    assert events()[0].status == "failed"
    assert events()[0].attempts == 5
    assert settings.report_settings()["last_status"] == "failed"


def test_selected_report_periods_and_custom_next_time(report_env):
    clock = report_env
    custom = clock[0] + timedelta(hours=3)
    saved = settings.save_report_settings(settings.UsageReportSettingsInput(
        enabled=True, interval_minutes=60, selected_periods=["month"], next_run_at=custom,
    ))
    assert datetime.fromisoformat(saved["next_run_at"]) == custom
    with db_session() as db:
        db.add(ModelUsage(model="m", input_tokens=10, output_tokens=5, usage_known=True,
                          cost=1, currency="USD", status="succeeded", created_at=clock[0] - timedelta(minutes=1)))
    service.enqueue_manual_report()
    row = events()[-1]
    assert "统计范围：本月。" in row.body
    assert "本月消耗 token：15" in row.body
    assert "当天消耗 token" not in row.body
    assert "累计费用" not in row.body


def test_unexpired_lease_is_not_stolen_and_expired_lease_recovers(report_env, monkeypatch):
    clock = report_env
    event_id = service.enqueue_manual_report()["id"]
    with db_session() as db:
        row = db.get(UsageReportDelivery, event_id)
        row.status, row.attempts, row.claim_token = "sending", 1, "old-claim"
        row.lease_until = clock[0] + timedelta(seconds=1)
    sent = []
    monkeypatch.setattr(smtp, "_deliver", lambda **kwargs: sent.append(kwargs))
    delivery.dispatch_usage_reports()
    assert sent == []
    clock[0] += timedelta(seconds=2)
    delivery.dispatch_usage_reports()
    assert len(sent) == 1
    assert (events()[0].status, events()[0].attempts, events()[0].claim_token) == ("sent", 2, "")


def test_concurrent_schedule_and_delivery_are_deduplicated(report_env, monkeypatch):
    clock = report_env
    settings.save_report_settings(settings.UsageReportSettingsInput(enabled=True, interval_minutes=1))
    clock[0] += timedelta(minutes=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: service.enqueue_due_report(), range(2)))
    assert len(events()) == 1
    entered, release = Event(), Event()
    sent = []
    def deliver(**kwargs):
        sent.append(kwargs)
        entered.set()
        assert release.wait(5)
    monkeypatch.setattr(smtp, "_deliver", deliver)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(delivery.dispatch_usage_reports)
        try:
            assert entered.wait(5)
            delivery.dispatch_usage_reports()
        finally:
            release.set()
        future.result(timeout=5)
    assert len(sent) == 1
    assert events()[0].status == "sent"


def test_stale_claim_cannot_overwrite_new_claim(report_env, monkeypatch):
    event_id = service.enqueue_manual_report()["id"]
    def replace_claim(**kwargs):
        with db_session() as db:
            row = db.get(UsageReportDelivery, event_id)
            row.claim_token = "replacement"
    monkeypatch.setattr(smtp, "_deliver", replace_claim)
    delivery.dispatch_usage_reports()
    assert events()[0].status == "sending"
    assert events()[0].claim_token == "replacement"


def test_interval_change_during_failed_send_cancels_old_periodic_retry(report_env, monkeypatch):
    clock = report_env
    settings.save_report_settings(settings.UsageReportSettingsInput(enabled=True, interval_minutes=1))
    clock[0] += timedelta(minutes=1)
    service.enqueue_due_report()
    def change_interval_and_fail(**kwargs):
        settings.save_report_settings(settings.UsageReportSettingsInput(enabled=True, interval_minutes=2))
        raise OSError("offline")
    monkeypatch.setattr(smtp, "_deliver", change_interval_and_fail)
    delivery.dispatch_usage_reports()
    assert events()[0].status == "cancelled"


def test_final_attempt_crash_expires_to_failed_without_sixth_send(report_env, monkeypatch):
    clock = report_env
    event_id = service.enqueue_manual_report()["id"]
    with db_session() as db:
        row = db.get(UsageReportDelivery, event_id)
        row.status, row.attempts, row.claim_token = "sending", 5, "dead-worker"
        row.lease_until = clock[0] - timedelta(seconds=1)
    monkeypatch.setattr(smtp, "_deliver", lambda **kwargs: pytest.fail("A sixth send must not happen"))
    delivery.dispatch_usage_reports()
    assert events()[0].status == "failed"
    assert events()[0].attempts == 5


def test_migration_round_trip_preserves_billing_and_usage(isolated_env):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from app.billing.settings import BillingSettingsInput, billing_settings, save_billing_settings
    from app.db import engine
    from sqlalchemy import text

    save_billing_settings(BillingSettingsInput(daily_budget=12))
    with db_session() as db:
        db.add(ModelUsage(model="historic", status="succeeded", input_tokens=100, usage_known=True, cost=2, currency="USD"))
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    with engine().begin() as connection:
        cfg.attributes["connection"] = connection
        command.downgrade(cfg, "0003_alert_email_delivery")
        assert connection.scalar(text("SELECT cost FROM model_usage WHERE model = 'historic'")) == 2
        command.upgrade(cfg, "head")
        assert connection.scalar(text("SELECT count(*) FROM usage_report_deliveries")) == 0
    assert billing_settings()["daily_budget"] == 12
