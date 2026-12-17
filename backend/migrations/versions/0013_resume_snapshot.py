"""Store redacted preparation checkpoints apart from compact public reports."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013_resume_snapshot"
down_revision = "0012_capture_scope"


def upgrade():
    op.add_column("preparation_reports", sa.Column("resume_snapshot", JSONB, nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("preparation_reports", "resume_snapshot")
