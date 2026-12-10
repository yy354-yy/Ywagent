"""M4-52 移除「资产」管理面：删除 asset_scope 表与 assistant_config.asset_scope_id。

背景：资产改为「平台自动发现 + 内部记录」，不再作为用户可见的管理对象。
本轮只删对外管理面的存储：

- drop `assistant_config.asset_scope_id`（智能体不再绑定资产范围）；
- drop `asset_scope` 表（业务/环境资产范围，仅服务授权与智能体配置使用）。

**不删** `asset` / `asset_alias` / `asset_match_pending`：探针、数据源、告警自动
发现，以及 incident/metric/risk/topology 的内部 `asset_id` 引用仍依赖这些表。
存量 `resource_grant.resource_type='ASSET'` 行同样保留（运行期数据裁剪仍在用），
服务授权页不再展示；下次对某主体做全量保存时会按缺失项置 REVOKED。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0018_drop_asset_scope"
down_revision = "m4_0017_drop_wiki_source"
branch_labels = None
depends_on = None

_AUDIT_COLS = [
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
]


def upgrade() -> None:
    op.drop_column("assistant_config", "asset_scope_id", schema="public")
    op.drop_table("asset_scope", schema="public")


def downgrade() -> None:
    """按 m3_0003 的原始结构重建空表与可空列（历史行不保留）。"""
    op.create_table(
        "asset_scope",
        sa.Column("scope_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("business", sa.String(64), nullable=True),
        sa.Column("environments_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("asset_ids_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        schema="public",
    )
    op.add_column("assistant_config",
                  sa.Column("asset_scope_id", sa.BigInteger, nullable=True),
                  schema="public")
