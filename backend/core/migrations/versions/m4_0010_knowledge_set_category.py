"""M4-20 知识库目录：knowledge_set 增加分类/分级。

- `category`：知识库分类（如“运维手册”“故障案例”“制度规范”），自由文本；
- `grade`：知识库分级（PUBLIC 公开 / INTERNAL 内部 / CONFIDENTIAL 机密），
  默认 INTERNAL；仅作可见性标注与筛选，数据授权仍按整个知识库（resource_grant）；
- downgrade 只删两列，不影响成员与文档。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0010_knowledge_set_category"
down_revision = "m4_0009_user_preference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_set",
        sa.Column("category", sa.String(64), nullable=True),
        schema="public",
    )
    op.add_column(
        "knowledge_set",
        sa.Column("grade", sa.String(16), nullable=False,
                  server_default="INTERNAL"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_column("knowledge_set", "grade", schema="public")
    op.drop_column("knowledge_set", "category", schema="public")
