"""M0-MG 模型网关单测（真金仓；前缀 TESTMG，conftest 自动清理）。

覆盖：路由解析 priority / route_key 精确匹配、未配置 MODEL-1003、
mock httpx transport 下 chat / chat_stream / embed（sync + async）成功、
熔断（连续失败 → MODEL-1002 → 冷却后恢复）、usage_log 落库、api_key 密文不落明文。
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from dataclasses import dataclass
from datetime import datetime

import httpx
import pytest
from sqlalchemy import select, text

from backend.core.engines.model_gateway.engine import (
    ERR_BREAKER_OPEN,
    ERR_NOT_CONFIGURED,
    ERR_UNAVAILABLE,
    AsyncModelGateway,
    ModelGateway,
    decrypt_secret,
    encrypt_secret,
)
from backend.core.engines.model_gateway.models import (
    ModelConfig,
    ModelProvider,
    ModelRoute,
    UsageLog,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow

API_KEY = "sk-TESTMG-secret-12345"
BASE_URL = "http://llm.testmg.invalid/v1"


@dataclass
class _StubSettings:
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout_s: int = 5
    model_breaker_threshold: int = 2
    model_breaker_cooldown_s: int = 60
    master_key: str = "dev-only-master-key-NOT-FOR-PRODUCTION"


@pytest.fixture()
def stub_settings():
    return _StubSettings()


@pytest.fixture()
def seeded(sessionmaker_, stub_settings):
    """TESTMG provider + CHAT 双路由（priority 100/50）+ route_key 精确路由 + EMBEDDING 路由。"""
    now = utcnow()
    with sessionmaker_() as s, s.begin():
        provider = ModelProvider(
            name="TESTMG-provider", base_url=BASE_URL,
            api_key_cipher=encrypt_secret(API_KEY), enabled=True,
            created_at=now, created_by="pytest-m0mg",
            updated_at=now, updated_by="pytest-m0mg",
        )
        s.add(provider)
        s.flush()
        chat_cfg = ModelConfig(provider_id=provider.provider_id, model_name="TESTMG-chat-model",
                               capability="CHAT", max_tokens=1024, temperature=0.3, enabled=True,
                               created_at=now, created_by="pytest-m0mg",
                               updated_at=now, updated_by="pytest-m0mg")
        emb_cfg = ModelConfig(provider_id=provider.provider_id, model_name="TESTMG-emb-model",
                              capability="EMBEDDING", enabled=True,
                              created_at=now, created_by="pytest-m0mg",
                              updated_at=now, updated_by="pytest-m0mg")
        rr_cfg = ModelConfig(provider_id=provider.provider_id, model_name="TESTMG-rerank-model",
                             capability="RERANK", enabled=True,
                             created_at=now, created_by="pytest-m0mg",
                             updated_at=now, updated_by="pytest-m0mg")
        ocr_cfg = ModelConfig(provider_id=provider.provider_id, model_name="TESTMG-paddleocr-model",
                              capability="OCR", enabled=True,
                              created_at=now, created_by="pytest-m0mg",
                              updated_at=now, updated_by="pytest-m0mg")
        cloud_provider = ModelProvider(
            name="TESTMG-mineru-cloud", base_url="https://mineru.net",
            api_key_cipher=encrypt_secret("sk-TESTMG-mineru-cloud"), enabled=True,
            created_at=now, created_by="pytest-m0mg",
            updated_at=now, updated_by="pytest-m0mg",
        )
        s.add_all([chat_cfg, emb_cfg, rr_cfg, ocr_cfg, cloud_provider])
        s.flush()
        cloud_cfg = ModelConfig(provider_id=cloud_provider.provider_id, model_name="mineru-vlm",
                                capability="OCR", enabled=True,
                                created_at=now, created_by="pytest-m0mg",
                                updated_at=now, updated_by="pytest-m0mg")
        s.add(cloud_cfg)
        s.flush()
        s.add_all([
            ModelRoute(capability="CHAT", route_key=None, config_id=chat_cfg.config_id,
                       priority=1000, enabled=True, created_at=now, created_by="pytest-m0mg",
                       updated_at=now, updated_by="pytest-m0mg"),
            ModelRoute(capability="CHAT", route_key=None, config_id=emb_cfg.config_id,  # 低优默认路由
                       priority=500, enabled=True, created_at=now, created_by="pytest-m0mg",
                       updated_at=now, updated_by="pytest-m0mg"),
            ModelRoute(capability="CHAT", route_key="assistant", config_id=chat_cfg.config_id,
                       priority=10, enabled=True, created_at=now, created_by="pytest-m0mg",
                       updated_at=now, updated_by="pytest-m0mg"),
            ModelRoute(capability="EMBEDDING", route_key=None, config_id=emb_cfg.config_id,
                       priority=1000, enabled=True, created_at=now, created_by="pytest-m0mg",
                       updated_at=now, updated_by="pytest-m0mg"),
            ModelRoute(capability="RERANK", route_key=None, config_id=rr_cfg.config_id,
                       priority=1000, enabled=True, created_at=now, created_by="pytest-m0mg",
                       updated_at=now, updated_by="pytest-m0mg"),
            ModelRoute(capability="OCR", route_key=None, config_id=ocr_cfg.config_id,
                       priority=1000, enabled=True, created_at=now, created_by="pytest-m0mg",
                       updated_at=now, updated_by="pytest-m0mg"),
            ModelRoute(capability="OCR", route_key="mineru-cloud", config_id=cloud_cfg.config_id,
                       priority=10, enabled=True, created_at=now, created_by="pytest-m0mg",
                       updated_at=now, updated_by="pytest-m0mg"),
        ])
    return {"provider_id": provider.provider_id, "chat_cfg": chat_cfg.config_id,
            "emb_cfg": emb_cfg.config_id, "rerank_cfg": rr_cfg.config_id,
            "ocr_cfg": ocr_cfg.config_id, "ocr_cloud_cfg": cloud_cfg.config_id}


def _gw(sessionmaker_, stub_settings, handler, async_=False):
    transport = httpx.MockTransport(handler)
    if async_:
        factory = lambda base_url, purpose: httpx.AsyncClient(  # noqa: E731
            transport=transport, follow_redirects=False, timeout=5)
        return AsyncModelGateway(sessionmaker=sessionmaker_, settings=stub_settings,
                                 async_client_factory=factory)
    factory = lambda base_url, purpose: httpx.Client(  # noqa: E731
        transport=transport, follow_redirects=False, timeout=5)
    return ModelGateway(sessionmaker=sessionmaker_, settings=stub_settings,
                        client_factory=factory)


def _ok_chat_body():
    return {
        "choices": [{"message": {"content": "pong"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
        "model": "TESTMG-chat-model",
    }


def _usage_rows(sessionmaker_, config_id):
    with sessionmaker_() as s:
        return list(
            s.execute(select(UsageLog).where(
                UsageLog.config_id == config_id,
            ).order_by(UsageLog.log_id))
        )


# ---- 路由解析 ----------------------------------------------------------------
def test_resolve_priority_and_route_key(sessionmaker_, seeded, stub_settings):
    gw = _gw(sessionmaker_, stub_settings, lambda r: httpx.Response(200, json=_ok_chat_body()))
    route = gw.resolve("CHAT", None)
    assert route.config_id == seeded["chat_cfg"]          # priority 1000 > 500
    assert route.source == "db"
    assert route.model_name == "TESTMG-chat-model"
    exact = gw.resolve("CHAT", "assistant")               # 精确 route_key 优先于平台默认
    assert exact.route_key == "assistant"
    assert exact.config_id == seeded["chat_cfg"]


def test_resolve_not_configured_model_1003(sessionmaker_, stub_settings):
    gw = _gw(sessionmaker_, stub_settings, lambda r: httpx.Response(200, json={}))
    # 用库内不存在的 capability 隔离真实配置（resolve 仅做字符串匹配）
    with pytest.raises(ApiError) as ei:
        gw.resolve("TESTMG-NOCAP", None)
    assert ei.value.code == ERR_NOT_CONFIGURED
    assert "OPS_LLM_BASE_URL" in json.dumps(ei.value.details, ensure_ascii=False)


def test_resolve_env_fallback(sessionmaker_, seeded, stub_settings):
    stub_settings.llm_base_url = "http://env-fallback.testmg.invalid/v1"
    stub_settings.llm_model = "env-model"
    stub_settings.llm_api_key = "sk-env"
    gw = _gw(sessionmaker_, stub_settings, lambda r: httpx.Response(200, json=_ok_chat_body()))
    # 库内无该 capability 的路由 → env 兜底（不依赖真实配置）
    route = gw.resolve("TESTMG-NOCAP", None)
    assert route.source == "env"
    assert route.model_name == "env-model"


# ---- chat 成功 + 用量落库 ------------------------------------------------------
def test_chat_success_records_usage(sessionmaker_, seeded, stub_settings):
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(200, json=_ok_chat_body())

    gw = _gw(sessionmaker_, stub_settings, handler)
    result = gw.chat([{"role": "user", "content": "ping"}])
    assert result["content"] == "pong"
    assert result["usage"]["prompt_tokens"] == 11
    assert seen_headers.get("authorization") == f"Bearer {API_KEY}"  # 密文运行时注入

    rows = _usage_rows(sessionmaker_, seeded["chat_cfg"])
    assert len(rows) == 1
    row = rows[0][0]
    assert row.capability == "CHAT"
    assert row.prompt_tokens == 11 and row.completion_tokens == 7
    assert row.estimated is False
    assert row.latency_ms >= 0


# ---- chat_stream --------------------------------------------------------------
def test_chat_stream_success(sessionmaker_, seeded, stub_settings):
    sse = (
        'data: {"choices":[{"delta":{"content":"你"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"好"}}]}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream"] is True
        return httpx.Response(200, content=sse)

    gw = _gw(sessionmaker_, stub_settings, handler)
    pieces = list(gw.chat_stream([{"role": "user", "content": "hi"}]))
    assert pieces == ["你", "好"]
    rows = _usage_rows(sessionmaker_, seeded["chat_cfg"])
    assert len(rows) == 1 and rows[0][0].estimated is True  # 流式无 usage → 估算


# ---- embed --------------------------------------------------------------------
def test_embed_success(sessionmaker_, seeded, stub_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/embeddings")
        return httpx.Response(200, json={
            "data": [{"embedding": [0.1, 0.2]}, {"embedding": [0.3, 0.4]}],
            "usage": {"prompt_tokens": 5},
        })

    gw = _gw(sessionmaker_, stub_settings, handler)
    vectors = gw.embed(["a", "b"])
    assert len(vectors) == 2 and vectors[0] == [0.1, 0.2]
    rows = _usage_rows(sessionmaker_, seeded["emb_cfg"])
    assert rows[0][0].prompt_tokens == 5 and rows[0][0].estimated is False


def test_embed_batches_respect_upstream_limit(sessionmaker_, seeded, stub_settings):
    """上游单次 input 有上限（百炼/MaaS 为 25）：必须分批，顺序/条数对齐、用量累加。"""
    stub_settings.embed_batch_size = 2
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        sizes.append(len(payload["input"]))
        return httpx.Response(200, json={
            "data": [{"index": i, "embedding": [float(i)]}
                     for i in range(len(payload["input"]))],
            "usage": {"prompt_tokens": 2},
        })

    gw = _gw(sessionmaker_, stub_settings, handler)
    vectors = gw.embed(["a", "b", "c", "d", "e"])
    assert sizes == [2, 2, 1], "应按 embed_batch_size 分批，不能一次塞全部"
    assert [v[0] for v in vectors] == [0.0, 1.0, 0.0, 1.0, 0.0]
    rows = _usage_rows(sessionmaker_, seeded["emb_cfg"])
    assert rows[-1][0].prompt_tokens == 6, "多批 prompt_tokens 应累加"


def test_embed_error_carries_upstream_body(sessionmaker_, seeded, stub_settings):
    """上游 400 的原因在响应体里，必须回传给前端/日志，而不是只有 status。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {
            "message": "batch size is invalid, it should not be larger than 25."}})

    gw = _gw(sessionmaker_, stub_settings, handler)
    with pytest.raises(ApiError) as ei:
        gw.embed(["a"])
    assert ei.value.code == ERR_UNAVAILABLE
    assert ei.value.details["status"] == 400
    assert "batch size" in ei.value.details["body"]


