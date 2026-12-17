"""Assign ordered positions to existing asset images."""

import sqlalchemy as sa
from alembic import op

revision = "0014_asset_image_batches"
down_revision = "0013_resume_snapshot"


def upgrade():
    op.add_column("assets", sa.Column("image_position", sa.BigInteger(), nullable=True))
    op.execute("""
        WITH positions AS (
            SELECT id, row_number() OVER (ORDER BY created_at, id) AS position FROM assets
        )
        UPDATE assets SET image_position = positions.position
        FROM positions WHERE assets.id = positions.id
    """)
    op.create_unique_constraint("uq_assets_image_position", "assets", ["image_position"])


def downgrade():
    op.drop_constraint("uq_assets_image_position", "assets", type_="unique")
    op.drop_column("assets", "image_position")
