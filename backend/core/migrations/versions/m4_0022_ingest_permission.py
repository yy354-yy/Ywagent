"""M4-56 上游接入权限落库：给已有数据源权限的角色补 ingest:read / ingest:manage。

背景：`shared/security/permissions.py` 新增了上游接入来源（alert_source）管理权限，
但角色授权存于 `sys_role_permission`。本迁移按已有数据源权限推导：
- 拥有 `datasource:read` 的角色 → 补 `ingest:read`
- 拥有 `datasource:write` 的角色 → 补 `ingest:manage`

downgrade：删除这两条权限码。
"""

from __future__ import annotations

from alembic import op

revision = "m4_0022_ingest_permission"
down_revision = "m4_0021_notify_permission"
branch_labels = None
depends_on = None

_GRANTS = (
    ("datasource:read", "ingest:read"),
    ("datasource:write", "ingest:manage"),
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
