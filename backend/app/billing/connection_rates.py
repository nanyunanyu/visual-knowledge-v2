"""Connection-specific prices layered over the shared billing settings."""
from __future__ import annotations

from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import model_settings
from ..db import advisory_lock, db_session
from ..db.models import AppSetting
from ..errors import BusinessError
from .settings import BILLING_KEY, BillingSettingsInput, ModelRate, TokenRate, _normalize_provider, parse_billing_settings

KEY = "billing.connection_rates.v1"


class ConnectionRate(TokenRate):
    provider_id: str
    provider_name: str
    model_id: str
    model: str


class RateBook(BaseModel):
    revision: int = 0
    rates: dict[str, ConnectionRate] = Field(default_factory=dict)


class RateRevision(BaseModel):
    revision: int = Field(ge=0)


class SaveRateInput(TokenRate, RateRevision):
    pass


def _load(db) -> tuple[BillingSettingsInput, RateBook]:
    rows = db.execute(select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_((BILLING_KEY, KEY))))
    stored = dict(rows.all())
    return parse_billing_settings(stored.get(BILLING_KEY, "{}")), RateBook.model_validate_json(stored.get(KEY, "{}"))


def _shared_rate(shared: BillingSettingsInput, address: str, model: str) -> ModelRate | None:
    matches = [rate for rate in shared.rates if rate.model == model.strip()]
    if len(matches) == 1:
        return matches[0]
    # Multiple old prices for the same ID must stay scoped until explicitly reconciled.
    return next((rate for rate in matches if rate.provider == address), None)


def effective_rate(address: str, model: str, provider_id: str | None = None) -> tuple[TokenRate | None, str]:
    with db_session() as db:
        shared, book = _load(db)
    override = book.rates.get(model_settings.model_id(provider_id, model)) if provider_id else None
    if override and override.currency == shared.currency:
        return override, shared.currency
    return _shared_rate(shared, address, model), shared.currency


def _target(provider_id: str, model_id: str, catalog=None):
    catalog = catalog if catalog is not None else model_settings.load()
    conn = catalog.connection(provider_id)
    model = catalog.models[provider_id].get(model_id)
    if model is None:
        raise BusinessError(404, "模型不存在")
    return conn, model


def _public_rate(shared, book, conn, model_id, model) -> dict:
    override = book.rates.get(model_id)
    fallback = _shared_rate(shared, _normalize_provider(conn.base_url) if conn.base_url else "", model.upstream_id)
    active = override if override and override.currency == shared.currency else None
    return {
        "revision": book.revision, "currency": shared.currency,
        "connection_rate": override, "shared_rate": fallback,
        "source": "connection" if active else "shared" if fallback else "unpriced",
    }


def list_rates() -> dict:
    catalog = model_settings.load()
    with db_session() as db:
        shared, book = _load(db)
    rates = []
    for rate in sorted(book.rates.values(), key=lambda item: (item.provider_name.casefold(), item.model)):
        conn = catalog.connections.get(rate.provider_id)
        attached = rate.provider_id in catalog.visible_ids() and rate.model_id in catalog.models[rate.provider_id]
        rates.append({
            **rate.model_dump(mode="json"),
            "provider_name": conn.name if conn and attached else rate.provider_name,
            "attached": attached,
        })
    return {"revision": book.revision, "currency": shared.currency, "rates": rates}


def get_rate(provider_id: str, model_id: str) -> dict:
    conn, model = _target(provider_id, model_id)
    with db_session() as db:
        shared, book = _load(db)
    return _public_rate(shared, book, conn, model_id, model)


def _save(db, book: RateBook) -> None:
    book.revision += 1
    db.merge(AppSetting(key=KEY, value=book.model_dump_json()))


def save_rate(provider_id: str, model_id: str, payload: SaveRateInput) -> dict:
    with db_session() as db:
        advisory_lock(db, BILLING_KEY, model_settings.KEY)
        conn, model = _target(provider_id, model_id, model_settings._load(db))
        shared, book = _load(db)
        if book.revision != payload.revision or shared.currency != payload.currency:
            raise BusinessError(409, "费率或币种已变更，请重新加载后保存")
        book.rates[model_id] = ConnectionRate(
            **payload.model_dump(exclude={"revision"}), provider_id=provider_id,
            provider_name=conn.name, model_id=model_id, model=model.upstream_id,
        )
        _save(db, book)
        return _public_rate(shared, book, conn, model_id, model)


def delete_rate(provider_id: str, model_id: str, payload: RateRevision) -> None:
    with db_session() as db:
        advisory_lock(db, BILLING_KEY)
        _, book = _load(db)
        if book.revision != payload.revision:
            raise BusinessError(409, "费率已变更，请重新加载后保存")
        rate = book.rates.get(model_id)
        if rate is None or rate.provider_id != provider_id:
            raise BusinessError(404, "专属费率不存在")
        del book.rates[model_id]
        _save(db, book)
