"""M4-24 探针最新采集快照：probe.latest_snapshot_json / probe.snapshot_at。

- 背景：探针心跳本来携带 load_summary（CPU/内存/磁盘），但心跳入参未接收、
  服务端也没有落库字段，管理页无法查看「这台服务器现在什么状态」。
- 本迁移只加两列：latest_snapshot_json（白名单字段的最近一次采集快照）、
  snapshot_at（该快照的接收时间）。历史数据留空，前端按「尚未上报」展示。
- 不改 probe_report 结构；上报明细仍由 probe_report 承担。
- downgrade 只删两列，不影响探针登记与凭证。

revision = "m4_0013_probe_snapshot"
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0013_probe_snapshot"
down_revision = "m4_0012_episode_asset_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("probe", sa.Column("latest_snapshot_json", sa.JSON), schema="public")
    op.add_column(
        "probe", sa.Column("snapshot_at", sa.DateTime(timezone=True)), schema="public",
    )


def downgrade() -> None:
    op.drop_column("probe", "snapshot_at", schema="public")
    op.drop_column("probe", "latest_snapshot_json", schema="public")
