"""M4-03 开放 API / 内嵌令牌（连真金仓；前缀 TESTEMB / pytest-m4emb）。

覆盖：sys_api_key 签发/唯一/吊销/过期/作用域、embed_token 签发/Origin 白名单/
撤销/过期/TTL、OpenAI 兼容 chat（别名解析/配额/错误映射/流式）、usage_log 归属、
共享鉴权通道（X-Api-Key 与 emb_ Bearer）、REST 全链路与迁移结构。
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text, update

from backend.core.api.v1 import conversation as conversation_api
from backend.core.api.v1 import openapi_compat
from backend.core.api.v1.openapi_compat import public_router
from backend.core.api.v1.openapi_compat import router as openapi_router
from backend.core.engines.model_gateway.engine import CAPABILITY_CHAT, ModelGateway, ResolvedRoute
from backend.core.modules.assistant.service import AssistantService
from backend.core.modules.identity.models import SysApiKey
from backend.core.modules.identity.openapi_service import ApiKeyService, EmbedTokenService
from backend.core.modules.model.service import ModelQuotaService
from backend.core.modules.openapi.service import OpenApiCompatService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import (
    AuthContext,
    set_api_key_resolver,
    set_authorization_resolver,
    set_embed_token_resolver,
)

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m4emb"


def _run(fn):
    @transactional()
    def _inner():
        return fn()

    return _inner()


def _sess():
    from backend.shared.persistence.base import current_session

    session = current_session()
    assert session is not None
    return session


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


# ---- 固件：已发布智能体 + 假网关 ------------------------------------------------
class _FakeGateway:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def chat(self, messages, *, route_key=None, temperature=None,
             max_tokens=None, usage_ctx=None):  # noqa: ANN001, ANN201
        self.calls.append({"messages": messages, "route_key": route_key,
                           "temperature": temperature, "max_tokens": max_tokens,
                           "usage_ctx": usage_ctx})
        return {"content": "hello", "finish_reason": "stop",
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                "model": "fake", "config_id": None, "latency_ms": 1}

    def chat_stream(self, messages, *, route_key=None, temperature=None,
                    max_tokens=None, usage_ctx=None):  # noqa: ANN001, ANN201
        self.calls.append({"messages": messages, "route_key": route_key,
                           "usage_ctx": usage_ctx})
        yield "你"
        yield "好"


def _seed_route(key: str = "ROUTE_EMB") -> None:
    """登记真实启用的 model_route（capability_routes 护栏要求 route_key 存在且启用）。"""
    import uuid as _uuid

    def _go():
        from backend.shared.persistence.base import current_session

        s = current_session()
        pid = s.execute(text(
            "INSERT INTO public.model_provider (name, base_url, enabled, "
            "created_by, updated_by) VALUES (:n, 'http://test', true, :op, :op) "
            "RETURNING provider_id"),
            {"n": f"TESTEMB-P-{_uuid.uuid4().hex[:8]}", "op": OPERATOR}).scalar_one()
        s.execute(text(
            "DELETE FROM public.model_route WHERE route_key = :rk"), {"rk": key})
        cid = s.execute(text(
            "INSERT INTO public.model_config (provider_id, model_name, capability, "
            "enabled, created_by, updated_by) "
            "VALUES (:p, 'TESTEMB-M', 'CHAT', true, :op, :op) RETURNING config_id"),
            {"p": pid, "op": OPERATOR}).scalar_one()
        s.execute(text(
            "INSERT INTO public.model_route (capability, route_key, config_id, "
            "enabled, created_by, updated_by) "
            "VALUES ('CHAT', :rk, :c, true, :op, :op)"),
            {"rk": key, "c": cid, "op": OPERATOR})

    _run(_go)


def _mk_published_assistant(*, published: bool = True) -> dict:
    _seed_route("ROUTE_EMB")
    name = f"TESTEMB-A-{_suffix()}"
    cfg = _run(lambda: AssistantService().save_draft(
        name=name, capability_routes={"QA": "ROUTE_EMB"},
        knowledge_set_ids=[], tool_enabled={}, operator=OPERATOR))
    if published:
        _run(lambda: AssistantService().publish(
            int(cfg["config_id"]), operator=OPERATOR))
    return {"config_id": int(cfg["config_id"]), "name": name}


def _api_ctx(app_ref: str) -> AuthContext:
    return AuthContext(user_id=9, username="apikey:test", auth_kind="API_KEY",
                       api_key_id=1, app_ref=app_ref,
                       permission_codes=frozenset({"openapi:invoke", "agent:chat"}))


# ---- 1. API Key 生命周期 -------------------------------------------------------
def test_api_key_lifecycle() -> None:
    def _go():
        session = _sess()
        svc = ApiKeyService()
        app = f"TESTEMB-APP-{_suffix()}"
        created = svc.create_key(
            name=f"TESTEMB-K-{_suffix()}", scopes=["openapi:invoke", "agent:chat"],
            owner_app=app, operator=OPERATOR)
        assert created["api_key"].startswith("ywk_")
        assert created["key_prefix"] == created["api_key"][:12]
        assert created["api_key"] not in str(created["scopes"])

        ctx = svc.resolve(created["api_key"])
        assert ctx.auth_kind == "API_KEY" and ctx.app_ref == app
        assert "openapi:invoke" in ctx.permission_codes
        assert ctx.api_key_id == created["api_key_id"]

        listed = svc.list_keys()
        assert any(k["api_key_id"] == created["api_key_id"] for k in listed)

        with pytest.raises(ApiError) as dup:
            svc.create_key(name=created["name"], scopes=["openapi:invoke"],
                           owner_app=app, operator=OPERATOR)
        assert dup.value.code == "COMMON-0409"

        with pytest.raises(ApiError) as bad:
            svc.create_key(name=f"TESTEMB-K-{_suffix()}", scopes=["no:such"],
                           owner_app=app, operator=OPERATOR)
        assert bad.value.code == "COMMON-0422"

        with pytest.raises(ApiError) as no_owner:
            svc.create_key(name=f"TESTEMB-K-{_suffix()}",
                           scopes=["openapi:invoke"], operator=OPERATOR)
        assert no_owner.value.code == "COMMON-0422"

        # 过期：创建时拒绝过去时间；运行期过期 → AUTH-1002
        with pytest.raises(ApiError) as past:
            svc.create_key(name=f"TESTEMB-K-{_suffix()}",
                           scopes=["openapi:invoke"], owner_app=app,
                           expires_at=datetime.now(UTC) - timedelta(minutes=1),
                           operator=OPERATOR)
        assert past.value.code == "COMMON-0422"
        session.execute(update(SysApiKey).where(
            SysApiKey.api_key_id == created["api_key_id"]).values(
            expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        session.expire_all()
        with pytest.raises(ApiError) as expired:
            svc.resolve(created["api_key"])
        assert expired.value.code == "AUTH-1002"

        # 吊销（幂等）→ AUTH-1003
        revoked = svc.revoke_key(created["api_key_id"], operator=OPERATOR)
        assert revoked["revoked_at"] is not None
        svc.revoke_key(created["api_key_id"], operator=OPERATOR)
        session.expire_all()
        with pytest.raises(ApiError) as gone:
            svc.resolve(created["api_key"])
        assert gone.value.code == "AUTH-1003"

        with pytest.raises(ApiError) as missing:
            svc.get_key(99999999)
        assert missing.value.code == "COMMON-0404"

    _run(_go)


# ---- 2. 内嵌令牌：Origin/范围/TTL/撤销 ----------------------------------------
def test_embed_token_origin_and_revocation() -> None:
    def _go():
        session = _sess()
        svc = EmbedTokenService()
        alias = f"TESTEMB-A-{_suffix()}"
        issued = svc.issue(
            assistant_ref=alias, origins=["https://App.Example.com/"],
            ttl_s=600, operator=OPERATOR, issued_by_user_id=9)
        assert issued["token"].startswith("emb_")
        assert issued["origins"] == ["https://app.example.com"]
        assert issued["scopes"] == ["agent:chat"]
        assert issued["expires_at"] is not None

        # 审计只记标识，不落令牌
        leaked = session.execute(text(
            "SELECT count(*) FROM public.audit_log WHERE detail_json::text LIKE :t"
        ), {"t": f"%{issued['token']}%"}).scalar()
        assert int(leaked) == 0
        audited = session.execute(text(
            "SELECT count(*) FROM public.audit_log WHERE subject_id = :pid "
            "AND event_code = 'openapi_embed_token_issued'"
        ), {"pid": issued["public_id"]}).scalar()
        assert int(audited) == 1

        ctx = svc.resolve(issued["token"], "https://app.example.com")
        assert ctx.auth_kind == "EMBED" and ctx.assistant_ref == alias
        assert "agent:chat" in ctx.permission_codes

        with pytest.raises(ApiError) as wrong:
            svc.resolve(issued["token"], "https://evil.example.com")
        assert wrong.value.code == "AUTH-1403"
        with pytest.raises(ApiError) as no_origin:
            svc.resolve(issued["token"], None)
        assert no_origin.value.code == "AUTH-1403"

        with pytest.raises(ApiError) as bad_origin:
            svc.issue(assistant_ref=alias, origins=["ftp://x"], operator=OPERATOR)
        assert bad_origin.value.code == "COMMON-0422"
        with pytest.raises(ApiError) as no_origin2:
            svc.issue(assistant_ref=alias, origins=[], operator=OPERATOR)
        assert no_origin2.value.code == "COMMON-0422"
        with pytest.raises(ApiError) as bad_ttl:
            svc.issue(assistant_ref=alias, origins=["https://a.example.com"],
                      ttl_s=30, operator=OPERATOR)
        assert bad_ttl.value.code == "COMMON-0422"

        # 过期 → AUTH-1002
        session.execute(text(
            "UPDATE public.embed_token SET expires_at = :ts WHERE embed_token_id = :id"
        ), {"ts": datetime.now(UTC) - timedelta(seconds=1),
            "id": issued["embed_token_id"]})
        session.expire_all()
        with pytest.raises(ApiError) as expired:
            svc.resolve(issued["token"], "https://app.example.com")
        assert expired.value.code == "AUTH-1002"

        # 撤销 → AUTH-1003
        assert svc.revoke(issued["embed_token_id"], operator=OPERATOR)[
            "revoked_at"] is not None
        session.expire_all()
        with pytest.raises(ApiError) as revoked:
            svc.resolve(issued["token"], "https://app.example.com")
        assert revoked.value.code == "AUTH-1003"

        assert any(t["public_id"] == issued["public_id"]
                   for t in svc.list_tokens(assistant_ref=alias))

    _run(_go)


# ---- 3. OpenAI 兼容 chat：别名解析 / 配额 / 错误 -------------------------------
def test_chat_compat_alias_quota_and_errors() -> None:
    cfg = _mk_published_assistant()
    gateway = _FakeGateway()
    svc = OpenApiCompatService(gateway=gateway)
    app = f"TESTEMB-APP-{_suffix()}"
    ctx = _api_ctx(app)

    result = svc.chat(ctx, model=cfg["name"],
                      messages=[{"role": "user", "content": "hi"}],
                      temperature=0.2, max_tokens=32)
    assert result["object"] == "chat.completion"
    assert result["model"] == cfg["name"]
    assert result["choices"][0]["message"]["content"] == "hello"
    assert result["usage"]["total_tokens"] == 10
    call = gateway.calls[-1]
    assert call["route_key"] == "ROUTE_EMB"
    assert call["usage_ctx"]["app_ref"] == app
    assert call["usage_ctx"]["api_key_id"] == 1

    stream = "".join(svc.chat_stream(
        ctx, model=cfg["name"],
        messages=[{"role": "user", "content": "hi"}]))
    assert "chat.completion.chunk" in stream and "data: [DONE]" in stream
    assert "你" in stream

    with pytest.raises(ApiError) as unknown:
        svc.chat(ctx, model=f"TESTEMB-NOPE-{_suffix()}",
                 messages=[{"role": "user", "content": "hi"}])
    assert unknown.value.code == "MODEL-1003"

    draft = _mk_published_assistant(published=False)
    with pytest.raises(ApiError) as unpublished:
        svc.chat(ctx, model=draft["name"],
                 messages=[{"role": "user", "content": "hi"}])
    assert unpublished.value.code == "MODEL-1003"

    # 令牌绑定的 assistant_ref 与请求 model 不一致 → 403
    scoped = AuthContext(user_id=9, auth_kind="API_KEY", api_key_id=1,
                         app_ref=app, assistant_ref=cfg["name"],
                         permission_codes=frozenset({"openapi:invoke"}))
    with pytest.raises(ApiError) as denied:
        scoped_svc = OpenApiCompatService(gateway=gateway)
        scoped_svc.chat(scoped, model="other-assistant",
                        messages=[{"role": "user", "content": "hi"}])
    assert denied.value.code == "AUTH-1403"

    # 配额：日 token 超限 → MODEL-1403
    def _quota_setup():
        session = _sess()
        quota_app = f"TESTEMB-APP-{_suffix()}"
        ModelQuotaService().create_quota(
            session, subject_type="APP", subject_ref=quota_app,
            max_concurrency=2, daily_token_limit=10, qps_limit=None,
            alert_threshold_pct=80, operator=OPERATOR)
        session.execute(text(
            "INSERT INTO public.usage_log (config_id, capability, prompt_tokens, "
            "completion_tokens, latency_ms, estimated, created_at, created_by, app_ref) "
            "VALUES (NULL, 'CHAT', 50, 0, 1, false, :ts, :by, :app)"
        ), {"ts": datetime.now(UTC), "by": OPERATOR, "app": quota_app})
        return quota_app

    quota_app = _run(_quota_setup)
    with pytest.raises(ApiError) as quota:
        OpenApiCompatService(gateway=gateway).chat(
            _api_ctx(quota_app), model=cfg["name"],
            messages=[{"role": "user", "content": "hi"}])
    assert quota.value.code == "MODEL-1403"


# ---- 4. 用量归属（user_id / app_ref / api_key_id） -----------------------------
def test_usage_log_attribution() -> None:
    app = f"TESTEMB-APP-{_suffix()}"
    gateway = ModelGateway()
    gateway._record_usage(
        ResolvedRoute(base_url="https://x.example.com", model_name="m"),
        CAPABILITY_CHAT, 5, 2, time.monotonic(), False,
        usage_ctx={"user_id": 9, "app_ref": app, "api_key_id": 4321})

    def _go():
        row = _sess().execute(text(
            "SELECT user_id, app_ref, api_key_id FROM public.usage_log "
            "WHERE app_ref = :app ORDER BY log_id DESC LIMIT 1"
        ), {"app": app}).first()
        assert row is not None
        assert int(row[0]) == 9 and row[1] == app and int(row[2]) == 4321

    _run(_go)


# ---- 4b. 按 API Key 聚合调用统计 ----------------------------------------------
def test_api_key_usage_summary() -> None:
    def _go():
        session = _sess()
        svc = ApiKeyService()
        app = f"TESTEMB-APP-{_suffix()}"
        created = svc.create_key(
            name=f"TESTEMB-U-{_suffix()}", scopes=["openapi:invoke"],
            owner_app=app, operator=OPERATOR)
        kid = created["api_key_id"]
        now = datetime.now(UTC)
        session.execute(text(
            "INSERT INTO public.usage_log (capability, prompt_tokens, "
            "completion_tokens, latency_ms, estimated, api_key_id, created_at, "
            "created_by) VALUES ('CHAT', 10, 5, 120, false, :k, :t, 'pytest'), "
            "('EMBEDDING', 3, 0, 30, false, :k, :t, 'pytest')"
        ), {"k": kid, "t": now})
        session.flush()
        data = svc.usage(kid, days=7)
        assert data["calls"] == 2
        assert data["prompt_tokens"] == 13 and data["completion_tokens"] == 5
        assert data["total_tokens"] == 18
        assert data["avg_latency_ms"] == 75
        assert sum(d["calls"] for d in data["by_day"]) == 2
        assert {c["capability"] for c in data["by_capability"]} == {
            "CHAT", "EMBEDDING"}
        assert svc.usage(kid, days=999)["days"] == 90
        # 造数清理：先删统计行，再删密钥（保留审计）
        session.execute(text(
            "DELETE FROM public.usage_log WHERE api_key_id = :k"), {"k": kid})
        session.execute(text(
            "DELETE FROM public.sys_api_key WHERE api_key_id = :k"), {"k": kid})

    _run(_go)


# ---- 5. REST 全链路 ------------------------------------------------------------
def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 9, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm)


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(openapi_router, prefix="/api/v1")
    app.include_router(conversation_api.router, prefix="/api/v1")
    app.include_router(public_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"openapi:manage", "openapi:invoke",
                                        "agent:chat"}),
        )

    set_authorization_resolver(_resolver)
    set_api_key_resolver(ApiKeyService().resolve)
    set_embed_token_resolver(EmbedTokenService().resolve)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_openapi_rest_end_to_end(monkeypatch) -> None:
    cfg = _mk_published_assistant()
    fake = _FakeGateway()
    monkeypatch.setattr(openapi_compat, "_compat",
                        OpenApiCompatService(gateway=fake))
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_token()}"}
        created = api.post("/api/v1/api-keys", headers=hdr, json={
            "name": f"TESTEMB-K-{_suffix()}", "scopes": ["openapi:invoke"],
            "owner_app": f"TESTEMB-APP-{_suffix()}"})
        assert created.status_code == 200, created.text
        data = created.json()["data"]
        plaintext = data["api_key"]
        key_id = data["api_key_id"]
        assert plaintext.startswith("ywk_")

        # 正常调用
        ok = api.post("/v1/chat/completions", headers={
            "Authorization": f"Bearer {plaintext}"},
            json={"model": cfg["name"],
                  "messages": [{"role": "user", "content": "hi"}]})
        assert ok.status_code == 200, ok.text
        assert ok.json()["choices"][0]["message"]["content"] == "hello"

        # X-Api-Key 通道
        ok2 = api.post("/v1/chat/completions", headers={"X-Api-Key": plaintext},
                       json={"model": cfg["name"],
                             "messages": [{"role": "user", "content": "hi"}]})
        assert ok2.status_code == 200, ok2.text

        # 流式
        stream = api.post("/v1/chat/completions", headers={
            "Authorization": f"Bearer {plaintext}"},
            json={"model": cfg["name"], "stream": True,
                  "messages": [{"role": "user", "content": "hi"}]})
        assert stream.status_code == 200
        assert "data: [DONE]" in stream.text
        assert "chat.completion.chunk" in stream.text

        # 参数校验 / 未知别名 / 无密钥
        bad = api.post("/v1/chat/completions",
                       headers={"Authorization": f"Bearer {plaintext}"},
                       json={"model": cfg["name"], "messages": []})
        assert bad.status_code == 400 and bad.json()["error"]["code"] == "COMMON-0422"
        unknown = api.post("/v1/chat/completions",
                           headers={"Authorization": f"Bearer {plaintext}"},
                           json={"model": "nope", "messages": [
                               {"role": "user", "content": "hi"}]})
        assert unknown.status_code == 503
        no_key = api.post("/v1/chat/completions",
                          json={"model": cfg["name"], "messages": [
                              {"role": "user", "content": "hi"}]})
        assert no_key.status_code == 401

        # 吊销后 401
        revoked = api.delete(f"/api/v1/api-keys/{key_id}", headers=hdr)
        assert revoked.status_code == 200, revoked.text
        after = api.post("/v1/chat/completions", headers={
            "Authorization": f"Bearer {plaintext}"},
            json={"model": cfg["name"],
                  "messages": [{"role": "user", "content": "hi"}]})
        assert after.status_code == 401
        assert after.json()["error"]["type"] == "invalid_api_key"

        # 内嵌令牌：签发 → Origin 校验 → 撤销
        issued = api.post("/api/v1/embed/tokens", headers=hdr, json={
            "assistant_ref": cfg["name"], "origins": ["https://app.example.com"],
            "ttl_s": 600})
        assert issued.status_code == 200, issued.text
        token = issued.json()["data"]["token"]
        token_id = issued.json()["data"]["embed_token_id"]
        with_origin = api.get("/api/v1/conversations", headers={
            "Authorization": f"Bearer {token}", "Origin": "https://app.example.com"})
        assert with_origin.status_code == 200, with_origin.text
        wrong_origin = api.get("/api/v1/conversations", headers={
            "Authorization": f"Bearer {token}", "Origin": "https://evil.example.com"})
        assert wrong_origin.status_code == 403
        no_origin = api.get("/api/v1/conversations", headers={
            "Authorization": f"Bearer {token}"})
        assert no_origin.status_code == 403

        assert "agent:chat" not in token

        assert api.delete(f"/api/v1/embed/tokens/{token_id}",
                          headers=hdr).status_code == 200
        revoked_token = api.get("/api/v1/conversations", headers={
            "Authorization": f"Bearer {token}", "Origin": "https://app.example.com"})
        assert revoked_token.status_code == 401

        # 未发布智能体不允许换取令牌
        draft = _mk_published_assistant(published=False)
        refused = api.post("/api/v1/embed/tokens", headers=hdr, json={
            "assistant_ref": draft["name"], "origins": ["https://app.example.com"]})
        assert refused.status_code == 422
    finally:
        set_authorization_resolver(None)
        set_api_key_resolver(None)
        set_embed_token_resolver(None)
        perm_cache.clear()


# ---- 6. 迁移结构 ---------------------------------------------------------------
def test_openapi_migration(kingbase_engine) -> None:
    insp = inspect(kingbase_engine)
    assert {"api_key_id", "public_id", "name", "key_prefix", "key_hash",
            "owner_user_id", "owner_app", "scopes_json", "assistant_ref",
            "expires_at", "revoked_at", "last_used_at", "perm_version",
            "revision"} <= {c["name"] for c in insp.get_columns("sys_api_key")}
    assert {"embed_token_id", "public_id", "token_hash", "assistant_ref",
            "origins_json", "scopes_json", "expires_at", "revoked_at",
            "last_used_at"} <= {c["name"] for c in insp.get_columns("embed_token")}
