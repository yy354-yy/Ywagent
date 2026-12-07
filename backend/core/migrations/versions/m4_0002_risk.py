"""M4-05 风险预测：risk_indicator_config + risk_forecast（06 §13.8–13.9）。

- 指标配置登记取数口径（metric_def_id）、趋势窗口、预测时限、恢复阈值与资产范围；
- 预测结果一行一次预测，同一指标×资产仅保留 ACTIVE（Service 刷新该行，不堆积）；
- 仅新增两张表；downgrade 逆序删表（先删结果表）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0002_risk"
down_revision = "m4_0001_probe_upgrade"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "risk_indicator_config",
        sa.Column("indicator_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("metric_def_id", sa.BigInteger, nullable=False),
        sa.Column("asset_scope_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("trend_window_s", sa.Integer, nullable=False, server_default="3600"),
        sa.Column("forecast_horizon_s", sa.Integer, nullable=False, server_default="86400"),
        sa.Column("recover_threshold", sa.Numeric(20, 6), nullable=False,
                  server_default="90"),
        sa.Column("unit", sa.String(16), nullable=False, server_default="%"),
        sa.Column("sampling_period_s", sa.Integer, nullable=False, server_default="60"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        schema="public",
    )
    op.create_table(
        "risk_forecast",
        sa.Column("forecast_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("indicator_config_id", sa.BigInteger, nullable=False),
        sa.Column("asset_id", sa.BigInteger, nullable=False),
        sa.Column("forecast_created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("predicted_touch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("basis_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("window_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("hit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lead_time_s", sa.Integer, nullable=True),
        sa.Column("potential_impact_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        schema="public",
    )
    op.create_index("ix_risk_forecast_status", "risk_forecast", ["status"])
    op.create_index(
        "ix_risk_forecast_indicator_asset", "risk_forecast",
        ["indicator_config_id", "asset_id"])


def downgrade() -> None:
    op.drop_index("ix_risk_forecast_indicator_asset", table_name="risk_forecast")
    op.drop_index("ix_risk_forecast_status", table_name="risk_forecast")
    op.drop_table("risk_forecast", schema="public")
    op.drop_table("risk_indicator_config", schema="public")
