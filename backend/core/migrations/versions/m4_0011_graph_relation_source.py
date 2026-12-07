"""M4-21 图谱关系接入：graph_relation_source（库表/接口 → 关系映射）。

- 一条记录 = 一个可复用的关系来源：数据源 + 取数配置 + 字段映射；
- 只保存配置，不保存业务数据行；每次预览/构建实时读取，最多 500 行；
- downgrade 只删表，不影响已发布的图谱批次。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0011_graph_relation_source"
down_revision = "m4_0010_knowledge_set_category"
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
        "graph_relation_source",
        sa.Column("relation_source_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("datasource_id", sa.BigInteger, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("config_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("mapping_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        schema="public",
    )
    op.create_index(
        "ix_graph_relation_source_datasource",
        "graph_relation_source", ["datasource_id"], schema="public",
    )


def downgrade() -> None:
    op.drop_index("ix_graph_relation_source_datasource",
                  table_name="graph_relation_source", schema="public")
    op.drop_table("graph_relation_source", schema="public")
