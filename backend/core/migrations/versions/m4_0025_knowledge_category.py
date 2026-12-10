"""M4-64 知识库分类字典：knowledge_category + knowledge_set.category_id。

背景（用户要求）：
- 新建知识库时的「分级（公开/内部/机密）」不要了；
- 「分类」不能再是自由文本（随便输入就多一个分类，无法维护），
  改为先建分类、再在新建/编辑知识库时从下拉里选。

本迁移：
1. 建 `knowledge_category`（名称唯一、排序、启用状态、审计列）；
2. `knowledge_set` 增 `category_id`（可空，空=未分类）；
3. 把历史 `category` 文本去重灌进字典并回填 `category_id`；
4. 保留 `knowledge_set.category` 作为分类名快照（列表/搜索用），
   `grade` 列保留但不再读写（无授权语义，删列只会丢标注）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0025_knowledge_category"
down_revision = "m4_0024_job_soft_delete"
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
        "knowledge_category",
        sa.Column("category_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("name", name="ux_knowledge_category_name"),
        schema="public",
    )
    op.create_index("ix_knowledge_category_status", "knowledge_category", ["status"],
                    schema="public")
    op.add_column("knowledge_set", sa.Column("category_id", sa.BigInteger), schema="public")

    # 历史自由文本分类 → 字典（去重、去空白）+ 回填引用
    # 注意：Kingbase 在 Oracle 兼容模式下 `'' IS NULL` 为真，`<> ''` 会过滤掉所有行，
    # 因此判空必须用 length(...) > 0，不能用 `<> ''`。
    op.execute(
        """
        INSERT INTO public.knowledge_category
            (name, sort_order, status, created_at, created_by, updated_at, updated_by)
        SELECT DISTINCT btrim(category), 0, 'ACTIVE', now(), 'migration', now(), 'migration'
        FROM public.knowledge_set
        WHERE category IS NOT NULL AND length(btrim(category)) > 0
        """
    )
    op.execute(
        """
        UPDATE public.knowledge_set ks
        SET category_id = kc.category_id
        FROM public.knowledge_category kc
        WHERE ks.category IS NOT NULL AND btrim(ks.category) = kc.name
        """
    )


def downgrade() -> None:
    op.drop_column("knowledge_set", "category_id", schema="public")
    op.drop_index("ix_knowledge_category_status", table_name="knowledge_category",
                  schema="public")
    op.drop_table("knowledge_category", schema="public")
