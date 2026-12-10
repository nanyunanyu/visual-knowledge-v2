"""Provider usage accounting and billing settings."""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Iterator
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select

from . import config
from .db import db_session
from .db.models import ModelUsage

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
