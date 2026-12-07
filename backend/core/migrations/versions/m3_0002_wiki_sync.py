"""M3-04 Wiki 增量同步源与案例入库外部键。

- 新增 knowledge_wiki_source：每个 Wiki 空间一行，cursor_json 存增量水位
  （last_updated_at / last_page_id），status 控制启停，revision 供 CAS；
- knowledge_document 增列 external_ref（WIKI_SYNC 的 space:page_id / CASE_REVIEW 的
  review:{id}），并加 (source, external_ref) 唯一索引，保证同一外部对象只入库一次；
- 仅新增表/列，downgrade 先删索引与列再删表。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m3_0002_wiki_sync"
down_revision = "m3_0001_datasource_sync"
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
    op.add_column("knowledge_document",
                  sa.Column("external_ref", sa.String(160), nullable=True),
                  schema="public")
    op.create_index(
        "ux_knowledge_document_source_ref", "knowledge_document",
        ["source", "external_ref"], unique=True, schema="public",
    )


def downgrade() -> None:
    op.drop_index("ux_knowledge_document_source_ref",
                  table_name="knowledge_document", schema="public")
    op.drop_column("knowledge_document", "external_ref", schema="public")
    op.drop_table("knowledge_wiki_source", schema="public")
