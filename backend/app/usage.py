"""Provider request accounting and compatible billing exports."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from sqlalchemy import select
import base64
import hashlib
import json
import re
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4

from .billing.connection_rates import effective_rate
from .billing.settings import BILLING_KEY, BillingSettingsInput, ModelRate, billing_settings, save_billing_settings
from .billing.statistics import budget_periods
from .billing.usage import calculate_cost, normalize_usage
from .db import db_session, utcnow
from .db.models import Asset, ModelCallLog, ModelUsage

if TYPE_CHECKING:
    from .model_settings import Connection

_context: ContextVar[dict[str, str]] = ContextVar("usage_context", default={})
_call_chain: ContextVar[dict[str, Any] | None] = ContextVar("model_call_chain", default=None)


@contextmanager
def model_call_chain() -> Iterator[str]:
    """Associate provider retries and nested agent turns with one logical operation."""
    current = _call_chain.get()
    if current is not None:
        yield str(current["id"])
        return
    chain = {"id": str(uuid4()), "attempt": 0, "parent_id": None}
    token = _call_chain.set(chain)
    try:
        yield chain["id"]
    finally:
        _call_chain.reset(token)


def _safe_payload(value: Any, images: list[dict[str, Any]], secrets: tuple[str, ...] = ()) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if re.search(r"api.?key|authorization|cookie|secret|password|access.?token|refresh.?token|vision.?token", str(key), re.I) or str(key).lower() == "headers":
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = _safe_payload(item, images, secrets)
        return result
    if isinstance(value, list):
        return [_safe_payload(item, images, secrets) for item in value]
    if isinstance(value, str):
        match = re.fullmatch(r"data:([^;,]+)?(?:;[^,]*)?;base64,(.*)", value, re.I | re.S)
        if match:
            encoded = match.group(2)
            try:
                raw = base64.b64decode(encoded, validate=False)
            except Exception:
                raw = b""
            meta = {"mime_type": match.group(1) or "application/octet-stream", "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "asset_id": "", "storage_key": ""}
            images.append(meta)
            return {"type": "image_reference", "metadata": meta}
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED]")
        value = re.sub(r"(?i)(Bearer\s+)[^\s\"']+", r"\1[REDACTED]", value)
        value = re.sub(r"data:([^;,]+)(?:;[^,]*)?;base64,[A-Za-z0-9+/=\s]+", "[IMAGE DATA OMITTED]", value, flags=re.I)
    return value


def safe_response_text(raw: str, secrets: tuple[str, ...] = ()) -> str:
    try:
        return json.dumps(_safe_payload(json.loads(raw), [], secrets), ensure_ascii=False)
    except (ValueError, TypeError):
        pass
    if raw.lstrip().startswith("data:") or "\ndata:" in raw:
        return "\n".join("data: " + safe_response_text(line[5:].strip(), secrets) if line.startswith("data:") else str(_safe_payload(line, [], secrets)) for line in raw.splitlines())
    raw = re.sub(r'(?i)(["\']?(?:api[_-]?key|authorization|cookie|password|secret)["\']?\s*[:=]\s*)["\']?[^\s,;<>]+', r'\1[REDACTED]', raw)
    return str(_safe_payload(raw, [], secrets))


def begin_model_call(*, provider: str, model: str, endpoint: str, action: str, request_payload: dict[str, Any], secrets: tuple[str, ...] = ()) -> int:
    """Durably create the audit and billing rows before a provider request is sent."""
    if not model:
        raise ValueError("model is required for an audited request")
    context = _context.get()
    chain = _call_chain.get()
    if chain is None:
        chain = {"id": str(uuid4()), "attempt": 0, "parent_id": None}
    chain["attempt"] += 1
    images: list[dict[str, Any]] = []
    # Retain small image descriptors, but never persist new request bodies.
    _safe_payload(request_payload, images, secrets)
    connection_id = context.get("provider_connection_id")
    rate, currency = effective_rate(provider, model, connection_id)
    input_price = Decimal(str(rate.input_price_per_million)) if rate else None
    output_price = Decimal(str(rate.output_price_per_million)) if rate else None
    cache_price = Decimal(str(rate.cache_read_price_per_million)) if rate and rate.cache_read_price_per_million is not None else None
    from urllib.parse import urlsplit, urlunsplit
    parts = urlsplit(endpoint)
    endpoint_netloc = parts.netloc.rsplit("@", 1)[-1]
    safe_endpoint = urlunsplit((parts.scheme, endpoint_netloc, parts.path, "", ""))
    provider_parts = urlsplit(provider)
    provider_netloc = provider_parts.netloc.rsplit("@", 1)[-1]
    safe_provider = urlunsplit((provider_parts.scheme, provider_netloc, provider_parts.path, "", ""))
    connection_name = context.get("provider_connection_name")
    if connection_name:
        connection_name = str(_safe_payload(connection_name, [], secrets))
    search_text = str(_safe_payload(" ".join([
        safe_provider, connection_name or "", model, action, context.get("stage", "unattributed"),
        context.get("site_id", ""), context.get("asset_id", ""), context.get("job_id", ""), chain["id"],
    ]), [], secrets))
    with db_session() as db:
        asset = db.get(Asset, context["asset_id"]) if context.get("asset_id") else None
        for image in images:
            image["asset_id"] = context.get("asset_id", "")
            image["storage_key"] = asset.storage_key if asset else ""
        row = ModelCallLog(
            logical_call_id=chain["id"], attempt_no=chain["attempt"], parent_call_id=chain.get("parent_id"),
            provider=str(_safe_payload(safe_provider, [], secrets)), model=model, endpoint=str(_safe_payload(safe_endpoint, [], secrets)), action=action,
            provider_connection_id=connection_id, provider_connection_name=connection_name,
            stage=context.get("stage", "unattributed"), site_id=context.get("site_id", ""),
            asset_id=context.get("asset_id", ""), job_id=context.get("job_id", ""),
            image_metadata=images, search_text=search_text,
            input_price_per_million=input_price, cache_read_price_per_million=cache_price,
            output_price_per_million=output_price, currency=currency,
        )
        db.add(row)
        db.flush()
        db.add(ModelUsage(
            model_call_id=row.id, site_id=context.get("site_id", ""), asset_id=context.get("asset_id", ""),
            stage=context.get("stage", "unattributed"), provider=str(_safe_payload(safe_provider, [], secrets)), model=model,
            provider_connection_id=connection_id,
            input_tokens=0, cache_read_tokens=0, output_tokens=0, usage_known=False,
            input_price_per_million=input_price, cache_read_price_per_million=cache_price,
            output_price_per_million=output_price, cost=None, currency=currency, status="started",
        ))
        call_id = row.id
    chain["parent_id"] = call_id
    return call_id


def finish_model_call(call_id: int, *, status: str, raw_response: str = "", response_payload: Any = None,
                      usage: Any = None, http_status: int | None = None, error_type: str = "", error_detail: str = "",
                      duration_ms: int | None = None, secrets: tuple[str, ...] = ()) -> None:
    normalized = normalize_usage(usage)
    with db_session() as db:
        row = db.get(ModelCallLog, call_id)
        if row is None:
            return
        row.status = status
        row.finished_at = utcnow()
        row.duration_ms = duration_ms
        row.http_status = http_status
        row.error_type = error_type
        # Keep a bounded, redacted error summary; provider bodies and SSE text
        # are deliberately omitted. Leave any previously stored bodies intact.
        row.error_detail = safe_response_text(error_detail, secrets)[:1000]
        if normalized:
            row.input_tokens = normalized.input_tokens
            row.output_tokens = normalized.output_tokens
            row.cache_read_tokens = normalized.cache_read_tokens
            row.usage_known = True
            rate = row.input_price_per_million
            out_rate = row.output_price_per_million
            cached_rate = row.cache_read_price_per_million if row.cache_read_price_per_million is not None else rate
            if rate is not None and out_rate is not None:
                row.cost = calculate_cost(normalized, input_price=Decimal(rate), output_price=Decimal(out_rate), cache_read_price=Decimal(cached_rate) if cached_rate is not None else None)
        bill = db.scalar(select(ModelUsage).where(ModelUsage.model_call_id == call_id))
        if bill is not None:
            bill.status = status
            if normalized:
                bill.input_tokens = normalized.input_tokens
                bill.output_tokens = normalized.output_tokens
                bill.cache_read_tokens = normalized.cache_read_tokens
                bill.usage_known = True
                bill.cost = row.cost
        row.search_text = str(_safe_payload(" ".join([
            row.provider, row.provider_connection_name or "", row.model, row.action, row.stage, row.site_id, row.asset_id,
            row.job_id, row.logical_call_id, status, error_type, row.error_detail,
        ]), [], secrets))


@contextmanager
def usage_context(*, site_id: str = "", asset_id: str = "", stage: str = "", job_id: str = "",
                  connection: Connection | None = None) -> Iterator[None]:
    current = _context.get()
    merged = {**current}
    if site_id:
        merged["site_id"] = site_id
    if asset_id:
        merged["asset_id"] = asset_id
    if job_id:
        merged["job_id"] = job_id
    if stage:
        merged["stage"] = stage
    if connection is not None:
        merged.update(provider_connection_id=connection.id, provider_connection_name=connection.name)
    token = _context.set(merged)
    try:
        yield
    finally:
        _context.reset(token)


def record_model_request(*, provider: str, model: str, usage: Any, status: str) -> None:
    if not model:
        return
    context = _context.get()
    connection_id = context.get("provider_connection_id")
    normalized = normalize_usage(usage)
    rate, currency = effective_rate(provider, model, connection_id)
    usage_known = normalized is not None
    input_tokens = normalized.input_tokens if normalized else 0
    output_tokens = normalized.output_tokens if normalized else 0
    cache_read_tokens = normalized.cache_read_tokens if normalized else 0
    input_price = Decimal(str(rate.input_price_per_million)) if rate else None
    output_price = Decimal(str(rate.output_price_per_million)) if rate else None
    cache_read_price = Decimal(str(rate.cache_read_price_per_million)) if rate and rate.cache_read_price_per_million is not None else None
    cost = None
    if rate and usage_known:
        cost = calculate_cost(normalized, input_price=input_price, output_price=output_price, cache_read_price=cache_read_price)
    with db_session() as db:
        db.add(
            ModelUsage(
                site_id=context.get("site_id", ""),
                asset_id=context.get("asset_id", ""),
                stage=context.get("stage", "unattributed"),
                provider=provider,
                provider_connection_id=connection_id,
                model=model,
                input_tokens=input_tokens,
                cache_read_tokens=cache_read_tokens,
                output_tokens=output_tokens,
                usage_known=usage_known,
                input_price_per_million=input_price,
                cache_read_price_per_million=cache_read_price,
                output_price_per_million=output_price,
                cost=cost,
                currency=currency,
                status=status,
            )
        )
