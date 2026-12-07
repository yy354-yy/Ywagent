"""release 域 ORM 模型（映射 m1_0008_asset_release；06 §10、方案 §4.3）。

- release_record（A 档）：不可变发布快照（snapshot_json 落库后禁改）；
  status 只记 READY/PUBLISHED/SUPERSEDED 生命周期，活动性由 pointer 投影（P1-11）。
- release_active_pointer（A 档）：object_type+object_ref 唯一，活动版本唯一权威指针；
  发布/回滚只改本表 + 写 history（同事务，方案 §4.3）。
- release_activation_history（B 档）：只增不改，每次 PUBLISH/ROLLBACK/OFFLINE 一条。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class ReleaseBase(DeclarativeBase):
    pass


class ReleaseRecord(ReleaseBase):
    """release_record（06 §10.1，任务卡口径）。"""

    __tablename__ = "release_record"

    release_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    biz_no: Mapped[str | None] = mapped_column(String(32))
    object_type: Mapped[str] = mapped_column(String(24))       # GRAPH/RULE/ASSISTANT
    object_ref: Mapped[str] = mapped_column(String(128))       # 如 build_id 字符串
    version: Mapped[int] = mapped_column(Integer)
    snapshot_json: Mapped[dict] = mapped_column(JSON)          # 不可变
    status: Mapped[str] = mapped_column(String(16), default="READY")  # READY/PUBLISHED/SUPERSEDED
    published_at: Mapped[datetime | None] = mapped_column()
    published_by: Mapped[str | None] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ReleaseActivePointer(ReleaseBase):
    """release_active_pointer（06 §10.3；UX(object_type, object_ref)）。"""

    __tablename__ = "release_active_pointer"

    pointer_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    object_type: Mapped[str] = mapped_column(String(24))
    object_ref: Mapped[str] = mapped_column(String(128))
    release_id: Mapped[int] = mapped_column(BigInteger)
    activated_at: Mapped[datetime] = mapped_column(default=utcnow)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ReleaseActivationHistory(ReleaseBase):
    """release_activation_history（06 §10.2；PUBLISH/ROLLBACK/OFFLINE 只增不改）。"""

    __tablename__ = "release_activation_history"

    activation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    object_type: Mapped[str] = mapped_column(String(24))
    object_ref: Mapped[str] = mapped_column(String(128))
    release_id: Mapped[int] = mapped_column(BigInteger)
    operation_type: Mapped[str] = mapped_column(String(16))    # PUBLISH/ROLLBACK/OFFLINE
    operator: Mapped[str] = mapped_column(String(64), default="system")
    activated_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
