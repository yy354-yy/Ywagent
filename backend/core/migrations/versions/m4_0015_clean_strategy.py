"""M4-39 知识加工：knowledge_clean_strategy（可维护的清洗 / 语义分段策略）。

- 背景：清洗能力原来只有 4 个硬编码枚举（NONE/BASIC/STANDARD/CUSTOM），
  自定义规则也只能在单次上传里内联填写，无法沉淀、复用与预览。
- 本迁移新增策略表：
  - steps_json：有序步骤数组（NORMALIZE/HTML_MD/EXCLUDE_LINES/REGEX_REPLACE/
    LLM_CLEAN/LLM_SPLIT），LLM 步骤按模型路由选择器调用；
  - llm_failure_policy：LLM 失败时 FALLBACK（保留规则清洗结果）或 FAIL（整篇失败重试）；
  - status/revision：停用与 CAS 更新。
- 上传文档时把策略快照写入 document_version.parse_meta_json，历史版本不受策略修改影响。
- downgrade 只删表，不改文档/版本/分段数据。

revision = "m4_0015_clean_strategy"
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0015_clean_strategy"
down_revision = "m4_0014_asset_discovery"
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
        "knowledge_clean_strategy",
        sa.Column("clean_strategy_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.String(512), nullable=True),
        sa.Column("steps_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("llm_failure_policy", sa.String(16), nullable=False,
                  server_default="FALLBACK"),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("public_id", name="ux_knowledge_clean_strategy_public_id"),
        sa.UniqueConstraint("name", name="ux_knowledge_clean_strategy_name"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("knowledge_clean_strategy", schema="public")
