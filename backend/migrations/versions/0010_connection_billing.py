"""Record the actual connection used by new model calls and usage rows."""
import sqlalchemy as sa
from alembic import op

revision = "0010_connection_billing"
down_revision = "0009_collector_preparation"


def upgrade() -> None:
    op.add_column("model_call_logs", sa.Column("provider_connection_id", sa.Text(), nullable=True))
    op.add_column("model_call_logs", sa.Column("provider_connection_name", sa.Text(), nullable=True))
    op.add_column("model_usage", sa.Column("provider_connection_id", sa.Text(), nullable=True))
    op.create_index("ix_model_call_connection_time", "model_call_logs", ["provider_connection_id", "started_at"],
                    postgresql_where=sa.text("provider_connection_id IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_model_call_connection_time", table_name="model_call_logs")
    op.drop_column("model_usage", "provider_connection_id")
    op.drop_column("model_call_logs", "provider_connection_name")
    op.drop_column("model_call_logs", "provider_connection_id")
