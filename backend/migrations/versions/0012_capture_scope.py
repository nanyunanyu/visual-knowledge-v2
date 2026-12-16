"""Persist image provenance and the independent per-version execution allowlist."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_capture_scope"
down_revision = "0011_site_access_block"


def upgrade():
    op.add_column("assets", sa.Column("capture", JSONB, nullable=False, server_default="{}"))
    # NULL preserves legacy activation. Empty means no execution allowed.
    op.add_column("site_adapters", sa.Column("verified_scopes", JSONB, nullable=True))


def downgrade():
    op.drop_column("site_adapters", "verified_scopes")
    op.drop_column("assets", "capture")
