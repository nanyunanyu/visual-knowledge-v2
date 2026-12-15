"""Durable preparation receipts and explicit legacy verification policy."""
from alembic import op

revision = "0009_collector_preparation"
down_revision = "0008_model_call_logs"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE site_adapters ADD COLUMN verification_policy_version INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE site_adapters ALTER COLUMN verification_policy_version SET DEFAULT 2;
        CREATE TABLE preparation_reports (
            id TEXT PRIMARY KEY,
            site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL DEFAULT '',
            adapter_id TEXT REFERENCES site_adapters(id) ON DELETE SET NULL,
            status TEXT NOT NULL DEFAULT 'running',
            data JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX ix_preparation_reports_site_id ON preparation_reports(site_id, created_at DESC);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE preparation_reports; ALTER TABLE site_adapters DROP COLUMN verification_policy_version;")
