"""开放 API 兼容层 Service（M4-03；07 §5）。

- POST /v1/chat/completions：OpenAI 兼容子集（model/messages/stream/temperature/
  max_tokens）。model = assistant_config.name（发布别名），经 release_active_pointer
  确认已发布后取 capability_routes 的 QA/CHAT 路由调用模型网关；不做智能体编排，
  事件/结构化证据走原生接口。
- 计量按调用身份与范围：usage_log 记 user_id/app_ref/api_key_id（ModelGateway）；
  调用前按主体做配额检查（日 token/QPS/并发），并发位在调用结束释放。
- 错误映射：AUTH-1002/1003→401、AUTH-1403→403、MODEL-1403/1429→429、
  MODEL-1001/1002/1003→503、COMMON-0422→400、其余→500（OpenAI error 形状）。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from typing import Any

from backend.core.engines.model_gateway.engine import ModelGateway
from backend.core.modules.assistant.service import AssistantService
from backend.core.modules.model.service import SUBJECT_APP, SUBJECT_USER, ModelQuotaService
from backend.core.modules.release.service import ReleaseService
from backend.shared.common.errors import ApiError
from backend.shared.persistence import transactional
from backend.shared.persistence.base import current_session
from backend.shared.security.deps import AuthContext

OBJECT_TYPE_ASSISTANT = "ASSISTANT"
MAX_TOKENS_LIMIT = 32000
_ESTIMATED_CHARS_PER_TOKEN = 4

_ERROR_MAP: dict[str, tuple[int, str]] = {
    "COMMON-0401": (401, "invalid_api_key"),
    "AUTH-1002": (401, "invalid_api_key"),
    "AUTH-1003": (401, "invalid_api_key"),
    "AUTH-1403": (403, "permission_denied"),
    "COMMON-0403": (403, "permission_denied"),
    "COMMON-0404": (404, "not_found"),
    "COMMON-0422": (400, "invalid_request_error"),
    "COMMON-0429": (429, "rate_limit_exceeded"),
    "MODEL-1403": (429, "insufficient_quota"),
    "MODEL-1429": (429, "insufficient_quota"),
    "MODEL-1001": (503, "service_unavailable"),
    "MODEL-1002": (503, "service_unavailable"),
    "MODEL-1003": (503, "service_unavailable"),
    "MODEL-1503": (503, "service_unavailable"),
    "MODEL-1408": (504, "timeout"),
    "MODEL-1504": (504, "timeout"),
}


def openai_error(exc: ApiError) -> tuple[int, dict[str, Any]]:
    """ApiError → (HTTP 状态, OpenAI error 对象)，供 /v1 端点与流式事件复用。"""
    status, err_type = _ERROR_MAP.get(exc.code, (500, "internal_error"))
    return status, {
        "error": {
            "message": exc.message,
            "type": err_type,
            "param": None,
            "code": exc.code,
            "details": exc.details,
        }
    }


def validate_messages(messages: Any) -> list[dict]:
    if not isinstance(messages, list) or not messages:
        raise ApiError("COMMON-0422", details={"field": "messages",
                                               "reason": "must_be_non_empty_list"})
    normalized: list[dict] = []
    for index, item in enumerate(messages):
        if not isinstance(item, dict):
            raise ApiError("COMMON-0422", details={"field": f"messages[{index}]"})
        role = str(item.get("role") or "").strip()
        if role not in ("system", "user", "assistant", "tool"):
            raise ApiError("COMMON-0422", details={
                "field": f"messages[{index}].role", "allowed":
                ["system", "user", "assistant", "tool"]})
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ApiError("COMMON-0422", details={
                "field": f"messages[{index}].content",
                "reason": "string_content_required"})
        normalized.append({"role": role, "content": content})
    return normalized


def _estimate_messages(messages: list[dict]) -> int:
    total = 0
    for item in messages:
        total += max(1, len(item["content"]) // _ESTIMATED_CHARS_PER_TOKEN) + 4
    return max(1, total)


def _estimate_text(text: str) -> int:
    return max(1, len(text or "") // _ESTIMATED_CHARS_PER_TOKEN)


def _usage_ctx(ctx: AuthContext) -> dict[str, Any]:
    return {
        "user_id": int(ctx.user_id) if ctx.user_id else None,
        "app_ref": ctx.app_ref,
        "api_key_id": ctx.api_key_id,
    }


class OpenApiCompatService:
    """OpenAI 兼容 chat completions（Router 只做参数校验与错误映射）。"""

    def __init__(self, gateway: ModelGateway | None = None) -> None:
        self._gateway = gateway or ModelGateway()

    # ---- 调用前准备（别名解析 + 配额/并发） --------------------------------
    def prepare(
        self, *, ctx: AuthContext, model: str | None, messages: list[dict],
        max_tokens: int | None,
    ) -> dict:
        alias = (ctx.assistant_ref or model or "").strip()
        if not alias:
            raise ApiError("COMMON-0422", details={"field": "model"})
        if ctx.assistant_ref and model and model.strip() != ctx.assistant_ref:
            raise ApiError("AUTH-1403", details={
                "reason": "assistant_scope_denied", "assistant_ref": ctx.assistant_ref})
        info = self._resolve_alias(alias)
        estimated = _estimate_messages(messages) + int(max_tokens or 512)
        quota = self._acquire_quota(ctx, estimated)
        return {**info, "usage_ctx": _usage_ctx(ctx), "quota": quota}

    @transactional()
    def _resolve_alias(self, alias: str) -> dict:
        cfg = AssistantService().find_config_by_name(alias)
        if cfg is None:
            raise ApiError("MODEL-1003", details={
                "model": alias, "reason": "assistant_alias_not_found"})
        release_id = ReleaseService().active_release_id(
            OBJECT_TYPE_ASSISTANT, str(cfg["config_id"]))
        if release_id is None:
            raise ApiError("MODEL-1003", details={
                "model": alias, "reason": "assistant_not_published"})
        routes = dict(cfg.get("capability_routes") or {})
        route_key = routes.get("QA") or routes.get("CHAT")
        return {
            "model": alias, "assistant_ref": alias,
            "assistant_config_id": int(cfg["config_id"]),
            "release_id": int(release_id), "route_key": route_key,
        }

    @transactional()
    def _acquire_quota(self, ctx: AuthContext, estimated_tokens: int) -> dict:
        session = current_session()
        assert session is not None
        if ctx.auth_kind == "API_KEY" and ctx.app_ref:
            subject_type, subject_ref = SUBJECT_APP, ctx.app_ref
        elif ctx.user_id:
            subject_type, subject_ref = SUBJECT_USER, str(ctx.user_id)
        else:
            subject_type = SUBJECT_APP
            subject_ref = f"apikey:{ctx.api_key_id or 'anonymous'}"
        svc = ModelQuotaService()
        svc.check(session, subject_type=subject_type, subject_ref=subject_ref,
                  estimated_tokens=estimated_tokens)
        svc.acquire_concurrency(session, subject_type=subject_type,
                                subject_ref=subject_ref)
        return {"subject_type": subject_type, "subject_ref": subject_ref}

    @staticmethod
    def release(quota: dict | None) -> None:
        if quota:
            ModelQuotaService.release_concurrency(
                quota["subject_type"], quota["subject_ref"])

    # ---- 非流式 ---------------------------------------------------------
    def chat(
        self, ctx: AuthContext, *, model: str | None, messages: list[dict],
        temperature: float | None = None, max_tokens: int | None = None,
    ) -> dict:
        prepared = self.prepare(ctx=ctx, model=model, messages=messages,
                                max_tokens=max_tokens)
        try:
            result = self._gateway.chat(
                messages, route_key=prepared["route_key"],
                temperature=temperature, max_tokens=max_tokens,
                usage_ctx=prepared["usage_ctx"])
        finally:
            self.release(prepared.get("quota"))
        usage = dict(result.get("usage") or {})
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if prompt is None:
            prompt = _estimate_messages(messages)
        if completion is None:
            completion = _estimate_text(result.get("content", ""))
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": prepared["model"],
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": result.get("content", "")},
                "finish_reason": result.get("finish_reason") or "stop",
            }],
            "usage": {
                "prompt_tokens": int(prompt),
                "completion_tokens": int(completion),
                "total_tokens": int(prompt) + int(completion),
            },
        }

    # ---- 流式 -----------------------------------------------------------
    def chat_stream(
        self, ctx: AuthContext, *, model: str | None, messages: list[dict],
        temperature: float | None = None, max_tokens: int | None = None,
    ) -> Iterator[str]:
        """返回 SSE 文本行（data: {...}）；配额/别名错误在返回前抛出（HTTP 错误）。"""
        prepared = self.prepare(ctx=ctx, model=model, messages=messages,
                                max_tokens=max_tokens)
        chunk_id = f"chatcmpl-{uuid.uuid4().hex}"
        created = int(time.time())
        display_model = prepared["model"]

        def _chunk(delta: dict, finish_reason: str | None = None) -> str:
            payload = {
                "id": chunk_id, "object": "chat.completion.chunk",
                "created": created, "model": display_model,
                "choices": [{"index": 0, "delta": delta,
                             "finish_reason": finish_reason}],
            }
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

        def _generate() -> Iterator[str]:
            try:
                yield _chunk({"role": "assistant"})
                for piece in self._gateway.chat_stream(
                        messages, route_key=prepared["route_key"],
                        temperature=temperature, max_tokens=max_tokens,
                        usage_ctx=prepared["usage_ctx"]):
                    yield _chunk({"content": piece})
                yield _chunk({}, "stop")
            except ApiError as exc:
                status, body = openai_error(exc)
                body["error"]["status"] = status
                yield f"data: {json.dumps(body, ensure_ascii=False)}\n\n"
            finally:
                self.release(prepared.get("quota"))
            yield "data: [DONE]\n\n"

        return _generate()
