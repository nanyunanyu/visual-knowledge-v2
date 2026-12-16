"""Validated billing configuration; independent of model requests and delivery."""
from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from .. import config
from ..db import advisory_lock, db_session
from ..db.models import AppSetting

BILLING_KEY = "billing.settings"


class TokenRate(BaseModel):
    input_price_per_million: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    output_price_per_million: float = Field(ge=0, le=1_000_000, allow_inf_nan=False)
    cache_read_price_per_million: float | None = Field(default=None, ge=0, le=1_000_000, allow_inf_nan=False)
    currency: str = Field(default="USD", min_length=3, max_length=3)

    price_source: str = Field(default="manual", max_length=100)
    price_fetched_at: datetime | None = None
    reference_price: bool = False

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()


class ModelRate(TokenRate):
    # Retained for reading address-scoped prices saved by earlier versions.
    provider: str = Field(default="", max_length=500)
    model: str = Field(min_length=1, max_length=200)

    @field_validator("model", mode="before")
    @classmethod
    def strip_model(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value

    @field_validator("provider")
    @classmethod
    def normalize_provider(cls, value: str) -> str:
        return _normalize_provider(value) if value else ""


class BudgetInput(BaseModel):
    daily_budget: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    monthly_budget: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class SharedRatesInput(BaseModel):
    currency: str = Field(default="USD", min_length=3, max_length=3)
    rates: list[ModelRate] = Field(default_factory=list, max_length=100)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()

    @model_validator(mode="after")
    def validate_rates(self, info: ValidationInfo):
        seen: dict[str, set[str]] = {}
        for rate in self.rates:
            providers = seen.setdefault(rate.model, set())
            if providers and not (
                (info.context or {}).get("allow_legacy_rates")
                and rate.provider and "" not in providers and rate.provider not in providers
            ):
                raise ValueError("每个模型 ID 只能配置一组通用费率")
            providers.add(rate.provider)
        if any(r.currency != self.currency for r in self.rates):
            raise ValueError("费率币种必须与预算币种一致")
        return self


class BillingSettingsInput(SharedRatesInput, BudgetInput):
    pass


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
    return parse_billing_settings(config.get_setting(BILLING_KEY, "{}")).model_dump(mode="json")


def parse_billing_settings(raw: str) -> BillingSettingsInput:
    try:
        return BillingSettingsInput.model_validate_json(raw, context={"allow_legacy_rates": True})
    except ValueError:
        return BillingSettingsInput()


def save_billing_settings(payload: BillingSettingsInput) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, BILLING_KEY)
        db.merge(AppSetting(key=BILLING_KEY, value=payload.model_dump_json()))
    return payload.model_dump(mode="json")


def update_billing_settings(payload: BudgetInput | SharedRatesInput) -> dict[str, Any]:
    with db_session() as db:
        advisory_lock(db, BILLING_KEY)
        row = db.get(AppSetting, BILLING_KEY)
        current = parse_billing_settings(row.value if row else "{}")
        # Budget-only edits must preserve unresolved legacy prices.
        updated = BillingSettingsInput.model_validate(
            {**current.model_dump(), **payload.model_dump()},
            context={"allow_legacy_rates": isinstance(payload, BudgetInput)},
        )
        db.merge(AppSetting(key=BILLING_KEY, value=updated.model_dump_json()))
        return updated.model_dump(mode="json")
