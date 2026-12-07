"""M4-02 容器发布：项目/版本/环境/模板/发布/审批六表（06 §11.5–11.10）。

- 仅新增六张表与索引，不触碰既有表；
- downgrade 逆序删除（先删审批/发布，再删版本/项目等）；
- 不建外键（与既有模块口径一致，由 Service 校验引用）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0003_container"
down_revision = "m4_0002_risk"
branch_labels = None
depends_on = None


def _audit_cols() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
    ]


def upgrade() -> None:
    op.create_table(
        "container_project",
        sa.Column("project_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("registry_url", sa.String(512), nullable=False),
        sa.Column("asset_id", sa.BigInteger, nullable=True),
        sa.Column("credential_id", sa.BigInteger, nullable=True),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_audit_cols(),
        schema="public",
    )
    op.create_table(
        "container_version",
        sa.Column("version_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("project_id", sa.BigInteger, nullable=False),
        sa.Column("version_tag", sa.String(128), nullable=False),
        sa.Column("image_digest", sa.String(128), nullable=False),
        sa.Column("build_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("build_meta_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        *_audit_cols(),
        schema="public",
    )
    op.create_index("ux_container_version_project_digest", "container_version",
                    ["project_id", "image_digest"], unique=True)
    op.create_table(
        "deploy_environment",
        sa.Column("environment_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("executor_identity", sa.String(128), nullable=False),
        sa.Column("constraints_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_audit_cols(),
        schema="public",
    )
    op.create_table(
        "deploy_template",
        sa.Column("template_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("content_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        *_audit_cols(),
        schema="public",
    )
    op.create_index("ux_deploy_template_code_version", "deploy_template",
                    ["code", "version"], unique=True)
    op.create_table(
        "deployment",
        sa.Column("deployment_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("project_id", sa.BigInteger, nullable=False),
        sa.Column("version_id", sa.BigInteger, nullable=False),
        sa.Column("environment_id", sa.BigInteger, nullable=False),
        sa.Column("template_version_id", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="CREATED"),
        sa.Column("health_check_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("rollback_of_deployment_id", sa.BigInteger, nullable=True),
        sa.Column("change_event_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("checkpoint_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_audit_cols(),
        schema="public",
    )
    op.create_index("ix_deployment_status", "deployment", ["status"])
    op.create_index("ix_deployment_environment", "deployment", ["environment_id"])
    op.create_table(
        "approval_record",
        sa.Column("approval_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("approval_type", sa.String(32), nullable=False),
        sa.Column("object_type", sa.String(32), nullable=False),
        sa.Column("object_id", sa.String(64), nullable=False),
        sa.Column("applicant_id", sa.String(64), nullable=False),
        sa.Column("approver_id", sa.String(64), nullable=True),
        sa.Column("decision", sa.String(16), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("comment", sa.Text, nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        *_audit_cols(),
        schema="public",
    )
    op.create_index("ix_approval_object", "approval_record",
                    ["object_type", "object_id"])


def downgrade() -> None:
    op.drop_index("ix_approval_object", table_name="approval_record")
    op.drop_table("approval_record", schema="public")
    op.drop_index("ix_deployment_environment", table_name="deployment")
    op.drop_index("ix_deployment_status", table_name="deployment")
    op.drop_table("deployment", schema="public")
    op.drop_index("ux_deploy_template_code_version", table_name="deploy_template")
    op.drop_table("deploy_template", schema="public")
    op.drop_table("deploy_environment", schema="public")
    op.drop_index("ux_container_version_project_digest", table_name="container_version")
    op.drop_table("container_version", schema="public")
    op.drop_table("container_project", schema="public")
