"""菜单与导航端点。

- GET   /api/v1/menus          管理端全量（含隐藏项，需 identity:manage）
- GET   /api/v1/menus/nav      当前用户可见导航（登录即可，按权限码过滤）
- PATCH /api/v1/menus/{id}     调整显隐/排序/所需权限码（identity:manage）

菜单项由 MENU_REGISTRY 代码注册，本接口不新增/删除菜单，避免出现不可达路由。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from backend.core.modules.menu.service import MenuService
from backend.shared.security.deps import AuthContext, current_user, require_permission

router = APIRouter(prefix="/menus", tags=["menus"])

_svc = MenuService()


class MenuPatchIn(BaseModel):
    label: str | None = Field(default=None, max_length=64)
    sort_order: int | None = Field(default=None, ge=0, le=9999)
    required_permission: str | None = Field(default=None, max_length=64)
    visible: bool | None = None
    expected_revision: int | None = None
    """是否写入 required_permission（允许显式置空）。"""
    touch_permission: bool = False


@router.get("")
def list_menus(
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    return {"data": _svc.list_all()}


@router.get("/nav")
def nav_menus(user: AuthContext = Depends(current_user)) -> dict:
    return {"data": _svc.list_nav(user.permission_codes)}


@router.patch("/{menu_id}")
def patch_menu(
    menu_id: int,
    body: MenuPatchIn,
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    _svc.update(
        menu_id,
        label=body.label,
        sort_order=body.sort_order,
        required_permission=body.required_permission,
        visible=body.visible,
        expected_revision=body.expected_revision,
        operator=user.username or str(user.user_id) or "api",
        touch_permission=body.touch_permission,
    )
    return {"data": {"menu_id": menu_id}}


@router.get("/catalog")
def list_catalog(
    user: AuthContext = Depends(require_permission("identity:manage")),
) -> dict:
    """可绑定权限码（菜单显隐的条件来源；含中文模块，便于按模块挑）。"""
    from backend.shared.security.permissions import catalog_rows

    return {"data": [
        {"code": row["code"], "name": row["name"], "group": row["group"],
         "description": row["description"], "stage": row["stage"]}
        for row in catalog_rows()
    ]}
