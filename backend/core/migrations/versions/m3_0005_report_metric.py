"""M3-09 报表口径配置表：report_metric（03 §18 六项，口径表驱动）。

- 一行 = 一项报表口径（code 唯一），formula_json 声明时间基准/分组/分母；
- 升级时种子六项口径（根因分布/规则命中频次/已复核判准率/漏判/平均恢复时长/通知降噪率）；
- 仅新增表；downgrade 删表（种子随表删除，无残留）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "m3_0005_report_metric"
down_revision = "m3_0004_absence_state"
branch_labels = None
depends_on = None

_SEEDS: tuple[tuple[str, str, str, str, str], ...] = (
    ("root_cause_distribution", "根因分布", "count",
     "已复核事件按最终原因分组；待查/未复核单列；复合原因单列",
     '{"basis":"created_at","group_by":["review.cause_code"],'
     '"denom":"reviewed_incidents","note":"composite=含 +/;/& 的 cause_code"}'),
    ("rule_hit_frequency", "规则命中频次", "count",
     "周期内按事件×规则版本去重计命中，另计执行量；重算不放大频次",
     '{"basis":"analysis_run.created_at","group_by":["rule_version_id"],'
     '"denom":"analysis_runs","note":"hits=count(distinct incident_id)"}'),
    ("review_accuracy", "已复核判准率", "ratio",
     "复核正确命中数/已复核命中数；展示覆盖率与样本数；分母为零显示无样本",
     '{"basis":"incident.created_at","group_by":["rule_version_id"],'
     '"denom":"reviewed_incidents_with_run","note":"correct=conclusion_code==cause_code"}'),
    ("missed_detection", "漏判", "count",
     "有人工标注适用故障样本中未识别数，按场景与版本拆分",
     '{"basis":"incident.created_at","group_by":["business","rule_version_id"],'
     '"denom":"reviewed_incidents_with_run","note":"missed=conclusion_code!=cause_code 或结论为 INSUFFICIENT/NORMAL"}'),
    ("mttr", "平均恢复时长", "seconds",
     "恢复时刻−首次告警时刻；均值/P95/样本数；未恢复单列",
     '{"basis":"incident.first_alert_at","group_by":[],'
     '"denom":"recovered_incidents","note":"unresolved=recovered_at 为空"}'),
    ("notification_dedup_rate", "通知降噪率", "ratio",
     "受抑制可通知次数/抑制前可通知次数；投递重试不计入分母",
     '{"basis":"alert_episode.first_triggered_at","group_by":[],'
     '"denom":"sum(trigger_count)","note":"delivered=episodes，suppressed=trigger_count-1 累加"}'),
)


def upgrade() -> None:
    op.create_table(
        "report_metric",
        sa.Column("metric_id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("public_id", sa.String(26), nullable=False, unique=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.String(512), nullable=True),
        sa.Column("unit", sa.String(32), nullable=False, server_default="count"),
        sa.Column("formula_json", sa.JSON, nullable=False,
                  server_default=sa.text("'{}'::json")),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("revision", sa.BigInteger, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("created_by", sa.String(64), nullable=False, server_default="system"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_by", sa.String(64), nullable=False, server_default="system"),
        schema="public",
    )
    for i, (code, name, unit, desc, formula) in enumerate(_SEEDS, start=1):
        op.execute(sa.text(
            "INSERT INTO public.report_metric (public_id, code, name, description, "
            "unit, formula_json, status, revision, created_by, updated_by) "
            "VALUES (:p, :c, :n, :d, :u, CAST(:f AS JSON), 'ACTIVE', 1, 'migration', 'migration')"
        ).bindparams(p=f"M3RPT{i:019d}", c=code, n=name, d=desc, u=unit, f=formula))


def downgrade() -> None:
    op.drop_table("report_metric", schema="public")
