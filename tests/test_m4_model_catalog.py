"""M4-19 模型接入目录（连真金仓；前缀 TESTMDL2 / pytest-cat）。

覆盖：供应商 CRUD + 名称唯一 + base_url 校验 + Key 只进不出 + 删除护栏、
模型配置 CRUD + 三能力 + 唯一 + 默认路由生成 + 路由占用护栏、
路由新建/删除 + 回退同能力校验 + 重复优先级、存前试连（monkeypatch）、
REST 权限（401）。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from backend.core.api.v1.model import router as model_router
from backend.core.modules.model import catalog_service as catalog_module
from backend.core.modules.model.catalog_service import ModelCatalogService
from backend.core.modules.model.service import ModelQuotaService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-cat"


def _run(fn):
    @transactional()
    def _inner():
        return fn(current_session())

    return _inner()


def _name(prefix: str = "TESTMDL2") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


# ---- 1. 供应商 CRUD ----------------------------------------------------------
def test_provider_crud_and_key_hygiene() -> None:
    svc = ModelCatalogService()

    created = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com/v1/",
        api_key="sk-secret-value", operator=OPERATOR))
    assert created["base_url"] == "https://gw.example.com/v1"
    assert created["api_key_set"] is True
    assert "sk-secret-value" not in str(created)
    assert created["config_count"] == 0

    pid = created["provider_id"]
    listed = _run(lambda s: svc.list_providers(s))
    row = next(p for p in listed if p["provider_id"] == pid)
    assert row["api_key_set"] is True
    assert "sk-secret-value" not in str(row)

    # 名称唯一
    with pytest.raises(ApiError) as dup:
        _run(lambda s: svc.create_provider(
            s, name=created["name"], base_url="https://x.example.com",
            operator=OPERATOR))
    assert dup.value.code == "COMMON-0409"

    # base_url 只允许 http/https
    with pytest.raises(ApiError) as bad_url:
        _run(lambda s: svc.create_provider(
            s, name=_name(), base_url="ftp://bad.example.com",
            operator=OPERATOR))
    assert bad_url.value.code == "COMMON-0422"

    # 空 api_key 不覆盖已存密钥
    updated = _run(lambda s: svc.update_provider(
        s, pid, patch={"name": created["name"], "api_key": ""},
        operator=OPERATOR))
    assert updated["api_key_set"] is True

    # 显式清空
    cleared = _run(lambda s: svc.update_provider(
        s, pid, patch={"clear_api_key": True}, operator=OPERATOR))
    assert cleared["api_key_set"] is False

    # 改名查重
    other = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://b.example.com", operator=OPERATOR))
    with pytest.raises(ApiError) as dup2:
        _run(lambda s: svc.update_provider(
            s, other["provider_id"], patch={"name": created["name"]},
            operator=OPERATOR))
    assert dup2.value.code == "COMMON-0409"

    deleted = _run(lambda s: svc.delete_provider(
        s, other["provider_id"], operator=OPERATOR))
    assert deleted["deleted"] is True
    with pytest.raises(ApiError) as missing:
        _run(lambda s: svc.delete_provider(s, other["provider_id"],
                                           operator=OPERATOR))
    assert missing.value.code == "COMMON-0404"


# ---- 2. 模型配置 CRUD + 默认路由 --------------------------------------------
def test_config_crud_and_default_route() -> None:
    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com",
        api_key="k", operator=OPERATOR))
    pid = provider["provider_id"]

    for capability in ("CHAT", "EMBEDDING", "RERANK"):
        created = _run(lambda s, c=capability: svc.create_config(
            s, provider_id=pid, capability=c,
            model_name=f"TESTMDL2-{c.lower()}", max_tokens=4096,
            temperature=0.7, make_default_route=True, operator=OPERATOR))
        assert created["config"]["capability"] == capability
        assert created["route"] is not None
        assert created["route"]["route_key"] is None
        assert created["route"]["capability"] == capability

    with pytest.raises(ApiError) as bad_cap:
        _run(lambda s: svc.create_config(
            s, provider_id=pid, capability="VISION",
            model_name="TESTMDL2-vision", operator=OPERATOR))
    assert bad_cap.value.code == "COMMON-0422"

    with pytest.raises(ApiError) as dup:
        _run(lambda s: svc.create_config(
            s, provider_id=pid, capability="CHAT",
            model_name="TESTMDL2-chat", make_default_route=False,
            operator=OPERATOR))
    assert dup.value.code == "COMMON-0409"

    chat = next(
        c for c in _run(lambda s: ModelQuotaService().list_configs(
            s, capability="CHAT"))
        if c["model_name"] == "TESTMDL2-chat")
    # 已被默认路由引用 → 不能改能力/换供应商
    with pytest.raises(ApiError) as in_use:
        _run(lambda s: svc.update_config(
            s, chat["config_id"], patch={"capability": "RERANK"},
            operator=OPERATOR))
    assert in_use.value.code == "COMMON-0409"
    with pytest.raises(ApiError) as del_in_use:
        _run(lambda s: svc.delete_config(s, chat["config_id"], operator=OPERATOR))
    assert del_in_use.value.code == "COMMON-0409"

    # 允许更新数值参数
    updated = _run(lambda s: svc.update_config(
        s, chat["config_id"], patch={"max_tokens": 8192, "temperature": 1.0},
        operator=OPERATOR))
    assert updated["max_tokens"] == 8192

    # 供应商有配置时禁止删除
    with pytest.raises(ApiError) as has_configs:
        _run(lambda s: svc.delete_provider(s, pid, operator=OPERATOR))
    assert has_configs.value.code == "COMMON-0409"
    assert has_configs.value.details.get("reason") == "has_model_configs"
    assert has_configs.value.details.get("config_ids"), "应回传占用中的 config_id 便于定位"


def test_delete_config_cascades_disabled_routes() -> None:
    """停用路由后必须能删模型；停用的路由随模型一起清理（原 bug：永远 409）。"""
    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com", operator=OPERATOR))
    created = _run(lambda s, p=provider["provider_id"]: svc.create_config(
        s, provider_id=p, capability="CHAT", model_name=_name("TESTMDL2-del"),
        make_default_route=True, operator=OPERATOR))
    config_id = created["config"]["config_id"]
    route_id = created["route"]["route_id"]
    assert created["route"]["enabled"] is True

    # 1) 仍有启用中的路由 → 拒绝，且错误信息可操作（带路由号 + 提示先停用）
    with pytest.raises(ApiError) as blocked:
        _run(lambda s: svc.delete_config(s, config_id, operator=OPERATOR))
    assert blocked.value.code == "COMMON-0409"
    assert blocked.value.details.get("reason") == "enabled_route_in_use"
    assert route_id in blocked.value.details.get("route_ids", [])
    assert "停用" in (blocked.value.message or "")

    # 2) 停用该路由后 → 删除成功，并连带删除这条已停用路由
    _run(lambda s: ModelQuotaService().update_route(
        s, route_id, patch={"enabled": False}, operator=OPERATOR))
    res = _run(lambda s: svc.delete_config(s, config_id, operator=OPERATOR))
    assert res["deleted"] is True
    assert res["deleted_routes"] == [route_id]

    remaining = _run(lambda s: ModelQuotaService().list_routes(s, capability="CHAT"))
    assert all(r["route_id"] != route_id for r in remaining)
    assert all(c["config_id"] != config_id for c in _run(
        lambda s: ModelQuotaService().list_configs(s, capability="CHAT")))


def test_delete_config_detaches_usage_log() -> None:
    """模型有历史用量记录时也必须能删除：只解除 usage_log.config_id 关联，保留账单。

    原 bug：`fk_usage_log_config` 外键导致 DELETE 直接 ForeignKeyViolation → 500。
    """
    from sqlalchemy import text as sa_text

    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com", operator=OPERATOR))
    created = _run(lambda s, p=provider["provider_id"]: svc.create_config(
        s, provider_id=p, capability="CHAT", model_name=_name("TESTMDL2-use"),
        make_default_route=True, operator=OPERATOR))
    config_id = created["config"]["config_id"]
    route_id = created["route"]["route_id"]
    _run(lambda s: ModelQuotaService().update_route(
        s, route_id, patch={"enabled": False}, operator=OPERATOR))

    marker = _name("TESTMDL2-req")

    def _add_usage(s):
        s.execute(
            sa_text(
                "INSERT INTO public.usage_log "
                "(config_id, capability, latency_ms, request_id, created_at) "
                "VALUES (:cid, 'CHAT', 12, :rid, now())"),
            {"cid": config_id, "rid": marker},
        )
        return s.execute(
            sa_text("SELECT config_id FROM public.usage_log WHERE request_id = :rid"),
            {"rid": marker},
        ).scalar()

    assert _run(_add_usage) == config_id

    res = _run(lambda s: svc.delete_config(s, config_id, operator=OPERATOR))
    assert res["deleted"] is True
    assert res["deleted_routes"] == [route_id]
    assert res["detached_usage_rows"] >= 1, "应把历史用量与模型解关联"

    # 用量行仍在（账单可追溯），只是 config_id 被置空
    def _check(s):
        return s.execute(
            sa_text("SELECT config_id FROM public.usage_log WHERE request_id = :rid"),
            {"rid": marker},
        ).scalar()

    assert _run(_check) is None

    # 清理本次测试写入的用量行
    _run(lambda s: s.execute(
        sa_text("DELETE FROM public.usage_log WHERE request_id = :rid"),
        {"rid": marker}))


# ---- 3. 路由新建 / 删除 / 校验 ----------------------------------------------
def test_route_create_and_validation() -> None:
    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com", operator=OPERATOR))
    pid = provider["provider_id"]

    primary = _run(lambda s: svc.create_config(
        s, provider_id=pid, capability="CHAT", model_name="TESTMDL2-p",
        make_default_route=False, operator=OPERATOR))["config"]
    backup = _run(lambda s: svc.create_config(
        s, provider_id=pid, capability="CHAT", model_name="TESTMDL2-b",
        make_default_route=False, operator=OPERATOR))["config"]
    emb = _run(lambda s: svc.create_config(
        s, provider_id=pid, capability="EMBEDDING", model_name="TESTMDL2-e",
        make_default_route=False, operator=OPERATOR))["config"]

    route_key = f"TESTMDL2-{uuid.uuid4().hex[:6]}"
    route = _run(lambda s: svc.create_route(
        s, capability="CHAT", config_id=primary["config_id"],
        route_key=route_key, priority=10,
        fallback_config_id=backup["config_id"], operator=OPERATOR))
    assert route["fallback_config_id"] == backup["config_id"]

    with pytest.raises(ApiError) as mismatch:
        _run(lambda s: svc.create_route(
            s, capability="CHAT", config_id=primary["config_id"],
            route_key=f"TESTMDL2-{uuid.uuid4().hex[:6]}",
            fallback_config_id=emb["config_id"], operator=OPERATOR))
    assert mismatch.value.code == "COMMON-0422"

    with pytest.raises(ApiError) as self_ref:
        _run(lambda s: svc.create_route(
            s, capability="CHAT", config_id=primary["config_id"],
            route_key=f"TESTMDL2-{uuid.uuid4().hex[:6]}",
            fallback_config_id=primary["config_id"], operator=OPERATOR))
    assert self_ref.value.code == "COMMON-0422"

    # 同能力下 route_key+priority 唯一
    with pytest.raises(ApiError) as dup_priority:
        _run(lambda s: svc.create_route(
            s, capability="CHAT", config_id=backup["config_id"],
            route_key=route_key, priority=10, operator=OPERATOR))
    assert dup_priority.value.code == "COMMON-0409"

    # 能力与模型不符
    with pytest.raises(ApiError) as cap_mismatch:
        _run(lambda s: svc.create_route(
            s, capability="RERANK", config_id=primary["config_id"],
            operator=OPERATOR))
    assert cap_mismatch.value.code == "COMMON-0422"

    removed = _run(lambda s: svc.delete_route(s, route["route_id"],
                                              operator=OPERATOR))
    assert removed["deleted"] is True


# ---- 4. 存前试连（monkeypatch） ---------------------------------------------
def test_provider_test_params_without_persisting(monkeypatch) -> None:
    svc = ModelCatalogService()
    calls: list[tuple[str, str | None]] = []

    def _fake(base_url: str, api_key: str | None, timeout_s: float = 8.0):
        calls.append((base_url, api_key))
        return True, "models=3", 12

    monkeypatch.setattr(catalog_module, "_http_models", _fake)
    result = svc.test_params(base_url="https://gw.example.com/", api_key="k1")
    assert result["ok"] is True
    assert result["detail"] == "models=3"
    assert calls == [("https://gw.example.com", "k1")]

    with pytest.raises(ApiError) as bad:
        svc.test_params(base_url="not-a-url", api_key=None)
    assert bad.value.code == "COMMON-0422"


def test_config_test_params_probes_single_model_without_persisting(monkeypatch) -> None:
    """模型配置「测试连接」：用供应商地址/密钥构造临时路由（config_id=None）。"""
    svc = ModelCatalogService()
    captured: dict = {}

    def _fake_probe(route, *, capability: str, timeout_s: float = 30.0):
        captured["route"] = route
        captured["capability"] = capability
        return True, "chat ok · model=m1", 12

    monkeypatch.setattr(catalog_module, "probe_route", _fake_probe)
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com/v1/",
        api_key="sk-probe", operator=OPERATOR))
    result = _run(lambda s: svc.test_config_params(
        s, provider_id=provider["provider_id"], capability="CHAT",
        model_name="m1", max_tokens=8192, temperature=0.3,
        params=None, operator=OPERATOR))
    assert result["ok"] is True
    assert result["detail"] == "chat ok · model=m1"
    assert result["provider_name"] == provider["name"]
    route = captured["route"]
    assert captured["capability"] == "CHAT"
    assert route.config_id is None, "试连不得进入熔断/用量统计"
    assert route.base_url == "https://gw.example.com/v1"
    assert route.api_key == "sk-probe"
    assert route.max_tokens == 8192 and route.temperature == 0.3

    # 与保存一致：参数校验/不存在的供应商照常报错
    with pytest.raises(ApiError) as bad:
        _run(lambda s: svc.test_config_params(
            s, provider_id=provider["provider_id"], capability="OCR",
            model_name="m1", params={"unknown": 1}, operator=OPERATOR))
    assert bad.value.code == "COMMON-0422"
    with pytest.raises(ApiError) as missing:
        _run(lambda s: svc.test_config_params(
            s, provider_id=99_999_999, capability="CHAT", model_name="m1",
            operator=OPERATOR))
    assert missing.value.code == "COMMON-0404"


def test_probe_error_detail_timeout_is_friendly() -> None:
    """传输层读超时转成可读中文原因，不暴露 socket 英文原文。"""
    from backend.core.engines.model_gateway.engine import (
        ERR_UNAVAILABLE,
        _probe_error_detail,
    )

    exc = ApiError(ERR_UNAVAILABLE, details={
        "op": "/embeddings", "reason": "The read operation timed out"})
    detail = _probe_error_detail(exc, timeout_s=30.0)
    assert detail.startswith("请求超时（30 秒）"), detail
    assert "上游模型未在限定时间内响应" in detail, detail
    assert "read operation timed out" not in detail, detail


# ---- 5. 启动探测读取库内默认 CHAT 路由 ---------------------------------------
def test_db_chat_endpoint_matches_default_route() -> None:
    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://dbgw.example.com",
        api_key="sk-db", operator=OPERATOR))
    _run(lambda s: svc.create_config(
        s, provider_id=provider["provider_id"], capability="CHAT",
        model_name="TESTMDL2-db-chat", make_default_route=True,
        priority=1000,  # 高于库内真实路由，保证探测取到本条
        operator=OPERATOR))

    from backend.bootstrap.lifecycle import _db_chat_endpoint

    endpoint = _db_chat_endpoint()
    assert endpoint == ("https://dbgw.example.com", "sk-db")


# ---- 6. REST -----------------------------------------------------------------
def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(model_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=1, perm_version=1,
            permission_codes=frozenset({"model:read", "model:manage"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_model_catalog_rest_endpoints(monkeypatch) -> None:
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_token()}"}
        monkeypatch.setattr(
            catalog_module, "_http_models",
            lambda base_url, api_key, timeout_s=8.0: (True, "reachable", 5))

        test = api.post("/api/v1/model-providers/test", headers=hdr, json={
            "base_url": "https://gw.example.com", "api_key": "k"})
        assert test.status_code == 200, test.text
        assert test.json()["data"]["ok"] is True

        created = api.post("/api/v1/model-providers", headers=hdr, json={
            "name": _name(), "base_url": "https://gw.example.com",
            "api_key": "k"})
        assert created.status_code == 200, created.text
        pid = created.json()["data"]["provider_id"]
        assert created.json()["data"]["api_key_set"] is True

        listed = api.get("/api/v1/model-providers", headers=hdr)
        assert listed.status_code == 200
        assert any(p["provider_id"] == pid for p in listed.json()["data"])

        tested = api.post(f"/api/v1/model-providers/{pid}/test", headers=hdr)
        assert tested.status_code == 200, tested.text
        assert tested.json()["data"]["ok"] is True

        cfg = api.post("/api/v1/model-configs", headers=hdr, json={
            "provider_id": pid, "capability": "EMBEDDING",
            "model_name": "TESTMDL2-rest-embed", "max_tokens": 8192,
            "temperature": 0, "make_default_route": True})
        assert cfg.status_code == 200, cfg.text
        config_id = cfg.json()["data"]["config"]["config_id"]
        assert cfg.json()["data"]["route"]["route_key"] is None
        route_id = cfg.json()["data"]["route"]["route_id"]

        routes = api.get("/api/v1/model-routes?capability=EMBEDDING", headers=hdr)
        assert routes.status_code == 200
        assert any(r["config_id"] == config_id for r in routes.json()["data"])

        assert api.delete(f"/api/v1/model-routes/{route_id}",
                          headers=hdr).status_code == 200
        assert api.delete(f"/api/v1/model-configs/{config_id}",
                          headers=hdr).status_code == 200
        assert api.delete(f"/api/v1/model-providers/{pid}",
                          headers=hdr).status_code == 200

        assert api.get("/api/v1/model-providers").status_code == 401
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()

# ---- 7. 供应商模型清单（/models 解析 + 已添加标注） ---------------------------
def _fake_guard(body: object):
    class _Resp:
        status_code = 200

        def json(self):
            return body

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            return _Resp()

    class _Guard:
        def client(self, purpose, timeout):
            return _Client()

    return lambda: _Guard()


def test_fetch_model_ids_parses_common_shapes(monkeypatch) -> None:
    from backend.shared.security import egress

    body = {"data": [{"id": "bge-m3", "owned_by": "b"}, {"id": "bge-m3"}, "gpt-4o-mini"]}
    monkeypatch.setattr(egress, "guard_from_settings", _fake_guard(body))
    ok, detail, latency, models = catalog_module._fetch_model_ids("https://gw.example.com", "k")
    assert ok is True
    assert detail == "models=2"          # 去重后 2 条
    assert latency >= 0
    assert [m["id"] for m in models] == ["bge-m3", "gpt-4o-mini"]

    # Ollama 风格 {models:[{name}]} 与纯字符串数组
    monkeypatch.setattr(egress, "guard_from_settings", _fake_guard({"models": [{"name": "qwen2.5"}]}))
    ok2, _d, _l, models2 = catalog_module._fetch_model_ids("https://gw.example.com", None)
    assert ok2 is True and [m["id"] for m in models2] == ["qwen2.5"]

    monkeypatch.setattr(egress, "guard_from_settings", _fake_guard(["a", "b"]))
    _ok3, _d3, _l3, models3 = catalog_module._fetch_model_ids("https://gw.example.com", None)
    assert [m["id"] for m in models3] == ["a", "b"]


def test_list_remote_models_marks_already_added(monkeypatch) -> None:
    from backend.shared.security import egress

    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com",
        api_key="sk-list", operator=OPERATOR))
    added_model = f"TESTMDL2-{uuid.uuid4().hex[:6]}-emb"
    _run(lambda s: svc.create_config(
        s, provider_id=provider["provider_id"], capability="EMBEDDING",
        model_name=added_model, make_default_route=False, operator=OPERATOR))

    monkeypatch.setattr(
        egress, "guard_from_settings",
        _fake_guard({"data": [{"id": added_model}, {"id": "gpt-4o-mini"}]}))
    out = _run(lambda s: svc.list_remote_models(s, provider["provider_id"]))
    assert out["ok"] is True and out["count"] == 2
    assert out["provider_name"] == provider["name"]
    assert {m["id"]: m["already_added"] for m in out["models"]} == {
        added_model: True, "gpt-4o-mini": False}

    with pytest.raises(ApiError) as missing:
        _run(lambda s: svc.list_remote_models(s, 99_999_999))
    assert missing.value.code == "COMMON-0404"


def test_list_remote_models_filters_by_capability(monkeypatch) -> None:
    """对话/向量/重排必须各自出清单，非对话家族落到 UNKNOWN。"""
    from backend.shared.security import egress

    svc = ModelCatalogService()
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com",
        api_key="sk-cap", operator=OPERATOR))
    monkeypatch.setattr(egress, "guard_from_settings", _fake_guard({
        "data": [
            {"id": "text-embedding-v4"},
            {"id": "qwen3-reranker-8b"},
            {"id": "qwen-plus"},
            {"id": "antdigital/Ling-3.1-flash"},
            {"id": "wanx2.1-t2i-turbo"},
        ]}))

    emb = _run(lambda s: svc.list_remote_models(
        s, provider["provider_id"], capability="EMBEDDING"))
    assert emb["total"] == 5 and emb["count"] == 1
    assert emb["capability"] == "EMBEDDING"
    assert [m["id"] for m in emb["models"]] == ["text-embedding-v4"]

    rerank = _run(lambda s: svc.list_remote_models(
        s, provider["provider_id"], capability="RERANK"))
    assert [m["id"] for m in rerank["models"]] == ["qwen3-reranker-8b"]

    chat = _run(lambda s: svc.list_remote_models(
        s, provider["provider_id"], capability="CHAT"))
    # 对话候选额外带未识别模型（私有命名），但不含已知的图像/语音家族
    assert [m["id"] for m in chat["models"]] == ["antdigital/Ling-3.1-flash", "qwen-plus"]
    assert all(m["capability_inferred"] for m in chat["models"]
               if m["id"] == "qwen-plus")
    assert next(m for m in chat["models"]
                if m["id"] == "antdigital/Ling-3.1-flash")["capability_inferred"] is False

    assert emb["unknown_count"] == 1 and chat["unknown_count"] == 1

    all_models = _run(lambda s: svc.list_remote_models(s, provider["provider_id"]))
    assert all_models["capability"] is None and all_models["count"] == 5
    assert {m["id"]: m["capability"] for m in all_models["models"]}[
        "wanx2.1-t2i-turbo"] == "OTHER"


# ---- 8. 路由/模型启用一致性护栏（防 MODEL-1003） -----------------------------
def _provider_and_config(svc, *, capability: str = "CHAT", enabled: bool = True,
                         make_default_route: bool = False):
    provider = _run(lambda s: svc.create_provider(
        s, name=_name(), base_url="https://gw.example.com", operator=OPERATOR))
    cfg = _run(lambda s: svc.create_config(
        s, provider_id=provider["provider_id"], capability=capability,
        model_name=_name("TESTMDL2-model"), enabled=enabled,
        make_default_route=make_default_route, operator=OPERATOR))
    return provider, cfg


def test_create_enabled_route_rejects_disabled_target() -> None:
    svc = ModelCatalogService()
    _provider, cfg = _provider_and_config(svc, enabled=False)

    with pytest.raises(ApiError) as err:
        _run(lambda s: svc.create_route(
            s, capability="CHAT", config_id=cfg["config"]["config_id"],
            enabled=True, operator=OPERATOR))
    assert err.value.code == "COMMON-0422"
    assert err.value.details.get("reason") == "target_disabled"

    # 停用状态建路由允许（先建后启）
    route = _run(lambda s: svc.create_route(
        s, capability="CHAT", config_id=cfg["config"]["config_id"],
        enabled=False, operator=OPERATOR))
    assert route["enabled"] is False


def test_default_route_follows_disabled_target() -> None:
    """停用模型时自动生成的默认路由必须是停用态，避免产生 MODEL-1003 组合。"""
    svc = ModelCatalogService()
    _provider, cfg = _provider_and_config(
        svc, enabled=False, make_default_route=True)
    assert cfg["route"] is not None
    assert cfg["route"]["enabled"] is False


def test_create_enabled_route_rejects_disabled_provider() -> None:
    svc = ModelCatalogService()
    provider, cfg = _provider_and_config(svc)
    _run(lambda s: svc.update_provider(
        s, provider["provider_id"], patch={"enabled": False}, operator=OPERATOR))

    with pytest.raises(ApiError) as err:
        _run(lambda s: svc.create_route(
            s, capability="CHAT", config_id=cfg["config"]["config_id"],
            enabled=True, operator=OPERATOR))
    assert err.value.code == "COMMON-0422"
    assert err.value.details.get("reason") == "target_disabled"


def test_disable_config_blocked_by_enabled_route() -> None:
    svc = ModelCatalogService()
    _provider, cfg = _provider_and_config(svc, make_default_route=True)
    config_id = cfg["config"]["config_id"]
    route_id = cfg["route"]["route_id"]

    with pytest.raises(ApiError) as err:
        _run(lambda s: svc.update_config(
            s, config_id, patch={"enabled": False}, operator=OPERATOR))
    assert err.value.code == "COMMON-0409"
    assert err.value.details.get("reason") == "enabled_route_in_use"
    assert route_id in err.value.details.get("route_ids", [])

    # 先停用路由即可停用模型
    _run(lambda s: ModelQuotaService().update_route(
        s, route_id, patch={"enabled": False}, operator=OPERATOR))
    disabled = _run(lambda s: svc.update_config(
        s, config_id, patch={"enabled": False}, operator=OPERATOR))
    assert disabled["enabled"] is False


def test_enable_route_blocked_when_target_disabled() -> None:
    svc = ModelCatalogService()
    _provider, cfg = _provider_and_config(svc, enabled=False)
    route = _run(lambda s: svc.create_route(
        s, capability="CHAT", config_id=cfg["config"]["config_id"],
        enabled=False, operator=OPERATOR))

    with pytest.raises(ApiError) as err:
        _run(lambda s: ModelQuotaService().update_route(
            s, route["route_id"], patch={"enabled": True}, operator=OPERATOR))
    assert err.value.code == "COMMON-0422"
    assert err.value.details.get("reason") == "target_disabled"

    _run(lambda s: svc.update_config(
        s, cfg["config"]["config_id"], patch={"enabled": True},
        operator=OPERATOR))
    enabled = _run(lambda s: ModelQuotaService().update_route(
        s, route["route_id"], patch={"enabled": True}, operator=OPERATOR))
    assert enabled["enabled"] is True
