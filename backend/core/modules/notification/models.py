"""通知渠道 ORM 模型（映射 m4_0019_notify_channel）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Boolean, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow

CHANNEL_HTTP = "HTTP"
CHANNEL_TYPES = (CHANNEL_HTTP,)


class NotificationBase(DeclarativeBase):
    pass


class NotifyChannel(NotificationBase):
    """notify_channel（A 档可变聚合根）：一条 Webhook 投递目标。

    `headers_json` 只放非敏感头（如 Content-Type）；令牌类信息走
    `secret_ref`（逻辑引用 credential），不在行内存明文。
    """

    __tablename__ = "notify_channel"

    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    type: Mapped[str] = mapped_column(String(16), default=CHANNEL_HTTP)
    url: Mapped[str] = mapped_column(String(512))
    headers_json: Mapped[dict | None] = mapped_column(JSON)
    secret_ref: Mapped[int | None] = mapped_column(BigInteger)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
