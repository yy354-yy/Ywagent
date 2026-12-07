"""M4-13 对话策略：assistant_config 增加 conversation_policy_json。

- 只新增一列 JSON，默认 {}，由 Service 层按 shared/conversation_policy.py 目录补默认值；
- 不建独立 conversation_policy 表：助手默认策略随发布快照版本化，单会话覆盖
  落在既有 session_state.dynamic_state_json，不新增结构；
- downgrade 只删列，不触碰已有配置与发布记录。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0007_conversation_policy"
down_revision = "m4_0006_menu"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "assistant_config",
        sa.Column("conversation_policy_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("assistant_config", "conversation_policy_json", schema="public")
