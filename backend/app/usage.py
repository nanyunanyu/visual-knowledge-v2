"""Provider usage accounting, billing settings, and durable production alerts."""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterator
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select

from . import config
from .db import advisory_lock, db_session, utcnow
from .db.models import AppSetting, Asset, CollectionRun, ModelUsage, Site, SystemAlert

BILLING_KEY = "billing.settings"
_context: ContextVar[dict[str, str]] = ContextVar("usage_context", default={})
_billing_zone = ZoneInfo("Asia/Shanghai")


class ModelRate(BaseModel):
    provider: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    input_price_per_million: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    output_price_per_million: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    currency: str = Field(default="USD", min_length=3, max_length=3)

    @field_validator("provider")
    @classmethod
    def normalize_provider(cls, value: str) -> str:
        return _normalize_provider(value)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()


class BillingSettingsInput(BaseModel):
    currency: str = Field(default="USD", min_length=3, max_length=3)
    daily_budget: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    monthly_budget: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    rates: list[ModelRate] = Field(default_factory=list, max_length=100)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()

    @model_validator(mode="after")
    def validate_rates(self):
        keys = [(r.provider, r.model) for r in self.rates]
        if len(keys) != len(set(keys)):
            raise ValueError("同一服务商和模型只能配置一组费率")
        if any(r.currency != self.currency for r in self.rates):
            raise ValueError("费率币种必须与预算币种一致")
        return self


def _normalize_provider(value: str) -> str:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("服务商必须填写有效的 HTTP(S) API 地址")
    path = parsed.path.rstrip("/")
    for endpoint in ("/responses", "/chat/completions", "/models"):
        if path.endswith(endpoint):
            path = path[: -len(endpoint)].rstrip("/")
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def billing_settings() -> dict[str, Any]:
    try:
        data = json.loads(config.get_setting(BILLING_KEY, "{}"))
        return BillingSettingsInput.model_validate(data).model_dump()
    except Exception:
        return BillingSettingsInput().model_dump()


def save_billing_settings(payload: BillingSettingsInput) -> dict[str, Any]:
    config.set_setting(BILLING_KEY, json.dumps(payload.model_dump(), ensure_ascii=False))
    return payload.model_dump()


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


@contextmanager
def usage_context(*, site_id: str = "", asset_id: str = "", stage: str = "") -> Iterator[None]:
    current = _context.get()
    merged = {**current}
    if site_id:
        merged["site_id"] = site_id
    if asset_id:
        merged["asset_id"] = asset_id
    if stage:
        merged["stage"] = stage
    token = _context.set(merged)
    try:
        yield
    finally:
        _context.reset(token)


def record_model_request(*, provider: str, model: str, usage: Any, status: str) -> None:
    if not model:
        return
    context = _context.get()
    profile = billing_settings()
    normalized = _normalized_usage(usage)
    rate = next((r for r in profile["rates"] if r["provider"] == provider and r["model"] == model), None)
    usage_known = normalized is not None
    input_tokens, output_tokens = normalized or (0, 0)
    input_price = Decimal(str(rate["input_price_per_million"])) if rate else None
    output_price = Decimal(str(rate["output_price_per_million"])) if rate else None
    cost = None
    currency = rate["currency"] if rate else profile["currency"]
    if rate and usage_known:
        cost = (Decimal(input_tokens) * input_price + Decimal(output_tokens) * output_price) / Decimal(1_000_000)
    with db_session() as db:
        db.add(
            ModelUsage(
                site_id=context.get("site_id", ""),
                asset_id=context.get("asset_id", ""),
                stage=context.get("stage", "unattributed"),
                provider=provider,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usage_known=usage_known,
                input_price_per_million=input_price,
                output_price_per_million=output_price,
                cost=cost,
                currency=currency,
                status=status,
            )
        )


def _normalized_usage(usage: Any) -> tuple[int, int] | None:
    if not isinstance(usage, dict):
        return None
    in_tok = usage.get("input_tokens") if isinstance(usage.get("input_tokens"), int) else usage.get("prompt_tokens")
    out_tok = usage.get("output_tokens") if isinstance(usage.get("output_tokens"), int) else usage.get("completion_tokens")
    if not isinstance(in_tok, int) or not isinstance(out_tok, int) or in_tok < 0 or out_tok < 0:
        return None
    return in_tok, out_tok


def _alert_upsert(db, *, fingerprint: str, kind: str, title: str, detail: str, site_id: str = "", severity: str = "warning") -> None:
    row = db.scalar(select(SystemAlert).where(SystemAlert.fingerprint == fingerprint, SystemAlert.status.in_(("active", "acknowledged"))).with_for_update())
    now = utcnow()
    if row:
        row.title, row.detail, row.last_seen_at = title, detail, now
        return
    db.add(SystemAlert(fingerprint=fingerprint, kind=kind, severity=severity, title=title, detail=detail, site_id=site_id, first_seen_at=now, last_seen_at=now))


