"""会话查询与对话策略端点（07 §2.0；M4-13 对话策略契约）。

- GET /conversations                          会话列表（当前用户）
- GET /conversations/{id}                     会话详情
- GET /conversations/{id}/messages            消息（当前用户）
- GET /conversations/{id}/policy              生效策略（默认 ← 助手发布 ← 会话覆盖）
- PUT /conversations/{id}/policy              更新会话覆盖（state_revision CAS）

历史会话留存（管理中心 → 历史会话，权限码 audit:read，跨用户只读）：
- GET /audit/conversations                    跨用户会话列表（按用户/关键词筛选）
- GET /audit/conversations/{id}               审计视角会话详情 + 生效策略
- GET /audit/conversations/{id}/messages      审计视角会话消息
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.conversation.service import ConversationService
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/conversations", tags=["conversation"])
audit_router = APIRouter(prefix="/audit/conversations", tags=["conversation-audit"])


class PolicyOverrideIn(BaseModel):
    """单会话覆盖；不提交的字段保持不变，clear_keys 用于回落到助手默认。"""

    memory_enabled: bool | None = None
    long_term_memory_enabled: bool | None = None
    short_term_window: int | None = Field(default=None, ge=1, le=50)
    clear_keys: list[str] = Field(default_factory=list)
    expected_revision: int = Field(ge=1)


@router.get("")
def list_conversations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    """当前用户的会话列表（按最近活跃倒序）。

    每项含 `conversation_id`、`created_at`、`last_active_at`、`message_count`，
    以及 `title`（取该会话首条用户提问，连续空白压缩为单个空格，超过 40 字截断加省略号；
    没有任何提问的会话 `title` 为空串）。
    """
    return ConversationService().list_conversations(user.user_id, page, page_size)


@router.get("/{conversation_id}")
def get_conversation(
    conversation_id: str,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    return {"data": ConversationService().get_conversation(conversation_id, user.user_id)}


@router.get("/{conversation_id}/messages")
def list_messages(
    conversation_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    """会话消息（仅本人可读）。

    按 `message_id` 倒序返回（最新在前）；前端按时间正序渲染前需自行反转。
    assistant 消息仅在 `perm_version` 与当前用户权限版本一致时返回，权限变更后旧回答隐藏。
    """
    return {"data": ConversationService().read_messages(conversation_id, user.user_id, limit)}


@router.get("/{conversation_id}/policy")
def get_policy(
    conversation_id: str,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    return {"data": ConversationService().effective_policy(conversation_id, user.user_id)}


@router.put("/{conversation_id}/policy")
def update_policy(
    conversation_id: str,
    body: PolicyOverrideIn,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    values = {
        key: value
        for key, value in body.model_dump(exclude_unset=True).items()
        if key not in ("clear_keys", "expected_revision") and value is not None
    }
    return {"data": ConversationService().update_policy_overrides(
        conversation_id, user.user_id, values,
        clear_keys=body.clear_keys, expected_revision=body.expected_revision,
        operator=user.username or "api",
    )}


# ---- 历史会话留存（审计只读，跨用户） ---------------------------------------
@audit_router.get("")
def list_all_conversations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user_id: int | None = Query(default=None, ge=1),
    keyword: str | None = Query(default=None, max_length=64),
    user: AuthContext = Depends(require_permission("audit:read")),
) -> dict:
    """跨用户会话留存列表；keyword 匹配会话标识 / 用户名 / 显示名。"""
    return ConversationService().list_all_conversations(
        page, page_size, user_id=user_id, keyword=keyword)


@audit_router.get("/{conversation_id}")
def get_conversation_audit(
    conversation_id: str,
    user: AuthContext = Depends(require_permission("audit:read")),
) -> dict:
    """审计视角会话详情（含生效策略），不做归属校验。"""
    service = ConversationService()
    return {"data": {
        "conversation": service.get_conversation_admin(conversation_id),
        "policy": service.effective_policy(conversation_id),
    }}


@audit_router.get("/{conversation_id}/messages")
def list_messages_audit(
    conversation_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    user: AuthContext = Depends(require_permission("audit:read")),
) -> dict:
    """审计视角会话消息（只读，不做归属校验）。"""
    return {"data": ConversationService().list_messages(conversation_id, limit)}
