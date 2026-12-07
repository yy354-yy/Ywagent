"""会话查询与对话策略端点（07 §2.0；M4-13 对话策略契约）。

- GET /conversations                          会话列表（当前用户）
- GET /conversations/{id}                     会话详情
- GET /conversations/{id}/messages            消息（当前用户）
- GET /conversations/{id}/policy              生效策略（默认 ← 助手发布 ← 会话覆盖）
- PUT /conversations/{id}/policy              更新会话覆盖（state_revision CAS）
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.conversation.service import ConversationService
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/conversations", tags=["conversation"])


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
