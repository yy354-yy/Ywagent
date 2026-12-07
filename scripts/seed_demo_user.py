"""创建/重置本地演示账号（开发联调用，生产禁用）。

用法：
  python scripts/seed_demo_user.py --username admin --password 'Admin@12345'
  python scripts/seed_demo_user.py --username admin --password '...' --reset-password

行为：
  - 用户不存在 → 创建 ACTIVE 用户；
  - 角色不存在 → 创建 ADMIN 角色并授予全部权限码；
  - 绑定用户-角色；已存在则幂等；
  - --reset-password 时重置密码并解锁（status=ACTIVE, perm_version+1，撤销旧会话）。
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from sqlalchemy import select, text  # noqa: E402

from backend.core.modules.authorization.models import (  # noqa: E402
    SysRole,
    SysRolePermission,
    SysUserRole,
)
from backend.core.modules.identity.models import SysUser  # noqa: E402
from backend.core.modules.identity.service import hash_password  # noqa: E402
from backend.shared.common.ids import new_public_id  # noqa: E402
from backend.shared.persistence.base import create_engine_and_sessionmaker  # noqa: E402
from backend.shared.security.permissions import ALL_PERMISSIONS  # noqa: E402

ROLE_CODE = "ADMIN"
ROLE_NAME = "平台管理员"


def main() -> int:
    parser = argparse.ArgumentParser(description="创建/重置本地演示账号")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="Admin@12345")
    parser.add_argument("--display-name", default="本地管理员")
    parser.add_argument("--role-code", default=ROLE_CODE)
    parser.add_argument("--reset-password", action="store_true")
    parser.add_argument("--no-all-permissions", action="store_true",
                        help="只建角色，不授予全部权限码")
    args = parser.parse_args()

    if len(args.password) < 8:
        print("密码至少 8 位", file=sys.stderr)
        return 2

    _, sessionmaker = create_engine_and_sessionmaker()
    now = datetime.now(UTC)
    with sessionmaker() as session, session.begin():
        user = session.execute(
            select(SysUser).where(SysUser.username == args.username)
        ).scalar_one_or_none()
        if user is None:
            user = SysUser(
                username=args.username,
                password_hash=hash_password(args.password),
                display_name=args.display_name,
                status="ACTIVE",
                perm_version=1,
                created_at=now, created_by="seed-demo",
                updated_at=now, updated_by="seed-demo",
            )
            session.add(user)
            session.flush()
            created = True
        else:
            created = False
            if args.reset_password:
                user.password_hash = hash_password(args.password)
                user.status = "ACTIVE"
                user.perm_version = int(user.perm_version or 1) + 1
                user.updated_at = now
                user.updated_by = "seed-demo"
                session.execute(text(
                    "UPDATE public.sys_session SET revoked_at = :now "
                    "WHERE user_id = :uid AND revoked_at IS NULL"
                ), {"now": now, "uid": user.sys_user_id})

        role = session.execute(
            select(SysRole).where(SysRole.code == args.role_code)
        ).scalar_one_or_none()
        if role is None:
            role = SysRole(
                public_id=new_public_id(),
                code=args.role_code,
                name=ROLE_NAME,
                description="本地开发/联调账号角色",
                is_builtin=False,
                status="ACTIVE",
                revision=1,
                created_at=now, created_by="seed-demo",
                updated_at=now, updated_by="seed-demo",
            )
            session.add(role)
            session.flush()

        link = session.execute(
            select(SysUserRole).where(
                SysUserRole.user_id == user.sys_user_id,
                SysUserRole.role_id == role.role_id,
            )
        ).scalar_one_or_none()
        if link is None:
            session.add(SysUserRole(user_id=user.sys_user_id, role_id=role.role_id))

        granted = 0
        if not args.no_all_permissions:
            existing = {
                row[0]
                for row in session.execute(
                    select(SysRolePermission.permission_code).where(
                        SysRolePermission.role_id == role.role_id
                    )
                )
            }
            for perm in ALL_PERMISSIONS:
                if perm.value not in existing:
                    session.add(SysRolePermission(
                        role_id=role.role_id, permission_code=perm.value))
                    granted += 1

        user_id, role_id, perm_version = (
            user.sys_user_id, role.role_id, user.perm_version)

    print(f"{'created' if created else 'updated'} user={args.username} "
          f"user_id={user_id} role={args.role_code}({role_id}) "
          f"perm_version={perm_version} granted={granted}")
    print(f"登录：POST /api/v1/auth/login  {{\"username\": \"{args.username}\", "
          f"\"password\": \"{args.password}\"}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
