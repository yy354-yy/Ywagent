"""assistant 域 REST 端点（M2-AC-01；07 §2.0）——Router 只做参数校验与 Service 调用。

- PUT  /api/v1/assistant/config   保存草稿（assistant:manage）
- POST /api/v1/assistant/publish  发布：release_record(ASSISTANT) 快照 + 指针切换
- GET  /api/v1/assistant/active   活动发布快照（无活动发布 → data: null，运行时走内置默认）
权限码：assistant:manage（shared/security/permissions.py 已登记，M2）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/assistant", tags=["assistant"])


def _svc():
    from backend.core.modules.assistant.service import AssistantService

    return AssistantService()


class AssistantConfigIn(BaseModel):
    """草稿保存请求体（06 §2.1；M3-05 六类对象引用）。"""

    name: str = Field(min_length=1, max_length=128)
    capability_routes: dict[str, str] = Field(default_factory=dict)
    knowledge_set_ids: list[int] = Field(default_factory=list)
    asset_scope_id: int | None = None
    rule_set_id: int | None = None
    tool_set_id: int | None = None
    tool_enabled: dict[str, Any] = Field(default_factory=dict)
    prompt_template_ref: str | None = Field(default=None, max_length=128)
    # None = 旧客户端未提交：更新时保留原策略，新建时取默认值（M4-13）
    conversation_policy: dict[str, Any] | None = None
    config_id: int | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class PublishIn(BaseModel):
    """发布请求体。"""

    config_id: int


class AssetScopeIn(BaseModel):
    """资产范围（M3-05）。"""

    name: str = Field(min_length=1, max_length=128)
    business: str | None = Field(default=None, max_length=64)
    environments: list[str] = Field(default_factory=list)
    asset_ids: list[int] = Field(default_factory=list)


class AssetScopePatch(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    business: str | None = Field(default=None, max_length=64)
    environments: list[str] | None = None
    asset_ids: list[int] | None = None
    status: str | None = Field(default=None, max_length=16)
    expected_revision: int | None = Field(default=None, ge=1)


class ToolSetIn(BaseModel):
    """工具集（M3-05）。"""

    name: str = Field(min_length=1, max_length=128)
    tools: list[str] = Field(default_factory=list)


class ToolSetPatch(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    tools: list[str] | None = None
    status: str | None = Field(default=None, max_length=16)
    expected_revision: int | None = Field(default=None, ge=1)


class RollbackIn(BaseModel):
    release_id: int


def _operator(user: AuthContext) -> str:
    return user.username or "api"


@router.put("/config")
def save_config(
    body: AssistantConfigIn,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """保存草稿（新建或全量覆盖；已发布配置再保存 = 开下一版草稿）。"""

    @transactional()
    def _run() -> dict:
        return _svc().save_draft(
            name=body.name, capability_routes=body.capability_routes,
            knowledge_set_ids=body.knowledge_set_ids,
            asset_scope_id=body.asset_scope_id, rule_set_id=body.rule_set_id,
            tool_set_id=body.tool_set_id,
            tool_enabled=body.tool_enabled,
            prompt_template_ref=body.prompt_template_ref,
            conversation_policy=body.conversation_policy,
            config_id=body.config_id,
            expected_revision=body.expected_revision,
            operator=user.username or "api",
        )

    return {"data": _run()}


@router.post("/publish")
def publish_config(
    body: PublishIn,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """发布：release_record(ASSISTANT) 不可变快照 + 活动指针切换（同事务）。"""

    @transactional()
    def _run() -> dict:
        return _svc().publish(body.config_id, operator=user.username or "api")

    return {"data": _run()}


@router.get("/active")
def active_config(
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """活动发布快照（指针投影）；无活动发布 → data null（运行时内置默认）。"""

    @transactional()
    def _run() -> dict | None:
        return _svc().active_snapshot()

    return {"data": _run()}


# ---- M4-13 对话策略（字段目录 + 分层说明） -----------------------------------
@router.get("/conversation-policy/schema")
def conversation_policy_schema(
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """策略字段目录：前端据此渲染开关/数值/范围，不自行硬编码。"""
    from backend.shared.conversation_policy import policy_schema

    return {"data": policy_schema()}


# ---- M3-05 六类配置对象 -------------------------------------------------------
@router.get("/configs")
def list_configs(
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    return {"data": _svc().list_configs()}


@router.get("/configs/{config_id}/releases")
def list_config_releases(
    config_id: int,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    return {"data": _svc().list_releases(config_id)}


@router.post("/configs/{config_id}/rollback")
def rollback_config(
    config_id: int,
    body: RollbackIn,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """回滚到指定历史快照（指针切换 + 激活历史，同一事务）。"""
    return {"data": _svc().rollback(config_id, body.release_id,
                                    operator=_operator(user))}


@router.get("/asset-scopes")
def list_asset_scopes(
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    return {"data": _svc().list_asset_scopes()}


@router.post("/asset-scopes")
def create_asset_scope(
    body: AssetScopeIn,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    return {"data": _svc().create_asset_scope(
        name=body.name, business=body.business, environments=body.environments,
        asset_ids=body.asset_ids, operator=_operator(user))}


@router.put("/asset-scopes/{scope_id}")
def update_asset_scope(
    scope_id: int,
    body: AssetScopePatch,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    values = body.model_dump(exclude_unset=True)
    expected = values.pop("expected_revision", None)
    return {"data": _svc().update_asset_scope(
        scope_id, values, expected_revision=expected, operator=_operator(user))}


@router.get("/tool-sets")
def list_tool_sets(
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """工具集列表（空表时懒播种「内置工具集」，需事务提交）。"""

    @transactional()
    def _run() -> dict:
        return _svc().list_tool_sets()

    return {"data": _run()}


@router.post("/tool-sets")
def create_tool_set(
    body: ToolSetIn,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    return {"data": _svc().create_tool_set(
        name=body.name, tools=body.tools, operator=_operator(user))}


@router.put("/tool-sets/{tool_set_id}")
def update_tool_set(
    tool_set_id: int,
    body: ToolSetPatch,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    values = body.model_dump(exclude_unset=True)
    expected = values.pop("expected_revision", None)
    return {"data": _svc().update_tool_set(
        tool_set_id, values, expected_revision=expected, operator=_operator(user))}
