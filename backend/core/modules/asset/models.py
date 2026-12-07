"""asset 域 ORM 模型（映射 m1_0008_asset_release；06 §9、方案 §4.1/4.2）。

- asset（A 档）：首期六类；UX(source_type, external_key, environment) 映射唯一键；
  managed_by/located_in 为属性列（不建边，方案 §4.1 勘误 11）。
- asset_alias（B 档）：跨源别名 UX(alias, source_type)。
- asset_match_pending（B 档）：MULTI/ZERO 待人工绑定（方案 §4.2）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, JSON, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class AssetBase(DeclarativeBase):
    pass


# 首期六类资产节点类型（方案 §4.1；扩展类型按现场 CMDB 增量注册，M3）
ASSET_TYPES: tuple[str, ...] = (
    "BusinessSystem", "Application", "Service",
    "Host", "DatabaseInstance", "Middleware",
)


class Asset(AssetBase):
    """asset（06 §9.1，任务卡口径）。"""

    __tablename__ = "asset"

    asset_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    asset_type: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(256))
    environment: Mapped[str] = mapped_column(String(64), default="default")
    business: Mapped[str | None] = mapped_column(String(128))
    source_type: Mapped[str] = mapped_column(String(64))
    external_key: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")  # ACTIVE/DISABLED
    managed_by: Mapped[str | None] = mapped_column(String(128))
    located_in: Mapped[str | None] = mapped_column(String(128))
    build_id: Mapped[int | None] = mapped_column(BigInteger)   # 当前图谱批次引用
    # M4-27 自动发现：来源渠道 / 最近发现时间 / 采集属性 / 人工锁定字段
    origin: Mapped[str | None] = mapped_column(String(32))      # PROBE/DATASOURCE/ALERT/CMDB/MANUAL
    last_seen_at: Mapped[datetime | None] = mapped_column()
    attrs_json: Mapped[dict | None] = mapped_column(JSON)
    locked_fields_json: Mapped[list | None] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AssetAlias(AssetBase):
    """asset_alias（06 §9.2；UX(alias, source_type)）。"""

    __tablename__ = "asset_alias"

    alias_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    asset_id: Mapped[int] = mapped_column(BigInteger)
    alias: Mapped[str] = mapped_column(String(256))
    source_type: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AssetMatchPending(AssetBase):
    """asset_match_pending（06 §9.3；MULTI/ZERO 待人工绑定）。"""

    __tablename__ = "asset_match_pending"

    pending_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_type: Mapped[str] = mapped_column(String(64))
    external_key: Mapped[str] = mapped_column(String(256))
    environment: Mapped[str] = mapped_column(String(64), default="default")
    raw_json: Mapped[dict | None] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(String(8))             # MULTI/ZERO
    status: Mapped[str] = mapped_column(String(16), default="PENDING")  # PENDING/RESOLVED
    resolved_asset_id: Mapped[int | None] = mapped_column(BigInteger)
    # created_at 由公共审计列承载
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
