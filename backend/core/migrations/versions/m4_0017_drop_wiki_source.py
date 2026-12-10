"""M4-44 移除「Wiki 同步源」功能：删除专用表 knowledge_wiki_source。

背景：该功能只对接 Confluence REST v1（`/rest/api/content`），当前部署没有
Confluence/兼容 Wiki，`knowledge_wiki_source` 长期为空表，界面术语反而干扰
「上传文档 → 切分 → 索引」的主流程。用户确认彻底删除，需要时再按本迁移的
downgrade 重建空表并恢复代码。

注意：
- 只删本功能专用表；`knowledge_document.external_ref` 与 `source='CASE_REVIEW'`
  仍被「已复核案例入库」使用，不动。
- 历史同步产生的文档（`source='WIKI_SYNC'`）在删除前已确认为 0 条；若其他环境
  有数据，删除表不会连带删文档，但文档将无法再增量更新，属预期。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0017_drop_wiki_source"
down_revision = "m4_0016_model_config_params"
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
    op.drop_table("knowledge_wiki_source", schema="public")


def downgrade() -> None:
    """按 m3_0002 的原始结构重建空表（历史行与水位不保留）。"""
    op.create_table(
        "knowledge_wiki_source",
        sa.Column("source_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("space_key", sa.String(128), nullable=False),
        sa.Column("knowledge_set_ids", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("cursor_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("credential_ref", sa.BigInteger, nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text, nullable=True),
        *_AUDIT_COLS,
        schema="public",
    )