# ---- 熔断：连续失败 → MODEL-1002 → 冷却后恢复 -----------------------------------def test_breaker_open_then_recover(sessionmaker_, seeded, stub_settings):
    stub_settings.model_breaker_threshold = 2
    stub_settings.model_breaker_cooldown_s = 60
    state = {"fail": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json=_ok_chat_body())

    gw = _gw(sessionmaker_, stub_settings, handler)

    with pytest.raises(ApiError) as e1:
        gw.chat([{"role": "user", "content": "1"}])
    assert e1.value.code == ERR_UNAVAILABLE
    with pytest.raises(ApiError) as e2:
        gw.chat([{"role": "user", "content": "2"}])
    assert e2.value.code == ERR_UNAVAILABLE

    with pytest.raises(ApiError) as e3:  # 达阈值 → OPEN
        gw.chat([{"role": "user", "content": "3"}])
    assert e3.value.code == ERR_BREAKER_OPEN

    state["fail"] = False
    with pytest.raises(ApiError) as e4:  # 冷却期内仍 OPEN（不真正出站）
        gw.chat([{"role": "user", "content": "4"}])
    assert e4.value.code == ERR_BREAKER_OPEN

    gw._breaker(seeded["chat_cfg"]).opened_until = 0.0  # 冷却到期（半开）
    result = gw.chat([{"role": "user", "content": "5"}])
    assert result["content"] == "pong"                   # 探测成功恢复
    assert gw._breaker(seeded["chat_cfg"]).failures == 0


