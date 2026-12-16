"""Combine a saved provider's model catalog with explicit price adapters."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, model_validator

from .. import config, model_settings
from ..errors import BusinessError
from ..llm import client
from . import pricing


class BillingModelsInput(BaseModel):
    kind: Literal["agent", "vision", "audit"] | None = None
    provider_id: str | None = None
    model_id: str | None = None

    @model_validator(mode="after")
    def exactly_one_connection(self):
        if bool(self.kind) == bool(self.provider_id):
            raise ValueError("请选择一个服务商连接")
        if self.model_id and not self.provider_id:
            raise ValueError("查询单个模型时请指定服务商连接")
        return self


def billing_models(payload: BillingModelsInput) -> dict:
    catalog = model_settings.load()
    if payload.provider_id:
        conn = catalog.connection(payload.provider_id)
    else:
        roles = {"agent": "main", "vision": "vision", "audit": "audit"}
        conn = catalog.targets[roles[payload.kind]].connection
    if conn is None or not conn.enabled or not conn.api_key:
        raise BusinessError(422, "请先保存连接及 API Key")
    target = catalog.models[conn.id].get(payload.model_id) if payload.model_id else None
    if payload.model_id and target is None:
        raise BusinessError(404, "模型不存在")
    base = config.provider_base_url(conn.base_url)
    catalog_warning = ""
    try:
        provider, models = client.provider_catalog(base, conn.api_key)
    except BusinessError:
        if not catalog.models[conn.id]:
            raise
        provider, models = client.usage_provider(base), []
        catalog_warning = "上游目录暂时无法读取，当前显示本地保存的模型。"
    raw_by_id = {item["id"]: item for item in models}
    for saved in catalog.models[conn.id].values():
        raw_by_id.setdefault(saved.upstream_id, {"id": saved.upstream_id})
    models = [raw_by_id[target.upstream_id]] if target else sorted(raw_by_id.values(), key=lambda item: item["id"])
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
    response = {"provider": provider, "models": result}
    if catalog_warning:
        response["catalog_warning"] = catalog_warning
    return response
