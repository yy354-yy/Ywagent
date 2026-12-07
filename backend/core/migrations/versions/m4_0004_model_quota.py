"""M4-04 用量配额与高级路由：model_quota + model_route 回退/配额引用 + usage_log 归属。

- 新增 model_quota（按 USER/APP 主体限额：并发、日 token、QPS、告警阈值）；
- model_route 增 fallback_config_id（主路由熔断时回退）与 quota_ref（配额引用）；
- usage_log 增 user_id/app_ref/api_key_id（开放 API 归属与按主体计量）；
- 仅新增表/列；downgrade 逆序删除，不触碰既有数据。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0004_model_quota"
down_revision = "m4_0003_container"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_quota",
        sa.Column("quota_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("subject_type", sa.String(16), nullable=False),
        sa.Column("subject_ref", sa.String(128), nullable=False),
        sa.Column("max_concurrency", sa.Integer, nullable=False, server_default="2"),
        sa.Column("daily_token_limit", sa.BigInteger, nullable=True),
        sa.Column("qps_limit", sa.Integer, nullable=True),
        sa.Column("alert_threshold_pct", sa.Integer, nullable=False,
                  server_default="80"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        sa.UniqueConstraint("subject_type", "subject_ref",
                            name="ux_model_quota_subject"),
        schema="public",
    )
    op.add_column("model_route", sa.Column("fallback_config_id", sa.BigInteger,
                                           nullable=True), schema="public")
    op.add_column("model_route", sa.Column("quota_ref", sa.String(128),
                                           nullable=True), schema="public")
    op.add_column("usage_log", sa.Column("user_id", sa.BigInteger,
                                         nullable=True), schema="public")
    op.add_column("usage_log", sa.Column("app_ref", sa.String(128),
                                         nullable=True), schema="public")
    op.add_column("usage_log", sa.Column("api_key_id", sa.BigInteger,
                                         nullable=True), schema="public")


def downgrade() -> None:
    op.drop_column("usage_log", "api_key_id", schema="public")
    op.drop_column("usage_log", "app_ref", schema="public")
    op.drop_column("usage_log", "user_id", schema="public")
    op.drop_column("model_route", "quota_ref", schema="public")
    op.drop_column("model_route", "fallback_config_id", schema="public")
    op.drop_table("model_quota", schema="public")
