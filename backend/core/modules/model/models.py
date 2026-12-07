"""model 域扩展 ORM（M4-04；06 §12.6）。

- model_quota：按主体（USER/APP）的并发、日 token、QPS 限额与告警阈值；
- 其余模型表（provider/config/route/prompt/usage）在 engine 层就地映射
  （`core/engines/model_gateway/models.py`），本模块只经 Service 访问。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class ModelBase(DeclarativeBase):
    pass


class ModelQuota(ModelBase):
    """model_quota（06 §12.6）。"""

    __tablename__ = "model_quota"

    quota_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    subject_type: Mapped[str] = mapped_column(String(16))   # USER / APP
    subject_ref: Mapped[str] = mapped_column(String(128))
    max_concurrency: Mapped[int] = mapped_column(Integer, default=2)
    daily_token_limit: Mapped[int | None] = mapped_column(BigInteger)
    qps_limit: Mapped[int | None] = mapped_column(Integer)
    alert_threshold_pct: Mapped[int] = mapped_column(Integer, default=80)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")
