"""Production alert evaluation and lifecycle operations."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from ..db import advisory_lock, db_session, utcnow
from ..db.models import AlertEmailEvent, AppSetting, Asset, CollectionRun, ModelUsage, Site, SystemAlert
from ..errors import BusinessError
from ..usage import billing_settings, budget_periods

_billing_zone = ZoneInfo("Asia/Shanghai")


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

        active_site_ids = set(db.scalars(select(CollectionRun.site_id).where(CollectionRun.status.in_(("queued", "running"))).distinct()).all())
        usage_site_ids = set(db.scalars(select(ModelUsage.site_id).where(ModelUsage.site_id != "", ModelUsage.usage_known.is_(True)).distinct()).all())
        monitored_site_ids = active_site_ids | usage_site_ids
        sites = db.scalars(select(Site).where(Site.deleted_at.is_(None), Site.id.in_(monitored_site_ids))).all() if monitored_site_ids else []
        live_site_ids = {site.id for site in sites}
        for site in sites:
            latest_asset = db.scalar(select(func.max(Asset.created_at)).where(Asset.source_site_id == site.id))
            anchor = latest_asset or site.created_at
            consumed = db.scalar(select(func.coalesce(func.sum(ModelUsage.input_tokens + ModelUsage.output_tokens), 0)).where(ModelUsage.site_id == site.id, ModelUsage.created_at >= anchor, ModelUsage.usage_known.is_(True))) or 0
            token_fp = f"site:{site.id}:token_without_ingest"
            if int(consumed) >= 500_000:
                _alert_upsert(db, fingerprint=token_fp, kind="token_without_ingest", title=f"{site.name} 消耗大量 token 但无新增数据", detail=f"上次成功入库后已消耗 {int(consumed):,} tokens，尚无新增入库。", site_id=site.id, severity="critical")
            else:
                _resolve_alert(db, token_fp)

            running_started = db.scalar(select(func.min(func.coalesce(CollectionRun.started_at, CollectionRun.created_at))).where(CollectionRun.site_id == site.id, CollectionRun.status.in_(("queued", "running"))))
            idle_fp = f"site:{site.id}:no_ingest_3h"
            idle_since = max(running_started, latest_asset) if running_started and latest_asset else running_started
            if idle_since and now - idle_since >= timedelta(hours=3):
                since_label = idle_since.astimezone(_billing_zone).strftime("%Y-%m-%d %H:%M")
                _alert_upsert(db, fingerprint=idle_fp, kind="no_ingest_3h", title=f"{site.name} 已超过 3 小时未成功入库", detail=f"采集任务进行中，自 {since_label}（北京时间）起没有新增入库。", site_id=site.id)
            else:
                _resolve_alert(db, idle_fp)

        old_site_alerts = db.scalars(select(SystemAlert).where(SystemAlert.site_id != "", SystemAlert.status.in_(("active", "acknowledged")))).all()
        for alert in old_site_alerts:
            if alert.site_id not in live_site_ids:
                alert.status = "resolved"
                alert.resolved_at = now
                _queue_email_event(db, alert, "resolved")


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
