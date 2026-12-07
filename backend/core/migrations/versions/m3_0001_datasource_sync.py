"""M3-01 数据源增量同步水位表：datasource_sync_state（06 §2.1）。

- 每个同步流一行，UX(datasource_id, stream_key)；cursor_json 存复合游标
  （更新时间+主键）与全量对比摘要，last_success_at 只在成功推进后更新。
- 仅新增表，不改既有表；downgrade 直接删表。
- 数据源删除时级联删除水位（同步流随数据源消失）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m3_0001_datasource_sync"
down_revision = "m2_0006_sql_template"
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
        "datasource_sync_state",
        sa.Column("sync_state_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("datasource_id", sa.BigInteger, nullable=False),
        sa.Column("stream_key", sa.String(64), nullable=False),
        sa.Column("cursor_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        *_AUDIT_COLS,
        sa.ForeignKeyConstraint(
            ["datasource_id"], ["public.datasource.datasource_id"],
            name="fk_datasource_sync_state_datasource", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("datasource_id", "stream_key",
                            name="ux_datasource_sync_state_ds_stream"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("datasource_sync_state", schema="public")
