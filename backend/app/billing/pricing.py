"""Price adapters. Public catalog amounts are reference prices, never provider quotes."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from threading import Lock
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..db import utcnow

LITELLM_CATALOG_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
_cache_lock = Lock()
_catalog_cache: tuple[float, dict[str, Any], str] | None = None


def _per_million(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value)) * 1_000_000
        if not amount.is_finite() or amount < 0 or amount > 1_000_000:
            return None
        return float(amount)
    except (InvalidOperation, ValueError, TypeError):
        return None


def _quote(input_price: Any, output_price: Any, *, source: str, reference: bool, fetched_at: str) -> dict[str, Any] | None:
    input_amount, output_amount = _per_million(input_price), _per_million(output_price)
    if input_amount is None or output_amount is None:
        return None
    return {"input_price_per_million": input_amount, "output_price_per_million": output_amount,
            "currency": "USD", "price_source": source, "reference_price": reference, "price_fetched_at": fetched_at}


def provider_quote(provider: str, model: dict[str, Any]) -> dict[str, Any] | None:
    if urlsplit(provider).hostname != "openrouter.ai":
        return None
    prices = model.get("pricing")
    if not isinstance(prices, dict):
        return None
    return _quote(prices.get("prompt"), prices.get("completion"), source="openrouter", reference=False, fetched_at=utcnow().isoformat())


def public_catalog() -> tuple[dict[str, Any], str]:
    global _catalog_cache
    with _cache_lock:
        if _catalog_cache and monotonic() - _catalog_cache[0] < 3600:
            return _catalog_cache[1], _catalog_cache[2]
        # This fixed public endpoint never receives saved provider credentials.
        response = httpx.get(LITELLM_CATALOG_URL, timeout=10, follow_redirects=False)
        response.raise_for_status()
        catalog = response.json()
        if not isinstance(catalog, dict):
            raise ValueError("公开价格目录格式不正确")
        fetched_at = utcnow().isoformat()
        _catalog_cache = monotonic(), catalog, fetched_at
        return catalog, fetched_at


def reference_quote(model: str, catalog: dict[str, Any], *, fetched_at: str) -> dict[str, Any] | None:
    # Exact IDs only: suffix guessing can silently select another vendor or price tier.
    prices = catalog.get(model)
    if not isinstance(prices, dict):
        return None
    return _quote(prices.get("input_cost_per_token"), prices.get("output_cost_per_token"),
                  source="litellm", reference=True, fetched_at=fetched_at)
