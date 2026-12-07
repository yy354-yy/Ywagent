"""菜单与导航（/api/v1/menus）集成测试（金仓实库）。

覆盖：注册项自动补齐、按权限码过滤可见导航、显隐切换、所需权限码校验与
修订号 CAS；测试结束恢复被修改的菜单行。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import ORJSONResponse
from fastapi.testclient import TestClient

from backend.core.api.v1.menus import router as menus_router
from backend.shared.common.errors import ApiError
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-menu"
ALL = {"identity:manage", "agent:chat", "audit:read"}


def _token(codes: set[str]) -> str:  # noqa: ARG001
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _auth() -> dict:
    return {"Authorization": f"Bearer {_token(ALL)}"}


@pytest.fixture()
def client():
    holder = {"codes": set(ALL)}

    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(holder["codes"]),
        )

    app = FastAPI()
    app.include_router(menus_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request: Request, exc: ApiError) -> ORJSONResponse:
        return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    client = TestClient(app, raise_server_exceptions=True)
    client.holder = holder  # type: ignore[attr-defined]
    try:
        yield client
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def test_nav_filters_by_permission(client):
    all_rows = client.get("/api/v1/menus", headers=_auth()).json()["data"]
    assert len(all_rows) >= 19
    codes = {r["code"] for r in all_rows}
    assert {"system-admin-users", "datasources", "conversations"} <= codes

    nav = client.get("/api/v1/menus/nav", headers=_auth()).json()["data"]
    nav_codes = {r["code"] for r in nav}
    assert "system-admin-users" in nav_codes  # 有 identity:manage
    assert "datasources" not in nav_codes      # 缺 datasource:read

    client.holder["codes"] = {"audit:read"}
    perm_cache.clear()
    nav2 = client.get("/api/v1/menus/nav", headers=_auth()).json()["data"]
    assert {r["code"] for r in nav2} == {"conversations", "system-admin-audit-logs"}
    conv = next(r for r in nav2 if r["code"] == "conversations")
    assert conv["label"] == "历史会话"
    assert conv["group_code"] == "system"

    client.holder["codes"] = {"assistant:manage"}
    perm_cache.clear()
    nav3 = client.get("/api/v1/menus/nav", headers=_auth()).json()["data"]
    assert {r["code"] for r in nav3} == {"assistant-config"}
    assert next(r for r in nav3 if r["code"] == "assistant-config")["label"] == "智能体配置"

    client.holder["codes"] = {"knowledge:read"}
    perm_cache.clear()
    nav4 = client.get("/api/v1/menus/nav", headers=_auth()).json()["data"]
    assert {"knowledge", "knowledge-clean"} <= {r["code"] for r in nav4}
    assert next(r for r in nav4 if r["code"] == "knowledge-clean")["label"] == "知识加工"


def test_toggle_visibility_and_validation(client):
    rows = client.get("/api/v1/menus", headers=_auth()).json()["data"]
    row = next(r for r in rows if r["code"] == "conversations")
    menu_id, revision = int(row["menu_id"]), int(row["revision"])
    original_perm = row["required_permission"]

    try:
        hidden = client.patch(
            f"/api/v1/menus/{menu_id}", headers=_auth(),
            json={"visible": False, "expected_revision": revision})
        assert hidden.status_code == 200, hidden.text
        nav = client.get("/api/v1/menus/nav", headers=_auth()).json()["data"]
        assert "conversations" not in {r["code"] for r in nav}

        stale = client.patch(
            f"/api/v1/menus/{menu_id}", headers=_auth(),
            json={"visible": True, "expected_revision": revision})
        assert stale.status_code == 409
        assert stale.json()["code"] == "COMMON-1409"

        bad = client.patch(
            f"/api/v1/menus/{menu_id}", headers=_auth(),
            json={"required_permission": "no:such", "touch_permission": True})
        assert bad.status_code == 422

        updated = client.get("/api/v1/menus", headers=_auth()).json()["data"]
        row2 = next(r for r in updated if r["code"] == "conversations")
        shown = client.patch(
            f"/api/v1/menus/{menu_id}", headers=_auth(),
            json={"visible": True, "required_permission": original_perm,
                  "touch_permission": True,
                  "expected_revision": int(row2["revision"])})
        assert shown.status_code == 200, shown.text
    finally:
        final = client.get("/api/v1/menus", headers=_auth()).json()["data"]
        row3 = next(r for r in final if r["code"] == "conversations")
        client.patch(
            f"/api/v1/menus/{menu_id}", headers=_auth(),
            json={"visible": True, "required_permission": original_perm,
                  "touch_permission": True,
                  "expected_revision": int(row3["revision"])})

    nav = client.get("/api/v1/menus/nav", headers=_auth()).json()["data"]
    assert "conversations" in {r["code"] for r in nav}
