"""Persist per-asset results for AI batch jobs."""
from alembic import op

revision = "0007_ai_batch_items"
down_revision = "0006_asset_source_context"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE ai_batch_items (
            batch_id TEXT NOT NULL REFERENCES ai_batch_jobs(id) ON DELETE CASCADE,
            asset_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            result_state TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (batch_id, asset_id)
        );
        CREATE INDEX ai_batch_items_batch_status_idx ON ai_batch_items (batch_id, status, created_at, asset_id);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE ai_batch_items")
