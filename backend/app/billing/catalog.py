"""Combine a saved provider's model catalog with explicit price adapters."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from .. import config
from ..llm import client
from . import pricing


class BillingModelsInput(BaseModel):
    kind: Literal["agent", "vision", "audit"]


def billing_models(payload: BillingModelsInput) -> dict:
    profile = config.effective_audit_profile() if payload.kind == "audit" else config.profile(payload.kind)
    base_url = profile["effective_base_url"] if payload.kind == "audit" else profile["base_url"]
    provider, models = client.model_catalog(payload.kind, client.ModelLookupInput(base_url=base_url))
    result, unmatched = [], []
    for model in models:
        quote = pricing.provider_quote(provider, model)
        item = {"model": model["id"], "input_price_per_million": None, "output_price_per_million": None,
                "cache_read_price_per_million": None,
                "currency": "USD", "price_source": "manual", "price_fetched_at": None,
                "reference_price": False, "price_error": ""}
        if quote:
            item.update(quote)
        else:
            unmatched.append(item)
        result.append(item)
    if unmatched:
        try:
            catalog, fetched_at = pricing.public_catalog()
        except Exception:
            for item in unmatched:
                item["price_error"] = "公开价格目录暂时不可用，请手动填写单价"
        else:
            for item in unmatched:
                quote = pricing.reference_quote(item["model"], catalog, fetched_at=fetched_at)
                if quote:
                    item.update(quote)
                else:
                    item["price_error"] = "未精确匹配到公开单价，请手动填写"
    return {"provider": provider, "models": result}
