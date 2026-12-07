"""M3-06 缺席规则判定状态表：absence_state（02 §5.6、06 §13.10）。

- 一行 = 一个缺席期（rule_version + asset + absence_episode_seq），UX 三列唯一；
- state 四态：SAMPLES_PRESENT / ABSENT / UNKNOWN / LATE_SAMPLE；
- last_sample_at 记数据水位，opened_at/closed_at 记缺席期起止；
- 幂等键 `rule_version:{id}:asset:{id}:absence:{seq}` 由 Service 派生（不入库）；
- 仅新增表，downgrade 删表。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m3_0004_absence_state"
down_revision = "m3_0003_config_objects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "absence_state",
        sa.Column("absence_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("rule_version_id", sa.BigInteger, nullable=False),
        sa.Column("asset_id", sa.BigInteger, nullable=False),
        sa.Column("absence_episode_seq", sa.Integer, nullable=False,
                  server_default="1"),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("last_sample_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detail_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        sa.UniqueConstraint("rule_version_id", "asset_id", "absence_episode_seq",
                            name="ux_absence_state_episode"),
        schema="public",
    )
    op.create_index("ix_absence_state_rule_asset", "absence_state",
                    ["rule_version_id", "asset_id"], schema="public")


def downgrade() -> None:
    op.drop_index("ix_absence_state_rule_asset", table_name="absence_state",
                  schema="public")
    op.drop_table("absence_state", schema="public")
