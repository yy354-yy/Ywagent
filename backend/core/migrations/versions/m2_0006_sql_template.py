"""M2-AG-06 只读 SQL 模板表：sql_query_template（06 §12.15）。

- 只存管理员预置的参数化单条 SELECT；执行侧强制只读账号、参数绑定、
  语句超时、max_rows 截断与脱敏列掩码（02 §3.4）。
- 仅新增表，不改既有表；downgrade 直接删表，代码侧无数据迁移依赖。
- datasource FK 使用 RESTRICT：仍有模板引用时不允许删除数据源。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m2_0006_sql_template"
down_revision = "m2_0005_incident_split"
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
        "sql_query_template",
        sa.Column("template_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("datasource_id", sa.BigInteger, nullable=False),
        sa.Column("sql_text", sa.Text, nullable=False),
        sa.Column("params_schema_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("max_rows", sa.Integer, nullable=False, server_default="200"),
        sa.Column("timeout_s", sa.Integer, nullable=False, server_default="10"),
        sa.Column("mask_columns_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("status", sa.String(16), nullable=False, server_default="DRAFT"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.ForeignKeyConstraint(
            ["datasource_id"], ["public.datasource.datasource_id"],
            name="fk_sql_query_template_datasource", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("public_id", name="ux_sql_query_template_public_id"),
        sa.UniqueConstraint("code", name="ux_sql_query_template_code"),
        schema="public",
    )
    op.create_index(
        "ix_sql_query_template_ds_status", "sql_query_template",
        ["datasource_id", "status"], schema="public",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sql_query_template_ds_status", table_name="sql_query_template",
        schema="public",
    )
    op.drop_table("sql_query_template", schema="public")
