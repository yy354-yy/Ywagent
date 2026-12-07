"""长期记忆（用户显式偏好）端点（M4-17）。

- GET    /preferences              当前用户偏好列表
- GET    /preferences/{key}        单个偏好
- PUT    /preferences/{key}        UPSERT（可选 expected_revision CAS）
- DELETE /preferences/{key}        删除（可选 expected_revision CAS）

偏好只保存用户主动设置的键值，不向量化历史对话；运行时仅在
long_term_memory_enabled 开启时装载（02 §2.2）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.conversation.service import ConversationService
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/preferences", tags=["preference"])


class PreferenceIn(BaseModel):
    value: dict[str, Any] = Field(default_factory=dict)
    expected_revision: int | None = Field(default=None, ge=0)


@router.get("")
def list_preferences(
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    return {"data": ConversationService().list_preferences(user.user_id)}


@router.get("/{key}")
def get_preference(
    key: str,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    row = ConversationService().get_preference(user.user_id, key)
    if row is None:
        from backend.shared.common.errors import ApiError

        raise ApiError("COMMON-0404", details={"resource": "preference", "id": key})
    return {"data": row}


@router.put("/{key}")
def set_preference(
    key: str,
    body: PreferenceIn,
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    return {"data": ConversationService().set_preference(
        user.user_id, key, body.value, expected_revision=body.expected_revision,
        operator=user.username or "api",
    )}


@router.delete("/{key}")
def delete_preference(
    key: str,
    expected_revision: int | None = Query(default=None, ge=0),
    user: AuthContext = Depends(require_permission("agent:chat")),
) -> dict:
    return {"data": ConversationService().delete_preference(
        user.user_id, key, expected_revision=expected_revision,
        operator=user.username or "api",
    )}
