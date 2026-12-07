"""M4-17 长期记忆：user_preference（用户显式设置的偏好）。

- 长期记忆只保存用户主动设置的键值，不向量化历史对话（02 §2.2、方案 §6.3）；
- (user_id, pref_key) 唯一，revision 供 UI 做 CAS；
- downgrade 只删表，不触碰会话/消息/配置数据。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0009_user_preference"
down_revision = "m4_0008_graph_connection"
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
        "user_preference",
        sa.Column("pref_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("user_id", sa.BigInteger, nullable=False),
        sa.Column("pref_key", sa.String(64), nullable=False),
        sa.Column("value_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("user_id", "pref_key", name="ux_user_preference_user_key"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("user_preference", schema="public")
