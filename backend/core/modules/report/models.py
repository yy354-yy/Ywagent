"""report 域 ORM 模型（M3-09；03 §18 六项口径由配置表驱动）。

report_metric：每一项报表口径一行（code 唯一），formula_json 存放口径声明
（时间基准/分组维度/计算说明），Service 按 code 分派计算，不把阈值与 SQL
硬编码进页面或报表代码。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class ReportBase(DeclarativeBase):
    pass


class ReportMetric(ReportBase):
    """report_metric（M3-09；六项报表口径登记）。"""

    __tablename__ = "report_metric"

    metric_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(String(512))
    unit: Mapped[str] = mapped_column(String(32), default="count")
    # 口径声明：{basis, group_by, denom, note}
    formula_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
