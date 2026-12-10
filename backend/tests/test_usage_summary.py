from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.billing.statistics import budget_periods, summarize_usage
from app.db import db_session
from app.db.models import ModelUsage


def test_beijing_boundaries_unknowns_multicurrency_and_future_records(isolated_env):
    now = datetime(2026, 12, 1, 17, tzinfo=timezone.utc)
    day, month, day_key, month_key = budget_periods(now)
    assert day == datetime(2026, 12, 1, 16, tzinfo=timezone.utc)
    assert month == datetime(2026, 11, 30, 16, tzinfo=timezone.utc)
    assert (day_key, month_key) == ("2026-12-02", "2026-12")
    def row(at, tokens, cost, currency="USD", known=True):
        return ModelUsage(model="m", status="succeeded", created_at=at, input_tokens=tokens, output_tokens=0, usage_known=known, cost=cost, currency=currency)
    with db_session() as db:
        db.add_all([row(day, 150, Decimal("1.25")), row(day - timedelta(seconds=1), 30, Decimal("2")),
                    row(month - timedelta(seconds=1), 50, Decimal("3"), "CNY"), row(now - timedelta(minutes=1), 999, None, known=False),
                    row(now - timedelta(minutes=2), 10, None), row(now, 1000, 100), row(now + timedelta(seconds=1), 1000, 100)])
    with db_session() as db:
        summary = summarize_usage(db, as_of=now)
    assert summary["today"]["tokens"] == 160
    assert summary["month"]["tokens"] == 190
    assert summary["total"]["tokens"] == 240
    assert summary["today"]["unknown_usage_calls"] == 1
    assert summary["today"]["unknown_cost_calls"] == 2
    assert summary["today"]["calls"] == 3
    assert summary["today"]["costs"] == {"USD": "1.25000000"}
    assert summary["total"]["costs"] == {"USD": "3.25000000", "CNY": "3.00000000"}


def test_empty_summary_and_default_periods(isolated_env):
    assert budget_periods()[0].tzinfo is not None
    with db_session() as db:
        summary = summarize_usage(db, as_of=datetime.now(timezone.utc))
    assert summary["today"]["tokens"] == 0
    assert summary["total"]["calls"] == 0
    assert summary["total"]["costs"] == {}


def test_cache_tokens_are_included_once_in_total_usage(isolated_env):
    now = datetime.now(timezone.utc)
    with db_session() as db:
        db.add(ModelUsage(model="cached", input_tokens=100, cache_read_tokens=60, output_tokens=20,
                          usage_known=True, cost=1, currency="USD", status="succeeded", created_at=now - timedelta(seconds=1)))
    with db_session() as db:
        summary = summarize_usage(db, as_of=now)
    assert summary["today"]["tokens"] == 120
