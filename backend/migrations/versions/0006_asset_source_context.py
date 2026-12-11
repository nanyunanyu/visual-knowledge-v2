"""Store source-page description provenance and vision-use decisions."""
from alembic import op

revision = "0006_asset_source_context"
down_revision = "0005_cached_token_billing"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE asset_source_contexts (
            asset_id TEXT PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
            raw_description TEXT NOT NULL DEFAULT '',
            source_kind TEXT NOT NULL DEFAULT 'unknown',
            source_url TEXT NOT NULL DEFAULT '',
            match_method TEXT NOT NULL DEFAULT 'unknown',
            confidence TEXT NOT NULL DEFAULT 'low',
            status TEXT NOT NULL DEFAULT 'unassessed',
            reason TEXT NOT NULL DEFAULT '',
            prompt_injected BOOLEAN NOT NULL DEFAULT false,
            last_prompt_injected_at TIMESTAMPTZ,
            evaluated_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX asset_source_context_status_idx ON asset_source_contexts (status, updated_at DESC);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE asset_source_contexts")
