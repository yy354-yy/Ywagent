"""M4-55 规则动作改造：新增 notify_channel（Webhook 通知渠道）。

背景：平台不再下发工单，规则命中后的动作改为「通知 + 生成分析任务」。
通知渠道只存"往哪里发"；投递由 outbox(purpose=NOTIFY) 完成，结果留在 outbox。

后续 m4_0020_drop_workorder 删除 ticket_target / work_order / work_order_update。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0019_notify_channel"
down_revision = "m4_0018_drop_asset_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notify_channel",
        sa.Column("channel_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("type", sa.String(16), nullable=False, server_default="HTTP"),
        sa.Column("url", sa.String(512), nullable=False),
        sa.Column("headers_json", sa.JSON, nullable=True),
        sa.Column("secret_ref", sa.BigInteger, nullable=True),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("notify_channel", schema="public")
