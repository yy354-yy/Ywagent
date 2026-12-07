"""M4-01 探针远程安装/批量部署/升级回滚：probe_upgrade_history 扩展列。

- 06 §11.4 口径：history 需记录 action(UPGRADE/ROLLBACK)、operator、approval_id；
- 为支持「下发升级 → 探针回调」两阶段，增加 status(PENDING/SUCCEEDED/FAILED_ROLLBACK)；
- 仅新增列；downgrade 逆序删列（不删表、不影响既有 result 列）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0001_probe_upgrade"
down_revision = "m3_0005_report_metric"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "probe_upgrade_history",
        sa.Column("action", sa.String(16), nullable=False, server_default="UPGRADE"),
    )
    op.add_column(
        "probe_upgrade_history",
        sa.Column("operator", sa.String(128), nullable=False, server_default="system"),
    )
    op.add_column(
        "probe_upgrade_history",
        sa.Column("approval_id", sa.BigInteger, nullable=True),
    )
    op.add_column(
        "probe_upgrade_history",
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
    )
    # 既有行（如有）按 result 回填 status，避免历史记录显示 PENDING。
    op.execute(sa.text(
        "UPDATE public.probe_upgrade_history SET status = result "
        "WHERE result IS NOT NULL"
    ))


def downgrade() -> None:
    op.drop_column("probe_upgrade_history", "status")
    op.drop_column("probe_upgrade_history", "approval_id")
    op.drop_column("probe_upgrade_history", "operator")
    op.drop_column("probe_upgrade_history", "action")
