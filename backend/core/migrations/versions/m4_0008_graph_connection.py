"""M4-14 Neo4j 连接管理：graph_connection。

- 连接信息落库（uri/username/credential_ref/database），密码只在密钥库；
- is_default 标记运行期使用的连接（服务层保证唯一），default_build_id 为
  拓扑浏览的默认图谱（可空；不改变发布指针与诊断取数）；
- last_test_* 记录最近一次已保存连接测试结果；
- downgrade 只删表，不触碰图谱批次/发布/审计。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0008_graph_connection"
down_revision = "m4_0007_conversation_policy"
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
        "graph_connection",
        sa.Column("connection_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("uri", sa.String(256), nullable=False),
        sa.Column("username", sa.String(128), nullable=False),
        sa.Column("credential_ref", sa.String(128), nullable=False),
        sa.Column("database", sa.String(64), nullable=True),
        sa.Column("default_build_id", sa.BigInteger, nullable=True),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("last_test_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_ok", sa.Boolean, nullable=True),
        sa.Column("last_test_error", sa.String(512), nullable=True),
        sa.Column("last_test_latency_ms", sa.Integer, nullable=True),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        schema="public",
    )
    op.create_index("ix_graph_connection_default", "graph_connection",
                    ["is_default", "status"], schema="public")


def downgrade() -> None:
    op.drop_index("ix_graph_connection_default", table_name="graph_connection",
                  schema="public")
    op.drop_table("graph_connection", schema="public")
