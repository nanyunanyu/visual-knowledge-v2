"""Provider request accounting and compatible billing exports."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from typing import Any, Iterator

from .billing.settings import BILLING_KEY, BillingSettingsInput, ModelRate, billing_settings, save_billing_settings
from .billing.statistics import budget_periods
from .db import db_session
from .db.models import ModelUsage

_context: ContextVar[dict[str, str]] = ContextVar("usage_context", default={})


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
