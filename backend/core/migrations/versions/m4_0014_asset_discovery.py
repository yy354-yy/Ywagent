"""M4-27 资产自动发现：asset.origin / last_seen_at / attrs_json / locked_fields_json。

- 背景：资产原来只能人工登记，维护成本高。改为由探针、数据源、CMDB 导入等
  数据源自动写入；人工只做纠错，且纠错过的字段不被自动同步覆盖。
- 新增列：
  - origin：发现渠道（PROBE / DATASOURCE / ALERT / CMDB / MANUAL）。
  - last_seen_at：最近一次被数据源「看到」的时间（判断资产是否还在线/有效）。
  - attrs_json：自动采集到的属性快照（IP、架构、端口、库名等）。
  - locked_fields_json：人工修正过的字段名清单，自动同步跳过这些字段。
- 历史数据：已有资产全部来自图谱 YAML 导入（build_id 非空）或手工登记，
  按此回填 origin，last_seen_at 留空。
- downgrade 只删四列，不触碰资产行与别名。

revision = "m4_0014_asset_discovery"
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0014_asset_discovery"
down_revision = "m4_0013_probe_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "asset", sa.Column("origin", sa.String(32), nullable=True), schema="public",
    )
    op.add_column(
        "asset",
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        schema="public",
    )
    op.add_column("asset", sa.Column("attrs_json", sa.JSON, nullable=True), schema="public")
    op.add_column(
        "asset", sa.Column("locked_fields_json", sa.JSON, nullable=True), schema="public",
    )
    # 历史回填：图谱导入的资产记为 CMDB，其余记为人工登记。
    op.execute(
        "UPDATE asset SET origin = 'CMDB' "
        "WHERE origin IS NULL AND build_id IS NOT NULL"
    )
    op.execute("UPDATE asset SET origin = 'MANUAL' WHERE origin IS NULL")


def downgrade() -> None:
    op.drop_column("asset", "locked_fields_json", schema="public")
    op.drop_column("asset", "attrs_json", schema="public")
    op.drop_column("asset", "last_seen_at", schema="public")
    op.drop_column("asset", "origin", schema="public")
