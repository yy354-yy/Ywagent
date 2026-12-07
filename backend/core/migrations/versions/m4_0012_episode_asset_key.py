"""M4-22 事件资产图谱键：alert_episode.asset_external_key（可回溯原始资产键）。

- 归并写入首条告警 asset_ref.external_key（资产未登记时也能做图谱取证）；
- downgrade 删列。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0012_episode_asset_key"
down_revision = "m4_0011_graph_relation_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "alert_episode",
        sa.Column("asset_external_key", sa.String(256), nullable=True),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("alert_episode", "asset_external_key", schema="public")
