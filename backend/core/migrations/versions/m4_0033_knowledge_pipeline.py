"""知识流水线（m4_0033）：knowledge_pipeline + knowledge_pipeline_run。

- 仅新增两张表/索引/种子，不修改任何既有表结构与数据；
- 两表之间及与既有表之间不建物理外键（仅逻辑关联 + 普通索引），避免给既有表
  增加外键/锁/删除限制；模板删除由 service 业务层保护（COMMON-1409）；
- 种子「默认知识流水线」（is_default=true / enabled=true / status=ACTIVE /
  model_route_key=NULL 平台默认 CHAT 路由 / 完整 canonical 默认策略）；
- knowledge_pipeline_run 记录每次运行的阶段/状态/决策快照/生效分段配置/错误；
- downgrade 仅按逆序删除两张新表（SET LOCAL lock_timeout，无 CASCADE），升级前
  全库逻辑备份用于恢复；run 历史随新表删除（预期）。
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "m4_0033_knowledge_pipeline"
down_revision = "m4_0032_free_query_global_policy"
branch_labels = None
depends_on = None

_AUDIT_COLS = [
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    sa.Column("created_by", sa.String(128), nullable=False, server_default="system"),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("now()")),
    sa.Column("updated_by", sa.String(128), nullable=False, server_default="system"),
]

_DEFAULT_POLICY = {
    "allowed_modes": ["GENERAL", "PARENT_CHILD"],
    "defaults": {
        "mode": "PARENT_CHILD",
        "separator_preset": "PARAGRAPH",
        "separator": "\n\n",
        "chunk_size": 128,
        "overlap": 0,
        "parent_size": 512,
    },
    "bounds": {
        "chunk_size_min": 32,
        "chunk_size_max": 4096,
        "parent_size_min": 32,
        "parent_size_max": 32768,
        "overlap_max_ratio": 0.5,
        "separator_max_length": 8,
    },
    "llm_failure_policy": "FALLBACK",
    "max_input_chars": 8000,
    "sample_max_sections": 20,
    "section_sample_chars": 300,
}


def upgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("SET LOCAL lock_timeout='5s'"))

    op.create_table(
        "knowledge_pipeline",
        sa.Column("pipeline_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.String(512)),
        sa.Column("model_route_key", sa.String(64)),
        sa.Column("enabled", sa.Boolean, nullable=False,
                  server_default=sa.text("true")),
        sa.Column("is_default", sa.Boolean, nullable=False,
                  server_default=sa.text("false")),
        sa.Column("policy_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("public_id", name="ux_knowledge_pipeline_public_id"),
        sa.UniqueConstraint("name", name="ux_knowledge_pipeline_name"),
        schema="public",
    )
    op.create_index("ix_knowledge_pipeline_enabled", "knowledge_pipeline",
                    ["enabled"], schema="public")
    op.create_index("ix_knowledge_pipeline_is_default", "knowledge_pipeline",
                    ["is_default"], schema="public")
    op.create_index("ix_knowledge_pipeline_status", "knowledge_pipeline",
                    ["status"], schema="public")

    op.create_table(
        "knowledge_pipeline_run",
        sa.Column("run_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False),
        sa.Column("pipeline_id", sa.BigInteger, nullable=False),
        sa.Column("pipeline_revision", sa.BigInteger, nullable=False,
                  server_default="1"),
        sa.Column("document_id", sa.BigInteger, nullable=False),
        sa.Column("doc_version_id", sa.BigInteger, nullable=False),
        sa.Column("job_id", sa.BigInteger),
        sa.Column("parent_run_id", sa.BigInteger),
        sa.Column("generation", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("trigger", sa.String(16), nullable=False,
                  server_default="UPLOAD"),
        sa.Column("status", sa.String(16), nullable=False,
                  server_default="RUNNING"),
        sa.Column("stage", sa.String(16), nullable=False, server_default="UPLOAD"),
        sa.Column("model_route_key", sa.String(64)),
        sa.Column("decision_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("chunk_config_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_summary", sa.Text),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("public_id", name="ux_knowledge_pipeline_run_public_id"),
        schema="public",
    )
    op.create_index("ix_knowledge_pipeline_run_pipeline_id",
                    "knowledge_pipeline_run", ["pipeline_id"], schema="public")
    op.create_index("ix_knowledge_pipeline_run_document_id",
                    "knowledge_pipeline_run", ["document_id"], schema="public")
    op.create_index("ix_knowledge_pipeline_run_doc_version_id",
                    "knowledge_pipeline_run", ["doc_version_id"], schema="public")
    op.create_index("ix_knowledge_pipeline_run_status",
                    "knowledge_pipeline_run", ["status"], schema="public")
    op.create_index("ix_knowledge_pipeline_run_parent_run_id",
                    "knowledge_pipeline_run", ["parent_run_id"], schema="public")

    # 幂等种子：默认流水线（已有同名则不重复插入）。
    # JSON 以转义后的 SQL 字面量内联，避免 alembic --sql 离线模式不替换
    # bind 参数而渲染为 CAST(NULL AS json)。
    policy_text = json.dumps(_DEFAULT_POLICY, ensure_ascii=False).replace("'", "''")
    db.execute(sa.text(f"""
        INSERT INTO public.knowledge_pipeline
            (public_id, name, description, model_route_key, enabled, is_default,
             policy_json, status, revision, created_by, updated_by)
        VALUES (
            'kp_default_000000000000001',
            '默认知识流水线',
            '系统默认知识流水线：自动规划分段配置，规划失败时回退默认配置',
            NULL,
            TRUE,
            TRUE,
            CAST('{policy_text}' AS json),
            'ACTIVE',
            1,
            'system',
            'system'
        )
        ON CONFLICT DO NOTHING
    """))


def downgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("SET LOCAL lock_timeout='5s'"))
    op.drop_table("knowledge_pipeline_run", schema="public")
    op.drop_table("knowledge_pipeline", schema="public")
