"""系统配置管理端 REST（用户 / 组织 / 角色 / 权限目录）。

- 用户：GET/POST /users、GET/PATCH /users/{id}、GET/PUT /users/{id}/roles
- 组织：GET/POST /orgs、PATCH/DELETE /orgs/{id}
- 角色：GET/POST /roles、PATCH/DELETE /roles/{id}
- 角色权限：GET/PUT /roles/{id}/permissions
- 权限目录：GET /permissions

权限码：identity:manage（用户/组织）、authorization:manage（角色/权限）。
口令只进不出；响应绝不返回 password_hash。所有写操作走 Service 内同事务审计。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.identity.service import IdentityService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

users_router = APIRouter(prefix="/users", tags=["identity"])
orgs_router = APIRouter(prefix="/orgs", tags=["identity"])
roles_router = APIRouter(prefix="/roles", tags=["authorization"])
permissions_router = APIRouter(prefix="/permissions", tags=["authorization"])

_identity = IdentityService()
_authz = AuthorizationService()


def _actor(user: AuthContext) -> str:
    return user.username or str(user.user_id) or "api"


class UserCreateIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=128)
    org_id: int | None = None
    role_ids: list[int] = Field(default_factory=list)
    status: str = Field(default="ACTIVE", pattern="^(ACTIVE|LOCKED|DISABLED)$")


class UserPatchIn(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    org_id: int | None = None
    status: str | None = Field(default=None, pattern="^(ACTIVE|LOCKED|DISABLED)$")
    password: str | None = Field(default=None, min_length=8, max_length=128)
    """org_id 是否参与变更：显式传 orgId=null 表示移出组织，须置 true。"""
    change_org: bool = False


class UserRolesIn(BaseModel):
    role_ids: list[int] = Field(default_factory=list)


class OrgCreateIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    parent_id: int | None = None


class OrgPatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    status: str | None = Field(default=None, pattern="^(ACTIVE|DISABLED)$")


class RoleCreateIn(BaseModel):
    code: str = Field(min_length=2, max_length=64, pattern="^[A-Za-z0-9_:-]+$")
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=256)


class RolePatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=256)
    status: str | None = Field(default=None, pattern="^(ACTIVE|DISABLED)$")
    expected_revision: int | None = None


class RolePermissionsIn(BaseModel):
    codes: list[str] = Field(default_factory=list)


# ---- 用户 -------------------------------------------------------------------


@users_router.get("")
def list_users(
    keyword: str | None = Query(default=None, max_length=64),
    status: str | None = Query(default=None, pattern="^(ACTIVE|LOCKED|DISABLED)$"),
    org_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    @transactional()
    def _run() -> dict:
        return _identity.list_users(
            keyword=keyword, status=status, org_id=org_id,
            page=page, page_size=page_size)

    data = _run()
    return {"data": data["items"], "page": data["page"],
            "page_size": data["page_size"], "total": data["total"]}


@users_router.post("")
def create_user(
    body: UserCreateIn,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    user_id = _identity.create_user(
        username=body.username, password=body.password,
        display_name=body.display_name or body.username,
        org_id=body.org_id, role_ids=body.role_ids,
        status=body.status, operator=_actor(user),
    )
    return {"data": {"user_id": user_id}}


@users_router.get("/{user_id}")
def get_user(
    user_id: int,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    @transactional()
    def _run() -> dict:
        return _identity.user_detail(user_id)

    return {"data": _run()}


@users_router.patch("/{user_id}")
def patch_user(
    user_id: int,
    body: UserPatchIn,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    _identity.update_user(
        user_id,
        display_name=body.display_name,
        org_id=body.org_id,
        status=body.status,
        password=body.password,
        change_org=body.change_org,
        operator=_actor(user),
    )
    return {"data": {"user_id": user_id}}


@users_router.delete("/{user_id}")
def delete_user(
    user_id: int,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    """删除用户（不能删除自己 / 最后一个管理员）。"""
    _identity.delete_user(
        user_id, operator=_actor(user), actor_id=getattr(user, "user_id", None))
    return {"data": {"user_id": user_id}}


@users_router.get("/{user_id}/roles")
def get_user_roles(
    user_id: int,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    @transactional()
    def _run() -> list[int]:
        return _authz.user_role_ids(user_id)

    return {"data": _run()}


@users_router.put("/{user_id}/roles")
def put_user_roles(
    user_id: int,
    body: UserRolesIn,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    _authz.set_user_roles(user_id, body.role_ids, operator=_actor(user))
    return {"data": {"user_id": user_id, "role_ids": body.role_ids}}


# ---- 组织 -------------------------------------------------------------------


@orgs_router.get("")
def list_orgs(
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        return _identity.list_orgs()

    return {"data": _run()}


@orgs_router.post("")
def create_org(
    body: OrgCreateIn,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    org_id = _identity.create_org(body.code, body.name, body.parent_id)
    return {"data": {"org_id": org_id}}


@orgs_router.patch("/{org_id}")
def patch_org(
    org_id: int,
    body: OrgPatchIn,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    _identity.update_org(org_id, name=body.name, status=body.status, operator=_actor(user))
    return {"data": {"org_id": org_id}}


@orgs_router.delete("/{org_id}")
def delete_org(
    org_id: int,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    _identity.delete_org(org_id, operator=_actor(user))
    return {"data": {"deleted": org_id}}


# ---- 角色 -------------------------------------------------------------------


@roles_router.get("")
def list_roles(
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        return _authz.list_roles()

    return {"data": _run()}


@roles_router.post("")
def create_role(
    body: RoleCreateIn,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    role_id = _authz.create_role(
        body.code, body.name, body.description, operator=_actor(user))
    return {"data": {"role_id": role_id}}


@roles_router.patch("/{role_id}")
def patch_role(
    role_id: int,
    body: RolePatchIn,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    _authz.update_role(
        role_id, name=body.name, description=body.description,
        status=body.status, expected_revision=body.expected_revision,
        operator=_actor(user),
    )
    return {"data": {"role_id": role_id}}


@roles_router.delete("/{role_id}")
def delete_role(
    role_id: int,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    _authz.delete_role(role_id, operator=_actor(user))
    return {"data": {"deleted": role_id}}


@roles_router.get("/{role_id}/permissions")
def get_role_permissions(
    role_id: int,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    @transactional()
    def _run() -> list[str]:
        return _authz.role_permissions(role_id)

    return {"data": _run()}


@roles_router.put("/{role_id}/permissions")
def put_role_permissions(
    role_id: int,
    body: RolePermissionsIn,
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    _authz.set_role_permissions(role_id, body.codes, operator=_actor(user))
    return {"data": {"role_id": role_id, "codes": sorted(set(body.codes))}}


# ---- 权限目录 ---------------------------------------------------------------


@permissions_router.get("")
def list_permissions(
    user: AuthContext = Depends(require_permission("authorization:manage")),
) -> dict:
    return {"data": AuthorizationService.permission_catalog()}
