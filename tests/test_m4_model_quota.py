"""M4-04 用量配额与高级路由（连真金仓；前缀 TESTMDL / pytest-m4mdl）。

覆盖：配额 CRUD/唯一/CAS、日 token 超限（MODEL-1403）、告警阈值、用量汇总、
Redis 降级放行、主路由熔断时回退到 fallback 配置、路由更新、REST 与迁移结构。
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
from sqlalchemy import inspect, text

from backend.core.api.v1.model import router as model_router
from backend.core.modules.model.service import ModelQuotaService, reset_redis
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m4mdl"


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


def _mk_provider(session, *, base_url: str = "https://a.example.com") -> int:
    return int(session.execute(text(
        "INSERT INTO model_provider (name, base_url, enabled, created_by, updated_by) "
        "VALUES (:n, :u, true, :by, :by) RETURNING provider_id"
    ), {"n": f"TESTMDL-P-{uuid.uuid4().hex[:10]}", "u": base_url,
        "by": OPERATOR}).scalar_one())


def _mk_config(session, provider_id: int, model_name: str,
               capability: str = "CHAT") -> int:
    return int(session.execute(text(
        "INSERT INTO model_config (provider_id, model_name, capability, enabled, "
        "created_by, updated_by) VALUES (:p, :m, :c, true, :by, :by) "
        "RETURNING config_id"
    ), {"p": provider_id, "m": model_name, "c": capability,
        "by": OPERATOR}).scalar_one())


def _mk_route(session, config_id: int, route_key: str, *,
              fallback_config_id: int | None = None,
              priority: int = 10) -> int:
    return int(session.execute(text(
        "INSERT INTO model_route (capability, route_key, config_id, priority, "
        "enabled, fallback_config_id, created_by, updated_by) "
        "VALUES ('CHAT', :k, :c, :pr, true, :fb, :by, :by) RETURNING route_id"
    ), {"k": route_key, "c": config_id, "pr": priority,
        "fb": fallback_config_id, "by": OPERATOR}).scalar_one())


def _usage(session, *, user_id: int | None = None, app_ref: str | None = None,
           prompt: int = 10, completion: int = 5,
           at: datetime | None = None) -> None:
    session.execute(text(
        "INSERT INTO usage_log (config_id, capability, prompt_tokens, "
        "completion_tokens, latency_ms, estimated, created_at, created_by, "
        "user_id, app_ref) VALUES (NULL, 'CHAT', :p, :c, 12, false, "
        ":ts, 'pytest-m4mdl', :u, :a)"
    ), {"p": prompt, "c": completion, "ts": at or datetime.now(UTC),
        "u": user_id, "a": app_ref})


# ---- 1. 配额 CRUD / 唯一 / CAS -------------------------------------------------
def test_quota_crud_and_validation() -> None:
    def _go():
        session = _sess()
        svc = ModelQuotaService()
        ref = f"TESTMDL-U-{uuid.uuid4().hex[:8]}"
        row = svc.create_quota(
            session, subject_type="USER", subject_ref=ref,
            max_concurrency=3, daily_token_limit=1000, qps_limit=5,
            alert_threshold_pct=85, operator=OPERATOR)
        assert row["subject_type"] == "USER" and row["revision"] == 1
        with pytest.raises(ApiError) as exc:
            svc.create_quota(session, subject_type="USER", subject_ref=ref,
                             operator=OPERATOR)
        assert exc.value.code == "COMMON-0409"
        with pytest.raises(ApiError) as exc:
            svc.create_quota(session, subject_type="TEAM", subject_ref=ref,
                             operator=OPERATOR)
        assert exc.value.code == "COMMON-0422"
        updated = svc.update_quota(
            session, row["quota_id"], expected_revision=1,
            patch={"daily_token_limit": 2000, "alert_threshold_pct": 90},
            operator=OPERATOR)
        assert updated["daily_token_limit"] == 2000 and updated["revision"] == 2
        with pytest.raises(ApiError) as exc:
            svc.update_quota(session, row["quota_id"], expected_revision=1,
                             patch={"enabled": False}, operator=OPERATOR)
        assert exc.value.code == "COMMON-1409"
        assert any(q["quota_id"] == row["quota_id"]
                   for q in svc.list_quotas(session))
        assert svc.get_by_subject(session, "USER", ref) is not None

    _run(_go)


# ---- 2. 日 token 超限 / 告警 / 用量汇总 ---------------------------------------
def test_daily_limit_alert_and_usage() -> None:
    def _go():
        session = _sess()
        svc = ModelQuotaService()
        user_id = int(uuid.uuid4().int % 100000) + 10000
        svc.create_quota(
            session, subject_type="USER", subject_ref=str(user_id),
            max_concurrency=2, daily_token_limit=100, qps_limit=None,
            alert_threshold_pct=80, operator=OPERATOR)
        now = datetime.now(UTC)
        _usage(session, user_id=user_id, prompt=40, completion=20,
               at=now - timedelta(hours=1))
        _usage(session, user_id=user_id, prompt=10, completion=10, at=now)

        assert svc.daily_tokens(session, "USER", str(user_id)) == 80
        ok = svc.check(session, subject_type="USER", subject_ref=str(user_id),
                       estimated_tokens=10)
        assert ok["allowed"] and ok["alert"] is True
        with pytest.raises(ApiError) as exc:
            svc.check(session, subject_type="USER", subject_ref=str(user_id),
                      estimated_tokens=30)
        assert exc.value.code == "MODEL-1403"

        summary = svc.usage_summary(
            session, subject_type="USER", subject_ref=str(user_id),
            start=now - timedelta(days=1), end=now + timedelta(minutes=1))
        assert summary["calls"] == 2 and summary["total_tokens"] == 80
        assert summary["prompt_tokens"] == 50
        assert len(summary["by_day"]) == 1

        # APP 按 app_ref 计量；无配额时放行
        app = f"TESTMDL-APP-{uuid.uuid4().hex[:8]}"
        _usage(session, app_ref=app, prompt=3, completion=2)
        assert svc.daily_tokens(session, "APP", app) == 5
        assert svc.check(session, subject_type="APP", subject_ref=app)[
            "allowed"] is True

    _run(_go)


# ---- 3. Redis 降级 / 并发限额 --------------------------------------------------
def test_redis_degrade_and_concurrency() -> None:
    reset_redis()

    def _go():
        session = _sess()
        svc = ModelQuotaService()
        ref = f"TESTMDL-Q-{uuid.uuid4().hex[:8]}"
        svc.create_quota(session, subject_type="USER", subject_ref=ref,
                         max_concurrency=1, daily_token_limit=None,
                         qps_limit=1, operator=OPERATOR)
        first = svc.check(session, subject_type="USER", subject_ref=ref)
        if first["degraded"]:
            second = svc.check(session, subject_type="USER", subject_ref=ref)
            assert second["degraded"] is True
        else:
            with pytest.raises(ApiError) as exc:
                svc.check(session, subject_type="USER", subject_ref=ref)
            assert exc.value.code == "MODEL-1403"

        got = svc.acquire_concurrency(session, subject_type="USER",
                                      subject_ref=ref)
        assert got["acquired"] is True
        if not got["degraded"]:
            with pytest.raises(ApiError) as exc:
                svc.acquire_concurrency(session, subject_type="USER",
                                        subject_ref=ref)
            assert exc.value.code == "MODEL-1403"
            svc.release_concurrency("USER", ref)
        got2 = svc.acquire_concurrency(session, subject_type="USER",
                                       subject_ref=ref)
        assert got2["acquired"] is True
        svc.release_concurrency("USER", ref)

    _run(_go)
    reset_redis()


# ---- 4. 高级路由：熔断回退 -----------------------------------------------------
def test_route_fallback_on_breaker() -> None:
    def _setup():
        session = _sess()
        p1 = _mk_provider(session, base_url="https://primary.example.com")
        p2 = _mk_provider(session, base_url="https://fallback.example.com")
        c1 = _mk_config(session, p1, f"TESTMDL-primary-{uuid.uuid4().hex[:6]}")
        c2 = _mk_config(session, p2, f"TESTMDL-fallback-{uuid.uuid4().hex[:6]}")
        key = f"TESTMDL-{uuid.uuid4().hex[:8]}"
        route_id = _mk_route(session, c1, key, fallback_config_id=c2)
        row = ModelQuotaService().update_route(
            session, route_id, patch={"quota_ref": "TESTMDL-quota"},
            operator=OPERATOR)
        return c1, c2, key, route_id, row

    c1, c2, key, route_id, row = _run(_setup)
    assert row["fallback_config_id"] == c2 and row["quota_ref"] == "TESTMDL-quota"

    from backend.core.engines.model_gateway.engine import CAPABILITY_CHAT, ModelGateway

    gateway = ModelGateway()
    normal = gateway.resolve(CAPABILITY_CHAT, key)
    assert normal.config_id == c1 and normal.fallback_config_id == c2
    assert normal.quota_ref == "TESTMDL-quota"

    gateway._breaker(c1).opened_until = time.monotonic() + 60
    fallback = gateway.resolve(CAPABILITY_CHAT, key)
    assert fallback.config_id == c2
    assert fallback.base_url == "https://fallback.example.com"

    rows = _run(lambda: ModelQuotaService().list_routes(_sess(), capability="CHAT"))
    assert any(r["route_id"] == route_id for r in rows)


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
    app.include_router(model_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"model:read", "model:manage"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_model_quota_rest() -> None:
    api = _api_client()
    ref = f"TESTMDL-R-{uuid.uuid4().hex[:8]}"
    try:
        hdr = {"Authorization": f"Bearer {_token()}"}
        created = api.post("/api/v1/model-quotas", headers=hdr, json={
            "subject_type": "USER", "subject_ref": ref,
            "max_concurrency": 2, "daily_token_limit": 50,
            "alert_threshold_pct": 80})
        assert created.status_code == 200, created.text
        q = created.json()["data"]
        qid = q["quota_id"]

        listed = api.get("/api/v1/model-quotas", headers=hdr)
        assert listed.status_code == 200
        assert any(r["quota_id"] == qid for r in listed.json()["data"])

        patched = api.patch(f"/api/v1/model-quotas/{qid}", headers=hdr,
                            json={"daily_token_limit": 60, "expected_revision": 1})
        assert patched.status_code == 200, patched.text
        assert patched.json()["data"]["revision"] == 2

        conflict = api.patch(f"/api/v1/model-quotas/{qid}", headers=hdr,
                             json={"enabled": False, "expected_revision": 1})
        assert conflict.status_code == 409

        checked = api.post("/api/v1/model-quotas/check", headers=hdr, json={
            "subject_type": "USER", "subject_ref": ref, "estimated_tokens": 1})
        assert checked.status_code == 200, checked.text
        assert checked.json()["data"]["allowed"] is True

        now = datetime.now(UTC)
        usage = api.get(
            "/api/v1/model-usage", headers=hdr,
            params={"subject_type": "USER", "subject_ref": ref,
                    "start": (now - timedelta(days=1)).isoformat(),
                    "end": (now + timedelta(minutes=1)).isoformat()})
        assert usage.status_code == 200, usage.text
        assert usage.json()["data"]["calls"] == 0

        routes = api.get("/api/v1/model-routes", headers=hdr)
        assert routes.status_code == 200

        unauth = api.get("/api/v1/model-quotas")
        assert unauth.status_code in (401, 403)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 6. 迁移结构 ---------------------------------------------------------------
def test_model_quota_migration(kingbase_engine) -> None:
    insp = inspect(kingbase_engine)
    assert {"quota_id", "public_id", "subject_type", "subject_ref",
            "max_concurrency", "daily_token_limit", "qps_limit",
            "alert_threshold_pct", "enabled", "revision"} <= {
        c["name"] for c in insp.get_columns("model_quota")}
    route_cols = {c["name"] for c in insp.get_columns("model_route")}
    assert {"fallback_config_id", "quota_ref"} <= route_cols
    usage_cols = {c["name"] for c in insp.get_columns("usage_log")}
    assert {"user_id", "app_ref", "api_key_id"} <= usage_cols
