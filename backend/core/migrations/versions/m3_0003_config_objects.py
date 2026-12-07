"""M3-05 配置对象拆分：资产范围 / 工具集 + 智能体配置引用。

- 新增 asset_scope（业务/环境/资产范围，name 唯一，revision 供 CAS）；
- 新增 tool_set（工具清单 tools_json，name 唯一，revision 供 CAS）；
- assistant_config 增列 asset_scope_id / rule_set_id / tool_set_id（可空，引用校验在
  Service 层做 REL-1001，不建外键以避免跨模块级联）；
- 仅新增表/列，downgrade 先删列再删表。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m3_0003_config_objects"
down_revision = "m3_0002_wiki_sync"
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
    op.create_table(
        "tool_set",
        sa.Column("tool_set_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("tools_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        schema="public",
    )
    for column in ("asset_scope_id", "rule_set_id", "tool_set_id"):
        op.add_column("assistant_config",
                      sa.Column(column, sa.BigInteger, nullable=True),
                      schema="public")


def downgrade() -> None:
    for column in ("tool_set_id", "rule_set_id", "asset_scope_id"):
        op.drop_column("assistant_config", column, schema="public")
    op.drop_table("tool_set", schema="public")
    op.drop_table("asset_scope", schema="public")
