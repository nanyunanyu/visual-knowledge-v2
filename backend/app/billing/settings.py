"""Validated billing configuration; independent of model requests and delivery."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

from .. import config

BILLING_KEY = "billing.settings"


class ModelRate(BaseModel):
    provider: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    input_price_per_million: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    output_price_per_million: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    cache_read_price_per_million: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    currency: str = Field(default="USD", min_length=3, max_length=3)

    price_source: str = Field(default="manual", max_length=100)
    price_fetched_at: datetime | None = None
    reference_price: bool = False

    @field_validator("model", mode="before")
    @classmethod
    def strip_model(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value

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
        return BillingSettingsInput.model_validate(data).model_dump(mode="json")
    except Exception:
        return BillingSettingsInput().model_dump()


def save_billing_settings(payload: BillingSettingsInput) -> dict[str, Any]:
    config.set_setting(BILLING_KEY, json.dumps(payload.model_dump(mode="json"), ensure_ascii=False))
    return payload.model_dump(mode="json")
