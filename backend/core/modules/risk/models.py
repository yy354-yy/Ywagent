"""risk 域 ORM 模型（M4-05；06 §13.8–13.9）。

- risk_indicator_config：一项风险指标（磁盘容量/连接池等）的取数、趋势窗口、
  预测时限、恢复阈值与资产范围；口径不写死在预测代码里。
- risk_forecast：一次预测结果（预计触线时间、依据、窗口、命中/误报/过期），
  同一指标×资产仅保留一条 ACTIVE，刷新时更新该行（不重复堆积）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Integer, Numeric, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class RiskBase(DeclarativeBase):
    pass


class RiskIndicatorConfig(RiskBase):
    """risk_indicator_config（06 §13.8）。"""

    __tablename__ = "risk_indicator_config"

    indicator_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    metric_def_id: Mapped[int] = mapped_column(BigInteger)
    # {"business": "...", "environment": "...", "asset_ids": [1,2]}
    asset_scope_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    trend_window_s: Mapped[int] = mapped_column(Integer, default=3600)
    forecast_horizon_s: Mapped[int] = mapped_column(Integer, default=86400)
    recover_threshold: Mapped[float] = mapped_column(Numeric(20, 6), default=90)
    unit: Mapped[str] = mapped_column(String(16), default="%")
    sampling_period_s: Mapped[int] = mapped_column(Integer, default=60)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class RiskForecast(RiskBase):
    """risk_forecast（06 §13.9）。"""

    __tablename__ = "risk_forecast"

    forecast_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    indicator_config_id: Mapped[int] = mapped_column(BigInteger)
    asset_id: Mapped[int] = mapped_column(BigInteger)
    forecast_created_at: Mapped[datetime] = mapped_column(default=utcnow)
    predicted_touch_at: Mapped[datetime | None] = mapped_column()
    basis_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    window_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # ACTIVE/HIT/MISSED/EXPIRED
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    hit_at: Mapped[datetime | None] = mapped_column()
    lead_time_s: Mapped[int | None] = mapped_column(Integer)
    potential_impact_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