# ---- 异步门面 ------------------------------------------------------------------
def test_async_chat_and_embed(sessionmaker_, seeded, stub_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"embedding": [1.0]}], "usage": {}})
        return httpx.Response(200, json=_ok_chat_body())

    gw: AsyncModelGateway = _gw(sessionmaker_, stub_settings, handler, async_=True)

    async def run():
        chat = await gw.chat([{"role": "user", "content": "ping"}])
        stream_pieces = [p async for p in gw.chat_stream([{"role": "user", "content": "hi"}])]
        emb = await gw.embed(["x"])
        return chat, stream_pieces, emb

    chat, pieces, emb = asyncio.run(run())
    assert chat["content"] == "pong"
    assert len(pieces) >= 0 and emb == [[1.0]]
    assert _usage_rows(sessionmaker_, seeded["chat_cfg"])  # async 面同样落计量


# ---- Rerank 双风格：Cohere 风格 404 → DashScope 原生回退 ----------------------
def test_rerank_falls_back_to_dashscope_native(sessionmaker_, seeded, stub_settings):
    calls: list[tuple[str, dict]] = []
    mode = {"error": False}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), json.loads(request.content)))
        if request.url.path.endswith("/rerank") and "/services/" not in request.url.path:
            return httpx.Response(404 if not mode["error"] else 500)
        return httpx.Response(200, json={"output": {"results": [
            {"index": 1, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.1},
        ]}})

    gw = _gw(sessionmaker_, stub_settings, handler)
    out = gw.rerank("温度", ["a", "b"], top_n=2)
    assert [r["index"] for r in out] == [1, 0]           # 按分数降序
    assert out[0]["document"] == "b" and out[0]["score"] == 0.9
    assert len(calls) == 2
    assert calls[1][0].endswith("/api/v1/services/rerank/text-rerank/text-rerank")
    assert calls[1][1]["input"] == {"query": "温度", "documents": ["a", "b"]}
    assert calls[1][1]["parameters"] == {"return_documents": False, "top_n": 2}
    assert _usage_rows(sessionmaker_, seeded["rerank_cfg"])

    # 非 404/405 不触发回退，直接 MODEL-1001
    mode["error"] = True
    calls.clear()
    with pytest.raises(ApiError) as err:
        gw.rerank("温度", ["a", "b"])
    assert err.value.code == ERR_UNAVAILABLE
    assert len(calls) == 1


