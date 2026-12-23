"""智能体自主查询全局开关：assistant_global_config（config_key='free_query'）。

- 新增单表 public.assistant_global_config，不修改既有表/既有数据；
- 种子行默认开启：{"enabled": true, "blocked_tables": [], "max_rows": 200, "timeout_s": 10}；
- downgrade 删除该表（升级前备份用于恢复）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0032_free_query_global_policy"
down_revision = "m4_0031_builtin_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "assistant_global_config",
        sa.Column("config_key", sa.String(64), nullable=False),
        sa.Column("value_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("created_by", sa.String(128), nullable=False, server_default="system"),
        sa.Column("updated_by", sa.String(128), nullable=False, server_default="system"),
        sa.PrimaryKeyConstraint("config_key", name="pk_assistant_global_config"),
        schema="public",
    )
    db = op.get_bind()
    db.execute(sa.text("SET LOCAL lock_timeout='5s'"))
    db.execute(sa.text("""
        INSERT INTO public.assistant_global_config
            (config_key, value_json, revision, created_by, updated_by)
        VALUES (
            'free_query',
            '{"enabled": true, "blocked_tables": [], "max_rows": 200, "timeout_s": 10}'::json,
            1,
            'system',
            'system'
        )
        ON CONFLICT (config_key) DO NOTHING
    """))


def downgrade() -> None:
    op.drop_table("assistant_global_config", schema="public")
