"""上游接入源（/api/v1/alert-sources）接口测试（M4-56，金仓实库）。

覆盖：列表、新建（Token 明文只返回一次、列表只回掩码）、重复编码 409、
非法类型 422、CAS 更新冲突 409、Token 轮换、被事件引用时删除护栏、
未被引用可删除、权限码（ingest:read / ingest:manage）。
所有数据以 `TESTINALS` 前缀创建，测试基座按 `TESTIN%` 清理。
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

import jwt
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import ORJSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import delete

from backend.core.api.v1.alert_sources import router as sources_router
from backend.core.modules.alert.models import AlertEpisode
from backend.shared.common.errors import ApiError
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m1in"
READ = {"ingest:read"}
MANAGE = {"ingest:read", "ingest:manage"}


def _code() -> str:
    return f"TESTINALS{uuid.uuid4().hex[:8].upper()}"


def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


@pytest.fixture()
def client():
    holder = {"codes": set(MANAGE)}

    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(holder["codes"]),
        )

    app = FastAPI()
    app.include_router(sources_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request: Request, exc: ApiError) -> ORJSONResponse:
        return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    c = TestClient(app, raise_server_exceptions=True)
    c.holder = holder  # type: ignore[attr-defined]
    try:
        yield c
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def _auth() -> dict:
    return {"Authorization": f"Bearer {_token()}"}


def _create(client: TestClient, code: str | None = None) -> dict:
    r = client.post(
        "/api/v1/alert-sources",
        json={"code": code or _code(), "name": "TESTINALS 接入源", "source_type": "WEBHOOK",
              "rate_limit_per_min": 600},
        headers=_auth(),
    )
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_create_list_mask_and_detail(client):
    created = _create(client)
    assert created["token"].startswith("als_")
    assert created["status"] == "ACTIVE"
    assert created["source_type"] == "WEBHOOK"
    assert created["ingest_path"] == "/api/v1/ingest/alerts"
    assert "token" not in created["token_masked"]
    assert created["token_masked"].endswith(created["token"][-4:])

    rows = client.get("/api/v1/alert-sources", headers=_auth()).json()["data"]
    row = next(r for r in rows if r["source_id"] == created["source_id"])
    assert row["code"] == created["code"]
    assert "token" not in row                      # 列表绝不回明文
    assert row["received_24h"] == 0
    assert row["open_episodes"] == 0

    detail = client.get(
        f"/api/v1/alert-sources/{created['source_id']}", headers=_auth()
    ).json()["data"]
    assert detail["code"] == created["code"]


def test_duplicate_code_and_invalid_type(client):
    code = _code()
    _create(client, code)
    dup = client.post(
        "/api/v1/alert-sources",
        json={"code": code, "name": "重复", "source_type": "WEBHOOK"},
        headers=_auth(),
    )
    assert dup.status_code == 409

    bad = client.post(
        "/api/v1/alert-sources",
        json={"code": _code(), "name": "类型错误", "source_type": "FTP"},
        headers=_auth(),
    )
    assert bad.status_code == 422

    missing = client.get("/api/v1/alert-sources/99999999", headers=_auth())
    assert missing.status_code == 404


def test_cas_update_and_rotate_token(client):
    created = _create(client)
    sid, rev = created["source_id"], created["revision"]

    bad = client.patch(
        f"/api/v1/alert-sources/{sid}",
        json={"name": "改名", "expected_revision": rev + 5},
        headers=_auth(),
    )
    assert bad.status_code == 409

    ok = client.patch(
        f"/api/v1/alert-sources/{sid}",
        json={"name": "TESTINALS 改名", "status": "DISABLED", "expected_revision": rev},
        headers=_auth(),
    )
    assert ok.status_code == 200, ok.text
    updated = ok.json()["data"]
    assert updated["name"] == "TESTINALS 改名"
    assert updated["status"] == "DISABLED"
    assert updated["revision"] == rev + 1

    rot = client.post(f"/api/v1/alert-sources/{sid}/rotate-token", headers=_auth())
    assert rot.status_code == 200, rot.text
    rotated = rot.json()["data"]
    assert rotated["token"].startswith("als_")
    assert rotated["token"] != created["token"]
    assert rotated["revision"] == updated["revision"] + 1


def test_delete_guard_when_referenced(client, sessionmaker_):
    created = _create(client)
    sid = created["source_id"]

    s = sessionmaker_()
    try:
        s.add(AlertEpisode(
            public_id=("TESTIN" + uuid.uuid4().hex[:20]).upper()[:26],
            source_id=sid,
            fingerprint=uuid.uuid4().hex,
            alert_type="TESTINALS",
            status="OPEN",
            first_triggered_at=datetime.now(timezone.utc),
            last_triggered_at=datetime.now(timezone.utc),
            created_by=OPERATOR,
            updated_by=OPERATOR,
        ))
        s.commit()
    finally:
        s.close()

    blocked = client.delete(f"/api/v1/alert-sources/{sid}", headers=_auth())
    assert blocked.status_code == 409

    s = sessionmaker_()
    try:
        s.execute(delete(AlertEpisode).where(AlertEpisode.source_id == sid))
        s.commit()
    finally:
        s.close()

    gone = client.delete(f"/api/v1/alert-sources/{sid}", headers=_auth())
    assert gone.status_code == 204
    assert client.get(f"/api/v1/alert-sources/{sid}", headers=_auth()).status_code == 404


def test_permission_split(client):
    client.holder["codes"] = set(READ)
    perm_cache.clear()
    assert client.get("/api/v1/alert-sources", headers=_auth()).status_code == 200
    denied = client.post(
        "/api/v1/alert-sources",
        json={"code": _code(), "name": "无写权限", "source_type": "WEBHOOK"},
        headers=_auth(),
    )
    assert denied.status_code == 403
