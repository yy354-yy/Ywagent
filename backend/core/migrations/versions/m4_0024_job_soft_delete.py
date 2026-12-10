"""M4-63 任务中心可追溯：job 软删除（deleted_at / deleted_by）。

背景：
- 用户反馈「做过很多任务，重启服务或不知何故任务中心没有数据」；
- 排查确认启动/bootstrap/beat/测试清理都不删 job，唯一删除路径是
  `DELETE /api/v1/jobs/{id}` 与 `POST /api/v1/jobs/batch-delete`，
  但删除动作此前不写审计，且为物理删除，误删即不可恢复。

本迁移只加列与索引，不改存量行（存量行 deleted_at 为 NULL，即「未删除」）：
- deleted_at：软删除时间，列表默认过滤；
- deleted_by：删除人（审计兜底，主审计在 audit_log）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0024_job_soft_delete"
down_revision = "m4_0023_drop_asset"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job", sa.Column("deleted_at", sa.DateTime(timezone=True)), schema="public")
    op.add_column("job", sa.Column("deleted_by", sa.String(64)), schema="public")
    op.create_index("ix_job_deleted_at", "job", ["deleted_at"], schema="public")


def downgrade() -> None:
    op.drop_index("ix_job_deleted_at", table_name="job", schema="public")
    op.drop_column("job", "deleted_by", schema="public")
    op.drop_column("job", "deleted_at", schema="public")
