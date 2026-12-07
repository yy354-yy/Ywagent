"""开放 API / 内嵌令牌 REST（M4-03；07 §5、06 §3.7）。

- POST /v1/chat/completions            OpenAI 兼容子集（X-Api-Key / Bearer ywk_）
- GET  /api/v1/api-keys                密钥列表（openapi:manage）
- POST /api/v1/api-keys                签发密钥（明文仅返回一次）
- GET  /api/v1/api-keys/{id}           密钥详情
- DELETE /api/v1/api-keys/{id}         吊销（立即生效）
- GET  /api/v1/embed/tokens            内嵌令牌列表（openapi:manage）
- POST /api/v1/embed/tokens            签发短时令牌（openapi:invoke）
- DELETE /api/v1/embed/tokens/{id}     撤销令牌（openapi:invoke）

/v1 端点错误统一 OpenAI error 形状（{error:{message,type,code}}），HTTP 映射见
`openapi.service._ERROR_MAP`；/api/v1 端点沿用平台信封。
"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from backend.core.modules.assistant.service import AssistantService
from backend.core.modules.identity.openapi_service import (
    EMBED_TTL_DEFAULT_S,
    ApiKeyService,
    EmbedTokenService,
)
from backend.core.modules.openapi.service import (
    MAX_TOKENS_LIMIT,
    OpenApiCompatService,
    openai_error,
    validate_messages,
)
from backend.core.modules.release.service import ReleaseService
from backend.shared.common.errors import ApiError
from backend.shared.persistence import transactional
from backend.shared.security.deps import AuthContext, current_user, require_permission

logger = logging.getLogger(__name__)

public_router = APIRouter(prefix="/v1", tags=["openapi"])
router = APIRouter(tags=["openapi"])

_keys = ApiKeyService()
_tokens = EmbedTokenService()
_compat = OpenApiCompatService()
_assistants = AssistantService()
_releases = ReleaseService()

OBJECT_TYPE_ASSISTANT = "ASSISTANT"
OPENAPI_SCOPE = "openapi:invoke"


class ChatCompletionIn(BaseModel):
    """OpenAI 兼容子集（仅字符串 content；其余字段不透传上游）。"""

    model: str | None = None
    messages: list[dict] = Field(default_factory=list)
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=MAX_TOKENS_LIMIT)


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    scopes: list[str] = Field(min_length=1)
    owner_user_id: int | None = Field(default=None, ge=1)
    owner_app: str | None = Field(default=None, max_length=64)
    assistant_ref: str | None = Field(default=None, max_length=128)
    expires_at: datetime | None = None


class EmbedTokenIn(BaseModel):
    assistant_ref: str = Field(min_length=1, max_length=128)
    origins: list[str] = Field(min_length=1, max_length=10)
    scopes: list[str] | None = None
    ttl_s: int = Field(default=EMBED_TTL_DEFAULT_S, ge=60, le=3600)


# ---- OpenAI 兼容端点 ---------------------------------------------------------
@public_router.post("/chat/completions")
def chat_completions(request: Request, payload: dict):
    """OpenAI 兼容 chat completions；错误一律 OpenAI error 形状。"""
    try:
        ctx = current_user(request)
        if OPENAPI_SCOPE not in ctx.permission_codes:
            raise ApiError("AUTH-1403", details={"required": OPENAPI_SCOPE})
        try:
            body = ChatCompletionIn.model_validate(payload)
        except ValidationError as exc:
            raise ApiError("COMMON-0422", details={
                "errors": exc.errors(include_url=False)}) from exc
        messages = validate_messages(body.messages)
        if body.stream:
            chunks = _compat.chat_stream(
                ctx, model=body.model, messages=messages,
                temperature=body.temperature, max_tokens=body.max_tokens)
            return StreamingResponse(chunks, media_type="text/event-stream")
        result = _compat.chat(
            ctx, model=body.model, messages=messages,
            temperature=body.temperature, max_tokens=body.max_tokens)
        return result
    except ApiError as exc:
        status, body = openai_error(exc)
        return JSONResponse(status_code=status, content=body)
    except Exception as exc:  # noqa: BLE001 —— OpenAI 形状兜底 500
        logger.exception("openapi chat failed: %s", exc)
        return JSONResponse(status_code=500, content={
            "error": {"message": "internal error", "type": "internal_error",
                      "param": None, "code": "COMMON-0500"}})


# ---- API Key 管理 ------------------------------------------------------------
@router.get("/api-keys")
def list_api_keys(
    _user: AuthContext = Depends(require_permission("openapi:manage")),  # noqa: B008
) -> dict:
    return {"data": _keys.list_keys()}


@router.post("/api-keys")
def create_api_key(
    body: ApiKeyIn,
    user: AuthContext = Depends(require_permission("openapi:manage")),  # noqa: B008
) -> dict:
    return {"data": _keys.create_key(
        name=body.name, scopes=body.scopes, owner_user_id=body.owner_user_id,
        owner_app=body.owner_app, assistant_ref=body.assistant_ref,
        expires_at=body.expires_at, operator=user.username or "api")}


@router.get("/api-keys/{key_id}")
def get_api_key(
    key_id: int,
    _user: AuthContext = Depends(require_permission("openapi:manage")),  # noqa: B008
) -> dict:
    return {"data": _keys.get_key(key_id)}


@router.get("/api-keys/{key_id}/usage")
def api_key_usage(
    key_id: int,
    days: int = 7,
    _user: AuthContext = Depends(require_permission("openapi:manage")),  # noqa: B008
) -> dict:
    """单把 API Key 的调用量 / token / 平均耗时（近 N 天，来源 usage_log）。"""
    return {"data": _keys.usage(key_id, days=days)}


@router.delete("/api-keys/{key_id}")
def revoke_api_key(
    key_id: int,
    user: AuthContext = Depends(require_permission("openapi:manage")),  # noqa: B008
) -> dict:
    return {"data": _keys.revoke_key(key_id, operator=user.username or "api")}


# ---- 内嵌令牌（iframe / JS SDK） ---------------------------------------------
@router.get("/embed/tokens")
def list_embed_tokens(
    assistant_ref: str | None = None,
    _user: AuthContext = Depends(require_permission("openapi:manage")),  # noqa: B008
) -> dict:
    return {"data": _tokens.list_tokens(assistant_ref=assistant_ref)}


@router.post("/embed/tokens")
def issue_embed_token(
    body: EmbedTokenIn,
    user: AuthContext = Depends(require_permission(OPENAPI_SCOPE)),  # noqa: B008
) -> dict:
    """业务后端换取短时令牌：assistant 必须存在且已发布（活动发布指针）。"""
    @transactional()
    def _run() -> dict:
        cfg = _assistants.find_config_by_name(body.assistant_ref)
        if cfg is None:
            raise ApiError("COMMON-0404", details={
                "resource": "assistant_config", "name": body.assistant_ref})
        if _releases.active_release_id(
                OBJECT_TYPE_ASSISTANT, str(cfg["config_id"])) is None:
            raise ApiError("COMMON-0422", details={
                "reason": "assistant_not_published",
                "assistant_ref": body.assistant_ref})
        return _tokens.issue(
            assistant_ref=body.assistant_ref, origins=body.origins,
            scopes=body.scopes, ttl_s=body.ttl_s,
            operator=user.username or "api", issued_by_user_id=user.user_id or None)

    return {"data": _run()}


@router.delete("/embed/tokens/{token_id}")
def revoke_embed_token(
    token_id: int,
    user: AuthContext = Depends(require_permission(OPENAPI_SCOPE)),  # noqa: B008
) -> dict:
    return {"data": _tokens.revoke(token_id, operator=user.username or "api")}
