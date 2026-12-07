"""assistant 域 ORM 模型（映射 m2_0004_assistant；06 §2.1）。

assistant_config（A 档）：智能体编制草稿。status 只记 DRAFT/PUBLISHED 编辑
生命周期；"线上用哪个版本"由 release_active_pointer(object_type=ASSISTANT)
投影（P1-11），发布快照在 release_record.snapshot_json（不可变）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, String
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class AssistantBase(DeclarativeBase):
    pass


class AssistantConfig(AssistantBase):
    """assistant_config（m2_0004_assistant；M3-05 拆出六对象引用）。"""

    __tablename__ = "assistant_config"

    config_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    # capability → route_key 映射（如 {"QA": "ROUTE_QA", "RCA": "ROUTE_RCA"}）
    capability_routes_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    # 数据范围（AC-02 数据维度）：检索允许的知识集清单
    knowledge_set_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    asset_scope_id: Mapped[int | None] = mapped_column(BigInteger)   # M3-05
    rule_set_id: Mapped[int | None] = mapped_column(BigInteger)      # M3-05
    tool_set_id: Mapped[int | None] = mapped_column(BigInteger)      # M3-05
    tool_enabled_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    prompt_template_ref: Mapped[str | None] = mapped_column(String(128))
    # M4-13 对话策略：字段目录/校验/默认值见 shared/conversation_policy.py
    conversation_policy_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")  # DRAFT/PUBLISHED
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AssetScope(AssistantBase):
    """asset_scope（M3-05；业务/环境/资产维度的数据范围配置对象）。"""

    __tablename__ = "asset_scope"

    scope_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    business: Mapped[str | None] = mapped_column(String(64))
    environments_json: Mapped[list | None] = mapped_column(JSON, default=list)
    asset_ids_json: Mapped[list | None] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ToolSet(AssistantBase):
    """tool_set（M3-05；智能体可用工具清单配置对象）。"""

    __tablename__ = "tool_set"

    tool_set_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    tools_json: Mapped[list | None] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