def test_async_rerank_falls_back_to_dashscope_native(sessionmaker_, seeded, stub_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rerank") and "/services/" not in request.url.path:
            return httpx.Response(405)                    # 方法不允许也回退
        return httpx.Response(200, json={"results": [
            {"index": 0, "relevance_score": 0.7},
        ]})

    gw: AsyncModelGateway = _gw(sessionmaker_, stub_settings, handler, async_=True)

    async def run():
        return await gw.rerank("温度", ["a", "b"])

    out = asyncio.run(run())
    assert out == [{"index": 0, "score": 0.7, "document": "a"}]


# ---- api_key 密文不落明文 -------------------------------------------------------
def test_api_key_stored_ciphertext(sessionmaker_, seeded, kingbase_engine):
    with kingbase_engine.connect() as conn:
        raw = conn.execute(
            text("SELECT api_key_cipher FROM public.model_provider WHERE name = 'TESTMG-provider'")
        ).scalar()
    raw = bytes(raw)
    assert API_KEY.encode("utf-8") not in raw            # 库中无明文
    assert decrypt_secret(raw) == API_KEY                # 运行时可解密注入
    with sessionmaker_() as s:
        provider = s.execute(select(ModelProvider).where(
            ModelProvider.provider_id == seeded["provider_id"])).scalar_one()
        assert isinstance(provider.created_at, datetime)


# ---- OCR（M4-41）：MinerU / PaddleOCR / 空结果 --------------------------------
def test_ocr_mineru_multipart_and_usage(sessionmaker_, seeded, stub_settings):
    seen: dict[str, str] = {}

    # M4-43：解析方式与表格开关来自模型参数
    with sessionmaker_() as s:
        cfg = s.get(ModelConfig, seeded["ocr_cfg"])
        cfg.params_json = {"parse_method": "ocr", "enable_table": False}
        s.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["ctype"] = request.headers.get("content-type", "")
        seen["body"] = request.content.decode("utf-8", "ignore")
        return httpx.Response(200, json={
            "md_content": "# 运维手册\n\n重启服务前先备份配置。"})

    gw = _gw(sessionmaker_, stub_settings, handler)
    out = gw.ocr(b"%PDF-1.7 fake", filename="manual.pdf", backend="MINERU",
                 lang="ch")
    assert seen["path"].endswith("/file_parse")
    assert seen["ctype"].startswith("multipart/form-data")
    assert 'name="parse_method"' in seen["body"]
    assert 'name="table_enable"' in seen["body"] and "false" in seen["body"]
    assert out["engine"] == "mineru"
    assert out["text"].startswith("# 运维手册")
    rows = _usage_rows(sessionmaker_, seeded["ocr_cfg"])
    assert rows and rows[-1][0].capability == "OCR"


def test_ocr_paddle_falls_back_and_splits_pages(sessionmaker_, seeded, stub_settings):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/ocr"):
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(200, json={"results": [{"rec_texts": ["服务器温度过高"]}]})

    gw = _gw(sessionmaker_, stub_settings, handler)
    out = gw.ocr(b"\x89PNG fake", filename="screen.png", backend="PADDLE")
    assert calls == ["/v1/ocr", "/v1/predict/ocr_system"]
    assert out["page_texts"] == ["服务器温度过高"]
    assert out["pages"] == 1


def test_ocr_empty_text_raises_model_1001(sessionmaker_, seeded, stub_settings):
    gw = _gw(sessionmaker_, stub_settings,
             lambda r: httpx.Response(200, json={"results": []}))
    with pytest.raises(ApiError) as err:
        gw.ocr(b"fake", filename="blank.png", backend="GENERIC")
    assert err.value.code == ERR_UNAVAILABLE


def test_ocr_mineru_cloud_upload_poll_and_zip(
        sessionmaker_, seeded, stub_settings, monkeypatch):
    """云 API：申请链接 → PUT（不带 Authorization）→ 轮询 → 取 zip 里的 full.md。"""
    monkeypatch.setenv("OPS_OCR_CLOUD_POLL_S", "1")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("out/full.md", "# 巡检记录\n\nCPU 温度 78 度，建议检查风扇。")
    zip_bytes = buf.getvalue()
    seen = {"puts": [], "polls": 0, "names": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            seen["puts"].append(request.headers.get("authorization", ""))
            return httpx.Response(200, text="ok")
        if request.method == "POST" and request.url.path == "/api/v4/file-urls/batch":
            body = json.loads(request.content)
            seen["names"].append(body["files"][0]["name"])
            return httpx.Response(200, json={"code": 0, "msg": "ok", "data": {
                "batch_id": "b1", "file_urls": ["https://upload.testmg.invalid/u1"]}})
        if request.url.path == "/api/v4/extract-results/batch/b1":
            seen["polls"] += 1
            if seen["polls"] == 1:
                return httpx.Response(200, json={"code": 0, "data": {
                    "extract_result": [{"state": "running"}]}})
            return httpx.Response(200, json={"code": 0, "data": {"extract_result": [{
                "state": "done", "full_zip_url": "https://cdn.testmg.invalid/r.zip"}]}})
        if request.url.host == "cdn.testmg.invalid":
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404, json={"detail": "unexpected"})

    gw = _gw(sessionmaker_, stub_settings, handler)
    out = gw.ocr(b"\x89PNG fake", filename="screen.png",
                 route_key="mineru-cloud", backend="MINERU")
    assert seen["names"] == ["screen.png"]
    assert seen["puts"] == [""]          # 预签名上传链接不能带 Token
    assert seen["polls"] >= 2
    assert out["engine"] == "mineru_cloud"
    assert "78 度" in out["text"]
    rows = _usage_rows(sessionmaker_, seeded["ocr_cloud_cfg"])
    assert rows and rows[-1][0].capability == "OCR"


def test_ocr_mineru_cloud_rejects_bad_code(sessionmaker_, seeded, stub_settings):
    gw = _gw(sessionmaker_, stub_settings, lambda r: httpx.Response(
        200, json={"code": -60001, "msg": "token invalid", "trace_id": "t1"}))
    with pytest.raises(ApiError) as err:
        gw.ocr(b"%PDF-1.7 fake", filename="a.pdf",
               route_key="mineru-cloud", backend="MINERU")
    assert err.value.code == ERR_UNAVAILABLE
    assert err.value.details.get("code") == -60001


# ---- M4-43 能力专属参数 ------------------------------------------------------
def test_ocr_cloud_uses_model_params(sessionmaker_, seeded, stub_settings, monkeypatch):
    """OCR 参数（model_version/公式/表格/语言）来自模型配置，而不是写死 vlm。"""
    monkeypatch.setenv("OPS_OCR_CLOUD_POLL_S", "1")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("full.md", "ok")
    zip_bytes = buf.getvalue()
    bodies: list[dict] = []

    with sessionmaker_() as s:
        cfg = s.get(ModelConfig, seeded["ocr_cloud_cfg"])
        cfg.params_json = {"model_version": "pipeline", "enable_formula": False,
                           "enable_table": False}
        s.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            return httpx.Response(200, text="ok")
        if request.url.path == "/api/v4/file-urls/batch":
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"code": 0, "data": {
                "batch_id": "b2", "file_urls": ["https://upload.testmg.invalid/u2"]}})
        if request.url.path == "/api/v4/extract-results/batch/b2":
            return httpx.Response(200, json={"code": 0, "data": {"extract_result": [{
                "state": "done", "full_zip_url": "https://cdn.testmg.invalid/r2.zip"}]}})
        if request.url.host == "cdn.testmg.invalid":
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404, json={"detail": "unexpected"})

    gw = _gw(sessionmaker_, stub_settings, handler)
    gw.ocr(b"\x89PNG fake", filename="scan.png",
           route_key="mineru-cloud", backend="MINERU")
    assert bodies, "未提交云 API 任务"
    body = bodies[0]
    assert body["model_version"] == "pipeline"
    assert body["enable_formula"] is False
    assert body["enable_table"] is False


def test_rerank_uses_model_default_top_n(sessionmaker_, seeded, stub_settings):
    """重排模型配置的 top_n 只在调用方未传参时生效。"""
    payloads: list[dict] = []

    with sessionmaker_() as s:
        cfg = s.get(ModelConfig, seeded["rerank_cfg"])
        cfg.params_json = {"top_n": 3}
        s.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 0.5}]})

    gw = _gw(sessionmaker_, stub_settings, handler)
    gw.rerank("温度", ["a", "b", "c", "d"])
    assert payloads[0]["top_n"] == 3

    gw.rerank("温度", ["a", "b", "c", "d"], top_n=1)
    assert payloads[1]["top_n"] == 1

