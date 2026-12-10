"""M4-56 资产域彻底下线：删除 asset / asset_alias / asset_match_pending。

背景：
- 用户确认平台不维护资产台账，资产不再人工登记，也不再自动发现；
- 告警、指标、风险、缺席规则与图谱统一改用稳定对象标识
  `object_id(external_key, source_type)`（见 `backend/shared/identity/object_key.py`）；
- `alert_episode.asset_id` / `metric_sample.asset_id` / `risk_forecast.asset_id` /
  `absence_state.asset_id` 均保留列，值改为该哈希 id，不做外键，因此删表不影响历史数据。

顺序：先删子表（alias/pending，外键指向 asset）再删 asset。
downgrade 按 m1_0008 + m4_0014 的结构重建三张空表（不恢复历史行）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0023_drop_asset"
down_revision = "m4_0022_ingest_permission"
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
    op.drop_index("ix_asset_pending_status", table_name="asset_match_pending",
                  schema="public")
    op.drop_table("asset_match_pending", schema="public")
    op.drop_index("ix_asset_alias_asset", table_name="asset_alias", schema="public")
    op.drop_table("asset_alias", schema="public")
    op.drop_index("ix_asset_status", table_name="asset", schema="public")
    op.drop_index("ix_asset_type_env", table_name="asset", schema="public")
    op.drop_table("asset", schema="public")


def downgrade() -> None:
    op.create_table(
        "asset",
        sa.Column("asset_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False),
        sa.Column("asset_type", sa.String(32), nullable=False),
        sa.Column("name", sa.String(256), nullable=False),
        sa.Column("environment", sa.String(64), nullable=False, server_default="default"),
        sa.Column("business", sa.String(128)),
        sa.Column("source_type", sa.String(64), nullable=False),
        sa.Column("external_key", sa.String(256), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("managed_by", sa.String(128)),
        sa.Column("located_in", sa.String(128)),
        sa.Column("build_id", sa.BigInteger),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("origin", sa.String(32)),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
        sa.Column("attrs_json", sa.JSON),
        sa.Column("locked_fields_json", sa.JSON),
        *_AUDIT_COLS,
        sa.UniqueConstraint("public_id", name="ux_asset_public_id"),
        sa.UniqueConstraint("source_type", "external_key", "environment",
                            name="ux_asset_source_ext_env"),
        schema="public",
    )
    op.create_index("ix_asset_type_env", "asset", ["asset_type", "environment"],
                    schema="public")
    op.create_index("ix_asset_status", "asset", ["status"], schema="public")

    op.create_table(
        "asset_alias",
        sa.Column("alias_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("asset_id", sa.BigInteger, nullable=False),
        sa.Column("alias", sa.String(256), nullable=False),
        sa.Column("source_type", sa.String(64), nullable=False),
        *_AUDIT_COLS,
        sa.UniqueConstraint("alias", "source_type", name="ux_asset_alias_alias_source"),
        sa.ForeignKeyConstraint(["asset_id"], ["public.asset.asset_id"],
                                name="fk_asset_alias_asset"),
        schema="public",
    )
    op.create_index("ix_asset_alias_asset", "asset_alias", ["asset_id"], schema="public")

    op.create_table(
        "asset_match_pending",
        sa.Column("pending_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("source_type", sa.String(64), nullable=False),
        sa.Column("external_key", sa.String(256), nullable=False),
        sa.Column("environment", sa.String(64), nullable=False, server_default="default"),
        sa.Column("raw_json", sa.JSON),
        sa.Column("reason", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("resolved_asset_id", sa.BigInteger),
        *_AUDIT_COLS,
        sa.ForeignKeyConstraint(["resolved_asset_id"], ["public.asset.asset_id"],
                                name="fk_asset_pending_asset"),
        schema="public",
    )
    op.create_index("ix_asset_pending_status", "asset_match_pending", ["status"],
                    schema="public")
