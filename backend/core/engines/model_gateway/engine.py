"""模型网关（MG-01/02/03，M0；详设 02 §7）：Chat/Embedding/Rerank/OCR 四适配、路由、熔断、用量。

- 路由：resolve(capability, route_key) —— DB model_route 优先精确 route_key 匹配，
  再回退 route_key IS NULL 的平台默认路由，同组内 priority 大者优先；
  DB 无路由时回退环境变量 OPS_LLM_BASE_URL / OPS_LLM_API_KEY / OPS_LLM_MODEL
  （模型服务地址两种配置方式均可配，不硬编码）。
- 出站：同步门面 httpx.Client 经 EgressGuard.client(purpose="model")；
  异步门面 httpx.AsyncClient 经 EgressGuard.async_client（同一 check_url 复检）。
- 熔断：per config_id 连续失败 N 次（settings.model_breaker_threshold，默认 5）
  → OPEN 冷却 settings.model_breaker_cooldown_s（默认 60s），冷却后半开放行一次探测；
  OPEN 期间直接抛 MODEL-1002。
- 用量：每次调用（成功/失败）写 public.usage_log 独立短事务（计量不随业务回滚丢失）；
  tokens 从响应 usage 取，缺失按字符长度估算并标 estimated=true；latency 实测。
- 凭据：provider 优先引用 credential 密文（cipher_text），否则 provider.api_key_cipher
  AES-256-GCM 密文列；运行时解密注入，日志/usage 不落明文。
  （engines 层禁止 import core.modules —— 分层契约，故本文件自带同构 AES-GCM 帮助函数，
  算法与 identity.service.encrypt_secret/decrypt_secret 一致：nonce12 + AESGCM。）

OpenAI 兼容端点：/chat/completions、/embeddings；rerank 无 OpenAI 兼容标准，
按业界常见 POST {base_url}/rerank（Cohere/Jina 风格：{model, query, documents, top_n}
→ results[{index, relevance_score}]）实现。

OCR 无统一协议（M4-41）：按供应商/模型名识别四种风格——
- MINERU：multipart POST {base_url}/file_parse（PDF/图片整包解析，返回 md_content）；
- MINERU_CLOUD：MinerU 官方云 API（base_url 含 mineru.net 或 /api/v4）——
  POST /api/v4/file-urls/batch 申请上传链接 → PUT 文件 → 轮询
  /api/v4/extract-results/batch/{batch_id} → 下载 full_zip_url 解包取 markdown；
- PADDLE：POST {base_url}/ocr {images:[base64]}（PaddleOCR 3.x / PaddleX 服务），
  404/405 时回退 /predict/ocr_system；
- GENERIC：POST {base_url}/ocr {image: base64}，兼容自建轻量服务。
PDF 逐页识别由 knowledge.pipeline 用 pypdfium2 渲染后传入 images。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from backend.settings import get_settings
from backend.shared.common.errors import ApiError
from backend.shared.common.logging import request_id_var

# ---- 错误码（contracts/schemas/errors.yaml 已登记） --------------------------
ERR_UNAVAILABLE = "MODEL-1001"   # 上游不可用/HTTP 非 2xx/连接失败
ERR_BREAKER_OPEN = "MODEL-1002"  # 网关熔断
ERR_NOT_CONFIGURED = "MODEL-1003"  # 路由/端点未配置

CONFIG_HINT = "模型服务地址在 model_provider 配置或 OPS_LLM_BASE_URL 环境变量，均可配"

CAPABILITY_CHAT = "CHAT"
CAPABILITY_EMBEDDING = "EMBEDDING"
CAPABILITY_RERANK = "RERANK"
CAPABILITY_OCR = "OCR"

_ESTIMATED_CHARS_PER_TOKEN = 4  # 粗略估算口径（中英混合偏保守）


# ---- AES-256-GCM（与 identity.service 同构；engines 层分层约束见文件头） -------
def _derive_key(master_key: str) -> bytes:
    return hashlib.sha256(master_key.encode("utf-8")).digest()


def encrypt_secret(plain: str, master_key: str | None = None) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _derive_key(master_key or get_settings().master_key)
    nonce12 = uuid.uuid4().bytes[:12]
    return nonce12 + AESGCM(key).encrypt(nonce12, plain.encode("utf-8"), None)


def decrypt_secret(cipher_text: bytes, master_key: str | None = None) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _derive_key(master_key or get_settings().master_key)
    nonce12, ct = bytes(cipher_text[:12]), bytes(cipher_text[12:])
    return AESGCM(key).decrypt(nonce12, ct, None).decode("utf-8")


# ---- 路由解析结果 ------------------------------------------------------------
@dataclass
class ResolvedRoute:
    """resolve 结果：调用与计量所需的最小上下文（api_key 仅内存，不落日志）。"""

    base_url: str
    model_name: str
    api_key: str | None = None
    config_id: int | None = None
    provider_id: int | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    route_key: str | None = None
    source: str = "db"  # db | env
    quota_ref: str | None = None
    fallback_config_id: int | None = None
    # 能力专属参数（M4-43）：OCR 的 model_version/enable_formula/enable_table/
    # language、RERANK 的 top_n 等；结构见 modules/model/capability_specs.py。
    params: dict = field(default_factory=dict)


@dataclass
class _BreakerState:
    failures: int = 0
    opened_until: float = 0.0

    def is_open(self, now: float) -> bool:
        return now < self.opened_until


# ---- 同步门面 ----------------------------------------------------------------
class ModelGateway:
    """模型网关同步门面（core Service / Celery worker 用）。

    sessionmaker / client_factory 可注入（测试用 MockTransport；生产缺省走
    persistence 默认 sessionmaker + EgressGuard.client）。
    """

    def __init__(
        self,
        sessionmaker: Any = None,
        settings: Any = None,
        client_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        self._sm = sessionmaker
        self._settings = settings or get_settings()
        self._client_factory = client_factory or self._default_client
        self._breakers: dict[int, _BreakerState] = {}

    # ---- 基础设施 ----
    @staticmethod
    def _default_client(base_url: str, purpose: str = "model"):  # noqa: ANN201
        # 必须用 guard_from_settings()：裸 EgressGuard() 是空白名单，
        # 内网模型/OCR 地址即便登记在 OPS_EGRESS_PRIVATE_ALLOW 也会被拒。
        from backend.shared.security.egress import guard_from_settings

        return guard_from_settings().client(
            purpose=purpose, timeout_s=get_settings().llm_timeout_s)

    def _session(self):  # noqa: ANN201
        if self._sm is not None:
            return self._sm()
        from backend.shared.persistence import base as pbase

        return pbase._get_default_sessionmaker()()

    def _breaker(self, config_id: int) -> _BreakerState:
        return self._breakers.setdefault(config_id, _BreakerState())

    # ---- 路由解析（02 §7.2） ----
    def resolve(self, capability: str, route_key: str | None = None) -> ResolvedRoute:
        """DB model_route 精确匹配 > 平台默认（route_key NULL），priority 大者优先；
        DB 无配置回退 OPS_LLM_* 环境变量；两者皆无 → MODEL-1003。"""
        from sqlalchemy import select

        from backend.core.engines.model_gateway.models import (
            ModelConfig,
            ModelProvider,
            ModelRoute,
        )

        with self._session() as session:
            row = (
                session.execute(
                    select(ModelRoute, ModelConfig, ModelProvider)
                    .join(ModelConfig, ModelRoute.config_id == ModelConfig.config_id)
                    .join(ModelProvider, ModelConfig.provider_id == ModelProvider.provider_id)
                    .where(
                        ModelRoute.enabled.is_(True),
                        ModelConfig.enabled.is_(True),
                        ModelProvider.enabled.is_(True),
                        ModelConfig.capability == capability,
                        ModelRoute.route_key == route_key,
                    )
                    .order_by(ModelRoute.priority.desc())
                    .limit(1)
                ).first()
                if route_key is not None
                else None
            )
            if row is None:
                row = session.execute(
                    select(ModelRoute, ModelConfig, ModelProvider)
                    .join(ModelConfig, ModelRoute.config_id == ModelConfig.config_id)
                    .join(ModelProvider, ModelConfig.provider_id == ModelProvider.provider_id)
                    .where(
                        ModelRoute.enabled.is_(True),
                        ModelConfig.enabled.is_(True),
                        ModelProvider.enabled.is_(True),
                        ModelConfig.capability == capability,
                        ModelRoute.route_key.is_(None),
                    )
                    .order_by(ModelRoute.priority.desc())
                    .limit(1)
                ).first()
            if row is not None:
                route, config, provider = row
                now_mono = time.monotonic()
                if route.fallback_config_id is not None and \
                        self._breaker(int(config.config_id)).is_open(now_mono):
                    fallback = session.execute(
                        select(ModelConfig, ModelProvider)
                        .join(ModelProvider, ModelConfig.provider_id == ModelProvider.provider_id)
                        .where(
                            ModelConfig.config_id == int(route.fallback_config_id),
                            ModelConfig.enabled.is_(True),
                            ModelProvider.enabled.is_(True),
                        )
                    ).first()
                    if fallback is not None:
                        config, provider = fallback
                return ResolvedRoute(
                    base_url=provider.base_url,
                    model_name=config.model_name,
                    api_key=self._load_api_key(session, provider),
                    config_id=config.config_id,
                    provider_id=provider.provider_id,
                    max_tokens=config.max_tokens,
                    temperature=float(config.temperature) if config.temperature is not None else None,
                    route_key=route.route_key,
                    source="db",
                    quota_ref=route.quota_ref,
                    fallback_config_id=route.fallback_config_id,
                    params=dict(config.params_json or {}),
                )

        # 环境变量兜底（部署一条命令可配）。
        # Embedding 有独立配置时必须优先使用它，不能回落 CHAT 的
        # OPS_LLM_*（DeepSeek /chat 服务不实现 /embeddings）。
        if capability == CAPABILITY_EMBEDDING:
            base_url = self._settings.embed_base_url
            model_name = self._settings.embed_model
            api_key = self._settings.embed_api_key
        else:
            base_url = self._settings.llm_base_url
            model_name = getattr(self._settings, "llm_model", None)
            api_key = self._settings.llm_api_key
        if base_url and model_name:
            return ResolvedRoute(
                base_url=base_url.rstrip("/"),
                model_name=model_name,
                api_key=api_key,
                config_id=None,
                route_key=route_key,
                source="env",
            )
        raise ApiError(ERR_NOT_CONFIGURED,
                       message=f"模型路由未配置：请为能力 {capability} 配置并启用默认路由",
                       details={
                           "capability": capability, "route_key": route_key,
                           "hint": CONFIG_HINT,
                       })

    def _load_api_key(self, session: Any, provider: Any) -> str | None:
        """凭据注入（02 §7.4）：credential.cipher_text 优先，其次 provider.api_key_cipher。"""
        from sqlalchemy import text as sa_text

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

    # ---- 三适配（02 §7.3） ----
    def chat(
        self, messages: list[dict], *, route_key: str | None = None,
        usage_ctx: dict[str, Any] | None = None, **kw: Any,
    ) -> dict:
        """OpenAI 兼容 POST {base_url}/chat/completions → {content, usage, model}。

        usage_ctx（M4-03）：{user_id, app_ref, api_key_id} 计量归属，不进入上游 payload。
        """
        route = self.resolve(CAPABILITY_CHAT, route_key)
        started = time.monotonic()
        payload: dict[str, Any] = {"model": route.model_name, "messages": messages}
        max_tokens = kw.pop("max_tokens", route.max_tokens)
        temperature = kw.pop("temperature", route.temperature)
        if max_tokens is None:
            # 输出护栏：路由未配置时兜底默认上限（决策层改造，审计 P1-11）
            max_tokens = getattr(self._settings, "llm_max_tokens_default", 2048)
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature
        payload.update(kw)
        try:
            body = self._post(route, "/chat/completions", payload)
        except ApiError:
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            raise
        usage = body.get("usage") or {}
        latency_ms = self._record_usage(
            route, CAPABILITY_CHAT,
            usage.get("prompt_tokens"), usage.get("completion_tokens"), started,
            estimated=usage.get("prompt_tokens") is None, usage_ctx=usage_ctx,
        )
        choices = body.get("choices") or [{}]
        return {
            "content": (choices[0].get("message") or {}).get("content", ""),
            "finish_reason": choices[0].get("finish_reason"),
            "usage": usage,
            "model": body.get("model", route.model_name),
            "config_id": route.config_id,
            "latency_ms": latency_ms,
        }

    def chat_stream_parts(
        self, messages: list[dict], *, route_key: str | None = None,
        usage_ctx: dict[str, Any] | None = None, **kw: Any,
    ) -> Iterator[tuple[str, str]]:
        """SSE 增量迭代器（带类型）：yield (kind, text)，kind ∈ {reasoning, content}。

        思考型模型（qwen3.6 等）的推理增量以 reasoning_content 下发，
        本方法原样透传，由调用方决定展示策略；usage 落库语义同 chat_stream。
        """
        route = self.resolve(CAPABILITY_CHAT, route_key)
        started = time.monotonic()
        payload: dict[str, Any] = {
            "model": route.model_name, "messages": messages, "stream": True,
        }
        if route.max_tokens is not None:
            payload["max_tokens"] = route.max_tokens
        else:
            # 输出护栏：路由未配置时兜底默认上限（决策层改造，审计 P1-11）
            payload["max_tokens"] = getattr(self._settings, "llm_max_tokens_default", 2048)
        if route.temperature is not None:
            payload["temperature"] = route.temperature
        payload.update(kw)
        client = self._client_factory(route.base_url, "model")
        self._breaker_check(route)
        prompt_est = _estimate_messages_tokens(messages)
        completion_chars = 0
        try:
            with client.stream(
                "POST",
                f"{route.base_url.rstrip('/')}/chat/completions",
                json=payload,
                headers=self._headers(route),
            ) as resp:
                if resp.status_code >= 300:
                    _raise_unavailable("chat_stream_parts", resp.status_code)
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    delta = ((chunk.get("choices") or [{}])[0].get("delta") or {})
                    reasoning = delta.get("reasoning_content") or ""
                    if reasoning:
                        completion_chars += len(reasoning)
                        yield "reasoning", reasoning
                    piece = delta.get("content") or ""
                    if piece:
                        completion_chars += len(piece)
                        yield "content", piece
        except ApiError:
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise
        except Exception:
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise
        self._record_usage(route, CAPABILITY_CHAT, None,
                           prompt_est, completion_chars, started, False,
                           usage_ctx=usage_ctx)

    def chat_stream(
        self, messages: list[dict], *, route_key: str | None = None,
        usage_ctx: dict[str, Any] | None = None, **kw: Any,
    ) -> Iterator[str]:
        """同端点 stream=true：SSE 增量迭代器（SSE 消费/聚合策略在 agent 王国）。
        全流结束后落一条 usage_log（tokens 缺失按估算）。只透传正文增量。"""
        for kind, piece in self.chat_stream_parts(
                messages, route_key=route_key, usage_ctx=usage_ctx, **kw):
            if kind == "content":
                yield piece
        route = self.resolve(CAPABILITY_CHAT, route_key)
        started = time.monotonic()
        payload: dict[str, Any] = {
            "model": route.model_name, "messages": messages, "stream": True,
        }
        if route.max_tokens is not None:
            payload["max_tokens"] = route.max_tokens
        else:
            # 输出护栏：路由未配置时兜底默认上限（决策层改造，审计 P1-11）
            payload["max_tokens"] = getattr(self._settings, "llm_max_tokens_default", 2048)
        if route.temperature is not None:
            payload["temperature"] = route.temperature
        payload.update(kw)
        client = self._client_factory(route.base_url, "model")
        self._breaker_check(route)
        prompt_est = _estimate_messages_tokens(messages)
        completion_chars = 0
        try:
            with client.stream(
                "POST",
                f"{route.base_url.rstrip('/')}/chat/completions",
                json=payload,
                headers=self._headers(route),
            ) as resp:
                if resp.status_code >= 300:
                    _raise_unavailable("chat_stream", resp.status_code)
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    delta = ((chunk.get("choices") or [{}])[0].get("delta") or {})
                    piece = delta.get("content") or ""
                    if piece:
                        completion_chars += len(piece)
                        yield piece
        except ApiError:
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise
        except Exception as exc:  # noqa: BLE001 —— 传输层异常统一收口
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={"op": "chat_stream", "reason": str(exc)}) from exc
        self._record_usage(
            route, CAPABILITY_CHAT,
            prompt_est, max(1, completion_chars // _ESTIMATED_CHARS_PER_TOKEN) if completion_chars else 0,
            started, estimated=True, usage_ctx=usage_ctx,
        )
        self._breaker_success(route)

    def embed(self, texts: list[str], *, route_key: str | None = None) -> list[list[float]]:
        """OpenAI 兼容 POST {base_url}/embeddings {model, input} → 向量列表。

        上游对单次 `input` 条数有上限（百炼/MaaS 常见 10~25，超出直接 400
        `batch size is invalid`），因此按 `embed_batch_size` 分批调用并顺序拼回。
        """
        route = self.resolve(CAPABILITY_EMBEDDING, route_key)
        if not texts:
            return []
        started = time.monotonic()
        batch_size = max(1, int(getattr(self._settings, "embed_batch_size", 10) or 10))
        vectors: list[list[float]] = []
        prompt_tokens: int | None = 0
        try:
            for start in range(0, len(texts), batch_size):
                batch = texts[start:start + batch_size]
                body = self._post(
                    route, "/embeddings", {"model": route.model_name, "input": batch})
                items = sorted(body.get("data", []), key=lambda i: i.get("index", 0))
                if len(items) != len(batch):
                    raise RuntimeError(
                        f"embedding 返回 {len(items)} 条 != 请求 {len(batch)} 条")
                vectors.extend(item["embedding"] for item in items)
                used = (body.get("usage") or {}).get("prompt_tokens")
                if used is None:
                    prompt_tokens = None
                elif prompt_tokens is not None:
                    prompt_tokens += int(used)
        except ApiError:
            self._record_usage(route, CAPABILITY_EMBEDDING, None, None, started, True, failed=True)
            raise
        self._record_usage(
            route, CAPABILITY_EMBEDDING,
            prompt_tokens, None, started, estimated=prompt_tokens is None,
        )
        return vectors

    def rerank(
        self, query: str, documents: list[str], *, route_key: str | None = None, top_n: int | None = None,
    ) -> list[dict]:
        """Rerank 无 OpenAI 兼容标准：优先 Cohere/Jina 风格 {base_url}/rerank；
        上游 404/405 时回退同域百炼/DashScope 原生 rerank 端点（见 _dashscope_rerank_url）。"""
        route = self.resolve(CAPABILITY_RERANK, route_key)
        if top_n is None and route.params.get("top_n") is not None:
            # 模型级默认 top_n（M4-43）：仅在调用方未指定时生效
            top_n = int(route.params["top_n"])
        started = time.monotonic()
        try:
            try:
                body = self._post(
                    route, "/rerank",
                    _rerank_payload("cohere", route.model_name, query, documents, top_n))
            except ApiError as exc:
                if exc.code != ERR_UNAVAILABLE or exc.details.get("status") not in (404, 405):
                    raise
                body = self._post_absolute(
                    route, _dashscope_rerank_url(route.base_url),
                    _rerank_payload("dashscope", route.model_name, query, documents, top_n),
                    op="rerank-dashscope")
        except ApiError:
            self._record_usage(route, CAPABILITY_RERANK, None, None, started, True, failed=True)
            raise
        self._record_usage(
            route, CAPABILITY_RERANK,
            _estimate_tokens(query) + sum(_estimate_tokens(d) for d in documents), None,
            started, estimated=True,
        )
        results = _rerank_results(body, documents)
        results.sort(key=lambda r: r["score"], reverse=True)
        return results

    # ---- OCR（M4-41：MinerU / PaddleOCR / 通用服务） ----
    def ocr(
        self, data: bytes, *, filename: str = "document.pdf",
        route_key: str | None = None, lang: str = "ch",
        backend: str | None = None, images: list[bytes] | None = None,
    ) -> dict:
        """识别扫描件/图片文字，返回 {text, page_texts, engine, pages, model}。

        - MINERU 风格整包解析 PDF/图片（/file_parse），page_texts 为空；
        - PADDLE / GENERIC 风格按「每页一张图」识别：PDF 用 pypdfium2 逐页渲染，
          逐页返回 page_texts，便于按页落章节；
        - images 可显式传入页面图（调用方已渲染时）。
        失败抛 MODEL-1001，details 带 op/status/body 便于前端定位。
        """
        route = self.resolve(CAPABILITY_OCR, route_key)
        started = time.monotonic()
        style = _ocr_style(route, backend)
        try:
            if style in ("MINERU", "MINERU_CLOUD"):
                if style == "MINERU_CLOUD":
                    text = self._ocr_mineru_cloud(route, data, filename, lang)
                else:
                    text = self._ocr_mineru(route, data, filename, lang)
                page_texts: list[str] = []
            else:
                page_images = images or (
                    _render_pdf_pages(data) if _is_pdf(data, filename) else [data])
                page_texts = self._ocr_page_images(
                    route, style, page_images, lang, filename)
                text = "\n\n".join(t for t in page_texts if t.strip())
            if not text.strip():
                raise ApiError(ERR_UNAVAILABLE, details={
                    "op": "ocr", "reason": "empty_text",
                    "hint": "上游未返回文字：请确认文件清晰、语言参数正确，或更换 OCR 服务"})
        except ApiError:
            self._record_usage(route, CAPABILITY_OCR, None, None, started, True, failed=True)
            raise
        except Exception as exc:  # noqa: BLE001 — 渲染/编码/解析异常同口径
            self._record_usage(route, CAPABILITY_OCR, None, None, started, True, failed=True)
            raise ApiError(ERR_UNAVAILABLE, details={
                "op": "ocr", "reason": str(exc)[:200]}) from exc
        self._record_usage(
            route, CAPABILITY_OCR,
            _estimate_tokens(text), None, started, estimated=True,
        )
        return {
            "text": text, "page_texts": page_texts, "engine": style.lower(),
            "pages": len(page_texts), "model": route.model_name,
        }

    def _ocr_mineru(
        self, route: ResolvedRoute, data: bytes, filename: str, lang: str,
    ) -> str:
        """MinerU 自建服务：multipart POST /file_parse，整包解析 PDF/图片。"""
        parse_method = str(route.params.get("parse_method") or "auto")
        if parse_method not in ("auto", "ocr", "txt"):
            parse_method = "auto"
        body = self._request(
            route, f"{route.base_url.rstrip('/')}/file_parse",
            files={"files": (filename or "document.pdf", data,
                             "application/pdf")},
            data={
                "parse_method": parse_method,
                "lang": lang or "ch",
                "return_md": "true",
                "return_content_list": "false",
                "return_images": "false",
                "table_enable": "true" if bool(route.params.get("enable_table", True))
                else "false",
            },
            op="/file_parse",
        )
        return _ocr_text_from_body(body)

    def _ocr_mineru_cloud(
        self, route: ResolvedRoute, data: bytes, filename: str, lang: str,
    ) -> str:
        """MinerU 官方云 API（v4 精准解析）：申请上传链接 → PUT → 轮询 → 取 zip。

        三步均为独立请求，任一步非 2xx 即失败；轮询总时长受
        OPS_OCR_CLOUD_TIMEOUT_S（默认 900s）约束，避免 Worker 长期占用。
        """
        if not route.api_key:
            raise ApiError(ERR_UNAVAILABLE, details={
                "op": "mineru_cloud", "reason": "api_key_missing",
                "hint": "MinerU 云 API 需要 Token：请在供应商 API Key 中填写"})
        base = _mineru_cloud_base(route.base_url)
        name = filename or "document.pdf"
        # 能力专属参数（M4-43）：解析版本 / 公式 / 表格 / 默认语言由模型配置决定
        params = route.params or {}
        model_version = str(params.get("model_version") or "")
        if model_version not in ("vlm", "pipeline"):
            model_version = "vlm"
        enable_formula = bool(params.get("enable_formula", True))
        enable_table = bool(params.get("enable_table", True))
        language = lang or "ch"
        submitted = self._request(
            route, f"{base}/api/v4/file-urls/batch",
            json={
                "files": [{"name": name, "is_ocr": True, "data_id": f"yw-{uuid.uuid4().hex[:12]}"}],
                "model_version": model_version,
                "enable_formula": enable_formula,
                "enable_table": enable_table,
                "language": language,
            },
            op="/api/v4/file-urls/batch",
        )
        data_obj = _mineru_cloud_data(submitted, "file-urls")
        batch_id = str(data_obj.get("batch_id") or "")
        urls = data_obj.get("file_urls") or []
        if not batch_id or not urls:
            raise ApiError(ERR_UNAVAILABLE, details={
                "op": "mineru_cloud", "reason": "no_upload_url",
                "body": json.dumps(submitted, ensure_ascii=False)[:400]})

        # PUT 上传：MinerU 明确要求不带 Content-Type（签名校验），也不带 Token
        client = self._client_factory(route.base_url, "model")
        self._breaker_check(route)
        try:
            put = client.put(str(urls[0]), content=data, headers={})
        except Exception as exc:  # noqa: BLE001
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={
                "op": "mineru_cloud_put", "reason": str(exc)[:200]}) from exc
        if put.status_code >= 300:
            self._breaker_fail(route)
            _raise_unavailable("mineru_cloud_put", put.status_code, put.text)
        self._breaker_success(route)

        result = self._poll_mineru_batch(route, base, batch_id)
        zip_url = str(result.get("full_zip_url") or "")
        if not zip_url:
            raise ApiError(ERR_UNAVAILABLE, details={
                "op": "mineru_cloud", "reason": "no_zip_url",
                "body": json.dumps(result, ensure_ascii=False)[:400]})
        raw = self._fetch_bytes(route, zip_url, op="mineru_cloud_zip")
        return _markdown_from_zip(raw)

    def _poll_mineru_batch(
        self, route: ResolvedRoute, base: str, batch_id: str,
    ) -> dict:
        deadline = time.monotonic() + _ocr_cloud_timeout_s()
        interval = _ocr_cloud_poll_s()
        last: dict = {}
        while True:
            body = self._get_json(
                route, f"{base}/api/v4/extract-results/batch/{batch_id}",
                op="/api/v4/extract-results/batch")
            data_obj = _mineru_cloud_data(body, "extract-results")
            results = data_obj.get("extract_result") or []
            if not isinstance(results, list):
                results = [results]
            if results:
                last = results[0] if isinstance(results[0], dict) else {}
            state = str(last.get("state") or "").lower()
            if state == "done":
                return last
            if state == "failed":
                raise ApiError(ERR_UNAVAILABLE, details={
                    "op": "mineru_cloud", "reason": "parse_failed",
                    "err_msg": str(last.get("err_msg") or "")[:300],
                    "file": last.get("file_name")})
            if time.monotonic() >= deadline:
                raise ApiError(ERR_UNAVAILABLE, details={
                    "op": "mineru_cloud", "reason": "poll_timeout",
                    "batch_id": batch_id, "state": state or "unknown",
                    "timeout_s": int(_ocr_cloud_timeout_s())})
            time.sleep(interval)

    def _get_json(
        self, route: ResolvedRoute, url: str, *, op: str,
    ) -> dict:
        self._breaker_check(route)
        client = self._client_factory(route.base_url, "model")
        try:
            resp = client.get(url, headers=self._headers(route, json_body=False))
            if resp.status_code >= 300:
                self._breaker_fail(route)
                _raise_unavailable(op, resp.status_code, resp.text,
                                   retry_after=_retry_after_header(resp))
            body = resp.json()
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={"op": op, "reason": str(exc)}) from exc
        self._breaker_success(route)
        return body

    def _fetch_bytes(self, route: ResolvedRoute, url: str, *, op: str) -> bytes:
        """下载结果包：预签名 CDN 地址，绝不能带 Authorization（避免泄露 Token）。"""
        from urllib.parse import urljoin

        client = self._client_factory(route.base_url, "model")
        target = url
        for _ in range(6):
            resp = client.get(target, headers={}, timeout=120.0)
            if resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("location")
                if not location:
                    break
                target = urljoin(target, location)
                continue
            if resp.status_code >= 300:
                _raise_unavailable(op, resp.status_code, resp.text)
            content = resp.content
            if len(content) > _OCR_CLOUD_MAX_BYTES:
                raise ApiError(ERR_UNAVAILABLE, details={
                    "op": op, "reason": "zip_too_large", "bytes": len(content)})
            return content
        raise ApiError(ERR_UNAVAILABLE, details={
            "op": op, "reason": "too_many_redirects", "url": url[:200]})

    def _ocr_page_images(
        self, route: ResolvedRoute, style: str, images: list[bytes],
        lang: str, filename: str,
    ) -> list[str]:
        """逐页识别（页序与 PDF 一致）；单页失败即整体失败，避免静默缺页。"""
        import base64

        texts: list[str] = []
        for index, image in enumerate(images, start=1):
            b64 = base64.b64encode(image).decode("ascii")
            if style == "PADDLE":
                payload = {"images": [b64]}
                try:
                    body = self._post(route, "/ocr", payload)
                except ApiError as exc:
                    if (exc.code != ERR_UNAVAILABLE
                            or exc.details.get("status") not in (404, 405)):
                        raise
                    body = self._post(route, "/predict/ocr_system", payload)
            else:
                body = self._request(
                    route, f"{route.base_url.rstrip('/')}/ocr",
                    json={
                        "image": b64,
                        "filename": f"{filename}-p{index}.png",
                        "lang": lang or "ch",
                    },
                    op="/ocr",
                )
            texts.append(_ocr_text_from_body(body))
        return texts

    # ---- HTTP 收口 ----
    @staticmethod
    def _headers(route: ResolvedRoute, json_body: bool = True) -> dict[str, str]:
        headers = {"Content-Type": "application/json"} if json_body else {}
        rid = request_id_var.get()
        if rid:
            headers["X-Request-Id"] = str(rid)
        if route.api_key:
            headers["Authorization"] = f"Bearer {route.api_key}"
        return headers

    def _breaker_check(self, route: ResolvedRoute) -> None:
        if route.config_id is None:
            return
        state = self._breaker(route.config_id)
        if state.is_open(time.monotonic()):
            raise ApiError(ERR_BREAKER_OPEN, details={
                "config_id": route.config_id,
                "cooldown_s": self._settings.model_breaker_cooldown_s,
            })

    def _breaker_fail(self, route: ResolvedRoute) -> None:
        if route.config_id is None:
            return
        state = self._breaker(route.config_id)
        state.failures += 1
        if state.failures >= self._settings.model_breaker_threshold:
            state.opened_until = time.monotonic() + self._settings.model_breaker_cooldown_s

    def _breaker_success(self, route: ResolvedRoute) -> None:
        if route.config_id is None:
            return
        self._breaker(route.config_id).failures = 0

    def _post(self, route: ResolvedRoute, path: str, payload: dict) -> dict:
        return self._post_absolute(
            route, f"{route.base_url.rstrip('/')}{path}", payload, op=path)

    def _post_absolute(
        self, route: ResolvedRoute, url: str, payload: dict, *, op: str,
    ) -> dict:
        return self._request(route, url, json=payload, op=op)

    def _request(
        self, route: ResolvedRoute, url: str, *, op: str,
        json: dict | None = None, data: dict | None = None,
        files: Any = None,
    ) -> dict:
        """统一出站收口：JSON 或 multipart（OCR 上传文件）。"""
        self._breaker_check(route)
        client = self._client_factory(route.base_url, "model")
        try:
            if files is not None:
                resp = client.post(url, data=data, files=files,
                                   headers=self._headers(route, json_body=False))
            else:
                resp = client.post(url, json=json, headers=self._headers(route))
            if resp.status_code >= 300:
                self._breaker_fail(route)
                _raise_unavailable(op, resp.status_code, resp.text,
                                   retry_after=_retry_after_header(resp))
            body = resp.json()
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={"op": op, "reason": str(exc)}) from exc
        self._breaker_success(route)
        return body

    # ---- 用量（02 §7.4：独立短事务，业务回滚不丢计量） ----
    def _record_usage(
        self, route: ResolvedRoute, capability: str,
        prompt_tokens: int | None, completion_tokens: int | None,
        started: float, estimated: bool, failed: bool = False,
        usage_ctx: dict[str, Any] | None = None,
    ) -> int:
        from backend.core.engines.model_gateway.models import UsageLog
        from backend.shared.common.timeutil import utcnow

        ctx = dict(usage_ctx or {})
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            with self._session() as session, session.begin():
                session.add(UsageLog(
                    config_id=route.config_id,
                    capability=capability,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=latency_ms,
                    estimated=estimated,
                    request_id=request_id_var.get() or None,
                    user_id=ctx.get("user_id"),
                    app_ref=ctx.get("app_ref"),
                    api_key_id=ctx.get("api_key_id"),
                    created_at=utcnow(),
                    created_by="system",
                ))
        except Exception:  # noqa: BLE001 —— 计量失败不阻断业务调用（02 §7.4 缓冲重投 TODO）
            pass
        if not failed:
            self._breaker_success(route)
        return latency_ms


# ---- 单模型连通测试（模型配置抽屉「测试连接」） ----------------------------
PROBE_TIMEOUT_S = 30.0


def _probe_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _probe_image_png() -> bytes:
    """生成带文字的极小 PNG，供 OCR 试连做最小样例；Pillow 不可用时退回 1x1 白图。"""
    import base64
    import io

    try:
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (96, 48), "white")
        ImageDraw.Draw(image).text((20, 16), "probe", fill="black")
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:  # noqa: BLE001 —— 缺 Pillow 不让试连直接崩
        return base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
            "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


# 试连遇到上游瞬时故障（免费模型常见的 429 共享池限流、网关 502/503）时，
# 单次失败不代表模型不可用：短退避重试，避免「测试连接」误报。
_PROBE_RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0)
_PROBE_RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
_PROBE_STATUS_HINTS: dict[int, str] = {
    401: "密钥无效或未授权",
    402: "账户余额/额度不足，请充值或更换供应商",
    403: "无权限访问该模型",
    404: "接口或模型不存在",
    429: "上游限流或过载，可稍后重试或更换模型",
}


def _probe_json_field(body: str, key: str) -> str:
    """从可能被截断的 JSON 文本里提取字符串字段（不依赖完整解析）。"""
    import re

    match = re.search(rf'"{key}"\s*:\s*"((?:[^"\\]|\\.)*)', body)
    if not match:
        return ""
    text = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
    return text.strip()


def _probe_body_summary(body: str) -> str:
    """把上游错误响应压成一行可读原因（OpenRouter/DeepSeek 都放在 error 里）。"""
    if not body:
        return ""
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001 —— 响应被截断/非 JSON 时走正则提取
        data = None
    if not isinstance(data, dict):
        raw = _probe_json_field(body, "raw")
        message = _probe_json_field(body, "message")
        provider = _probe_json_field(body, "provider_name")
        main = raw or message
        if main:
            return f"{main} · provider={provider}"[:220] if provider else main[:220]
        return body[:200]
    err = data.get("error")
    main = ""
    provider = ""
    if isinstance(err, dict):
        meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
        raw = meta.get("raw") if isinstance(meta.get("raw"), str) else ""
        message = err.get("message") if isinstance(err.get("message"), str) else ""
        main = raw.strip() or message.strip()
        provider = str(meta.get("provider_name") or "").strip()
    elif isinstance(err, str):
        main = err.strip()
    if not main:
        for key in ("message", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                main = value.strip()
                break
    if not main:
        return body[:200]
    if provider:
        main = f"{main} · provider={provider}"
    return main[:220]


def _probe_retry_delay(details: dict[str, Any], default: float) -> float:
    """优先遵循上游 Retry-After（秒），限制在 [default, 8s] 内。"""
    try:
        hinted = float(str(details.get("retry_after") or ""))
    except (TypeError, ValueError):
        return default
    if hinted <= 0:
        return default
    return max(default, min(hinted, 8.0))


def _probe_error_detail(exc: ApiError, *, timeout_s: float | None = None) -> str:
    details = dict(exc.details or {})
    status = details.get("status")
    body = str(details.get("body") or details.get("reason") or "").strip()
    if status is not None:
        try:
            hint = _PROBE_STATUS_HINTS.get(int(status), "")
        except (TypeError, ValueError):
            hint = ""
        prefix = f"HTTP {status}" + (f" {hint}" if hint else "")
        summary = _probe_body_summary(body)
        return f"{prefix} · {summary}" if summary else prefix
    # 传输层读超时：httpx/socket 原文是 "The read operation timed out"，
    # 直接拼在「模型网关不可用」后面会让用户误以为平台网关故障，这里给可读原因。
    lowered = body.lower()
    if "timed out" in lowered or "timeout" in lowered:
        limit = f"（{timeout_s:g} 秒）" if timeout_s else ""
        return f"请求超时{limit} · 上游模型未在限定时间内响应，可稍后重试或更换模型/供应商"
    message = str(exc.message or exc.code or "")
    summary = _probe_body_summary(body)
    return f"{message} · {summary}" if summary else message


def probe_route(
    route: ResolvedRoute, *, capability: str, timeout_s: float = PROBE_TIMEOUT_S,
) -> tuple[bool, str, int]:
    """按能力对一条临时路由发一次最小真实调用，用于「测试连接」。

    route.config_id 必须为 None：不触发/不计入熔断，也不写 usage_log，
    避免测试调用污染生产用量与熔断状态。429/5xx 等瞬时失败会短退避重试
    （最多 2 次），仍失败则返回带中文原因与上游摘要的 detail，不抛出。
    """
    from backend.shared.security.egress import guard_from_settings

    started = time.monotonic()
    cap = str(capability or "").upper()
    # OCR 自建解析（MinerU / PaddleOCR）首包模型加载可能较慢，单独放宽超时
    effective_timeout = 60.0 if cap == CAPABILITY_OCR else timeout_s
    gateway = ModelGateway(
        client_factory=lambda base_url, purpose: guard_from_settings().client(
            purpose, effective_timeout))

    def _attempt() -> tuple[bool, str]:
        if cap == CAPABILITY_CHAT:
            payload: dict[str, Any] = {
                "model": route.model_name,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": min(int(route.max_tokens or 16), 16),
            }
            if route.temperature is not None:
                payload["temperature"] = route.temperature
            body = gateway._post(route, "/chat/completions", payload)
            choices = body.get("choices") if isinstance(body, dict) else None
            if not isinstance(choices, list) or not choices:
                return (False, "响应缺少 choices：" + json.dumps(
                    body, ensure_ascii=False)[:160])
            return True, f"chat ok · model={body.get('model') or route.model_name}"

        if cap == CAPABILITY_EMBEDDING:
            body = gateway._post(
                route, "/embeddings", {"model": route.model_name, "input": ["ping"]})
            items = body.get("data") if isinstance(body, dict) else None
            first = items[0] if isinstance(items, list) and items else None
            vector = first.get("embedding") if isinstance(first, dict) else None
            if not isinstance(vector, list) or not vector:
                return (False, "响应缺少向量数据：" + json.dumps(
                    body, ensure_ascii=False)[:160])
            return True, f"embedding ok · dim={len(vector)}"

        if cap == CAPABILITY_RERANK:
            query = "测试"
            documents = ["测试文档", "另一个文档"]
            top_n = min(max(1, int(route.params.get("top_n") or 2)), len(documents))
            try:
                body = gateway._post(
                    route, "/rerank",
                    _rerank_payload("cohere", route.model_name, query, documents, top_n))
            except ApiError as exc:
                if exc.code != ERR_UNAVAILABLE or exc.details.get("status") not in (404, 405):
                    raise
                body = gateway._post_absolute(
                    route, _dashscope_rerank_url(route.base_url),
                    _rerank_payload("dashscope", route.model_name, query,
                                    documents, top_n),
                    op="rerank-dashscope")
            results = _rerank_results(body, documents) if isinstance(body, dict) else []
            if not results:
                return (False, "响应缺少 results：" + json.dumps(
                    body, ensure_ascii=False)[:160])
            return True, f"rerank ok · results={len(results)}"

        if cap == CAPABILITY_OCR:
            style = _ocr_style(route, None)
            image = _probe_image_png()
            if style == "MINERU_CLOUD":
                if not route.api_key:
                    return False, "MinerU 云 API 需要 Token：请在供应商 API Key 中填写"
                base = _mineru_cloud_base(route.base_url)
                # 只申请上传链接验证 Token 与接口可达，不上传文件、不提交解析，
                # 避免一次试连就占用云端解析额度/长时间轮询。
                body = gateway._request(
                    route, f"{base}/api/v4/file-urls/batch",
                    json={
                        "files": [{"name": "probe.png", "is_ocr": True,
                                   "data_id": f"yw-probe-{uuid.uuid4().hex[:8]}"}],
                        "model_version": "pipeline", "enable_formula": False,
                        "enable_table": False, "language": "ch",
                    },
                    op="/api/v4/file-urls/batch")
                data_obj = _mineru_cloud_data(body, "file-urls")
                if not data_obj.get("batch_id") or not data_obj.get("file_urls"):
                    return (False, "云 API 未返回上传地址：" + json.dumps(
                        body, ensure_ascii=False)[:160])
                return True, "mineru cloud ok · Token 与上传接口可用（未提交解析）"
            if style == "MINERU":
                gateway._request(
                    route, f"{route.base_url.rstrip('/')}/file_parse",
                    files={"files": ("probe.png", image, "image/png")},
                    data={"parse_method": "ocr", "lang": "ch", "return_md": "true",
                          "return_content_list": "false", "return_images": "false",
                          "table_enable": "false"},
                    op="/file_parse")
                return True, "mineru ok · /file_parse 已响应"
            texts = gateway._ocr_page_images(
                route, style, [image], "ch", "probe.png")
            return True, f"ocr ok · style={style} · pages={len(texts)}"

        if cap == "OTHER":
            return False, "「其他模型」仅做台账登记，暂无内置调用协议可测试"
        return False, f"不支持的能力：{cap}"

    attempt = 0
    while True:
        attempt += 1
        try:
            ok, detail = _attempt()
            return ok, detail, _probe_ms(started)
        except ApiError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            retryable = (
                exc.code == ERR_UNAVAILABLE
                and details.get("status") in _PROBE_RETRYABLE_STATUSES
                and attempt <= len(_PROBE_RETRY_DELAYS_S)
            )
            if retryable:
                delay = _probe_retry_delay(
                    details, _PROBE_RETRY_DELAYS_S[attempt - 1])
                time.sleep(delay)
                continue
            detail = _probe_error_detail(exc, timeout_s=effective_timeout)
            if attempt > 1:
                detail = f"{detail}（已重试 {attempt - 1} 次）"
            return False, detail, _probe_ms(started)
        except Exception as exc:  # noqa: BLE001 —— 传输/解析异常统一转失败详情
            return False, str(exc)[:200] or exc.__class__.__name__, _probe_ms(started)


def _retry_after_header(resp: Any) -> str | None:
    """读取上游 Retry-After（秒或 HTTP 日期文本，试连只取数字秒数）。"""
    headers = getattr(resp, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("retry-after")
    except Exception:  # noqa: BLE001 —— 兼容测试替身
        return None
    return str(value).strip()[:32] if value else None


def _raise_unavailable(
    op: str, status: int, body: str | None = None,
    retry_after: str | None = None,
) -> None:
    details: dict[str, Any] = {"op": op, "status": status}
    if body:
        # 上游 400/401/429 的原因都在响应体里（如 batch size 超限、模型未开通、
        # 上游限流），只回状态码会让用户无从下手；截断保存便于前端/日志定位。
        # 1200 足够容纳 OpenRouter 这类带 metadata 的错误体，又不至于撑爆响应。
        details["body"] = body[:1200]
    if retry_after:
        details["retry_after"] = retry_after
    raise ApiError(ERR_UNAVAILABLE,
                   message=f"模型网关不可用（{op} 返回 HTTP {status}）",
                   details=details)


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // _ESTIMATED_CHARS_PER_TOKEN)


def _estimate_messages_tokens(messages: list[dict]) -> int:
    """估算提示词 tokens；图片 data URL 体积大且不按字符计价，先压成占位符再估算。"""
    def _shrink(value: Any) -> Any:
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for key, item in value.items():
                if key == "image_url" and isinstance(item, dict) and str(item.get("url") or "").startswith("data:"):
                    out[key] = {"url": "data:image"}
                else:
                    out[key] = _shrink(item)
            return out
        if isinstance(value, list):
            return [_shrink(item) for item in value]
        return value

    return _estimate_tokens(json.dumps(_shrink(messages), ensure_ascii=False))


# ---- Rerank 双风格适配（OpenAI 兼容 MaaS 常见差异） ----
_DASHSCOPE_RERANK_PATH = "/api/v1/services/rerank/text-rerank/text-rerank"


def _dashscope_rerank_url(base_url: str) -> str:
    """由 base_url 的 scheme+host 推导百炼/DashScope 原生 rerank 端点。

    OpenAI 兼容代理（如 maas.*）通常不实现 /rerank，但同一域名下保留原生路径。
    """
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(base_url)
    return urlunsplit((parts.scheme, parts.netloc, _DASHSCOPE_RERANK_PATH, "", ""))


def _rerank_payload(
    style: str, model: str, query: str, documents: list[str], top_n: int | None,
) -> dict[str, Any]:
    if style == "dashscope":
        payload: dict[str, Any] = {
            "model": model,
            "input": {"query": query, "documents": documents},
            "parameters": {"return_documents": False},
        }
        if top_n is not None:
            payload["parameters"]["top_n"] = int(top_n)
        return payload
    payload = {"model": model, "query": query, "documents": documents}
    if top_n is not None:
        payload["top_n"] = int(top_n)
    return payload


def _rerank_results(body: dict, documents: list[str]) -> list[dict]:
    raw = body.get("results")
    if raw is None:  # DashScope 原生：output.results
        raw = (body.get("output") or {}).get("results") or []
    return [
        {
            "index": int(item["index"]),
            "score": item.get("relevance_score", item.get("score")),
            "document": documents[int(item["index"])],
        }
        for item in raw
        if 0 <= int(item["index"]) < len(documents)
    ]


# ---- OCR 风格识别与结果抽取（M4-41） ---------------------------------------
_OCR_MAX_RENDER_PAGES = 200   # 单文档逐页渲染上限（防超大扫描件打满内存）


def _is_pdf(data: bytes, filename: str) -> bool:
    name = str(filename or "").lower()
    return name.endswith(".pdf") or data[:5] == b"%PDF-"


def _render_pdf_pages(data: bytes) -> list[bytes]:
    """PDF 逐页渲染成 PNG（150dpi 左右），供 PaddleOCR/通用图片接口识别。"""
    import io

    try:
        import pypdfium2 as pdfium
    except ImportError as exc:  # pragma: no cover —— 依赖缺失时给出可操作提示
        raise ApiError(ERR_UNAVAILABLE, details={
            "op": "ocr", "reason": "pypdfium2_missing",
            "hint": "未安装 pypdfium2，无法把 PDF 渲染为图片；请改用 MinerU 整包解析",
        }) from exc
    images: list[bytes] = []
    pdf = pdfium.PdfDocument(io.BytesIO(data))
    try:
        total = min(len(pdf), _OCR_MAX_RENDER_PAGES)
        for index in range(total):
            page = pdf[index]
            bitmap = page.render(scale=2.0)
            image = bitmap.to_pil()
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            images.append(buf.getvalue())
    finally:
        pdf.close()
    return images


def _ocr_style(route: ResolvedRoute, backend: str | None) -> str:
    """按显式选择 > 服务地址 > 模型名推断 OCR 协议风格。"""
    chosen = str(backend or "").upper()
    base = str(route.base_url or "").lower()
    is_cloud = "mineru.net" in base or "/api/v4" in base
    if chosen == "MINERU":
        return "MINERU_CLOUD" if is_cloud else "MINERU"
    if chosen in ("PADDLE", "GENERIC"):
        return chosen
    name = f"{route.model_name or ''} {route.base_url or ''}".lower()
    if is_cloud or "mineru" in name:
        return "MINERU_CLOUD" if is_cloud else "MINERU"
    if any(hint in name for hint in ("paddle", "pp-ocr", "ppocr", "rapidocr")):
        return "PADDLE"
    return "GENERIC"


_OCR_SKIP_KEYS = {"type", "label", "score", "confidence", "bbox", "boxes", "points",
                  "page_idx", "page_no", "img_path", "image_path", "width", "height"}


def _collect_ocr_text(node: Any) -> list[str]:
    """从 MinerU/PaddleOCR/自建服务的多种响应结构里抽取正文。"""
    if isinstance(node, list):
        out: list[str] = []
        for item in node:
            out.extend(_collect_ocr_text(item))
        return out
    if not isinstance(node, dict):
        return []
    for key in ("md_content", "markdown"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return [value]
    for key in ("rec_texts", "texts"):
        value = node.get(key)
        if isinstance(value, list):
            texts = [str(item) for item in value if str(item).strip()]
            if texts:
                return ["\n".join(texts)]
    for key in ("content_list", "results", "data", "output", "prunedResult", "pages"):
        if key in node:
            found = _collect_ocr_text(node[key])
            if found:
                return found
    for key in ("text", "content", "rec_text"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return [value]
    out = []
    for key, value in node.items():
        if key in _OCR_SKIP_KEYS:
            continue
        if isinstance(value, (dict, list)):
            out.extend(_collect_ocr_text(value))
    return out


def _ocr_text_from_body(body: Any) -> str:
    seen: set[str] = set()
    parts: list[str] = []
    for chunk in _collect_ocr_text(body):
        text = chunk.strip()
        if text and text not in seen:
            seen.add(text)
            parts.append(text)
    return "\n\n".join(parts)


# ---- MinerU 官方云 API（v4 精准解析） ----------------------------------------
_MINERU_CLOUD_DEFAULT_BASE = "https://mineru.net"
_OCR_CLOUD_MAX_BYTES = 200 * 1024 * 1024   # 结果 zip 上限（官方单文件 ≤200MB）


def _mineru_cloud_base(base_url: str | None) -> str:
    base = (base_url or _MINERU_CLOUD_DEFAULT_BASE).strip().rstrip("/")
    if base.endswith("/api/v4"):
        base = base[: -len("/api/v4")]
    return base or _MINERU_CLOUD_DEFAULT_BASE


def _ocr_cloud_timeout_s() -> float:
    try:
        return float(os.environ.get("OPS_OCR_CLOUD_TIMEOUT_S") or 900)
    except (TypeError, ValueError):
        return 900.0


def _ocr_cloud_poll_s() -> float:
    try:
        return max(1.0, float(os.environ.get("OPS_OCR_CLOUD_POLL_S") or 5))
    except (TypeError, ValueError):
        return 5.0


def _mineru_cloud_data(body: Any, op: str) -> dict:
    """校验 MinerU 统一信封 {code,msg,data}：code!=0 直接映射 MODEL-1001。"""
    if not isinstance(body, dict):
        raise ApiError(ERR_UNAVAILABLE, details={
            "op": "mineru_cloud", "reason": "bad_response", "stage": op})
    code = body.get("code")
    if code not in (0, "0", None):
        raise ApiError(ERR_UNAVAILABLE, details={
            "op": "mineru_cloud", "stage": op, "code": code,
            "msg": str(body.get("msg") or "")[:300],
            "trace_id": str(body.get("trace_id") or "")[:64]})
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def _markdown_from_zip(raw: bytes) -> str:
    """从结果 zip 中取 markdown：优先 full.md，否则拼接所有 .md。"""
    import io
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".md")]
            if not names:
                raise ApiError(ERR_UNAVAILABLE, details={
                    "op": "mineru_cloud", "reason": "zip_without_markdown",
                    "files": zf.namelist()[:20]})
            full = [n for n in names if n.rsplit("/", 1)[-1].lower() == "full.md"]
            picked = full or sorted(names)
            parts: list[str] = []
            for name in picked:
                text = zf.read(name).decode("utf-8", "ignore").strip()
                if text:
                    parts.append(text)
            return "\n\n".join(parts)
    except zipfile.BadZipFile as exc:
        raise ApiError(ERR_UNAVAILABLE, details={
            "op": "mineru_cloud", "reason": "bad_zip"}) from exc


# ---- 异步门面（agent 王国经 shared/contracts.ModelContract.async_gateway 获取） ----
class AsyncModelGateway(ModelGateway):
    """异步门面：httpx.AsyncClient 经 EgressGuard.async_client（M0-MG-02 补齐）。"""

    def __init__(
        self,
        sessionmaker: Any = None,
        settings: Any = None,
        async_client_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        super().__init__(sessionmaker=sessionmaker, settings=settings)
        self._async_client_factory = async_client_factory or self._default_async_client

    @staticmethod
    def _default_async_client(base_url: str, purpose: str = "model"):  # noqa: ANN201
        from backend.shared.security.egress import guard_from_settings

        return guard_from_settings().async_client(
            purpose=purpose, timeout_s=get_settings().llm_timeout_s)

    def async_gateway(self) -> "AsyncModelGateway":
        """shared/contracts.ModelContract 入口：返回自身（进程内实现，拆服务换 HTTP）。"""
        return self

    async def chat(
        self, messages: list[dict], *, route_key: str | None = None,
        usage_ctx: dict[str, Any] | None = None, **kw: Any,
    ) -> dict:
        route = self.resolve(CAPABILITY_CHAT, route_key)
        started = time.monotonic()
        payload: dict[str, Any] = {"model": route.model_name, "messages": messages}
        if route.max_tokens is not None:
            payload["max_tokens"] = route.max_tokens
        else:
            # 输出护栏：路由未配置时兜底默认上限（决策层改造，审计 P1-11）
            payload["max_tokens"] = getattr(self._settings, "llm_max_tokens_default", 2048)
        if route.temperature is not None:
            payload["temperature"] = route.temperature
        payload.update(kw)
        self._breaker_check(route)
        client = self._async_client_factory(route.base_url, "model")
        try:
            resp = await client.post(
                f"{route.base_url.rstrip('/')}/chat/completions",
                json=payload, headers=self._headers(route),
            )
            if resp.status_code >= 300:
                self._breaker_fail(route)
                _raise_unavailable("chat", resp.status_code, resp.text)
            body = resp.json()
        except ApiError:
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={"op": "chat", "reason": str(exc)}) from exc
        usage = body.get("usage") or {}
        latency_ms = self._record_usage(
            route, CAPABILITY_CHAT,
            usage.get("prompt_tokens"), usage.get("completion_tokens"), started,
            estimated=usage.get("prompt_tokens") is None, usage_ctx=usage_ctx,
        )
        choices = body.get("choices") or [{}]
        return {
            "content": (choices[0].get("message") or {}).get("content", ""),
            "finish_reason": choices[0].get("finish_reason"),
            "usage": usage,
            "model": body.get("model", route.model_name),
            "config_id": route.config_id,
            "latency_ms": latency_ms,
        }

    async def chat_stream(
        self, messages: list[dict], *, route_key: str | None = None,
        usage_ctx: dict[str, Any] | None = None, **kw: Any,
    ) -> AsyncIterator[str]:
        route = self.resolve(CAPABILITY_CHAT, route_key)
        started = time.monotonic()
        payload: dict[str, Any] = {"model": route.model_name, "messages": messages, "stream": True}
        if route.max_tokens is not None:
            payload["max_tokens"] = route.max_tokens
        else:
            # 输出护栏：路由未配置时兜底默认上限（决策层改造，审计 P1-11）
            payload["max_tokens"] = getattr(self._settings, "llm_max_tokens_default", 2048)
        payload.update(kw)
        self._breaker_check(route)
        client = self._async_client_factory(route.base_url, "model")
        completion_chars = 0
        try:
            async with client.stream(
                "POST", f"{route.base_url.rstrip('/')}/chat/completions",
                json=payload, headers=self._headers(route),
            ) as resp:
                if resp.status_code >= 300:
                    self._breaker_fail(route)
                    _raise_unavailable("chat_stream", resp.status_code)
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    piece = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                    if piece:
                        completion_chars += len(piece)
                        yield piece
        except ApiError:
            # 熔断计数：ApiError 分支同样计失败（审计 P2-20：async 通道熔断永不打开）
            self._breaker_fail(route)
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={"op": "chat_stream", "reason": str(exc)}) from exc
        self._record_usage(
            route, CAPABILITY_CHAT,
            _estimate_messages_tokens(messages),
            max(1, completion_chars // _ESTIMATED_CHARS_PER_TOKEN) if completion_chars else 0,
            started, estimated=True, usage_ctx=usage_ctx,
        )
        self._breaker_success(route)

    async def chat_stream_trace(
        self, messages: list[dict], *, route_key: str | None = None,
        usage_ctx: dict[str, Any] | None = None, **kw: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        """Item73：流式增量 + 最终 finish_reason（保持 chat_stream 原接口兼容）。

        yield {"type": "delta", "text": piece}；流正常结束后 yield
        {"type": "finish", "finish_reason": "stop"|"length"|...}。
        """
        route = self.resolve(CAPABILITY_CHAT, route_key)
        started = time.monotonic()
        payload: dict[str, Any] = {"model": route.model_name, "messages": messages, "stream": True}
        if route.max_tokens is not None:
            payload["max_tokens"] = route.max_tokens
        else:
            payload["max_tokens"] = getattr(self._settings, "llm_max_tokens_default", 2048)
        payload.update(kw)
        self._breaker_check(route)
        client = self._async_client_factory(route.base_url, "model")
        completion_chars = 0
        finish_reason: str | None = None
        try:
            async with client.stream(
                "POST", f"{route.base_url.rstrip('/')}/chat/completions",
                json=payload, headers=self._headers(route),
            ) as resp:
                if resp.status_code >= 300:
                    self._breaker_fail(route)
                    _raise_unavailable("chat_stream_trace", resp.status_code)
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    choice = ((chunk.get("choices") or [{}])[0] or {})
                    if choice.get("finish_reason") is not None:
                        finish_reason = str(choice.get("finish_reason"))
                    delta_obj = choice.get("delta") or {}
                    reasoning = delta_obj.get("reasoning_content") or ""
                    if reasoning:
                        completion_chars += len(reasoning)
                        yield {"type": "reasoning", "text": reasoning}
                    piece = delta_obj.get("content") or ""
                    if piece:
                        completion_chars += len(piece)
                        yield {"type": "delta", "text": piece}
        except ApiError:
            self._breaker_fail(route)
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={
                "op": "chat_stream_trace", "reason": str(exc)}) from exc
        self._record_usage(
            route, CAPABILITY_CHAT,
            _estimate_messages_tokens(messages),
            max(1, completion_chars // _ESTIMATED_CHARS_PER_TOKEN) if completion_chars else 0,
            started, estimated=True, usage_ctx=usage_ctx,
        )
        self._breaker_success(route)
        yield {"type": "finish", "finish_reason": finish_reason or "stop"}

    async def chat_stream_parts(
        self, messages: list[dict], *, route_key: str | None = None,
        usage_ctx: dict[str, Any] | None = None, **kw: Any,
    ) -> AsyncIterator[tuple[str, str]]:
        """异步流式（带类型）：yield (kind, text)，kind ∈ {reasoning, content}。

        思考型模型的推理增量（reasoning_content）原样透传，
        由 agent 组装层决定展示策略（思考折叠面板）。
        """
        route = self.resolve(CAPABILITY_CHAT, route_key)
        started = time.monotonic()
        payload: dict[str, Any] = {"model": route.model_name, "messages": messages, "stream": True}
        if route.max_tokens is not None:
            payload["max_tokens"] = route.max_tokens
        else:
            payload["max_tokens"] = getattr(self._settings, "llm_max_tokens_default", 2048)
        if route.temperature is not None:
            payload["temperature"] = route.temperature
        payload.update(kw)
        self._breaker_check(route)
        client = self._async_client_factory(route.base_url, "model")
        completion_chars = 0
        try:
            async with client.stream(
                "POST", f"{route.base_url.rstrip('/')}/chat/completions",
                json=payload, headers=self._headers(route),
            ) as resp:
                if resp.status_code >= 300:
                    self._breaker_fail(route)
                    _raise_unavailable("chat_stream_parts", resp.status_code)
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    delta = (json.loads(data).get("choices") or [{}])[0].get("delta") or {}
                    reasoning = delta.get("reasoning_content") or ""
                    if reasoning:
                        completion_chars += len(reasoning)
                        yield "reasoning", reasoning
                    piece = delta.get("content") or ""
                    if piece:
                        completion_chars += len(piece)
                        yield "content", piece
        except ApiError:
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_usage(route, CAPABILITY_CHAT, None, None, started, True,
                               failed=True, usage_ctx=usage_ctx)
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={
                "op": "chat_stream_parts", "reason": str(exc)}) from exc
        self._record_usage(
            route, CAPABILITY_CHAT,
            _estimate_messages_tokens(messages),
            max(1, completion_chars // _ESTIMATED_CHARS_PER_TOKEN) if completion_chars else 0,
            started, estimated=True, usage_ctx=usage_ctx,
        )
        self._breaker_success(route)

    async def embed(self, texts: list[str], *, route_key: str | None = None) -> list[list[float]]:
        route = self.resolve(CAPABILITY_EMBEDDING, route_key)
        if not texts:
            return []
        started = time.monotonic()
        batch_size = max(1, int(getattr(self._settings, "embed_batch_size", 10) or 10))
        self._breaker_check(route)
        client = self._async_client_factory(route.base_url, "model")
        vectors: list[list[float]] = []
        prompt_tokens: int | None = 0
        try:
            for start in range(0, len(texts), batch_size):
                batch = texts[start:start + batch_size]
                resp = await client.post(
                    f"{route.base_url.rstrip('/')}/embeddings",
                    json={"model": route.model_name, "input": batch},
                    headers=self._headers(route),
                )
                if resp.status_code >= 300:
                    self._breaker_fail(route)
                    _raise_unavailable("embeddings", resp.status_code, resp.text)
                body = resp.json()
                items = sorted(body.get("data", []), key=lambda i: i.get("index", 0))
                if len(items) != len(batch):
                    raise RuntimeError(
                        f"embedding 返回 {len(items)} 条 != 请求 {len(batch)} 条")
                vectors.extend(item["embedding"] for item in items)
                used = (body.get("usage") or {}).get("prompt_tokens")
                if used is None:
                    prompt_tokens = None
                elif prompt_tokens is not None:
                    prompt_tokens += int(used)
            self._breaker_success(route)
        except ApiError:
            self._record_usage(route, CAPABILITY_EMBEDDING, None, None, started, True, failed=True)
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_usage(route, CAPABILITY_EMBEDDING, None, None, started, True, failed=True)
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={"op": "embeddings", "reason": str(exc)}) from exc
        self._record_usage(
            route, CAPABILITY_EMBEDDING,
            prompt_tokens, None, started, estimated=prompt_tokens is None,
        )
        return vectors

    async def rerank(
        self, query: str, documents: list[str], *, route_key: str | None = None, top_n: int | None = None,
    ) -> list[dict]:
        route = self.resolve(CAPABILITY_RERANK, route_key)
        if top_n is None and route.params.get("top_n") is not None:
            top_n = int(route.params["top_n"])
        started = time.monotonic()
        self._breaker_check(route)
        client = self._async_client_factory(route.base_url, "model")

        async def _call(url: str, payload: dict, op: str) -> dict:
            resp = await client.post(url, json=payload, headers=self._headers(route))
            if resp.status_code >= 300:
                self._breaker_fail(route)
                _raise_unavailable(op, resp.status_code, resp.text)
            return resp.json()

        try:
            try:
                body = await _call(
                    f"{route.base_url.rstrip('/')}/rerank",
                    _rerank_payload("cohere", route.model_name, query, documents, top_n),
                    "rerank")
            except ApiError as exc:
                if exc.code != ERR_UNAVAILABLE or exc.details.get("status") not in (404, 405):
                    raise
                body = await _call(
                    _dashscope_rerank_url(route.base_url),
                    _rerank_payload("dashscope", route.model_name, query, documents, top_n),
                    "rerank-dashscope")
        except ApiError:
            self._record_usage(route, CAPABILITY_RERANK, None, None, started, True, failed=True)
            raise
        except Exception as exc:  # noqa: BLE001
            self._record_usage(route, CAPABILITY_RERANK, None, None, started, True, failed=True)
            self._breaker_fail(route)
            raise ApiError(ERR_UNAVAILABLE, details={"op": "rerank", "reason": str(exc)}) from exc
        self._record_usage(
            route, CAPABILITY_RERANK,
            _estimate_tokens(query) + sum(_estimate_tokens(d) for d in documents), None,
            started, estimated=True,
        )
        results = _rerank_results(body, documents)
        results.sort(key=lambda r: r["score"], reverse=True)
        return results


__all__ = [
    "AsyncModelGateway", "ModelGateway", "ModelGatewayStub", "ResolvedRoute",
    "encrypt_secret", "decrypt_secret",
    "ERR_UNAVAILABLE", "ERR_BREAKER_OPEN", "ERR_NOT_CONFIGURED", "CONFIG_HINT",
]

# 兼容别名：bootstrap/composition.py 历史注册名 ModelGatewayStub → 真实网关
# （组合根无需改动即获得最小可用网关；骨架偏差就此消除）。
ModelGatewayStub = ModelGateway  # noqa: F841
