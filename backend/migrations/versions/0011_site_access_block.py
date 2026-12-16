"""Track access barriers independently of collection progress."""
import sqlalchemy as sa
from alembic import op

revision = "0011_site_access_block"
down_revision = "0010_connection_billing"


def upgrade() -> None:
    op.add_column("sites", sa.Column("access_block_reason", sa.Text(), server_default="", nullable=False))
    op.execute(sa.text("""
        UPDATE sites
        SET access_block_reason = CASE
            WHEN last_error LIKE '站点需要登录或人工接入：%' THEN last_error
            ELSE exhaustion_reason
        END
        WHERE deleted_at IS NULL AND (
            last_error LIKE '站点需要登录或人工接入：%'
            OR exhaustion_reason ~ '^(遇访问限制暂停：)?(login|captcha|paywall): '
        )
    """))
    # An older author job used the same error for manual gates and no-image mapping results.
    op.execute(sa.text("""
        UPDATE sites AS site
        SET access_block_reason = site.last_error
        WHERE site.deleted_at IS NULL AND site.access_block_reason = ''
          AND site.last_error = '站点存在实际访问门禁，已保留探测报告'
          AND EXISTS (
              SELECT 1 FROM preparation_reports AS report
              WHERE report.site_id = site.id
                AND report.data -> 'manifest' ->> 'status' = 'manual'
                AND report.job_id = (
                    SELECT job.id FROM jobs AS job
                    WHERE job.site_id = site.id AND job.kind IN ('site_map', 'site_author', 'site_verify')
                    ORDER BY job.created_at DESC, job.id DESC
                    LIMIT 1
                )
          )
    """))


def downgrade() -> None:
    op.drop_column("sites", "access_block_reason")
