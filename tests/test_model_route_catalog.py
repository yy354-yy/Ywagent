"""模型路由可读性与回退校验（连真金仓；前缀 TESTMDL / pytest-m4mdl）。

覆盖：`GET /model-routes` 返回供应方/模型名（前端不再出现空列）、
`GET /model-configs` 只读清单、回退配置校验（不得等于主模型/能力需一致）、
以及 PATCH 返回体同样带可读字段。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.model import router as model_router
from backend.core.modules.model.service import ModelQuotaService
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


def _mk_provider(session, name: str) -> int:
    return int(session.execute(text(
        "INSERT INTO model_provider (name, base_url, enabled, created_by, updated_by) "
        "VALUES (:n, 'https://m.example.com', true, :by, :by) RETURNING provider_id"
    ), {"n": name, "by": OPERATOR}).scalar_one())


def _mk_config(session, provider_id: int, model_name: str,
               capability: str = "CHAT") -> int:
    return int(session.execute(text(
        "INSERT INTO model_config (provider_id, model_name, capability, enabled, "
        "created_by, updated_by) VALUES (:p, :m, :c, true, :by, :by) "
        "RETURNING config_id"
    ), {"p": provider_id, "m": model_name, "c": capability,
        "by": OPERATOR}).scalar_one())


def _mk_route(session, config_id: int, route_key: str,
              capability: str = "CHAT", priority: int = 10) -> int:
    return int(session.execute(text(
        "INSERT INTO model_route (capability, route_key, config_id, priority, "
        "enabled, created_by, updated_by) "
        "VALUES (:c, :k, :cfg, :pr, true, :by, :by) RETURNING route_id"
    ), {"c": capability, "k": route_key, "cfg": config_id, "pr": priority,
        "by": OPERATOR}).scalar_one())


def test_route_view_and_config_catalog() -> None:
    def _go():
        session = _sess()
        suffix = uuid.uuid4().hex[:8]
        provider_name = f"TESTMDL-P-{suffix}"
        provider_id = _mk_provider(session, provider_name)
        primary = _mk_config(session, provider_id, f"TESTMDL-model-a-{suffix}")
        backup = _mk_config(session, provider_id, f"TESTMDL-model-b-{suffix}")
        embedding = _mk_config(session, provider_id, f"TESTMDL-embed-{suffix}",
                               capability="EMBEDDING")
        route_id = _mk_route(session, primary, f"TESTMDL-route-{suffix}")

        svc = ModelQuotaService()
        routes = [r for r in svc.list_routes(session, capability="CHAT")
                  if r["route_id"] == route_id]
        assert len(routes) == 1
        assert routes[0]["provider"] == provider_name
        assert routes[0]["model_name"] == f"TESTMDL-model-a-{suffix}"

        catalog = svc.list_configs(session)
        by_id = {c["config_id"]: c for c in catalog}
        assert by_id[primary]["provider"] == provider_name
        assert by_id[backup]["capability"] == "CHAT"
        assert by_id[embedding]["capability"] == "EMBEDDING"
        assert "api_key" not in by_id[primary]

        updated = svc.update_route(
            session, route_id,
            patch={"fallback_config_id": backup, "priority": 30},
            operator=OPERATOR)
        assert updated["fallback_config_id"] == backup
        assert updated["model_name"] == f"TESTMDL-model-a-{suffix}"
        assert updated["provider"] == provider_name
        assert updated["priority"] == 30

        with pytest.raises(ApiError) as same:
            svc.update_route(session, route_id,
                             patch={"fallback_config_id": primary}, operator=OPERATOR)
        assert same.value.code == "COMMON-0422"
        assert same.value.details["reason"] == "must_differ_from_primary"

        with pytest.raises(ApiError) as mismatch:
            svc.update_route(session, route_id,
                             patch={"fallback_config_id": embedding},
                             operator=OPERATOR)
        assert mismatch.value.code == "COMMON-0422"
        assert mismatch.value.details["reason"] == "capability_mismatch"

        with pytest.raises(ApiError) as missing:
            svc.update_route(session, route_id,
                             patch={"fallback_config_id": 99999999},
                             operator=OPERATOR)
        assert missing.value.code == "COMMON-0404"

    _run(_go)


def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def test_model_configs_api(sessionmaker_) -> None:
    def _go():
        session = _sess()
        suffix = uuid.uuid4().hex[:8]
        provider_id = _mk_provider(session, f"TESTMDL-P-{suffix}")
        config_id = _mk_config(session, provider_id, f"TESTMDL-model-{suffix}")
        return config_id

    seeded = _run(_go)

    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"model:read"}),
        )

    app = FastAPI()
    app.include_router(model_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        client = TestClient(app, raise_server_exceptions=True)
        hdr = {"Authorization": f"Bearer {_token()}"}
        resp = client.get("/api/v1/model-configs", headers=hdr)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["data"]
        assert isinstance(rows, list)
        target = [r for r in rows if r["config_id"] == seeded]
        assert len(target) == 1
        first = target[0]
        assert {"config_id", "capability", "model_name", "provider"} <= set(first)
        assert "api_key_cipher" not in first

        def _deny(claims):  # noqa: ANN001, ANN202
            return perm_cache.PermSnapshot(
                user_id=int(claims.get("user_id", 0)),
                perm_version=int(claims.get("perm_version", 0)),
                permission_codes=frozenset(),
            )

        set_authorization_resolver(_deny)
        perm_cache.clear()
        forbidden = client.get("/api/v1/model-configs", headers=hdr)
        assert forbidden.status_code == 403
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
