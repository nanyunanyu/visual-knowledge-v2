"""Persist cache-read usage and its request-time price snapshot."""
from alembic import op

revision = "0005_cached_token_billing"
down_revision = "0004_usage_reports"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE model_usage
            ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN cache_read_price_per_million NUMERIC(14, 6);
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE model_usage
            DROP COLUMN cache_read_price_per_million,
            DROP COLUMN cache_read_tokens;
    """)