def _resolve_alert(db, fingerprint: str) -> None:
    row = db.scalar(select(SystemAlert).where(SystemAlert.fingerprint == fingerprint, SystemAlert.status.in_(("active", "acknowledged"))).with_for_update())
    if row:
        row.status = "resolved"
        row.resolved_at = utcnow()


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
        budget_checks = (
            ("daily", settings["daily_budget"], day_start, day_key),
            ("monthly", settings["monthly_budget"], month_start, month_key),
        )
        for period, budget, start_at, period_key in budget_checks:
            if budget is None or budget <= 0:
                continue
            spent = db.scalar(
                select(func.coalesce(func.sum(ModelUsage.cost), 0)).where(
                    ModelUsage.created_at >= start_at,
                    ModelUsage.created_at < now,
                    ModelUsage.currency == settings["currency"],
                    ModelUsage.cost.is_not(None),
                )
            ) or 0
            ratio = float(spent) / float(budget)
            for threshold in (80, 100):
                fingerprint = f"budget:{period}:{period_key}:{threshold}"
                if ratio >= threshold / 100:
                    _alert_upsert(db, fingerprint=fingerprint, kind="budget", title=f"{period.title()} AI 预算达到 {threshold}%", detail=f"已用 {float(spent):.4f} / {float(budget):.4f} {settings['currency']}（{ratio:.0%}）", severity="critical" if threshold == 100 else "warning")
                else:
                    _resolve_alert(db, fingerprint)

        # A schedule alone does not mean collection is currently running.
        # Keep token alerts scoped to sites with model usage, and the three-
        # hour rule scoped to actual queued or running collection jobs.
        active_site_ids = set(
            db.scalars(
                select(CollectionRun.site_id)
                .where(CollectionRun.status.in_(("queued", "running")))
                .distinct()
            ).all()
        )
        usage_site_ids = set(
            db.scalars(
                select(ModelUsage.site_id)
                .where(ModelUsage.site_id != "", ModelUsage.usage_known.is_(True))
                .distinct()
            ).all()
        )
        monitored_site_ids = active_site_ids | usage_site_ids
        sites = db.scalars(
            select(Site).where(Site.deleted_at.is_(None), Site.id.in_(monitored_site_ids))
        ).all() if monitored_site_ids else []
        live_site_ids = {site.id for site in sites}
        for site in sites:
            latest_asset = db.scalar(select(func.max(Asset.created_at)).where(Asset.source_site_id == site.id))
            anchor = latest_asset or site.created_at
            consumed = db.scalar(
                select(func.coalesce(func.sum(ModelUsage.input_tokens + ModelUsage.output_tokens), 0)).where(
                    ModelUsage.site_id == site.id,
                    ModelUsage.created_at >= anchor,
                    ModelUsage.usage_known.is_(True),
                )
            ) or 0
            token_fp = f"site:{site.id}:token_without_ingest"
            if int(consumed) >= 500_000:
                _alert_upsert(db, fingerprint=token_fp, kind="token_without_ingest", title=f"{site.name} 消耗大量 token 但无新增数据", detail=f"上次成功入库后已消耗 {int(consumed):,} tokens，尚无新增入库。", site_id=site.id, severity="critical")
            else:
                _resolve_alert(db, token_fp)

            running_started = db.scalar(
                select(func.min(func.coalesce(CollectionRun.started_at, CollectionRun.created_at))).where(
                    CollectionRun.site_id == site.id,
                    CollectionRun.status.in_(("queued", "running")),
                )
            )
            idle_fp = f"site:{site.id}:no_ingest_3h"
            idle_since = max(running_started, latest_asset) if running_started and latest_asset else running_started
            if idle_since and now - idle_since >= timedelta(hours=3):
                since_label = idle_since.astimezone(_billing_zone).strftime("%Y-%m-%d %H:%M")
                _alert_upsert(db, fingerprint=idle_fp, kind="no_ingest_3h", title=f"{site.name} 已超过 3 小时未成功入库", detail=f"采集任务进行中，自 {since_label}（北京时间）起没有新增入库。", site_id=site.id)
            else:
                _resolve_alert(db, idle_fp)

        # Deleted sites have no ongoing alert context. Token alerts for
        # inactive sites remain eligible for recovery after a later ingest.
        old_site_alerts = db.scalars(select(SystemAlert).where(SystemAlert.site_id != "", SystemAlert.status.in_(("active", "acknowledged")))).all()
        for alert in old_site_alerts:
            if alert.site_id not in live_site_ids:
                alert.status = "resolved"
                alert.resolved_at = now


def list_alerts(*, limit: int = 100) -> list[dict[str, Any]]:
    with db_session() as db:
        rows = db.scalars(select(SystemAlert).order_by(SystemAlert.status != "active", SystemAlert.status != "acknowledged", SystemAlert.first_seen_at.desc()).limit(limit)).all()
        return [
            {"id": row.id, "kind": row.kind, "severity": row.severity, "title": row.title, "detail": row.detail, "site_id": row.site_id, "status": row.status, "first_seen_at": row.first_seen_at.isoformat(), "last_seen_at": row.last_seen_at.isoformat(), "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None, "acknowledged_at": row.acknowledged_at.isoformat() if row.acknowledged_at else None}
            for row in rows
        ]


def acknowledge_alert(alert_id: int) -> dict[str, Any]:
    with db_session() as db:
        row = db.get(SystemAlert, alert_id)
        if not row:
            from .errors import BusinessError
            raise BusinessError(404, "预警不存在")
        if row.status == "active":
            row.status = "acknowledged"
            row.acknowledged_at = utcnow()
        return {"id": row.id, "status": row.status}
