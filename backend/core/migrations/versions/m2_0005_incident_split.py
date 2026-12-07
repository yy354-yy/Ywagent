"""M1-IN-05 事件人工拆分：incident.parent_incident_id（06 §5.1 自引用、07 §2.7）。

拆分动作不是新状态（04 §4：SPLIT 是动作，不是状态），父子关系由自引用列表达：
拆分产生的新事件记 parent_incident_id = 源事件，源事件保持原状态并按剩余发作
重算。列可空（普通事件无父），并建索引支撑"某事件的全部拆分产物"查询。

排序说明：本迁移排在 M2 迁移链之后（当前 head = m2_0004_assistant），
文件名按落地顺序命名；语义归属 M1-IN-05。

回滚：删除索引与列。历史父子关系随列一并丢弃（拆分审计仍在 audit_log）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m2_0005_incident_split"
down_revision = "m2_0004_assistant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "incident",
        sa.Column("parent_incident_id", sa.BigInteger, nullable=True),
        schema="public",
    )
    op.create_foreign_key(
        "fk_incident_parent", "incident", "incident",
        ["parent_incident_id"], ["incident_id"],
        ondelete="SET NULL", source_schema="public", referent_schema="public",
    )
    op.create_index(
        "ix_incident_parent", "incident", ["parent_incident_id"], schema="public",
    )


def downgrade() -> None:
    op.drop_index("ix_incident_parent", table_name="incident", schema="public")
    op.drop_constraint("fk_incident_parent", "incident", type_="foreignkey", schema="public")
    op.drop_column("incident", "parent_incident_id", schema="public")
