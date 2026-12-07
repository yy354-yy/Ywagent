"""系统配置管理端 REST 集成测试（金仓实库；前缀 TESTIDSA / 操作者 pytest-m0id）。

覆盖：用户 CRUD（口令不回显/重名 409/状态与组织变更）、组织树（父子/删除护栏）、
角色 CRUD（修订号 CAS/内置保护/成员删除护栏）、角色权限全量替换与非法码 422、
权限目录、越权 403。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import ORJSONResponse
from fastapi.testclient import TestClient

from backend.core.api.v1.system_admin import (
    orgs_router,
    permissions_router,
    roles_router,
    users_router,
)
from backend.shared.common.errors import ApiError
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m0id"
GRANTED = {"identity:manage", "authorization:manage"}


def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _auth() -> dict:
    return {"Authorization": f"Bearer {_token()}"}


@pytest.fixture()
def client():
    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(GRANTED),
        )

    app = FastAPI()
    for router in (users_router, orgs_router, roles_router, permissions_router):
        app.include_router(router, prefix="/api/v1")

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


def _sfx() -> str:
    return uuid.uuid4().hex[:8]


def _create_role(client: TestClient, code: str) -> int:
    resp = client.post(
        "/api/v1/roles", headers=_auth(),
        json={"code": code, "name": code.upper(), "description": "pytest"})
    assert resp.status_code == 200, resp.text
    return int(resp.json()["data"]["role_id"])


def _create_user(client: TestClient, username: str, **extra) -> int:
    payload = {"username": username, "password": "Passw0rd!x",
               "display_name": username.upper(), **extra}
    resp = client.post("/api/v1/users", headers=_auth(), json=payload)
    assert resp.status_code == 200, resp.text
    return int(resp.json()["data"]["user_id"])


def test_user_crud_roles_and_no_secret(client):
    suffix = _sfx()
    username = f"TESTIDSA_u{suffix}"
    user_id = _create_user(client, username)

    listed = client.get(
        "/api/v1/users", headers=_auth(),
        params={"keyword": username, "page": 1, "page_size": 20})
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["total"] == 1
    row = body["data"][0]
    assert row["username"] == username
    assert row["status"] == "ACTIVE"
    assert row["roles"] == []
    assert "password" not in row and "password_hash" not in row
    assert "passwordHash" not in row

    dup = client.post(
        "/api/v1/users", headers=_auth(),
        json={"username": username, "password": "Passw0rd!x"})
    assert dup.status_code == 409
    assert dup.json()["code"] == "COMMON-0409"

    weak = client.post(
        "/api/v1/users", headers=_auth(),
        json={"username": f"TESTIDSA_w{suffix}", "password": "short"})
    assert weak.status_code == 422

    patched = client.patch(
        f"/api/v1/users/{user_id}", headers=_auth(),
        json={"status": "DISABLED", "display_name": "改名"})
    assert patched.status_code == 200, patched.text
    detail = client.get(f"/api/v1/users/{user_id}", headers=_auth()).json()["data"]
    assert detail["status"] == "DISABLED"
    assert detail["display_name"] == "改名"

    role_id = _create_role(client, f"TESTIDSA_r{suffix}")
    put = client.put(
        f"/api/v1/users/{user_id}/roles", headers=_auth(),
        json={"role_ids": [role_id]})
    assert put.status_code == 200, put.text
    roles = client.get(f"/api/v1/users/{user_id}/roles", headers=_auth()).json()["data"]
    assert roles == [role_id]
    detail = client.get(f"/api/v1/users/{user_id}", headers=_auth()).json()["data"]
    assert detail["roles"] == [f"TESTIDSA_r{suffix}"]

    missing = client.get("/api/v1/users/999999999", headers=_auth())
    assert missing.status_code == 404


def test_org_tree_and_delete_guard(client):
    suffix = _sfx()
    root = client.post(
        "/api/v1/orgs", headers=_auth(),
        json={"code": f"TESTIDSA_o{suffix}", "name": "总部"})
    assert root.status_code == 200, root.text
    root_id = int(root.json()["data"]["org_id"])

    child = client.post(
        "/api/v1/orgs", headers=_auth(),
        json={"code": f"TESTIDSA_c{suffix}", "name": "分部", "parent_id": root_id})
    assert child.status_code == 200, child.text
    child_id = int(child.json()["data"]["org_id"])

    orgs = client.get("/api/v1/orgs", headers=_auth()).json()["data"]
    by_id = {int(o["org_id"]): o for o in orgs}
    assert by_id[child_id]["org_level"] == 2
    assert by_id[child_id]["parent_id"] == root_id
    assert by_id[root_id]["org_path"].startswith("/")

    patched = client.patch(
        f"/api/v1/orgs/{child_id}", headers=_auth(), json={"name": "分部-改名"})
    assert patched.status_code == 200
    orgs = client.get("/api/v1/orgs", headers=_auth()).json()["data"]
    assert {int(o["org_id"]): o for o in orgs}[child_id]["name"] == "分部-改名"

    guard_children = client.delete(f"/api/v1/orgs/{root_id}", headers=_auth())
    assert guard_children.status_code == 409
    assert guard_children.json()["details"]["reason"] == "org_has_children"

    user_id = _create_user(client, f"TESTIDSA_ou{suffix}", org_id=child_id)
    guard_users = client.delete(f"/api/v1/orgs/{child_id}", headers=_auth())
    assert guard_users.status_code == 409
    assert guard_users.json()["details"]["reason"] == "org_has_users"

    moved = client.patch(
        f"/api/v1/users/{user_id}", headers=_auth(),
        json={"org_id": None, "change_org": True})
    assert moved.status_code == 200, moved.text
    assert client.delete(f"/api/v1/orgs/{child_id}", headers=_auth()).status_code == 200
    assert client.delete(f"/api/v1/orgs/{root_id}", headers=_auth()).status_code == 200


def test_roles_permissions_and_cas(client):
    suffix = _sfx()
    code = f"TESTIDSA_role_{suffix}"
    role_id = _create_role(client, code)

    listed = client.get("/api/v1/roles", headers=_auth()).json()["data"]
    row = next(r for r in listed if int(r["role_id"]) == role_id)
    assert row["code"] == code
    assert row["permission_count"] == 0
    assert row["is_builtin"] is False

    put = client.put(
        f"/api/v1/roles/{role_id}/permissions", headers=_auth(),
        json={"codes": ["audit:read", "identity:manage", "audit:read"]})
    assert put.status_code == 200, put.text
    codes = client.get(
        f"/api/v1/roles/{role_id}/permissions", headers=_auth()).json()["data"]
    assert codes == ["audit:read", "identity:manage"]

    bad = client.put(
        f"/api/v1/roles/{role_id}/permissions", headers=_auth(),
        json={"codes": ["no:such:code"]})
    assert bad.status_code == 422

    ok = client.patch(
        f"/api/v1/roles/{role_id}", headers=_auth(),
        json={"name": "改名角色", "expected_revision": 1})
    assert ok.status_code == 200, ok.text
    stale = client.patch(
        f"/api/v1/roles/{role_id}", headers=_auth(),
        json={"name": "再改", "expected_revision": 1})
    assert stale.status_code == 409
    assert stale.json()["code"] == "COMMON-1409"

    user_id = _create_user(client, f"TESTIDSA_ru{suffix}")
    client.put(f"/api/v1/users/{user_id}/roles", headers=_auth(),
               json={"role_ids": [role_id]})
    blocked = client.delete(f"/api/v1/roles/{role_id}", headers=_auth())
    assert blocked.status_code == 409
    assert blocked.json()["details"]["reason"] == "role_has_members"

    client.put(f"/api/v1/users/{user_id}/roles", headers=_auth(), json={"role_ids": []})
    assert client.delete(f"/api/v1/roles/{role_id}", headers=_auth()).status_code == 200
    assert client.get(
        f"/api/v1/roles/{role_id}/permissions", headers=_auth()).status_code == 404


def test_builtin_role_protected(client, sessionmaker_):
    from backend.core.modules.authorization.models import SysRole
    from backend.shared.common.ids import new_public_id

    suffix = _sfx()
    with sessionmaker_() as session:
        role = SysRole(
            public_id=new_public_id(), code=f"TESTIDSA_b{suffix}",
            name="内置角色", is_builtin=True, status="ACTIVE")
        session.add(role)
        session.commit()
        role_id = int(role.role_id)

    resp = client.delete(f"/api/v1/roles/{role_id}", headers=_auth())
    assert resp.status_code == 409
    assert resp.json()["details"]["reason"] == "builtin_role_protected"

    disabled = client.patch(
        f"/api/v1/roles/{role_id}", headers=_auth(), json={"status": "DISABLED"})
    assert disabled.status_code == 422


def test_permission_catalog_and_forbidden(client):
    catalog = client.get("/api/v1/permissions", headers=_auth()).json()["data"]
    by_code = {p["code"]: p for p in catalog}
    assert by_code["identity:manage"]["kind"] == "PLATFORM"
    assert by_code["tool:incident:read"]["kind"] == "TOOL"
    assert len(catalog) >= 50
    # 中文模块 + 说明：角色配置页按 group 分组、以中文展示
    assert by_code["identity:manage"]["group"] == "用户与组织"
    assert by_code["identity:manage"]["group_order"] == 0
    assert by_code["tool:incident:read"]["group"] == "智能体工具"
    assert by_code["datasource:write"]["description"]

    def _deny(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(),
        )

    set_authorization_resolver(_deny)
    perm_cache.clear()
    for path in ("/api/v1/users", "/api/v1/orgs", "/api/v1/roles", "/api/v1/permissions"):
        resp = client.get(path, headers=_auth())
        assert resp.status_code == 403, path
        assert resp.json()["code"] == "AUTH-1403"


def test_permission_catalog_groups_are_complete():
    """模块/说明/排序自洽：无未知模块、无空模块、排序与声明一致。"""
    from backend.shared.security import permissions as perm_mod

    rows = perm_mod.catalog_rows()
    assert len(rows) == len(perm_mod.ALL_PERMISSIONS)
    order = {name: i for i, name in enumerate(perm_mod.PERMISSION_GROUPS)}
    for row in rows:
        assert row["group"] in order, row
        assert row["group_order"] == order[row["group"]]
        assert row["description"].strip(), row
    # 每个声明的模块都必须至少有一项权限，避免配置页出现空分组
    assert {row["group"] for row in rows} == set(perm_mod.PERMISSION_GROUPS)


def test_user_delete_cleans_bindings(client):
    """删除用户：404 收口、角色关联清理，角色无成员后可删。"""
    suffix = _sfx()
    username = f"TESTIDSA_del{suffix}"
    user_id = _create_user(client, username)
    role_id = _create_role(client, f"TESTIDSA_dr{suffix}")
    put = client.put(
        f"/api/v1/users/{user_id}/roles", headers=_auth(),
        json={"role_ids": [role_id]})
    assert put.status_code == 200, put.text

    deleted = client.delete(f"/api/v1/users/{user_id}", headers=_auth())
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"]["user_id"] == user_id
    assert client.get(f"/api/v1/users/{user_id}", headers=_auth()).status_code == 404

    # 清理了 sys_user_role：角色已无成员，可正常删除（成员护栏不再触发）
    role_deleted = client.delete(f"/api/v1/roles/{role_id}", headers=_auth())
    assert role_deleted.status_code == 200, role_deleted.text

    missing = client.delete("/api/v1/users/999999999", headers=_auth())
    assert missing.status_code == 404
