"""PostgreSQL snapshots and configurable production-alert lifecycle integration."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import config
from app.alerts import service
from app.alerts.contracts import ProductionAlertSettings
from app.alerts.queries import production_snapshots
from app.alerts.rules_settings import RULES_SETTINGS_KEY, rules_settings, save_rules_settings
from app.billing.settings import BillingSettingsInput, save_billing_settings
from app.db import db_session
from app.db.models import AlertEmailEvent, Asset, AssetObservation, CollectionRun, ModelUsage, Site, SystemAlert


@pytest.fixture
def production_clock(isolated_env, monkeypatch):
    clock = [datetime(2026, 12, 11, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(service, "utcnow", lambda: clock[0])
    return clock


def seed_stalled_site(now):
    with db_session() as db:
        db.add(Site(id="site-1", slug="site-1", name="Stalled site", created_at=now - timedelta(hours=8)))
        db.flush()
        db.add(CollectionRun(
            id="run-1", site_id="site-1", trigger_kind="manual", status="running",
            created_at=now - timedelta(hours=4), started_at=now - timedelta(hours=4),
        ))
        db.add(ModelUsage(
            site_id="site-1", model="m", stage="generation", usage_known=True,
            status="succeeded", input_tokens=300_000, output_tokens=200_000,
            created_at=now - timedelta(hours=1),
        ))


def test_settings_missing_or_invalid_content_falls_back_to_defaults(isolated_env):
    assert rules_settings() == ProductionAlertSettings()
    for raw in ("invalid json", "null", '{"no_ingest_hours": 0}', '{"token_without_ingest_enabled": "false"}'):
        config.set_setting(RULES_SETTINGS_KEY, raw)
        assert rules_settings() == ProductionAlertSettings()


def test_snapshots_aggregate_calls_without_multiplying_by_assets_or_runs(production_clock):
    now = production_clock[0]
    seed_stalled_site(now)
    latest = now - timedelta(hours=2)
    with db_session() as db:
        for offset in (2, 0):
            db.add(Asset(
                id=f"asset-{offset}", storage_key=f"blob-{offset}", original_filename="image.png",
                source_site_id="site-1", created_at=latest - timedelta(hours=offset),
            ))
        db.add(CollectionRun(
            id="run-2", site_id="site-1", trigger_kind="manual", status="queued",
            created_at=now - timedelta(hours=5),
        ))
        # Only recognition and knowledge generation/correction belong in the
        # token alert; site setup, collection and audit usage is excluded.
        for stage, at, tokens, known, status in (
            ("site_map", latest - timedelta(seconds=1), 9_000_000, True, "succeeded"),
            ("site_collect", latest, 15, True, "succeeded"),
            ("recognition", latest + timedelta(minutes=5), 45, True, "succeeded"),
            ("generation", latest + timedelta(minutes=10), 140, True, "succeeded"),
            ("audit", latest + timedelta(minutes=20), 30, True, "failed"),
            ("audit_fix", latest + timedelta(minutes=25), 20, True, "succeeded"),
            ("audit", latest + timedelta(minutes=30), 9_000_000, False, "succeeded"),
            ("generation", now + timedelta(hours=1), 9_000_000, True, "succeeded"),
        ):
            db.add(ModelUsage(
                site_id="site-1", model="m", stage=stage, created_at=at, input_tokens=tokens,
                cache_read_tokens=10 if tokens == 140 else 0, output_tokens=0, usage_known=known, status=status,
            ))
        for outcome in ("deduped", "filtered_quality", "failed"):
            db.add(AssetObservation(site_id="site-1", outcome=outcome, created_at=now - timedelta(minutes=5)))
    with db_session() as db:
        snapshots = production_snapshots(db, now=now)
    assert len(snapshots) == 1
    assert snapshots[0].tokens_since_ingest == 500_205
    assert snapshots[0].latest_asset_at == latest
    assert snapshots[0].active_run_since == now - timedelta(hours=5)


def test_snapshot_site_scope_and_queued_run_fallback(production_clock):
    now = production_clock[0]
    with db_session() as db:
        for name in ("known", "unknown", "queued", "deleted", "idle"):
            db.add(Site(
                id=name, slug=name, name=name, created_at=now - timedelta(days=2),
                schedule_enabled=name == "idle", deleted_at=now if name == "deleted" else None,
            ))
        db.flush()
        for name in ("known", "unknown", "deleted", "missing"):
            db.add(ModelUsage(
                site_id=name, model="m", stage="generation", usage_known=name != "unknown", status="succeeded",
                input_tokens=600_000, created_at=now - timedelta(hours=1),
            ))
        db.add(CollectionRun(
            id="queued-run", site_id="queued", trigger_kind="manual", status="queued",
            created_at=now - timedelta(hours=3),
        ))
    with db_session() as db:
        snapshots = {snapshot.site_id: snapshot for snapshot in production_snapshots(db, now=now)}
    assert set(snapshots) == {"known", "queued"}
    assert snapshots["known"].tokens_since_ingest == 600_000
    assert snapshots["known"].active_run_since is None
    assert snapshots["queued"].active_run_since == now - timedelta(hours=3)
    assert snapshots["queued"].tokens_since_ingest == 0


def test_non_vision_and_non_generation_usage_does_not_trigger_token_alert(production_clock):
    now = production_clock[0]
    with db_session() as db:
        db.add(Site(id="setup-only", slug="setup-only", name="Setup only", created_at=now - timedelta(days=2)))
        db.add(ModelUsage(
            site_id="setup-only", model="m", stage="authoring", usage_known=True,
            status="succeeded", input_tokens=900_000, output_tokens=0,
            created_at=now - timedelta(minutes=1),
        ))
    service.evaluate_alerts()
    with db_session() as db:
        assert db.scalars(select(SystemAlert)).all() == []


def test_nonqualifying_stage_resolves_existing_token_alert(production_clock):
    seed_stalled_site(production_clock[0])
    service.evaluate_alerts()
    with db_session() as db:
        usage = db.scalar(select(ModelUsage).where(ModelUsage.site_id == "site-1"))
        usage.stage = "authoring"
    production_clock[0] += timedelta(minutes=1)
    service.evaluate_alerts()
    with db_session() as db:
        alert = db.scalar(select(SystemAlert).where(SystemAlert.kind == "token_without_ingest"))
        assert alert.status == "resolved"


@pytest.mark.parametrize("settings,expected_kind", [
    (ProductionAlertSettings(no_ingest_hours=6), "token_without_ingest"),
    (ProductionAlertSettings(token_without_ingest_threshold=600_000), "no_ingest_3h"),
])
def test_evaluation_honors_saved_thresholds(production_clock, settings, expected_kind):
    seed_stalled_site(production_clock[0])
    save_rules_settings(settings)
    service.evaluate_alerts()
    with db_session() as db:
        alerts = db.scalars(select(SystemAlert)).all()
        assert [row.kind for row in alerts] == [expected_kind]


def test_tokens_still_trigger_after_collection_finishes(production_clock):
    seed_stalled_site(production_clock[0])
    with db_session() as db:
        run = db.get(CollectionRun, "run-1")
        run.status = "succeeded"
        run.finished_at = production_clock[0]
    service.evaluate_alerts()
    with db_session() as db:
        alerts = db.scalars(select(SystemAlert)).all()
        assert [row.kind for row in alerts] == ["token_without_ingest"]


@pytest.mark.parametrize("change", ["disable_idle", "disable_tokens", "disable_both", "raise_thresholds", "new_asset", "delete_site"])
def test_config_changes_and_new_ingest_resolve_only_owned_alerts_once(production_clock, change):
    seed_stalled_site(production_clock[0])
    service.evaluate_alerts()
    with db_session() as db:
        alerts = db.scalars(select(SystemAlert)).all()
        assert {row.kind for row in alerts} == {"no_ingest_3h", "token_without_ingest"}
        ids = {row.kind: row.id for row in alerts}
        for row in alerts:
            row.status = "acknowledged"
        # Another owner's site alert must survive this evaluator's reconciliation.
        service._alert_upsert(db, fingerprint="other-owner", kind="other", site_id="missing", title="Other", detail="")

    active_kinds = set()
    if change == "disable_idle":
        save_rules_settings(ProductionAlertSettings(no_ingest_enabled=False))
        active_kinds = {"token_without_ingest"}
    elif change == "disable_tokens":
        save_rules_settings(ProductionAlertSettings(token_without_ingest_enabled=False))
        active_kinds = {"no_ingest_3h"}
    elif change == "disable_both":
        save_rules_settings(ProductionAlertSettings(no_ingest_enabled=False, token_without_ingest_enabled=False))
    elif change == "raise_thresholds":
        save_rules_settings(ProductionAlertSettings(no_ingest_hours=6, token_without_ingest_threshold=600_000))
    elif change == "new_asset":
        with db_session() as db:
            db.add(Asset(
                id="new", storage_key="new", original_filename="new.png", source_site_id="site-1",
                created_at=production_clock[0] + timedelta(seconds=1),
            ))
    elif change == "delete_site":
        with db_session() as db:
            db.get(Site, "site-1").deleted_at = production_clock[0]

    # Configuration saving must not itself scan data or mutate alert state.
    with db_session() as db:
        assert all(db.get(SystemAlert, id_).status == "acknowledged" for id_ in ids.values())
    production_clock[0] += timedelta(minutes=1)
    service.evaluate_alerts()
    production_clock[0] += timedelta(minutes=1)
    service.evaluate_alerts()

    with db_session() as db:
        for kind, id_ in ids.items():
            alert = db.get(SystemAlert, id_)
            assert alert.status == ("acknowledged" if kind in active_kinds else "resolved")
            assert (alert.resolved_at is None) == (kind in active_kinds)
            events = db.scalars(select(AlertEmailEvent).where(AlertEmailEvent.alert_id == id_).order_by(AlertEmailEvent.id)).all()
            assert [event.event_type for event in events] == (["triggered"] if kind in active_kinds else ["triggered", "resolved"])
        assert db.scalar(select(SystemAlert).where(SystemAlert.fingerprint == "other-owner")).status == "active"
        assert len(db.scalars(select(SystemAlert)).all()) == 3


def test_budget_alerts_remain_independent_of_production_rules(production_clock):
    save_rules_settings(ProductionAlertSettings(no_ingest_enabled=False, token_without_ingest_enabled=False))
    save_billing_settings(BillingSettingsInput(daily_budget=10, monthly_budget=10))
    with db_session() as db:
        db.add(ModelUsage(
            model="m", usage_known=True, status="succeeded", cost=11, currency="USD",
            created_at=production_clock[0] - timedelta(minutes=1),
        ))
    for _ in range(2):
        service.evaluate_alerts()
        production_clock[0] += timedelta(minutes=1)
    with db_session() as db:
        alerts = db.scalars(select(SystemAlert)).all()
        assert len(alerts) == 4
        assert all(row.kind == "budget" for row in alerts)
        assert sum(row.severity == "critical" for row in alerts) == 2
        assert len(db.scalars(select(AlertEmailEvent)).all()) == 4
