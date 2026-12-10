"""M4-55 工单域下线：删除 ticket_target / work_order / work_order_update。

背景：平台定位为「接收上游信息 → 归并 → 根因分析」，不承担下发工单；
用户确认存量工单均为测试数据，可直接删除。规则动作已改为
notify / analysis_task（见 m4_0019_notify_channel）。

删除顺序按外键：work_order_update → work_order → ticket_target。
downgrade 按 m1_0006 原结构重建空表（历史数据不恢复）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m4_0020_drop_workorder"
down_revision = "m4_0019_notify_channel"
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
    op.drop_index("ix_work_order_update_order", table_name="work_order_update", schema="public")
    op.drop_table("work_order_update", schema="public")
    op.drop_index("ix_work_order_status", table_name="work_order", schema="public")
    op.drop_index("ix_work_order_incident", table_name="work_order", schema="public")
    op.drop_table("work_order", schema="public")
    op.drop_table("ticket_target", schema="public")


def downgrade() -> None:
    op.create_table(
        "ticket_target",
        sa.Column("target_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("target_code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("channel", sa.String(16), nullable=False, server_default="BUILTIN"),
        sa.Column("params_json", sa.JSON),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("target_code", name="ux_ticket_target_code"),
        schema="public",
    )
    op.create_table(
        "work_order",
        sa.Column("work_order_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False),
        sa.Column("biz_no", sa.String(32), nullable=False),
        sa.Column("incident_id", sa.BigInteger, nullable=False),
        sa.Column("ticket_target_id", sa.BigInteger, nullable=False),
        sa.Column("purpose", sa.String(8), nullable=False, server_default="CREATE"),
        sa.Column("status", sa.String(16), nullable=False, server_default="CREATED"),
        sa.Column("severity", sa.String(16)),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("analysis_run_id", sa.BigInteger),
        sa.Column("analysis_version", sa.Integer),
        sa.Column("payload_json", sa.JSON),
        sa.Column("external_status", sa.String(64)),
        sa.Column("external_no", sa.String(128)),
        sa.Column("external_synced_at", sa.DateTime(timezone=True)),
        sa.Column("first_alert_at", sa.DateTime(timezone=True)),
        sa.Column("recovered_at", sa.DateTime(timezone=True)),
        sa.Column("biz_recovered_at", sa.DateTime(timezone=True)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        *_AUDIT_COLS,
        sa.UniqueConstraint("public_id", name="ux_work_order_public_id"),
        sa.UniqueConstraint("biz_no", name="ux_work_order_biz_no"),
        sa.UniqueConstraint("incident_id", "ticket_target_id", "purpose",
                            name="ux_work_order_main"),
        sa.ForeignKeyConstraint(["incident_id"], ["public.incident.incident_id"],
                                name="fk_work_order_incident"),
        sa.ForeignKeyConstraint(["ticket_target_id"], ["public.ticket_target.target_id"],
                                name="fk_work_order_ticket_target"),
        sa.ForeignKeyConstraint(["analysis_run_id"], ["public.analysis_run.run_id"],
                                name="fk_work_order_analysis_run"),
        schema="public",
    )
    op.create_index("ix_work_order_incident", "work_order", ["incident_id"], schema="public")
    op.create_index("ix_work_order_status", "work_order", ["status"], schema="public")
    op.create_table(
        "work_order_update",
        sa.Column("update_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("work_order_id", sa.BigInteger, nullable=False),
        sa.Column("operation", sa.String(8), nullable=False),
        sa.Column("operation_key", sa.String(320), nullable=False),
        sa.Column("analysis_version", sa.Integer),
        sa.Column("payload_json", sa.JSON),
        *_AUDIT_COLS,
        sa.UniqueConstraint("operation_key", name="ux_work_order_update_operation_key"),
        sa.ForeignKeyConstraint(["work_order_id"], ["public.work_order.work_order_id"],
                                name="fk_work_order_update_order", ondelete="CASCADE"),
        schema="public",
    )
    op.create_index("ix_work_order_update_order", "work_order_update",
                    ["work_order_id"], schema="public")
