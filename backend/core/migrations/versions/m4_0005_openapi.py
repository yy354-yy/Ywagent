"""M4-03 开放 API / 内嵌令牌：sys_api_key + embed_token。

- sys_api_key（06 §3.7）：开放 API 调用身份；只存 SHA-256，明文仅签发时返回一次；
  scopes 为权限码快照，perm_version 支撑 APP 授权变更后的即时失效。
- embed_token（07 §5）：iframe/JS SDK 短时令牌；限 Origin、限范围、可撤销；
  审计只记 public_id/前缀，不落令牌本身。
- 仅新增表；downgrade 逆序删除，不触碰既有数据。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0005_openapi"
down_revision = "m4_0004_model_quota"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sys_api_key",
        sa.Column("api_key_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("key_prefix", sa.String(12), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("owner_user_id", sa.BigInteger, nullable=True),
        sa.Column("owner_app", sa.String(64), nullable=True),
        sa.Column("scopes_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("assistant_ref", sa.String(128), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("perm_version", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        schema="public",
    )
    op.create_index("ix_sys_api_key_owner_app", "sys_api_key", ["owner_app"],
                    schema="public")
    op.create_index("ix_sys_api_key_expires_at", "sys_api_key", ["expires_at"],
                    schema="public")

    op.create_table(
        "embed_token",
        sa.Column("embed_token_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("assistant_ref", sa.String(128), nullable=False),
        sa.Column("origins_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("scopes_json", sa.JSON, nullable=False,
                  server_default=sa.text("'[]'::json")),
        sa.Column("issued_by_user_id", sa.BigInteger, nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        schema="public",
    )
    op.create_index("ix_embed_token_expires_at", "embed_token", ["expires_at"],
                    schema="public")
    op.create_index("ix_embed_token_assistant_ref", "embed_token", ["assistant_ref"],
                    schema="public")


def downgrade() -> None:
    op.drop_index("ix_embed_token_assistant_ref", table_name="embed_token",
                  schema="public")
    op.drop_index("ix_embed_token_expires_at", table_name="embed_token",
                  schema="public")
    op.drop_table("embed_token", schema="public")
    op.drop_index("ix_sys_api_key_expires_at", table_name="sys_api_key", schema="public")
    op.drop_index("ix_sys_api_key_owner_app", table_name="sys_api_key", schema="public")
    op.drop_table("sys_api_key", schema="public")
