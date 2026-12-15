from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import db_session, utcnow
from app.db.models import AppSetting, Asset, CollectionRun, ModelUsage, Site, SystemAlert
from app.alerts.service import evaluate_alerts
from app.usage import BillingSettingsInput, ModelRate, record_model_request, save_billing_settings, usage_context


def test_request_usage_saves_pricing_snapshot(isolated_env):
    save_billing_settings(
        BillingSettingsInput(
            currency="USD",
            rates=[ModelRate(provider="https://api.example.com/v1/responses", model="vision-model", input_price_per_million=2, output_price_per_million=4)],
        )
    )

    with usage_context(site_id="site-1", asset_id="asset-1", stage="generation"):
        record_model_request(
            provider="https://api.example.com/v1",
            model="vision-model",
            usage={"input_tokens": 1_000_000, "output_tokens": 500_000},
            status="succeeded",
        )

    with db_session() as db:
        row = db.scalar(select(ModelUsage))
        assert row is not None
        assert row.site_id == "site-1"
        assert row.asset_id == "asset-1"
        assert row.stage == "generation"
        assert row.usage_known is True
        assert row.input_tokens == 1_000_000
        assert row.output_tokens == 500_000
        assert float(row.cost) == 4
        assert row.currency == "USD"


@pytest.mark.parametrize("usage", [
    {"prompt_tokens": 1_000_000, "completion_tokens": 500_000,
     "prompt_tokens_details": {"cached_tokens": 400_000}},
    {"input_tokens": 600_000, "output_tokens": 500_000, "cache_read_input_tokens": 400_000},
])
def test_cached_usage_uses_cache_price_and_counts_cache_tokens_once(isolated_env, usage):
    save_billing_settings(BillingSettingsInput(rates=[ModelRate(
        provider="https://api.example.com/v1", model="cached-model", input_price_per_million=2,
        output_price_per_million=4, cache_read_price_per_million=0.5,
    )]))
    record_model_request(provider="https://api.example.com/v1", model="cached-model", usage=usage, status="succeeded")
    with db_session() as db:
        row = db.scalar(select(ModelUsage))
        assert row.input_tokens == 1_000_000
        assert row.cache_read_tokens == 400_000
        assert row.cache_read_price_per_million == 0.5
        assert float(row.cost) == 3.4


def test_cached_usage_falls_back_to_input_price(isolated_env):
    save_billing_settings(BillingSettingsInput(rates=[ModelRate(
        provider="https://api.example.com/v1", model="cached-model", input_price_per_million=2,
        output_price_per_million=4,
    )]))
    record_model_request(provider="https://api.example.com/v1", model="cached-model",
                         usage={"input_tokens": 1_000_000, "output_tokens": 0,
                                "input_tokens_details": {"cached_tokens": 400_000}}, status="succeeded")
    with db_session() as db:
        row = db.scalar(select(ModelUsage))
        assert row.cache_read_tokens == 400_000
        assert row.cache_read_price_per_million is None
        assert float(row.cost) == 2


def test_site_alerts_resolve_after_new_asset_is_ingested(isolated_env):
    now = utcnow()
    with db_session() as db:
        db.add(Site(id="site-1", slug="site-1", name="Test Site", collection_status="collecting", created_at=now - timedelta(hours=4)))
        db.flush()
        db.add(CollectionRun(id="run-1", site_id="site-1", trigger_kind="manual", status="running", started_at=now - timedelta(hours=4)))
        db.add(
            ModelUsage(
                site_id="site-1",
                stage="generation",
                model="agent-model",
                input_tokens=300_000,
                output_tokens=200_000,
                usage_known=True,
                status="succeeded",
                created_at=now - timedelta(hours=3, minutes=30),
            )
        )

    evaluate_alerts()
    with db_session() as db:
        active = db.scalars(select(SystemAlert).where(SystemAlert.status == "active")).all()
        assert {row.kind for row in active} == {"token_without_ingest", "no_ingest_3h"}
        checkpoint = db.get(AppSetting, "alerts.last_evaluated_at")
        checkpoint.value = (utcnow() - timedelta(minutes=2)).isoformat()
        db.add(Asset(id="asset-1", storage_key="blob-1", original_filename="new-image.png", source_site_id="site-1", created_at=utcnow()))

    evaluate_alerts()
    with db_session() as db:
        alerts = db.scalars(select(SystemAlert)).all()
        assert all(row.status == "resolved" and row.resolved_at is not None for row in alerts)


def test_scheduled_idle_site_does_not_raise_three_hour_alert(isolated_env):
    now = utcnow()
    with db_session() as db:
        db.add(
            Site(
                id="scheduled-site",
                slug="scheduled-site",
                name="Scheduled but idle",
                collection_status="mapped",
                schedule_enabled=True,
                next_run_at=now - timedelta(days=3),
                created_at=now - timedelta(days=10),
            )
        )
        db.add(
            ModelUsage(
                site_id="scheduled-site",
                stage="site_map",
                model="agent-model",
                input_tokens=100,
                output_tokens=100,
                usage_known=True,
                status="succeeded",
                created_at=now - timedelta(days=5),
            )
        )

    evaluate_alerts()

    with db_session() as db:
        alerts = db.scalars(select(SystemAlert)).all()
        assert alerts == []
