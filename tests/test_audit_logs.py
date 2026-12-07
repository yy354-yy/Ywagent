"""操作审计查询（GET /api/v1/audit-logs）集成测试（金仓实库；前缀 TESTAUD）。

覆盖：条件过滤（事件码/对象/结果）、时间窗、分页与稳定倒序、事件码清单、
参数校验（非法时间/区间反转/结果枚举）与越权 403。
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import ORJSONResponse
from fastapi.testclient import TestClient

from backend.core.api.v1.audit_logs import router as audit_router
from backend.core.modules.audit.service import record
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-audit"
EVENT = "TESTAUD_EVENT"


def _run(fn):
    @transactional()
    def _inner():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _inner()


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
def client(sessionmaker_):
    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"audit:read"}),
        )

    app = FastAPI()
    app.include_router(audit_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request: Request, exc: ApiError) -> ORJSONResponse:
        return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        yield TestClient(app, raise_server_exceptions=True)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def _seed(object_id: str, *, result: str = "SUCCESS", created_at=None) -> None:
    def _inner(session):
        entry = record(
            session, event_code=EVENT, subject_type="USER", subject_id=OPERATOR,
            object_type="test_object", object_id=object_id, result=result,
            detail={"echo": object_id}, created_by=OPERATOR,
        )
        if created_at is not None:
            entry.created_at = created_at
        session.flush()

    _run(_inner)


def _auth() -> dict:
    return {"Authorization": f"Bearer {_token()}"}


def test_filter_and_order(client, sessionmaker_):
    suffix = uuid.uuid4().hex[:8]
    old_id, new_id = f"TESTAUD-{suffix}-old", f"TESTAUD-{suffix}-new"
    _seed(old_id, created_at=datetime.now(UTC) - timedelta(days=1))
    _seed(new_id)
    _seed(f"TESTAUD-{suffix}-denied", result="DENIED")

    resp = client.get(f"/api/v1/audit-logs?object_id={new_id}", headers=_auth())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1
    row = body["data"][0]
    assert row["event_code"] == EVENT
    assert row["object_id"] == new_id
    assert row["detail_json"] == {"echo": new_id}
    assert row["result"] == "SUCCESS"

    both = client.get(
        "/api/v1/audit-logs", headers=_auth(),
        params={"object_type": "test_object", "created_by": OPERATOR,
                "from": (datetime.now(UTC) - timedelta(minutes=5)).isoformat()})
    assert both.status_code == 200
    assert both.json()["total"] == 2  # 只含今天两条（昨天那条被时间窗过滤）

    denied = client.get(
        f"/api/v1/audit-logs?object_id=TESTAUD-{suffix}-denied&result=DENIED",
        headers=_auth())
    assert denied.json()["total"] == 1

    listed = client.get(
        f"/api/v1/audit-logs?object_type=test_object&created_by={OPERATOR}"
        f"&page_size=2&page=1", headers=_auth())
    assert listed.status_code == 200
    data = listed.json()["data"]
    assert len(data) == 2
    assert data[0]["object_id"].endswith("denied")  # created_at 倒序，最新在前


def test_event_codes(client, sessionmaker_):
    _seed(f"TESTAUD-{uuid.uuid4().hex[:8]}")
    resp = client.get("/api/v1/audit-logs/event-codes?limit=500", headers=_auth())
    assert resp.status_code == 200
    assert EVENT in resp.json()["data"]


def test_object_type_filter_is_case_insensitive(client, sessionmaker_):
    suffix = uuid.uuid4().hex[:8]
    target = f"TESTAUD-{suffix}-upper"
    _seed(target)

    resp = client.get(
        "/api/v1/audit-logs", headers=_auth(),
        params={"object_type": "TEST_OBJECT", "created_by": OPERATOR},
    )
    assert resp.status_code == 200
    assert any(r["object_id"] == target for r in resp.json()["data"])


def test_validation_and_forbidden(client):
    bad = client.get("/api/v1/audit-logs?from=not-a-date", headers=_auth())
    assert bad.status_code == 422
    assert bad.json()["code"] == "COMMON-0422"

    rev = client.get(
        "/api/v1/audit-logs?from=2026-12-03T00:00:00Z&to=2026-12-01T00:00:00Z",
        headers=_auth())
    assert rev.status_code == 422

    enum = client.get("/api/v1/audit-logs?result=MAYBE", headers=_auth())
    assert enum.status_code == 422

    def _deny(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(),
        )

    set_authorization_resolver(_deny)
    perm_cache.clear()
    forbidden = client.get("/api/v1/audit-logs", headers=_auth())
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "AUTH-1403"
