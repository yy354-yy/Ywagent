"""M4-06 菜单与导航：sys_menu。

- 菜单项由后端 MENU_REGISTRY 代码注册（route/icon/label 来自前端导航），
  本表只持久化「显隐、排序、所需权限码」，避免运行期新增不可达路由。
- MenuService.ensure_seeded 在首次读取时补齐缺失项；本迁移只建表。
- downgrade 逆序删表，不触碰既有数据。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0006_menu"
down_revision = "m4_0005_openapi"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sys_menu",
        sa.Column("menu_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("group_code", sa.String(32), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("route", sa.String(128), nullable=False),
        sa.Column("icon", sa.String(32), nullable=False, server_default="table"),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="100"),
        sa.Column("required_permission", sa.String(64), nullable=True),
        sa.Column("visible", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        schema="public",
    )
    op.create_index("ix_sys_menu_group", "sys_menu", ["group_code", "sort_order"],
                    schema="public")


def downgrade() -> None:
    op.drop_index("ix_sys_menu_group", table_name="sys_menu", schema="public")
    op.drop_table("sys_menu", schema="public")
