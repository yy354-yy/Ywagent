"""智能体文件生成产物表 agent_artifact（Item68）。

- 新增 public.agent_artifact：产物元数据 + 私有 MinIO 对象键 + run/tool_invocation/
  conversation/message 关联；不修改既有表，不触碰 m4_0033_knowledge_pipeline 对象。
- 迁移链：m4_0033_knowledge_pipeline -> m4_0034_agent_artifacts（单 head）。
- downgrade 删除本表与索引。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0034_agent_artifacts"
down_revision = "m4_0033_knowledge_pipeline"
branch_labels = None
depends_on = None

_AUDIT_COLS = [
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    sa.Column("created_by", sa.String(128), nullable=False, server_default="system"),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    sa.Column("updated_by", sa.String(128), nullable=False, server_default="system"),
]


def upgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("SET LOCAL lock_timeout='5s'"))
    op.create_table(
        "agent_artifact",
        sa.Column("artifact_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False),
        sa.Column("run_id", sa.BigInteger, nullable=True),
        sa.Column("tool_invocation_id", sa.BigInteger, nullable=True),
        sa.Column("conversation_id", sa.BigInteger, nullable=True),
        sa.Column("message_id", sa.BigInteger, nullable=True),
        sa.Column("user_id", sa.BigInteger, nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("extension", sa.String(16), nullable=False),
        sa.Column("content_type", sa.String(160), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("bucket", sa.String(64), nullable=False, server_default="agent-artifacts"),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("public_id", name="ux_agent_artifact_public_id"),
        schema="public",
    )
    op.create_index("ix_agent_artifact_run_id", "agent_artifact", ["run_id"],
                    schema="public")
    op.create_index("ix_agent_artifact_tool_invocation_id", "agent_artifact",
                    ["tool_invocation_id"], schema="public")
    op.create_index("ix_agent_artifact_conversation_id", "agent_artifact",
                    ["conversation_id"], schema="public")
    op.create_index("ix_agent_artifact_message_id", "agent_artifact", ["message_id"],
                    schema="public")
    op.create_index("ix_agent_artifact_user_id", "agent_artifact", ["user_id"],
                    schema="public")


def downgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("SET LOCAL lock_timeout='5s'"))
    op.drop_table("agent_artifact", schema="public")
