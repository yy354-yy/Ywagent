"""部署自检与辅助脚本（Ywagent 2.0）。

按 docs/部署指南.md 的流程提供可执行子命令：

  python scripts/deploy.py check                  # 校验前置条件与组件连通性（不写任何数据）
  python scripts/deploy.py check --env-file .env  # 指定环境变量文件
  python scripts/deploy.py migrate                # alembic upgrade head
  python scripts/deploy.py build-web              # 前端 npm install + npm run build
  python scripts/deploy.py seed-admin --password '...'   # 创建/重置管理员

check 只读：做连接探测与版本比对，不改库、不改配置。
输出不含凭据明文。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK, WARN, FAIL = "OK", "WARN", "FAIL"

REQUIRED_ENV = (
    "OPS_DB_DSN",
    "OPS_REDIS_URL",
    "OPS_MINIO_ENDPOINT",
    "OPS_MINIO_ACCESS_KEY",
    "OPS_MINIO_SECRET_KEY",
    "OPS_NEO4J_URI",
    "OPS_NEO4J_PASSWORD",
    "OPS_MILVUS_URI",
)

INSECURE_DEFAULTS = ("NOT-FOR-PRODUCTION",)


def load_env_file(path: Path) -> int:
    """读取 KEY=VALUE 形式的环境变量文件；已存在的环境变量优先。"""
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


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.rows.append((status, name, detail))

    def has_failure(self) -> bool:
        return any(status == FAIL for status, _, _ in self.rows)

    def render(self) -> None:
        for status, name, detail in self.rows:
            print(f"[{status:<4}] {name}" + (f"  {detail}" if detail else ""))

    def counts(self) -> tuple[int, int, int]:
        def count(state: str) -> int:
            return sum(1 for status, _, _ in self.rows if status == state)

        return count(OK), count(WARN), count(FAIL)


def _check_python(rep: Report) -> None:
    major, minor = sys.version_info[:2]
    if (major, minor) >= (3, 11):
        rep.add(OK, "python", f"{major}.{minor}.{sys.version_info.micro}")
    else:
        rep.add(FAIL, "python", f"{major}.{minor} 低于 requires-python >=3.11")


def _check_env(rep: Report, names: Iterable[str]) -> None:
    for name in names:
        value = os.environ.get(name, "").strip()
        if not value:
            rep.add(FAIL, f"env {name}", "未配置")
            continue
        if any(marker in value for marker in INSECURE_DEFAULTS):
            rep.add(FAIL, f"env {name}", "仍是开发默认值，必须替换")
            continue
        rep.add(OK, f"env {name}")


def _check_db(rep: Report) -> None:
    dsn = os.environ.get("OPS_DB_DSN", "").strip()
    if not dsn:
        return
    try:
        from sqlalchemy import text

        from backend.shared.persistence.base import create_engine_and_sessionmaker

        engine, _ = create_engine_and_sessionmaker(dsn)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        rep.add(OK, "postgres/kingbase", "连接成功")
    except Exception as exc:  # noqa: BLE001 - 部署自检要把失败原因原样报出
        rep.add(FAIL, "postgres/kingbase", str(exc).splitlines()[0][:160])
        return

    try:
        from alembic.config import Config
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory

        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "backend" / "core" / "migrations"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
        if current == head:
            rep.add(OK, "db migration", f"已是 head ({current})")
        elif current is None:
            rep.add(FAIL, "db migration", f"库未迁移；执行 deploy.py migrate 到 {head}")
        else:
            rep.add(FAIL, "db migration", f"当前 {current}，目标 {head}；执行 deploy.py migrate")
    except Exception as exc:  # noqa: BLE001
        rep.add(WARN, "db migration", f"无法比对版本：{str(exc).splitlines()[0][:120]}")


def _check_redis(rep: Report) -> None:
    url = os.environ.get("OPS_REDIS_URL", "").strip()
    if not url:
        return
    try:
        import redis

        client = redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5)
        client.ping()
        rep.add(OK, "redis", "PING 成功")
    except Exception as exc:  # noqa: BLE001
        rep.add(FAIL, "redis", str(exc).splitlines()[0][:160])


def _check_minio(rep: Report) -> None:
    endpoint = os.environ.get("OPS_MINIO_ENDPOINT", "").strip()
    if not endpoint:
        return
    try:
        import httpx

        resp = httpx.get(endpoint.rstrip("/") + "/minio/health/live", timeout=5)
        if resp.status_code == 200:
            rep.add(OK, "minio", "health/live 200")
        else:
            rep.add(FAIL, "minio", f"health/live {resp.status_code}")
    except Exception as exc:  # noqa: BLE001
        rep.add(FAIL, "minio", str(exc).splitlines()[0][:160])


def _check_neo4j(rep: Report) -> None:
    uri = os.environ.get("OPS_NEO4J_URI", "").strip()
    password = os.environ.get("OPS_NEO4J_PASSWORD", "").strip()
    if not uri or not password:
        return
    try:
        from neo4j import GraphDatabase

        driver = GraphDatabase.driver(
            uri,
            auth=(os.environ.get("OPS_NEO4J_USER", "neo4j"), password),
            connection_timeout=5,
        )
        try:
            driver.verify_connectivity()
            rep.add(OK, "neo4j", "verify_connectivity 成功")
        finally:
            driver.close()
    except Exception as exc:  # noqa: BLE001
        rep.add(FAIL, "neo4j", str(exc).splitlines()[0][:160])


def _check_milvus(rep: Report) -> None:
    uri = os.environ.get("OPS_MILVUS_URI", "").strip()
    if not uri:
        return
    try:
        import warnings

        from pymilvus import MilvusClient

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            client = MilvusClient(uri=uri, timeout=5)
            client.list_collections()
            client.close()
        rep.add(OK, "milvus", "连接成功")
    except Exception as exc:  # noqa: BLE001
        rep.add(FAIL, "milvus", str(exc).splitlines()[0][:160])


def _check_node(rep: Report) -> None:
    node = shutil.which("node")
    npm = shutil.which("npm")
    if node:
        try:
            version = subprocess.run(
                [node, "--version"], capture_output=True, text=True, timeout=15, check=False
            ).stdout.strip()
            rep.add(OK, "node", version)
        except Exception as exc:  # noqa: BLE001
            rep.add(WARN, "node", str(exc)[:120])
    else:
        rep.add(WARN, "node", "未安装；只部署后端时可忽略")
    if npm:
        rep.add(OK, "npm", shutil.which("npm") or "")
    else:
        rep.add(WARN, "npm", "未安装；无法构建前端")

    frontend = ROOT / "frontend"
    if (frontend / "package.json").exists() and not (frontend / "package-lock.json").exists():
        rep.add(WARN, "frontend lockfile", "没有 package-lock.json，构建将使用 npm install")


def _check_egress(rep: Report) -> None:
    value = os.environ.get("OPS_EGRESS_PRIVATE_ALLOW", "").strip()
    if value:
        rep.add(OK, "env OPS_EGRESS_PRIVATE_ALLOW")
    else:
        rep.add(
            WARN,
            "env OPS_EGRESS_PRIVATE_ALLOW",
            "为空时私网数据源/模型一律拒绝（fail-closed），内网部署需按网段配置",
        )


def cmd_check(args: argparse.Namespace) -> int:
    loaded = load_env_file(Path(args.env_file))
    print(f"env file: {args.env_file}（载入 {loaded} 项，已存在的环境变量优先）\n")

    rep = Report()
    _check_python(rep)
    _check_env(rep, REQUIRED_ENV)
    _check_env(rep, ("OPS_JWT_SECRET", "OPS_MASTER_KEY"))
    _check_egress(rep)
    _check_db(rep)
    _check_redis(rep)
    _check_minio(rep)
    _check_neo4j(rep)
    _check_milvus(rep)
    _check_node(rep)
    rep.render()

    ok, warn, fail = rep.counts()
    print(f"\n合计：OK {ok} / WARN {warn} / FAIL {fail}")
    if fail:
        print("存在 FAIL 项，按提示修正后重跑。")
        return 1
    print("前置检查通过。下一步：deploy.py migrate → 启动 API/Worker → deploy.py build-web")
    return 0


def _run(cmd: list[str], cwd: Path) -> int:
    print("+", " ".join(cmd), f"(cwd={cwd})")
    return subprocess.call(cmd, cwd=str(cwd))


def cmd_migrate(args: argparse.Namespace) -> int:
    load_env_file(Path(args.env_file))
    return _run([sys.executable, "-m", "alembic", "upgrade", "head"], ROOT)


def cmd_build_web(args: argparse.Namespace) -> int:
    frontend = ROOT / "frontend"
    install = ["npm", "ci"] if (frontend / "package-lock.json").exists() else ["npm", "install"]
    code = _run(install, frontend)
    if code != 0:
        return code
    return _run(["npm", "run", "build"], frontend)


def cmd_seed_admin(args: argparse.Namespace) -> int:
    load_env_file(Path(args.env_file))
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "seed_demo_user.py"),
        "--username",
        args.username,
        "--password",
        args.password,
    ]
    if args.reset_password:
        cmd.append("--reset-password")
    return _run(cmd, ROOT)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ywagent 部署自检与辅助脚本")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="校验部署前置条件（只读）")
    check.add_argument("--env-file", default=str(ROOT / ".env"))
    check.set_defaults(func=cmd_check)

    migrate = sub.add_parser("migrate", help="执行 alembic upgrade head")
    migrate.add_argument("--env-file", default=str(ROOT / ".env"))
    migrate.set_defaults(func=cmd_migrate)

    build = sub.add_parser("build-web", help="构建前端 dist")
    build.set_defaults(func=cmd_build_web)

    seed = sub.add_parser("seed-admin", help="创建/重置管理员")
    seed.add_argument("--env-file", default=str(ROOT / ".env"))
    seed.add_argument("--username", default="admin")
    seed.add_argument("--password", required=True)
    seed.add_argument("--reset-password", action="store_true")
    seed.set_defaults(func=cmd_seed_admin)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
