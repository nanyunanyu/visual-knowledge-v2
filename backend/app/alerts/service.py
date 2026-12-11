"""Production alert evaluation and lifecycle operations."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..billing.settings import billing_settings
from ..billing.statistics import budget_periods
from ..db import advisory_lock, db_session, utcnow
from ..db.models import AlertEmailEvent, AppSetting, ModelUsage, SystemAlert
from ..errors import BusinessError
from .contracts import PRODUCTION_RULE_KINDS, ProductionAlertSettings
from .queries import production_snapshots
from .rules import no_ingest_rule, token_without_ingest_rule
from .rules_settings import rules_settings


def _queue_email_event(db, alert: SystemAlert, event_type: str) -> None:
    state = "恢复" if event_type == "resolved" else "触发"
    db.add(AlertEmailEvent(alert_id=alert.id, event_type=event_type, payload={
        "subject": f"[生产预警{state}] {alert.title}",
        "body": f"预警状态：{state}\n级别：{alert.severity}\n标题：{alert.title}\n详情：{alert.detail}\n首次发现：{alert.first_seen_at.isoformat()}\n最近发现：{alert.last_seen_at.isoformat()}",
    }))


def _alert_upsert(db, *, fingerprint: str, kind: str, title: str, detail: str, site_id: str = "", severity: str = "warning") -> None:
    row = db.scalar(select(SystemAlert).where(SystemAlert.fingerprint == fingerprint, SystemAlert.status.in_(("active", "acknowledged"))).with_for_update())
    now = utcnow()
    if row:
        row.title, row.detail, row.last_seen_at = title, detail, now
        return
    row = SystemAlert(fingerprint=fingerprint, kind=kind, severity=severity, title=title, detail=detail, site_id=site_id, first_seen_at=now, last_seen_at=now)
    db.add(row)
    db.flush()
    _queue_email_event(db, row, "triggered")


def _resolve_alert(db, fingerprint: str) -> None:
    row = db.scalar(select(SystemAlert).where(SystemAlert.fingerprint == fingerprint, SystemAlert.status.in_(("active", "acknowledged"))).with_for_update())
    if row:
        row.status = "resolved"
        row.resolved_at = utcnow()
        _queue_email_event(db, row, "resolved")


def _evaluate_production_rules(db: Session, settings: ProductionAlertSettings, *, now: datetime) -> None:
    triggered_fingerprints: set[str] = set()
    for snapshot in production_snapshots(db, now=now):
        results = (
            no_ingest_rule(snapshot, settings, now=now),
            token_without_ingest_rule(snapshot, settings),
        )
        for result in results:
            if result.triggered:
                triggered_fingerprints.add(result.fingerprint)
                _alert_upsert(
                    db, fingerprint=result.fingerprint, kind=result.kind,
                    title=result.title, detail=result.detail, site_id=result.site_id, severity=result.severity,
                )

    # Also reconcile disabled rules and deleted/unmonitored sites, but leave
    # unrelated alert kinds to their own lifecycle owners.
    open_alerts = db.scalars(
        select(SystemAlert).where(
            SystemAlert.kind.in_(PRODUCTION_RULE_KINDS),
            SystemAlert.site_id != "",
            SystemAlert.status.in_(("active", "acknowledged")),
        )
    ).all()
    for alert in open_alerts:
        if alert.fingerprint not in triggered_fingerprints:
            _resolve_alert(db, alert.fingerprint)


def evaluate_alerts() -> None:
    now = utcnow()
    settings = billing_settings()
    with db_session() as db:
        advisory_lock(db, "production-alert-evaluation")
        checkpoint = db.get(AppSetting, "alerts.last_evaluated_at")
        if checkpoint:
            try:
                last = datetime.fromisoformat(checkpoint.value)
                if last.tzinfo is None:
                    last = last.replace(tzinfo=timezone.utc)
                if now - last < timedelta(seconds=55):
                    return
            except ValueError:
                pass
        if checkpoint:
            checkpoint.value = now.isoformat()
        else:
            db.add(AppSetting(key="alerts.last_evaluated_at", value=now.isoformat()))

        day_start, month_start, day_key, month_key = budget_periods(now)
        for period, budget, start_at, period_key in (("daily", settings["daily_budget"], day_start, day_key), ("monthly", settings["monthly_budget"], month_start, month_key)):
            if budget is None or budget <= 0:
                continue
            spent = db.scalar(select(func.coalesce(func.sum(ModelUsage.cost), 0)).where(ModelUsage.created_at >= start_at, ModelUsage.created_at < now, ModelUsage.currency == settings["currency"], ModelUsage.cost.is_not(None))) or 0
            ratio = float(spent) / float(budget)
            for threshold in (80, 100):
                fingerprint = f"budget:{period}:{period_key}:{threshold}"
                if ratio >= threshold / 100:
                    _alert_upsert(db, fingerprint=fingerprint, kind="budget", title=f"{period.title()} AI 预算达到 {threshold}%", detail=f"已用 {float(spent):.4f} / {float(budget):.4f} {settings['currency']}（{ratio:.0%}）", severity="critical" if threshold == 100 else "warning")
                else:
                    _resolve_alert(db, fingerprint)

        _evaluate_production_rules(db, rules_settings(), now=now)


def list_alerts(*, limit: int = 100) -> list[dict[str, Any]]:
    with db_session() as db:
        rows = db.scalars(select(SystemAlert).order_by(SystemAlert.status != "active", SystemAlert.status != "acknowledged", SystemAlert.first_seen_at.desc()).limit(limit)).all()
        return [{"id": row.id, "kind": row.kind, "severity": row.severity, "title": row.title, "detail": row.detail, "site_id": row.site_id, "status": row.status, "first_seen_at": row.first_seen_at.isoformat(), "last_seen_at": row.last_seen_at.isoformat(), "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None, "acknowledged_at": row.acknowledged_at.isoformat() if row.acknowledged_at else None} for row in rows]


def acknowledge_alert(alert_id: int) -> dict[str, Any]:
    with db_session() as db:
        row = db.get(SystemAlert, alert_id)
        if not row:
            raise BusinessError(404, "预警不存在")
        if row.status == "active":
            row.status = "acknowledged"
            row.acknowledged_at = utcnow()
        return {"id": row.id, "status": row.status}
