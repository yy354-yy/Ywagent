"""M4-55 通知权限落库：给已有事件权限的角色补 notify:read / notify:manage。

背景：`shared/security/permissions.py` 新增了通知渠道权限码，但角色授权存于
`sys_role_permission`。本迁移按「已有事件权限」推导：
- 拥有 `incident:read`  的角色 → 补 `notify:read`（可查看通知渠道/记录）
- 拥有 `incident:manage` 的角色 → 补 `notify:manage`（可新建/修改/测试渠道）

downgrade：删除这两条权限码（回滚后角色恢复工单时代的权限集合）。
"""

from __future__ import annotations

from alembic import op

revision = "m4_0021_notify_permission"
down_revision = "m4_0020_drop_workorder"
branch_labels = None
depends_on = None

_GRANTS = (
    ("incident:read", "notify:read"),
    ("incident:manage", "notify:manage"),
)


def _grant(source: str, target: str) -> None:
    op.execute(
        f"""
        INSERT INTO public.sys_role_permission (role_id, permission_code)
        SELECT rp.role_id, '{target}'
          FROM public.sys_role_permission rp
         WHERE rp.permission_code = '{source}'
           AND NOT EXISTS (
               SELECT 1 FROM public.sys_role_permission x
                WHERE x.role_id = rp.role_id
                  AND x.permission_code = '{target}'
           )
        """
    )


def upgrade() -> None:
    for source, target in _GRANTS:
        _grant(source, target)


def downgrade() -> None:
    for _source, target in _GRANTS:
        op.execute(
            f"DELETE FROM public.sys_role_permission WHERE permission_code = '{target}'"
        )
