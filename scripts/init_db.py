"""数据库初始化脚本（Ywagent 2.0）。

把「建库 → 迁移 → 对象桶 → 管理员」串成一条**幂等**命令，供 `deploy/install.sh`
和手工部署共用；不重复实现已有逻辑：

  1. `--create-db`：目标库不存在时，用同一 DSN 的维护库执行 `CREATE DATABASE`
     （只支持 PostgreSQL / KingbaseES；MySQL/达梦请先手工建库）
  2. `alembic upgrade head`（迁移目录 `backend/core/migrations`）
  3. 确保 MinIO 桶存在（`OPS_MINIO_BUCKET` 与知识库原件桶 `ops-originals`）
  4. 调用 `scripts/seed_demo_user.py` 创建管理员（复用其幂等逻辑）

用法：
  python scripts/init_db.py --admin-password '强口令'
  python scripts/init_db.py --env-file .env --create-db --wait-db 120
  python scripts/init_db.py --skip-admin --skip-buckets      # 只做迁移
  python scripts/init_db.py --create-db --dry-run            # 只打印计划

退出码：0 成功；1 执行失败；2 参数/配置错误。
所有输出都不打印口令与完整 DSN。
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MIN_ADMIN_PASSWORD_LEN = 8
ORIGINALS_BUCKET = "ops-originals"


# --------------------------------------------------------------------------- #
# 环境变量
# --------------------------------------------------------------------------- #
def load_env_file(path: Path) -> int:
    """读取 KEY=VALUE 环境变量文件；已存在的进程环境变量优先（与 deploy.py 一致）。"""
    if not path.exists():
        return 0
    count = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value
            count += 1
    return count


def _register_kingbase(dsn: str) -> None:
    """金仓方言注册必须先于 create_engine（见 backend/shared/persistence/base.py）。"""
    if dsn.startswith("kingbase"):
        import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401


def _first_line(exc: BaseException, limit: int = 200) -> str:
    text = str(exc).strip().splitlines()
    line = text[0] if text else exc.__class__.__name__
    return line[:limit]


# --------------------------------------------------------------------------- #
# 1. 建库
# --------------------------------------------------------------------------- #
def create_database_if_missing(dsn: str) -> bool:
    """目标库不存在时创建；返回 True 表示已存在或已创建，False 表示跳过。

    维护库按候选顺序尝试（`postgres` → `template1` → `test` → `security`），
    因为金仓默认实例不一定有 `postgres` 库。连接账号需有建库权限。
    """
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    backend = url.get_backend_name()
    if backend not in ("postgresql", "kingbase"):
        print(f"[SKIP] 建库：驱动 {backend} 不支持自动建库，请先手工创建数据库")
        return False

    dbname = url.database
    if not dbname:
        print("[FAIL] DSN 中没有数据库名", file=sys.stderr)
        raise SystemExit(2)

    _register_kingbase(dsn)
    last_error: BaseException | None = None
    for candidate in ("postgres", "template1", "test", "security"):
        if candidate == dbname:
            continue
        try:
            engine = create_engine(
                url.set(database=candidate),
                isolation_level="AUTOCOMMIT",
                pool_pre_ping=True,
                connect_args={"connect_timeout": 5} if backend == "postgresql" else {},
            )
        except Exception as exc:  # noqa: BLE001 - 逐个候选维护库探测
            last_error = exc
            continue
        try:
            with engine.connect() as conn:
                exists = conn.execute(
                    text("SELECT 1 FROM pg_database WHERE datname = :name"),
                    {"name": dbname},
                ).first()
                if exists:
                    print(f"[OK]   建库：{dbname} 已存在")
                    return True
                quoted = engine.dialect.identifier_preparer.quote(dbname)
                conn.execute(text(f"CREATE DATABASE {quoted}"))
            print(f"[OK]   建库：已创建 {dbname}")
            return True
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        finally:
            engine.dispose()

    print(
        "[FAIL] 建库失败：无法连接维护库或没有建库权限；"
        f"请手工创建数据库 {dbname}。最后错误：{_first_line(last_error) if last_error else '未知'}",
        file=sys.stderr,
    )
    raise SystemExit(1)


# --------------------------------------------------------------------------- #
# 2. 等待 / 迁移
# --------------------------------------------------------------------------- #
def wait_for_db(dsn: str, timeout_s: int, interval_s: int = 3) -> None:
    """轮询 SELECT 1，直到数据库可连接或超时。"""
    if timeout_s <= 0:
        return
    from sqlalchemy import text

    from backend.shared.persistence.base import create_engine_and_sessionmaker

    deadline = time.monotonic() + timeout_s
    attempt = 0
    while True:
        attempt += 1
        engine = None
        try:
            engine, _ = create_engine_and_sessionmaker(dsn)
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            print(f"[OK]   数据库就绪（第 {attempt} 次探测）")
            return
        except Exception as exc:  # noqa: BLE001 - 部署期需要持续重试
            if time.monotonic() >= deadline:
                print(
                    f"[FAIL] 等待数据库超时（{timeout_s}s）：{_first_line(exc)}",
                    file=sys.stderr,
                )
                raise SystemExit(1) from exc
            remaining = max(0, int(deadline - time.monotonic()))
            print(f"[WAIT] 数据库未就绪，{remaining}s 后重试：{_first_line(exc, 120)}")
            time.sleep(interval_s)
        finally:
            if engine is not None:
                engine.dispose()


def run_migrations(dry_run: bool = False) -> None:
    cmd = [sys.executable, "-m", "alembic", "upgrade", "head"]
    print("+", " ".join(cmd))
    if dry_run:
        return
    code = subprocess.call(cmd, cwd=str(ROOT))
    if code != 0:
        print("[FAIL] 数据库迁移失败", file=sys.stderr)
        raise SystemExit(code)


# --------------------------------------------------------------------------- #
# 3. 对象桶
# --------------------------------------------------------------------------- #
def ensure_buckets(strict: bool, dry_run: bool = False) -> None:
    """创建默认桶与知识库原件桶；MinIO 未配置/不可达时默认只告警。"""
    from backend.settings import get_settings

    default_bucket = os.environ.get("OPS_MINIO_BUCKET") or get_settings().minio_bucket
    buckets = list(dict.fromkeys([default_bucket, ORIGINALS_BUCKET]))
    print(f"+ MinIO 确保桶存在：{', '.join(buckets)}")
    if dry_run:
        return
    if not (os.environ.get("OPS_MINIO_ENDPOINT") or "").strip():
        print("[SKIP] 建桶：OPS_MINIO_ENDPOINT 未配置")
        return

    from backend.core.infrastructure.minio.client import ArtifactStore

    for bucket in buckets:
        try:
            ArtifactStore(bucket).ensure_bucket()
            print(f"[OK]   建桶：{bucket}")
        except Exception as exc:  # noqa: BLE001 - 建桶失败不应阻断 API 启动
            if strict:
                print(f"[FAIL] 建桶 {bucket} 失败：{_first_line(exc)}", file=sys.stderr)
                raise SystemExit(1) from exc
            print(f"[WARN] 建桶 {bucket} 失败（可稍后在页面重试）：{_first_line(exc)}")


# --------------------------------------------------------------------------- #
# 4. 管理员
# --------------------------------------------------------------------------- #
def seed_admin(username: str, password: str, reset: bool, dry_run: bool = False) -> None:
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "seed_demo_user.py"),
        "--username",
        username,
        "--password",
        password,
    ]
    if reset:
        cmd.append("--reset-password")
    shown = ["******" if part == password else part for part in cmd]
    print("+", " ".join(shown))
    if dry_run:
        return
    code = subprocess.call(cmd, cwd=str(ROOT))
    if code != 0:
        print("[FAIL] 创建/重置管理员失败", file=sys.stderr)
        raise SystemExit(code)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ywagent 数据库初始化（建库 → 迁移 → 建桶 → 管理员，幂等）"
    )
    parser.add_argument("--env-file", default=str(ROOT / ".env"), help="环境变量文件")
    parser.add_argument("--create-db", action="store_true", help="目标库不存在时自动创建（PG/金仓）")
    parser.add_argument("--wait-db", type=int, default=0, metavar="SECONDS",
                        help="等待数据库可连接的最长秒数（0 表示不等待）")
    parser.add_argument("--skip-migrate", action="store_true", help="跳过 alembic upgrade head")
    parser.add_argument("--skip-buckets", action="store_true", help="跳过 MinIO 建桶")
    parser.add_argument("--strict-buckets", action="store_true", help="建桶失败时以非零码退出")
    parser.add_argument("--skip-admin", action="store_true", help="跳过管理员创建")
    parser.add_argument("--admin-username", default="admin")
    parser.add_argument("--admin-password", default="", help="管理员口令（缺省随机生成并打印一次）")
    parser.add_argument("--reset-admin-password", action="store_true",
                        help="管理员已存在时强制重置口令（会使旧会话失效）")
    parser.add_argument("--dry-run", action="store_true", help="只打印将执行的步骤")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    loaded = load_env_file(Path(args.env_file))
    print(f"env file: {args.env_file}（载入 {loaded} 项，已存在的环境变量优先）")
    for name in ("OPS_DB_DSN", "OPS_REDIS_URL", "OPS_MINIO_ENDPOINT", "OPS_NEO4J_URI", "OPS_MILVUS_URI"):
        state = "已配置" if os.environ.get(name, "").strip() else "未配置"
        print(f"  - {name}: {state}")

    dsn = os.environ.get("OPS_DB_DSN", "").strip()
    if not dsn:
        print("[FAIL] OPS_DB_DSN 未配置；请先准备 .env", file=sys.stderr)
        return 2

    print("\n== 1/4 数据库 ==")
    if args.create_db:
        if args.dry_run:
            print("+ 目标库不存在时执行 CREATE DATABASE（PG/金仓）")
        else:
            create_database_if_missing(dsn)
    else:
        print("[SKIP] 建库：未指定 --create-db")
    if not args.dry_run:
        wait_for_db(dsn, args.wait_db)

    print("\n== 2/4 迁移 ==")
    if args.skip_migrate:
        print("[SKIP] 迁移：--skip-migrate")
    else:
        run_migrations(args.dry_run)

    print("\n== 3/4 对象存储 ==")
    if args.skip_buckets:
        print("[SKIP] 建桶：--skip-buckets")
    else:
        ensure_buckets(args.strict_buckets, args.dry_run)

    print("\n== 4/4 管理员 ==")
    password = ""
    generated = False
    if args.skip_admin:
        print("[SKIP] 管理员：--skip-admin")
    else:
        password = args.admin_password or os.environ.get("OPS_ADMIN_PASSWORD", "").strip()
        if not password:
            password = secrets.token_urlsafe(12)
            generated = True
        if len(password) < MIN_ADMIN_PASSWORD_LEN:
            print(f"[FAIL] 管理员口令至少 {MIN_ADMIN_PASSWORD_LEN} 位", file=sys.stderr)
            return 2
        seed_admin(args.admin_username, password, args.reset_admin_password, args.dry_run)

    print("\n== 完成 ==")
    if args.dry_run:
        print("dry-run：未写入任何数据。")
        return 0
    if generated:
        print(f"管理员初始口令（仅本次显示，请立即修改）：{args.admin_username} / {password}")
    elif not args.skip_admin:
        print("管理员口令沿用传入值，未回显。")
    print("下一步：")
    print("  1) python scripts/deploy.py check --env-file <env>   # 复核连通性与迁移版本")
    print("  2) systemctl restart ywops-api ywops-worker         # 或直接启动 API/Worker")
    print("  3) 浏览器登录后修改管理员口令")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
