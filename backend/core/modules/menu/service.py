"""菜单注册与导航服务（sys_menu）。

设计取舍：菜单项（路由/图标/文案）由代码注册，数据库只持久化运营可调项
（显隐、排序、所需权限码），避免管理端新增指向不存在路由的菜单。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Identity, Integer, String, delete, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.core.modules.audit.service import record
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence import transactional
from backend.shared.persistence.base import current_session

EVT_MENU_CHANGED = "sys_menu_changed"


class MenuBase(DeclarativeBase):
    """menu 域独立 Base（仅映射）。"""


class SysMenu(MenuBase):
    __tablename__ = "sys_menu"
    __table_args__ = {"schema": "public"}

    menu_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    group_code: Mapped[str] = mapped_column(String(32))
    label: Mapped[str] = mapped_column(String(64))
    route: Mapped[str] = mapped_column(String(128))
    icon: Mapped[str] = mapped_column(String(32), default="table")
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    required_permission: Mapped[str | None] = mapped_column(String(64))
    visible: Mapped[bool] = mapped_column(Boolean, default=True)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(64), default="system")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(64), default="system")


# 与前端 AppShell 静态导航一一对应；新增页面时同步登记。
MENU_REGISTRY: tuple[dict[str, Any], ...] = (
    {"code": "conversations", "group_code": "system", "label": "历史会话",
     "route": "/conversations", "icon": "history", "sort_order": 45,
     "required_permission": "audit:read"},
    {"code": "incidents", "group_code": "runtime", "label": "事件中心",
     "route": "/incidents", "icon": "alert", "sort_order": 10,
     "required_permission": "incident:read"},
    {"code": "tickets", "group_code": "runtime", "label": "工单列表",
     "route": "/tickets", "icon": "send", "sort_order": 20,
     "required_permission": "ticket:read"},
    {"code": "jobs", "group_code": "runtime", "label": "任务中心",
     "route": "/jobs", "icon": "git", "sort_order": 30,
     "required_permission": "job:read"},
    {"code": "system-admin-users", "group_code": "system", "label": "用户管理",
     "route": "/system-admin/users", "icon": "users", "sort_order": 10,
     "required_permission": "identity:manage"},
    {"code": "system-admin-organizations", "group_code": "system", "label": "组织管理",
     "route": "/system-admin/organizations", "icon": "node", "sort_order": 20,
     "required_permission": "identity:manage"},
    {"code": "system-admin-roles", "group_code": "system", "label": "角色与权限",
     "route": "/system-admin/roles", "icon": "key", "sort_order": 30,
     "required_permission": "authorization:manage"},
    {"code": "system-admin-audit-logs", "group_code": "system", "label": "操作日志",
     "route": "/system-admin/audit-logs", "icon": "history", "sort_order": 40,
     "required_permission": "audit:read"},
    {"code": "system-admin-menus", "group_code": "system", "label": "菜单管理",
     "route": "/system-admin/menus", "icon": "table", "sort_order": 50,
     "required_permission": "identity:manage"},
    {"code": "datasources", "group_code": "general", "label": "数据库管理",
     "route": "/datasources", "icon": "server", "sort_order": 10,
     "required_permission": "datasource:read"},
    {"code": "probes", "group_code": "general", "label": "探针管理",
     "route": "/probes", "icon": "probe", "sort_order": 20,
     "required_permission": "probe:read"},
    {"code": "assets", "group_code": "general", "label": "资产管理",
     "route": "/assets", "icon": "node", "sort_order": 25,
     "required_permission": "asset:manage"},
    {"code": "graph-config", "group_code": "general", "label": "图谱管理",
     "route": "/graph-config", "icon": "topo", "sort_order": 30,
     "required_permission": "topology:read"},
    {"code": "containers", "group_code": "general", "label": "容器管理",
     "route": "/containers", "icon": "box", "sort_order": 40,
     "required_permission": "container:read"},
    {"code": "knowledge", "group_code": "general", "label": "知识库配置",
     "route": "/knowledge", "icon": "doc", "sort_order": 50,
     "required_permission": "knowledge:read"},
    {"code": "knowledge-clean", "group_code": "general", "label": "知识加工",
     "route": "/knowledge-clean", "icon": "git", "sort_order": 52,
     "required_permission": "knowledge:read"},
    {"code": "models", "group_code": "general", "label": "模型配置",
     "route": "/models", "icon": "brain", "sort_order": 60,
     "required_permission": "model:read"},
    {"code": "risk", "group_code": "general", "label": "风险预测",
     "route": "/risk", "icon": "alert", "sort_order": 65,
     "required_permission": "risk:read"},
    {"code": "interfaces", "group_code": "general", "label": "接口管理",
     "route": "/interfaces", "icon": "key", "sort_order": 80,
     "required_permission": "openapi:manage"},
    {"code": "rules", "group_code": "business", "label": "规则构建",
     "route": "/rules", "icon": "git", "sort_order": 10,
     "required_permission": "rule:read"},
    {"code": "topology", "group_code": "business", "label": "图谱构建",
     "route": "/topology", "icon": "topo", "sort_order": 20,
     "required_permission": "topology:read"},
    {"code": "service-authorization", "group_code": "business", "label": "服务授权",
     "route": "/service-authorization", "icon": "key", "sort_order": 40,
     "required_permission": "authorization:manage"},
    {"code": "assistant-config", "group_code": "business", "label": "智能体配置",
     "route": "/assistant-config", "icon": "send", "sort_order": 50,
     "required_permission": "assistant:manage"},
)


class MenuService:
    @staticmethod
    def _view(row: SysMenu) -> dict[str, Any]:
        return {
            "menu_id": int(row.menu_id),
            "code": row.code,
            "group_code": row.group_code,
            "label": row.label,
            "route": row.route,
            "icon": row.icon,
            "sort_order": int(row.sort_order),
            "required_permission": row.required_permission,
            "visible": bool(row.visible),
            "revision": int(row.revision),
        }

    # 已撤除的菜单：随版本升级清掉旧库里残留的行（只列明确下线的 code）。
    RETIRED_MENU_CODES: tuple[str, ...] = ("sql-templates", "conversation-config", "knowledge-sets")

    # 已改名但保留的菜单：仅当库里仍是旧默认文案时同步，避免覆盖运营手工改名。
    RENAMED_MENU_LABELS: dict[str, tuple[str, str]] = {
        "assistant-config": ("智能体发布", "智能体配置"),
    }

    # 菜单归属迁移（v2.0）：历史会话从「对话」移到「系统管理」并改用审计只读权限。
    # 仅当库中行仍是旧默认值时才同步，避免覆盖运营手工改名/改权限。
    LEGACY_MENU_DEFAULTS: dict[str, tuple[dict[str, Any], ...]] = {
        "conversations": (
            {"group_code": "dialogue", "label": "历史对话",
             "required_permission": "agent:chat"},
        ),
    }

    @staticmethod
    def ensure_seeded(session: Any) -> None:
        existing = {
            str(r[0]) for r in session.execute(select(SysMenu.code)).all()
        }
        added = False
        retired = [code for code in MenuService.RETIRED_MENU_CODES if code in existing]
        if retired:
            session.execute(delete(SysMenu).where(SysMenu.code.in_(retired)))
            for code in retired:
                existing.discard(code)
        renamed = False
        for code, (old_label, new_label) in MenuService.RENAMED_MENU_LABELS.items():
            if code not in existing:
                continue
            row = session.execute(
                select(SysMenu).where(SysMenu.code == code)
            ).scalars().first()
            if row is not None and row.label == old_label:
                row.label = new_label
                row.revision = int(row.revision) + 1
                row.updated_at = utcnow()
                row.updated_by = "system"
                renamed = True
        migrated = False
        for item in MENU_REGISTRY:
            legacy_list = MenuService.LEGACY_MENU_DEFAULTS.get(item["code"])
            if not legacy_list or item["code"] not in existing:
                continue
            row = session.execute(
                select(SysMenu).where(SysMenu.code == item["code"])
            ).scalars().first()
            if row is None:
                continue
            for legacy in legacy_list:
                if not all(str(getattr(row, field)) == str(value)
                           for field, value in legacy.items()):
                    continue
                for field in ("group_code", "label", "route", "icon",
                              "sort_order", "required_permission"):
                    setattr(row, field, item[field])
                row.revision = int(row.revision or 1) + 1
                row.updated_at = utcnow()
                row.updated_by = "system"
                migrated = True
                break
        for item in MENU_REGISTRY:
            if item["code"] in existing:
                continue
            session.add(SysMenu(**item))
            added = True
        if added or retired or renamed or migrated:
            session.flush()

    @transactional("REQUIRED")
    def list_all(self) -> list[dict[str, Any]]:
        session = current_session()
        assert session is not None
        self.ensure_seeded(session)
        rows = session.execute(
            select(SysMenu).order_by(SysMenu.group_code, SysMenu.sort_order, SysMenu.menu_id)
        ).scalars().all()
        return [self._view(r) for r in rows]

    @transactional("REQUIRED")
    def list_nav(self, permission_codes: frozenset[str]) -> list[dict[str, Any]]:
        """当前用户可见导航：visible=true 且权限码满足（NULL=登录即可见）。"""
        session = current_session()
        assert session is not None
        self.ensure_seeded(session)
        rows = session.execute(
            select(SysMenu)
            .where(SysMenu.visible.is_(True))
            .order_by(SysMenu.group_code, SysMenu.sort_order, SysMenu.menu_id)
        ).scalars().all()
        return [
            self._view(r) for r in rows
            if not r.required_permission or r.required_permission in permission_codes
        ]

    @transactional("REQUIRED")
    def update(
        self, menu_id: int, label: str | None = None, sort_order: int | None = None,
        required_permission: str | None = None, visible: bool | None = None,
        expected_revision: int | None = None, operator: str = "api",
        touch_permission: bool = False,
    ) -> None:
        session = current_session()
        assert session is not None
        row = session.get(SysMenu, int(menu_id))
        if row is None:
            raise ApiError("COMMON-0404", details={"menu_id": menu_id})
        if expected_revision is not None and int(row.revision) != int(expected_revision):
            raise ApiError("COMMON-1409", details={
                "menu_id": menu_id, "expected_revision": expected_revision,
                "current_revision": int(row.revision)})
        if touch_permission:
            if required_permission:
                from backend.shared.security.permissions import exists

                if not exists(required_permission):
                    raise ApiError("COMMON-0422", details={
                        "field": "required_permission",
                        "reason": f"permission_code_not_registered: {required_permission}"})
            row.required_permission = required_permission
        if label is not None:
            row.label = label
        if sort_order is not None:
            row.sort_order = int(sort_order)
        if visible is not None:
            row.visible = visible
        row.revision = int(row.revision) + 1
        row.updated_at = utcnow()
        row.updated_by = operator
        session.flush()
        record(
            session, event_code=EVT_MENU_CHANGED, subject_type="USER",
            subject_id=operator, object_type="sys_menu",
            object_id=str(menu_id), result="SUCCESS",
            detail={"action": "update", "visible": row.visible,
                    "required_permission": row.required_permission,
                    "operator": operator},
        )
