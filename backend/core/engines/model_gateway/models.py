"""模型网关 ORM（仅 core 内部使用；表结构见迁移 m0_0004_model / 06 §12）。

engines 层不建公共模型目录：与 task 引擎一致，模型随引擎落地（task/engine/models.py 同构）。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Identity,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


# 说明：为避免与 shared/persistence 公共声明基座耦合（06 §1 公共列口径），
# 本组 ORM 采用最小显式列映射（不含关系导航与 FK 声明，FK 在迁移内以原生 SQL 建立），
# 仅供网关查询与 usage_log 写入使用。
class GatewayBase(DeclarativeBase):
    pass


class ModelProvider(GatewayBase):
    __tablename__ = "model_provider"
    __table_args__ = {"schema": "public"}

    provider_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    base_url: Mapped[str] = mapped_column(String(512))
    credential_id: Mapped[int | None] = mapped_column(BigInteger)
    api_key_cipher: Mapped[bytes | None] = mapped_column(LargeBinary)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class ModelConfig(GatewayBase):
    __tablename__ = "model_config"
    __table_args__ = {"schema": "public"}

    config_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider_id: Mapped[int] = mapped_column(BigInteger)
    model_name: Mapped[str] = mapped_column(String(256))
    capability: Mapped[str] = mapped_column(String(16))  # CHAT/EMBEDDING/RERANK/OCR/OTHER
    max_tokens: Mapped[int | None] = mapped_column(Integer)
    temperature: Mapped[Decimal | None] = mapped_column(Numeric(4, 2))
    # 能力专属参数（M4-43）：结构由 capability_specs 按能力定义，如 OCR 的
    # model_version/enable_formula/enable_table/language、RERANK 的 top_n。
    params_json: Mapped[dict | None] = mapped_column(JSON)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class ModelRoute(GatewayBase):
    __tablename__ = "model_route"
    __table_args__ = {"schema": "public"}

    route_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    capability: Mapped[str] = mapped_column(String(16))
    route_key: Mapped[str | None] = mapped_column(String(64))  # NULL=平台默认
    config_id: Mapped[int] = mapped_column(BigInteger)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    fallback_config_id: Mapped[int | None] = mapped_column(BigInteger)
    quota_ref: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class PromptVersion(GatewayBase):
    __tablename__ = "prompt_version"
    __table_args__ = {"schema": "public"}

    prompt_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(Integer)
    template: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


class UsageLog(GatewayBase):
    __tablename__ = "usage_log"
    __table_args__ = {"schema": "public"}

    log_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    config_id: Mapped[int | None] = mapped_column(BigInteger)
    capability: Mapped[str] = mapped_column(String(16))
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer)
    estimated: Mapped[bool] = mapped_column(Boolean, default=True)
    request_id: Mapped[str | None] = mapped_column(String(64))
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    app_ref: Mapped[str | None] = mapped_column(String(128))
    api_key_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str] = mapped_column(String(64), default="system")
