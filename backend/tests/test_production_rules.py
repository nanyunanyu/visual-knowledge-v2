"""Pure rule tests: no database, workers, SMTP or environment fixture required."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app.alerts.contracts import ProductionAlertSettings, SiteProductionSnapshot
from app.alerts.rules import no_ingest_rule, token_without_ingest_rule

NOW = datetime(2026, 12, 11, 0, tzinfo=timezone.utc)
SNAPSHOT = SiteProductionSnapshot(
    site_id="site-1", site_name="Example", site_created_at=NOW - timedelta(days=2),
    latest_asset_at=None, active_run_since=NOW - timedelta(hours=4), tokens_since_ingest=500_000,
)


@pytest.mark.parametrize("hours", [1, 3, 6, 720])
@pytest.mark.parametrize("seconds_from_threshold,triggered", [(-1, False), (0, True), (1, True)])
def test_no_ingest_uses_configured_threshold(hours, seconds_from_threshold, triggered):
    snapshot = replace(SNAPSHOT, active_run_since=NOW - timedelta(hours=hours, seconds=seconds_from_threshold))
    result = no_ingest_rule(snapshot, ProductionAlertSettings(no_ingest_hours=hours), now=NOW)
    assert result.triggered is triggered
    assert f"{hours} 小时" in result.title
    assert result.fingerprint == "site:site-1:no_ingest_3h"
    assert result.severity == "warning"


@pytest.mark.parametrize("latest_asset_at,active_run_since,triggered", [
    (None, None, False),
    (NOW - timedelta(hours=8), None, False),
    (NOW - timedelta(hours=1), NOW - timedelta(hours=4), False),
    (NOW - timedelta(hours=8), NOW - timedelta(hours=1), False),
    (NOW - timedelta(hours=3), NOW - timedelta(hours=4), True),
])
def test_no_ingest_requires_active_run_and_restarts_after_new_asset(latest_asset_at, active_run_since, triggered):
    snapshot = replace(SNAPSHOT, latest_asset_at=latest_asset_at, active_run_since=active_run_since)
    assert no_ingest_rule(snapshot, ProductionAlertSettings(), now=NOW).triggered is triggered


@pytest.mark.parametrize("threshold", [1, 500_000, 1_000_000_000_000])
@pytest.mark.parametrize("delta,triggered", [(-1, False), (0, True), (1, True)])
def test_token_rule_uses_configured_threshold_without_active_run(threshold, delta, triggered):
    snapshot = replace(SNAPSHOT, active_run_since=None, tokens_since_ingest=threshold + delta)
    result = token_without_ingest_rule(snapshot, ProductionAlertSettings(token_without_ingest_threshold=threshold))
    assert result.triggered is triggered
    assert result.fingerprint == "site:site-1:token_without_ingest"
    assert result.severity == "critical"


def test_rule_switches_are_independent():
    idle_disabled = ProductionAlertSettings(no_ingest_enabled=False)
    assert not no_ingest_rule(SNAPSHOT, idle_disabled, now=NOW).triggered
    assert token_without_ingest_rule(SNAPSHOT, idle_disabled).triggered
    tokens_disabled = ProductionAlertSettings(token_without_ingest_enabled=False)
    assert no_ingest_rule(SNAPSHOT, tokens_disabled, now=NOW).triggered
    assert not token_without_ingest_rule(SNAPSHOT, tokens_disabled).triggered
