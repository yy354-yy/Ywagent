"""模型接入目录（M4-19）：供应商 / 模型配置 / 路由的表单化管理。

设计口径：
- 供应商（model_provider）保存 base_url 与加密后的 API Key；Key 只进不出，
  列表只返回 `api_key_set` 布尔值。
- 模型（model_config）按能力 CHAT/EMBEDDING/RERANK 登记；创建时可同时
  生成平台默认路由（route_key=NULL），让知识库/对话立即可用。
- 路由（model_route）保留既有回退/配额字段，单独支持新建与删除。
- 试连分两级：供应商试连只读 `GET {base_url}/models`；模型试连（存前）按能力
  发一次最小真实调用，不落库、不写 usage_log、不触发熔断，均经 EgressGuard。
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import func, select, text as sa_text

from backend.core.engines.model_gateway.engine import (
    CAPABILITY_CHAT,
    CAPABILITY_EMBEDDING,
    CAPABILITY_OCR,
    CAPABILITY_RERANK,
    ResolvedRoute,
    decrypt_secret,
    encrypt_secret,
    probe_route,
)
from backend.core.engines.model_gateway.models import (
    ModelConfig,
    ModelProvider,
    ModelRoute,
)
from backend.core.modules.audit.service import record
from backend.core.modules.model.capability_specs import validate_params
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow

CAPABILITY_UNKNOWN = "UNKNOWN"
CAPABILITY_OTHER = "OTHER"

CAPABILITIES: tuple[str, ...] = (
    CAPABILITY_CHAT, CAPABILITY_EMBEDDING, CAPABILITY_RERANK, CAPABILITY_OCR,
    CAPABILITY_OTHER)

# 供应商 /models 往往把对话、向量、重排、图像、语音混在一个清单里，历史模型也
# 不会主动下线。这里按模型名做「保守分类」：只有命中明确特征才归类，识别不了的
# 归到 UNKNOWN，避免把 wanx/whisper 这类模型塞进对话候选。
_OCR_HINTS = ("mineru", "paddleocr", "paddle-ocr", "pp-ocr", "ppocr",
              "rapidocr", "tesseract", "-ocr", "ocr-", "ocr_", "ocr2")
_RERANK_HINTS = ("rerank", "re-rank", "reranking", "reranker")
_EMBED_HINTS = (
    "embedding", "embeddings", "embed-", "-embed", "text-embedding",
    "bge-", "gte-", "jina-embedding", "jina-embeddings", "nomic-embed",
    "m3e", "e5-", "voyage-", "conan-embedding", "aquila-embed",
    "sentence-transformers", "piccolo",
)
_NON_CHAT_HINTS = (
    "whisper", "tts", "cosyvoice", "sambert", "paraformer", "asr", "speech",
    "wanx", "dall-e", "stable-diffusion", "sdxl", "cogvideo", "sora",
    "moderation", "guard", "video", "image", "image-generation", "flux-",
    "flux.1", "kling", "seedream", "seedance",
)
_CHAT_HINTS = (
    "gpt-", "gpt4", "chatgpt", "o1-", "o3-", "o4-", "qwen", "qwq",
    "llama", "mistral", "mixtral", "glm", "claude", "gemini", "gemma",
    "deepseek", "moonshot", "kimi", "doubao", "ernie", "hunyuan", "spark",
    "baichuan", "internlm", "phi-", "command-r", "nova-", "grok", "abab",
    "yi-", "minimax", "step-", "chat-", "-chat", "instruct",
)


def classify_model(model_id: str) -> str:
    """按模型名推断能力。

    RERANK / EMBEDDING / OCR / CHAT 为可识别能力；图像、语音、视频等明确非对话
    家族返回 OTHER；完全看不出用途的返回 UNKNOWN（对话列表会附带展示并标注）。
    """
    name = str(model_id or "").lower()
    if any(hint in name for hint in _RERANK_HINTS):
        return CAPABILITY_RERANK
    if any(hint in name for hint in _OCR_HINTS):
        return CAPABILITY_OCR
    if any(hint in name for hint in _EMBED_HINTS):
        return CAPABILITY_EMBEDDING
    if any(hint in name for hint in _NON_CHAT_HINTS):
        return CAPABILITY_OTHER
    if any(hint in name for hint in _CHAT_HINTS):
        return CAPABILITY_CHAT
    return CAPABILITY_UNKNOWN


def _invalid(field: str, reason: str, *, message: str | None = None,
             **extra: Any) -> ApiError:
    return ApiError("COMMON-0422", message=message,
                    details={"field": field, "reason": reason, **extra})


def _normalize_base_url(value: str) -> str:
    url = str(value or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise _invalid("base_url", "http_or_https_required")
    if len(url) > 512:
        raise _invalid("base_url", "too_long", max_length=512)
    return url


def _http_models(base_url: str, api_key: str | None, timeout_s: float = 8.0) -> tuple[bool, str, int]:
    """GET {base_url}/models；返回 (ok, detail, latency_ms)，异常转 detail 不抛出。"""
    from backend.shared.security.egress import EgressDenied, guard_from_settings

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    started = time.monotonic()
    try:
        with guard_from_settings().client("model", timeout_s) as client:
            resp = client.get(f"{base_url.rstrip('/')}/models", headers=headers)
        latency = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}", latency
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001 —— 非 JSON 端点仍视为可达
            return True, "reachable", latency
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, list):
            return True, f"models={len(data)}", latency
        return True, "reachable", latency
    except EgressDenied as exc:
        return False, f"egress_denied: {exc}", int((time.monotonic() - started) * 1000)
    except Exception as exc:  # noqa: BLE001 —— 超时/连接失败统一返回失败详情
        return False, str(exc)[:200], int((time.monotonic() - started) * 1000)


def _fetch_model_ids(
    base_url: str, api_key: str | None, timeout_s: float = 8.0,
) -> tuple[bool, str, int, list[dict[str, str]]]:
    """GET {base_url}/models 并解析可用模型清单。

    兼容三种常见返回：OpenAI `{data:[{id,owned_by}]}`、Ollama `{models:[{name}]}`、
    纯字符串数组。返回 (ok, detail, latency_ms, models)，异常转 detail 不抛出。
    """
    from backend.shared.security.egress import EgressDenied, guard_from_settings

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    started = time.monotonic()
    try:
        with guard_from_settings().client("model", timeout_s) as client:
            resp = client.get(f"{base_url.rstrip('/')}/models", headers=headers)
        latency = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}", latency, []
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001 —— 非 JSON 端点只说明可达，清单为空
            return True, "reachable", latency, []
        items: list[Any] = []
        if isinstance(body, dict):
            raw = body.get("data")
            if not isinstance(raw, list):
                raw = body.get("models")
            items = raw if isinstance(raw, list) else []
        elif isinstance(body, list):
            items = body
        models: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in items:
            if isinstance(item, str):
                model_id, owner = item, ""
            elif isinstance(item, dict):
                model_id = item.get("id") or item.get("name") or item.get("model") or ""
                owner = item.get("owned_by") or item.get("publisher") or ""
            else:
                continue
            model_id = str(model_id).strip()
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            models.append({
                "id": model_id,
                "owned_by": str(owner or ""),
                "capability": classify_model(model_id),
            })
        models.sort(key=lambda m: m["id"])
        return True, f"models={len(models)}", latency, models
    except EgressDenied as exc:
        return False, f"egress_denied: {exc}", int((time.monotonic() - started) * 1000), []
    except Exception as exc:  # noqa: BLE001 —— 超时/连接失败统一返回失败详情
        return False, str(exc)[:200], int((time.monotonic() - started) * 1000), []


class ModelCatalogService:
    """供应商、模型配置与路由的维护服务（不含配额计算）。"""
    # ---- 供应商 -------------------------------------------------------------
    def list_providers(self, session: Any) -> list[dict[str, Any]]:
        counts = dict(session.execute(
            select(ModelConfig.provider_id, func.count(ModelConfig.config_id))
            .group_by(ModelConfig.provider_id)
        ).all())
        rows = session.execute(
            select(ModelProvider).order_by(ModelProvider.provider_id)
        ).scalars().all()
        return [{
            "provider_id": int(p.provider_id),
            "name": p.name,
            "base_url": p.base_url,
            "enabled": bool(p.enabled),
            "api_key_set": bool(p.api_key_cipher) or p.credential_id is not None,
            "config_count": int(counts.get(int(p.provider_id), 0)),
            "created_at": p.created_at,
            "updated_at": p.updated_at,
        } for p in rows]

    def create_provider(
        self, session: Any, *, name: str, base_url: str, api_key: str | None = None,
        enabled: bool = True, operator: str = "system",
    ) -> dict[str, Any]:
        name = str(name or "").strip()
        if not 1 <= len(name) <= 128:
            raise _invalid("name", "length_1_128")
        if session.execute(
            select(ModelProvider.provider_id).where(ModelProvider.name == name)
        ).first() is not None:
            raise ApiError("COMMON-0409", details={
                "field": "name", "reason": "duplicate", "value": name})
        now = utcnow()
        row = ModelProvider(
            name=name, base_url=_normalize_base_url(base_url),
            api_key_cipher=encrypt_secret(api_key) if api_key else None,
            enabled=bool(enabled), created_at=now, created_by=operator,
            updated_at=now, updated_by=operator,
        )
        session.add(row)
        session.flush()
        record(session, event_code="model_provider_created",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_PROVIDER", object_id=str(row.provider_id),
               detail={"name": name, "base_url": row.base_url},
               created_by=operator)
        return self._provider_view(session, row)

    def update_provider(
        self, session: Any, provider_id: int, *, patch: dict[str, Any],
        operator: str = "system",
    ) -> dict[str, Any]:
        row = session.get(ModelProvider, int(provider_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_provider", "provider_id": provider_id})
        if "name" in patch and patch["name"] is not None:
            name = str(patch["name"]).strip()
            if not 1 <= len(name) <= 128:
                raise _invalid("name", "length_1_128")
            dup = session.execute(
                select(ModelProvider.provider_id).where(
                    ModelProvider.name == name,
                    ModelProvider.provider_id != row.provider_id)
            ).first()
            if dup is not None:
                raise ApiError("COMMON-0409", details={
                    "field": "name", "reason": "duplicate", "value": name})
            row.name = name
        if "base_url" in patch and patch["base_url"]:
            row.base_url = _normalize_base_url(patch["base_url"])
        if patch.get("clear_api_key"):
            row.api_key_cipher = None
            row.credential_id = None
        elif patch.get("api_key") not in (None, ""):
            row.api_key_cipher = encrypt_secret(str(patch["api_key"]))
            row.credential_id = None
        if "enabled" in patch and patch["enabled"] is not None:
            row.enabled = bool(patch["enabled"])
        row.updated_at = utcnow()
        row.updated_by = operator
        session.flush()
        record(session, event_code="model_provider_updated",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_PROVIDER", object_id=str(row.provider_id),
               detail={"name": row.name, "base_url": row.base_url,
                       "api_key_changed": bool(patch.get("api_key") or patch.get("clear_api_key"))},
               created_by=operator)
        return self._provider_view(session, row)

    def delete_provider(self, session: Any, provider_id: int, *,
                        operator: str = "system") -> dict[str, Any]:
        row = session.get(ModelProvider, int(provider_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_provider", "provider_id": provider_id})
        configs = session.execute(
            select(ModelConfig.config_id).where(
                ModelConfig.provider_id == row.provider_id
            ).order_by(ModelConfig.config_id)
        ).scalars().all()
        if configs:
            config_ids = [int(c) for c in configs]
            raise ApiError(
                "COMMON-0409",
                message=(f"该供应商下还有 {len(config_ids)} 个模型（config_id {config_ids}），"
                         "请先在「模型」页签删除这些模型，再删除供应商"),
                details={
                    "field": "provider_id", "reason": "has_model_configs",
                    "provider_id": int(row.provider_id),
                    "config_ids": config_ids,
                    "hint": "模型删除后供应商才能删除；停用模型不算删除",
                })
        session.delete(row)
        record(session, event_code="model_provider_deleted",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_PROVIDER", object_id=str(provider_id),
               detail={"name": row.name}, created_by=operator)
        return {"provider_id": int(provider_id), "deleted": True}

    def test_provider(self, session: Any, provider_id: int, *,
                      operator: str = "system") -> dict[str, Any]:
        row = session.get(ModelProvider, int(provider_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_provider", "provider_id": provider_id})
        api_key = self._api_key(session, row)
        ok, detail, latency = _http_models(row.base_url, api_key)
        record(session, event_code="model_provider_tested",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_PROVIDER", object_id=str(provider_id),
               result="SUCCESS" if ok else "FAILED",
               detail={"ok": ok, "detail": detail, "latency_ms": latency},
               created_by=operator)
        return {"provider_id": int(provider_id), "ok": ok,
                "detail": detail, "latency_ms": latency}

    def test_params(self, *, base_url: str, api_key: str | None,
                    operator: str = "system") -> dict[str, Any]:
        url = _normalize_base_url(base_url)
        ok, detail, latency = _http_models(url, api_key)
        return {"base_url": url, "ok": ok, "detail": detail, "latency_ms": latency}

    def list_remote_models(
        self, session: Any, provider_id: int, capability: str | None = None,
    ) -> dict[str, Any]:
        """读取供应商 /models 的可用模型清单（只读，不回显密钥）。

        - 每条记录带 `capability`（按模型名推断）、`capability_inferred`
          与 `already_added`。
        - 传入 `capability` 时只返回该能力的候选：对话额外带上 UNKNOWN
          （私有命名/新模型不至于被误藏，界面会标注“未识别”）；向量/重排
          只返回明确命中的模型。已知的图像/语音/视频归 OTHER，不混入对话。
        - `unknown_count` 提示整份清单里未识别的数量。
        """
        row = session.get(ModelProvider, int(provider_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_provider", "provider_id": provider_id})
        wanted = self._capability(capability) if capability else None
        api_key = self._api_key(session, row)
        ok, detail, latency, models = _fetch_model_ids(row.base_url, api_key)
        existing = set(session.execute(
            select(ModelConfig.model_name).where(
                ModelConfig.provider_id == int(provider_id))
        ).scalars().all())
        unknown_count = sum(1 for item in models if item["capability"] == CAPABILITY_UNKNOWN)
        total = len(models)
        if wanted is not None:
            allowed = {wanted}
            if wanted == CAPABILITY_CHAT:
                allowed.add(CAPABILITY_UNKNOWN)
            models = [item for item in models if item["capability"] in allowed]
        for item in models:
            item["already_added"] = item["id"] in existing
            item["capability_inferred"] = (
                item["capability"] != CAPABILITY_UNKNOWN)
        return {
            "provider_id": int(provider_id),
            "provider_name": row.name,
            "base_url": row.base_url,
            "ok": ok,
            "detail": detail,
            "latency_ms": latency,
            "capability": wanted,
            "total": total,
            "count": len(models),
            "unknown_count": unknown_count,
            "models": models,
        }

    # ---- 模型配置 -----------------------------------------------------------
    def create_config(
        self, session: Any, *, provider_id: int, capability: str,
        model_name: str, max_tokens: int | None = None,
        temperature: float | None = None, enabled: bool = True,
        make_default_route: bool = True, route_key: str | None = None,
        priority: int = 100, operator: str = "system",
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        provider = session.get(ModelProvider, int(provider_id))
        if provider is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_provider", "provider_id": provider_id})
        capability = self._capability(capability)
        model_name = self._model_name(model_name)
        self._validate_limits(max_tokens, temperature)
        cleaned_params = validate_params(capability, params)
        dup = session.execute(
            select(ModelConfig.config_id).where(
                ModelConfig.provider_id == int(provider_id),
                ModelConfig.model_name == model_name,
                ModelConfig.capability == capability)
        ).first()
        if dup is not None:
            raise ApiError("COMMON-0409", details={
                "field": "model_name", "reason": "duplicate",
                "provider_id": int(provider_id), "capability": capability})
        now = utcnow()
        row = ModelConfig(
            provider_id=int(provider_id), model_name=model_name,
            capability=capability, max_tokens=max_tokens,
            temperature=temperature, enabled=bool(enabled),
            params_json=cleaned_params or None,
            created_at=now, created_by=operator, updated_at=now, updated_by=operator,
        )
        session.add(row)
        session.flush()
        route = None
        if make_default_route:
            route = self._ensure_route(
                session, capability=capability, route_key=route_key,
                config_id=int(row.config_id), priority=priority,
                operator=operator,
            )
        record(session, event_code="model_config_created",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_CONFIG", object_id=str(row.config_id),
               detail={"provider_id": int(provider_id), "capability": capability,
                       "model_name": model_name,
                       "route_id": int(route.route_id) if route is not None else None},
               created_by=operator)
        return {"config": self._config_view(session, row),
                "route": self._route_view(session, route) if route is not None else None}

    def update_config(
        self, session: Any, config_id: int, *, patch: dict[str, Any],
        operator: str = "system",
    ) -> dict[str, Any]:
        row = session.get(ModelConfig, int(config_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_config", "config_id": config_id})
        new_capability = patch.get("capability")
        if new_capability is not None and self._capability(new_capability) != row.capability:
            route_ids = self._route_ids(session, row.config_id)
            if route_ids:
                raise ApiError(
                    "COMMON-0409",
                    message=(f"该模型仍被 {len(route_ids)} 条路由引用（路由 {route_ids}），"
                             "不能更换能力；请先删除这些路由"),
                    details={"field": "capability", "reason": "route_in_use",
                             "route_ids": route_ids})
            row.capability = new_capability
            # 能力换了，旧能力的专属参数不再适用；未显式提交 params 时清空，
            # 避免 OCR 参数残留在对话模型上被 /model-configs 展示成脏数据。
            if "params" not in patch:
                row.params_json = None
        if patch.get("provider_id") is not None:
            provider = session.get(ModelProvider, int(patch["provider_id"]))
            if provider is None:
                raise ApiError("COMMON-0404", details={
                    "resource": "model_provider", "provider_id": patch["provider_id"]})
            route_ids = self._route_ids(session, row.config_id)
            if route_ids:
                raise ApiError(
                    "COMMON-0409",
                    message=(f"该模型仍被 {len(route_ids)} 条路由引用（路由 {route_ids}），"
                             "不能更换供应商；请先删除这些路由"),
                    details={"field": "provider_id", "reason": "route_in_use",
                             "route_ids": route_ids})
            row.provider_id = int(patch["provider_id"])
        if patch.get("model_name") is not None:
            model_name = self._model_name(patch["model_name"])
            dup = session.execute(
                select(ModelConfig.config_id).where(
                    ModelConfig.provider_id == row.provider_id,
                    ModelConfig.model_name == model_name,
                    ModelConfig.capability == row.capability,
                    ModelConfig.config_id != row.config_id)
            ).first()
            if dup is not None:
                raise ApiError("COMMON-0409", details={
                    "field": "model_name", "reason": "duplicate"})
            row.model_name = model_name
        if "max_tokens" in patch:
            self._validate_limits(patch.get("max_tokens"), None)
            row.max_tokens = patch.get("max_tokens")
        if "temperature" in patch:
            self._validate_limits(None, patch.get("temperature"))
            row.temperature = patch.get("temperature")
        if "params" in patch:
            cleaned = validate_params(row.capability, patch.get("params"))
            row.params_json = cleaned or None
        if "enabled" in patch and patch["enabled"] is not None:
            new_enabled = bool(patch["enabled"])
            if not new_enabled:
                routes = self._enabled_route_ids(session, row.config_id)
                if routes:
                    raise ApiError("COMMON-0409", message=(
                        "该模型仍被启用中的路由引用，请先停用这些路由再停用模型"),
                        details={
                            "field": "enabled", "reason": "enabled_route_in_use",
                            "route_ids": routes,
                            "hint": "该模型仍被启用中的路由引用，请先停用这些路由再停用模型"})
            row.enabled = new_enabled
        row.updated_at = utcnow()
        row.updated_by = operator
        session.flush()
        record(session, event_code="model_config_updated",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_CONFIG", object_id=str(row.config_id),
               detail={"capability": row.capability, "model_name": row.model_name},
               created_by=operator)
        return self._config_view(session, row)

    def test_config_params(
        self, session: Any, *, provider_id: int, capability: str,
        model_name: str, max_tokens: int | None = None,
        temperature: float | None = None,
        params: dict[str, Any] | None = None, operator: str = "system",
    ) -> dict[str, Any]:
        """存前试连单个模型：按能力发一次最小真实调用，验证模型本身可用。

        与供应商「测试连通」（只探测 GET /models）不同，这里会真正请求
        /chat/completions、/embeddings、/rerank 或 OCR 端点，能发现
        「清单里有、实际已下线/无权限/欠费」的模型。不落库、不写 usage_log、
        不触发熔断（临时路由 config_id=None）。
        """
        provider = session.get(ModelProvider, int(provider_id))
        if provider is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_provider", "provider_id": provider_id})
        capability = self._capability(capability)
        model_name = self._model_name(model_name)
        self._validate_limits(max_tokens, temperature)
        cleaned = validate_params(capability, params)
        route = ResolvedRoute(
            base_url=provider.base_url, model_name=model_name,
            api_key=self._api_key(session, provider),
            config_id=None, provider_id=int(provider.provider_id),
            max_tokens=max_tokens,
            temperature=float(temperature) if temperature is not None else None,
            source="db", params=cleaned,
        )
        ok, detail, latency = probe_route(route, capability=capability)
        return {
            "provider_id": int(provider.provider_id),
            "provider_name": provider.name,
            "capability": capability,
            "model_name": model_name,
            "ok": ok,
            "detail": detail,
            "latency_ms": latency,
        }

    def delete_config(self, session: Any, config_id: int, *,
                      operator: str = "system") -> dict[str, Any]:
        """删除模型配置。

        引用规则（与「停用模型」保持一致，只看路由是否启用）：
        - 仍有**启用中**路由引用（主或回退）→ 409，并给出路由编号，提示先停用；
        - 只剩**已停用**路由引用 → 这些路由已经不起作用，随模型一起删除，
          避免出现「停了路由却还是删不掉模型」的死锁。
        """
        row = session.get(ModelConfig, int(config_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_config", "config_id": config_id})
        routes = session.execute(
            select(ModelRoute).where(
                (ModelRoute.config_id == row.config_id)
                | (ModelRoute.fallback_config_id == row.config_id)
            ).order_by(ModelRoute.route_id)
        ).scalars().all()
        enabled = [r for r in routes if r.enabled]
        if enabled:
            labels = "、".join(
                "#{0}（{1}{2}）".format(
                    int(r.route_id), r.capability,
                    "/" + r.route_key if r.route_key else "")
                for r in enabled
            )
            raise ApiError(
                "COMMON-0409",
                message=(
                    f"该模型仍被 {len(enabled)} 条启用中的路由引用：{labels}。"
                    "请先在「模型路由」停用这些路由，再删除本模型"
                ),
                details={
                    "field": "config_id", "reason": "enabled_route_in_use",
                    "route_ids": [int(r.route_id) for r in enabled],
                    "hint": "停用路由后即可删除模型；停用的路由会随模型一起清理",
                })

        deleted_routes: list[int] = []
        for r in routes:
            session.delete(r)
            deleted_routes.append(int(r.route_id))
            record(session, event_code="model_route_deleted",
                   subject_type="USER", subject_id=operator,
                   object_type="MODEL_ROUTE", object_id=str(r.route_id),
                   detail={"reason": "cascade_with_model_config",
                           "config_id": int(row.config_id),
                           "capability": r.capability, "route_key": r.route_key},
                   created_by=operator)

        # 无 ORM relationship 时 SQLAlchemy 不保证删除顺序，先 flush 掉子表再删主表
        session.flush()

        # usage_log 也有指向 model_config 的外键，且是历史账单/延迟数据：
        # 解除关联（config_id 置空）而不是删除记录，否则删模型会直接 500。
        detached_usage = session.execute(
            sa_text("UPDATE public.usage_log SET config_id = NULL WHERE config_id = :cid"),
            {"cid": int(row.config_id)},
        ).rowcount

        session.delete(row)
        record(session, event_code="model_config_deleted",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_CONFIG", object_id=str(config_id),
               detail={"model_name": row.model_name,
                       "deleted_routes": deleted_routes,
                       "detached_usage_rows": int(detached_usage or 0)},
               created_by=operator)
        return {"config_id": int(config_id), "deleted": True,
                "deleted_routes": deleted_routes,
                "detached_usage_rows": int(detached_usage or 0)}

    # ---- 路由 ---------------------------------------------------------------
    def create_route(
        self, session: Any, *, capability: str, config_id: int,
        route_key: str | None = None, priority: int = 100,
        fallback_config_id: int | None = None, quota_ref: str | None = None,
        enabled: bool = True, operator: str = "system",
    ) -> dict[str, Any]:
        capability = self._capability(capability)
        config = session.get(ModelConfig, int(config_id))
        if config is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_config", "config_id": config_id})
        if config.capability != capability:
            raise _invalid("config_id", "capability_mismatch",
                           config_capability=config.capability)
        if enabled:
            provider = session.get(ModelProvider, int(config.provider_id))
            if not config.enabled or provider is None or not provider.enabled:
                raise _invalid("config_id", "target_disabled",
                               message="路由指向的模型或供应商未启用，请先启用后再创建启用中的路由",
                               hint="先启用该模型与供应商，再创建启用中的路由")
        route_key = self._route_key(route_key)
        self._validate_route_targets(session, capability, int(config_id),
                                     fallback_config_id)
        self._assert_route_unique(session, capability, route_key, int(priority))
        row = ModelRoute(
            capability=capability, route_key=route_key,
            config_id=int(config_id), priority=int(priority),
            enabled=bool(enabled), fallback_config_id=fallback_config_id,
            quota_ref=(str(quota_ref)[:128] if quota_ref else None),
            created_at=utcnow(), created_by=operator,
            updated_at=utcnow(), updated_by=operator,
        )
        session.add(row)
        session.flush()
        record(session, event_code="model_route_created",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_ROUTE", object_id=str(row.route_id),
               detail={"capability": capability, "route_key": route_key,
                       "config_id": int(config_id)},
               created_by=operator)
        return self._route_view(session, row)

    def delete_route(self, session: Any, route_id: int, *,
                     operator: str = "system") -> dict[str, Any]:
        row = session.get(ModelRoute, int(route_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_route", "route_id": route_id})
        session.delete(row)
        record(session, event_code="model_route_deleted",
               subject_type="USER", subject_id=operator,
               object_type="MODEL_ROUTE", object_id=str(route_id),
               detail={"capability": row.capability, "route_key": row.route_key},
               created_by=operator)
        return {"route_id": int(route_id), "deleted": True}

    # ---- 内部 ---------------------------------------------------------------

    def set_default_route(self, session: Any, route_id: int, *,
                          operator: str = "api") -> dict[str, Any]:
        """把路由设为其能力的平台默认（仅 route_key 为空的候选）。

        目标 priority 提到 1000，同能力其它平台默认路由降为 100；
        resolve 按 capability + route_key IS NULL + priority 最大者取默认。
        """
        from backend.core.engines.model_gateway.models import ModelRoute

        row = session.get(ModelRoute, int(route_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_route", "reason": "not_found"})
        if row.route_key:
            raise ApiError("COMMON-0422", details={
                "field": "route_key", "reason": "named_route_cannot_be_default"})
        siblings = session.execute(
            select(ModelRoute).where(
                ModelRoute.capability == row.capability,
                ModelRoute.route_key.is_(None))).scalars().all()
        for r in siblings:
            if int(r.route_id) == int(route_id):
                r.priority = 1000
                r.updated_by = operator
            else:
                r.priority = min(int(r.priority), 100)
                r.updated_by = operator
        session.flush()
        return self._route_view(session, row)

    @staticmethod
    def _capability(value: str) -> str:
        capability = str(value or "").upper()
        if capability not in CAPABILITIES:
            raise _invalid("capability", "unsupported", allowed=list(CAPABILITIES))
        return capability

    @staticmethod
    def _model_name(value: str) -> str:
        name = str(value or "").strip()
        if not 1 <= len(name) <= 256:
            raise _invalid("model_name", "length_1_256")
        return name

    @staticmethod
    def _route_key(value: str | None) -> str | None:
        if value is None:
            return None
        key = str(value).strip()
        if not key:
            return None
        if len(key) > 64:
            raise _invalid("route_key", "too_long", max_length=64)
        return key

    @staticmethod
    def _validate_limits(max_tokens: int | None, temperature: float | None) -> None:
        if max_tokens is not None and not 1 <= int(max_tokens) <= 10_000_000:
            raise _invalid("max_tokens", "out_of_range", min=1, max=10_000_000)
        if temperature is not None and not 0 <= float(temperature) <= 2:
            raise _invalid("temperature", "out_of_range", min=0, max=2)

    @staticmethod
    def _validate_route_targets(
        session: Any, capability: str, config_id: int,
        fallback_config_id: int | None,
    ) -> None:
        if fallback_config_id is None:
            return
        if int(fallback_config_id) == int(config_id):
            raise _invalid("fallback_config_id", "must_differ_from_primary")
        fallback = session.get(ModelConfig, int(fallback_config_id))
        if fallback is None:
            raise ApiError("COMMON-0404", details={
                "resource": "model_config", "config_id": fallback_config_id})
        if fallback.capability != capability:
            raise _invalid("fallback_config_id", "capability_mismatch")

    @staticmethod
    def _assert_route_unique(
        session: Any, capability: str, route_key: str | None, priority: int,
    ) -> None:
        if route_key is None:
            return  # 平台默认路由允许多条（NULL 不参与唯一比较，按优先级取第一条）
        dup = session.execute(
            select(ModelRoute.route_id).where(
                ModelRoute.capability == capability,
                ModelRoute.route_key == route_key,
                ModelRoute.priority == int(priority))
        ).first()
        if dup is not None:
            raise ApiError("COMMON-0409", details={
                "field": "priority", "reason": "duplicate_route",
                "capability": capability, "route_key": route_key,
                "priority": int(priority)})

    def _ensure_route(
        self, session: Any, *, capability: str, route_key: str | None,
        config_id: int, priority: int, operator: str,
    ) -> ModelRoute:
        route_key = self._route_key(route_key)
        existing = session.execute(
            select(ModelRoute).where(
                ModelRoute.capability == capability,
                ModelRoute.config_id == int(config_id),
                ModelRoute.route_key.is_(None) if route_key is None
                else ModelRoute.route_key == route_key)
        ).scalars().first()
        if existing is not None:
            return existing
        self._assert_route_unique(session, capability, route_key, int(priority))
        # 目标模型/供应商未启用时，自动生成的路由只能是停用态，
        # 否则会出现「启用路由指向停用模型」→ 对话 MODEL-1003。
        config = session.get(ModelConfig, int(config_id))
        provider = (session.get(ModelProvider, int(config.provider_id))
                    if config is not None else None)
        route_enabled = bool(
            config is not None and config.enabled
            and provider is not None and provider.enabled
        )
        row = ModelRoute(
            capability=capability, route_key=route_key, config_id=int(config_id),
            priority=int(priority), enabled=route_enabled,
            created_at=utcnow(), created_by=operator,
            updated_at=utcnow(), updated_by=operator,
        )
        session.add(row)
        session.flush()
        return row

    @staticmethod
    def _route_uses(session: Any, config_id: int) -> bool:
        used = session.execute(
            select(ModelRoute.route_id).where(
                (ModelRoute.config_id == int(config_id))
                | (ModelRoute.fallback_config_id == int(config_id))
            ).limit(1)
        ).first()
        return used is not None

    @staticmethod
    def _route_ids(session: Any, config_id: int) -> list[int]:
        """引用该模型的全部路由（无论启用与否），用于给出可操作的错误信息。"""
        rows = session.execute(
            select(ModelRoute.route_id).where(
                (ModelRoute.config_id == int(config_id))
                | (ModelRoute.fallback_config_id == int(config_id))
            ).order_by(ModelRoute.route_id)
        ).scalars().all()
        return [int(r) for r in rows]

    @staticmethod
    def _enabled_route_ids(session: Any, config_id: int) -> list[int]:
        """引用该模型的「启用中」路由（主/回退），用于阻止停用导致 1003。"""
        rows = session.execute(
            select(ModelRoute.route_id).where(
                ModelRoute.enabled.is_(True),
                (ModelRoute.config_id == int(config_id))
                | (ModelRoute.fallback_config_id == int(config_id)),
            )
        ).scalars().all()
        return [int(r) for r in rows]

    @staticmethod
    def _api_key(session: Any, provider: ModelProvider) -> str | None:
        if provider.credential_id is not None:
            cipher = session.execute(
                sa_text("SELECT cipher_text FROM public.credential WHERE credential_id = :cid"),
                {"cid": provider.credential_id},
            ).scalar()
            if cipher is not None:
                return decrypt_secret(bytes(cipher))
        if provider.api_key_cipher:
            return decrypt_secret(bytes(provider.api_key_cipher))
        return None

    @staticmethod
    def _provider_view(session: Any, row: ModelProvider) -> dict[str, Any]:
        count = int(session.execute(
            select(func.count(ModelConfig.config_id)).where(
                ModelConfig.provider_id == row.provider_id)
        ).scalar_one())
        return {
            "provider_id": int(row.provider_id),
            "name": row.name,
            "base_url": row.base_url,
            "enabled": bool(row.enabled),
            "api_key_set": bool(row.api_key_cipher) or row.credential_id is not None,
            "config_count": count,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @staticmethod
    def _config_view(session: Any, row: ModelConfig) -> dict[str, Any]:
        provider = session.get(ModelProvider, int(row.provider_id))
        return {
            "config_id": int(row.config_id),
            "provider_id": int(row.provider_id),
            "provider": getattr(provider, "name", None),
            "capability": row.capability,
            "model_name": row.model_name,
            "max_tokens": int(row.max_tokens) if row.max_tokens is not None else None,
            "temperature": float(row.temperature) if row.temperature is not None else None,
            "params": dict(row.params_json or {}),
            "enabled": bool(row.enabled),
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @staticmethod
    def _route_view(session: Any, row: ModelRoute) -> dict[str, Any]:
        config = session.get(ModelConfig, int(row.config_id))
        provider = session.get(ModelProvider, int(config.provider_id)) if config else None
        return {
            "route_id": int(row.route_id),
            "capability": row.capability,
            "route_key": row.route_key,
            "config_id": int(row.config_id),
            "priority": int(row.priority),
            "enabled": bool(row.enabled),
            "fallback_config_id": int(row.fallback_config_id)
            if row.fallback_config_id is not None else None,
            "quota_ref": row.quota_ref,
            "model_name": getattr(config, "model_name", None),
            "provider": getattr(provider, "name", None),
        }
