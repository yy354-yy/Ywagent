"""assistant 域 REST 端点（M2-AC-01；07 §2.0）——Router 只做参数校验与 Service 调用。

- PUT  /api/v1/assistant/config   保存草稿（assistant:manage）
- POST /api/v1/assistant/publish  发布：release_record(ASSISTANT) 快照 + 指针切换
- GET  /api/v1/assistant/active   活动发布快照（无活动发布 → data: null，运行时走内置默认）
- POST /api/v1/assistant/configs/{id}/disable|enable  下架 / 重新启用（M4-77）
权限码：assistant:manage（shared/security/permissions.py 已登记，M2）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from backend.shared.common.errors import ApiError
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
    rule_set_id: int | None = None
    tool_set_id: int | None = None
    tool_enabled: dict[str, Any] = Field(default_factory=dict)
    prompt_template_ref: str | None = Field(default=None, max_length=128)
    prompt_overrides: dict[str, Any] | None = Field(default=None)
    # None = 旧客户端未提交：更新时保留原策略，新建时取默认值（M4-13）
    conversation_policy: dict[str, Any] | None = None
    config_id: int | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class PublishIn(BaseModel):
    """发布请求体。"""

    config_id: int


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


class FreeQueryPolicyIn(BaseModel):
    """智能体自主查询全局策略（m4_0032；默认开启）。"""

    enabled: bool
    blocked_tables: list[str]
    max_rows: int
    timeout_s: int
    expected_revision: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _require_object_and_fields(cls, data: Any) -> Any:
        # 契约 COMMON-0422：请求体必须是对象且四个策略字段全部必填；
        # 在 Pydantic 字段校验前直接抛业务错误信封，不回退 FastAPI 422。
        if not isinstance(data, dict):
            raise ApiError("COMMON-0422", message="自主查询全局策略校验失败",
                           details={"field": "body", "reason": "required"})
        for field in ("enabled", "blocked_tables", "max_rows", "timeout_s"):
            if field not in data:
                raise ApiError("COMMON-0422", message="自主查询全局策略校验失败",
                               details={"field": field, "reason": "required"})
        return data

    @field_validator("enabled", mode="before")
    @classmethod
    def _strict_enabled(cls, value: Any) -> bool:
        # 显式拒绝 0/1/"true" 等宽松转换，错误信封与 Service 校验保持一致。
        if not isinstance(value, bool):
            raise ApiError("COMMON-0422", message="自主查询全局策略校验失败", details={
                "field": "enabled", "reason": "must_be_bool",
                "allowed": [True, False]})
        return value

    @field_validator("blocked_tables", mode="before")
    @classmethod
    def _strict_blocked(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            raise ApiError("COMMON-0422", message="自主查询全局策略校验失败", details={
                "field": "blocked_tables", "reason": "must_be_list",
                "allowed": "list"})
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise ApiError("COMMON-0422", message="自主查询全局策略校验失败",
                               details={
                                   "field": "blocked_tables",
                                   "reason": "item_must_be_string",
                                   "index": index,
                                   "allowed": r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$",
                               })
        return value

    @field_validator("max_rows", "timeout_s", mode="before")
    @classmethod
    def _strict_integer(cls, value: Any, info: ValidationInfo) -> int:
        # Pydantic 会把 bool 当 int；这里严格拒绝 bool/字符串/浮点数。
        if isinstance(value, bool) or not isinstance(value, int):
            field = info.field_name
            allowed = [1, 500] if field == "max_rows" else [1, 30]
            raise ApiError("COMMON-0422", message="自主查询全局策略校验失败", details={
                "field": field, "reason": "must_be_integer", "allowed": allowed})
        return value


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
            rule_set_id=body.rule_set_id,
            tool_set_id=body.tool_set_id,
            tool_enabled=body.tool_enabled,
            prompt_template_ref=body.prompt_template_ref,
            prompt_overrides=body.prompt_overrides,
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


# ---- 全局自主查询策略（m4_0032；默认开启，旧数据源 enabled 运行期忽略） --------
@router.get("/free-query-policy")
def get_free_query_policy(
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """读取全局自主查询策略（缺行返回默认开启策略，revision=0）。"""

    @transactional()
    def _run() -> dict:
        return _svc().free_query_policy_view()

    return {"data": _run()}


@router.put("/free-query-policy")
def update_free_query_policy(
    body: FreeQueryPolicyIn,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """更新全局自主查询策略（严格校验 + CAS + 同事务审计）。"""
    payload = body.model_dump(exclude={"expected_revision"})

    @transactional()
    def _run() -> dict:
        return _svc().update_free_query_policy(
            payload, operator=_operator(user),
            expected_revision=body.expected_revision,
        )

    return {"data": _run()}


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


@router.delete("/configs/{config_id}")
def delete_config(
    config_id: int,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """删除智能体：草稿可直接删；已上架须先下架，下架后可删（连同本对象发布快照）。"""
    return {"data": _svc().delete_config(config_id, operator=_operator(user))}


@router.post("/configs/{config_id}/disable")
def disable_config(
    config_id: int,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """下架已上架智能体（M4-77）：保留发布指针，可原版本重新上架；下架后可删除。"""
    return {"data": _svc().disable_config(config_id, operator=_operator(user))}


@router.post("/configs/{config_id}/enable")
def enable_config(
    config_id: int,
    user: AuthContext = Depends(require_permission("assistant:manage")),
) -> dict:
    """重新上架已下架智能体（沿用原发布版本）。"""
    return {"data": _svc().enable_config(config_id, operator=_operator(user))}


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
