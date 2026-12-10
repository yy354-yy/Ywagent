"""持久化基础设施（M0-DB-02/03）：engine/session 工厂、@transactional、Repository 基类、
修订号乐观锁 guarded_update（README §4.4、06 §1/§18）。

- `@transactional(propagation="REQUIRED"|"REQUIRES_NEW")`：基于 contextvar 会话栈，
  REQUIRED 无事务则开启、有则加入；REQUIRES_NEW 挂起新会话独立提交/回滚。
- `Repository`：持有 session，公共列 created_at/created_by/updated_at/updated_by
  由基类填默认（06 §1 审计列 NOT NULL 约定的代码侧兜底）。
- `guarded_update`：`UPDATE ... SET ... , revision = :expected+1
  WHERE pk = :id AND revision = :expected`，影响 0 行 →
  RevisionConflictError（COMMON-1409，06 §1.1 R5）。
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from functools import wraps
from typing import Any, Callable, TypeVar

from backend.shared.common.errors import RevisionConflictError
from backend.settings import get_settings

T = TypeVar("T")
logger = logging.getLogger(__name__)

# ---- 会话栈（contextvar，异步/线程各自独立） -------------------------------
_SESSION_STACK: ContextVar[tuple[Any, ...]] = ContextVar("_dsh_session_stack", default=())

# 默认 sessionmaker（测试可用 set_default_sessionmaker 注入；生产按 settings DSN 惰性构建）
_default_sessionmaker: Any = None


def set_default_sessionmaker(sessionmaker_: Any) -> None:
    """注入默认 sessionmaker（bootstrap 组合根 / 测试装配用）。"""
    global _default_sessionmaker
    _default_sessionmaker = sessionmaker_


def db_connect_args(dsn: str | None) -> dict:
    """PG 系（Kingbase/PostgreSQL）连接级超时参数（06 §1 通用规则补充）。

    用 libpq 的 `options` 而不是建连后 `SET`：SET 在事务里会被回滚，且对池内
    已建连接不生效。`statement_timeout`/`lock_timeout` 为 0 时不注入（沿用服务端）。
    非 PG 方言（如达梦）返回 {}，避免不支持的启动参数导致建连失败。
    """
    if not dsn or not dsn.startswith(("kingbase", "postgresql", "postgres")):
        return {}
    settings = get_settings()
    pairs: list[str] = []
    statement_ms = int(getattr(settings, "db_statement_timeout_ms", 0) or 0)
    lock_ms = int(getattr(settings, "db_lock_timeout_ms", 0) or 0)
    if statement_ms > 0:
        pairs.append(f"-c statement_timeout={statement_ms}")
    if lock_ms > 0:
        pairs.append(f"-c lock_timeout={lock_ms}")
    return {"options": " ".join(pairs)} if pairs else {}


def create_engine_and_sessionmaker(dsn: str | None = None) -> tuple[Any, Any]:
    """SQLAlchemy Engine（同步）+ sessionmaker 工厂（01 §5 步骤 3）。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    dsn = dsn or get_settings().db_dsn
    if not dsn:
        raise RuntimeError("OPS_DB_DSN 未配置，无法创建引擎")
    if dsn.startswith("kingbase"):
        # 金仓方言注册（01 §2.1 / 06 附录 A.1）：version 串解析与方言差异收口点
        import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401
    engine = create_engine(
        dsn, pool_pre_ping=True, connect_args=db_connect_args(dsn))
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _get_default_sessionmaker() -> Any:
    global _default_sessionmaker
    if _default_sessionmaker is None:
        _, sm = create_engine_and_sessionmaker()
        _default_sessionmaker = sm
    return _default_sessionmaker


def current_session() -> Any | None:
    """当前事务栈顶 session；无事务时 None。"""
    stack = _SESSION_STACK.get()
    return stack[-1] if stack else None


def transactional(propagation: str = "REQUIRED") -> Callable[[Callable[..., T]], Callable[..., T]]:
    """事务边界装饰器（REQUIRED / REQUIRES_NEW）。

    - REQUIRED：栈非空 → 直接加入当前事务（不新建 session）；
      栈空 → 开新 session + begin，正常返回提交、异常回滚并透传。
    - REQUIRES_NEW：无视栈，独立 session + begin 提交/回滚；结束后恢复外层栈。
    """
    if propagation not in ("REQUIRED", "REQUIRES_NEW"):
        raise ValueError(f"非法 propagation: {propagation}")

    def deco(fn: Callable[..., T]) -> Callable[..., T]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            stack = _SESSION_STACK.get()
            if propagation == "REQUIRED" and stack:
                return fn(*args, **kwargs)  # 加入当前事务
            sm = _get_default_sessionmaker()
            with sm() as session:
                token = _SESSION_STACK.set((session,))
                try:
                    with session.begin():
                        result = fn(*args, **kwargs)
                    # 提交后钩子（TaskEngine/Outbox 的投递登记在 session.info）：
                    # 必须在 commit 之后、session 关闭之前执行；失败不回滚已提交业务。
                    for hook in session.info.pop("after_commit", []):
                        try:
                            hook()
                        except Exception:  # noqa: BLE001
                            logger.debug("after_commit hook failed", exc_info=True)
                    return result
                finally:
                    _SESSION_STACK.reset(token)

        return wrapper

    return deco


def _pk_column(model: type) -> Any:
    """取 ORM 模型主键列（兼容 id / sys_user_id / job_id 等命名）。"""
    from sqlalchemy import inspect as sa_inspect

    mapper = sa_inspect(model)
    pks = mapper.primary_key
    if len(pks) != 1:
        raise ValueError(f"guarded_update 仅支持单列主键模型: {model.__name__}")
    return pks[0]


def guarded_update(
    session: Any,
    model: type,
    entity_id: Any,
    expected_revision: int,
    values: dict[str, Any],
) -> bool:
    """修订号乐观锁 CAS（06 §1.1 R5）：影响行数 0 → RevisionConflictError（COMMON-1409）。

    一条 UPDATE 同时完成赋值与 revision 自增校验：
    `UPDATE ... SET <values>, revision = :expected + 1 WHERE pk = :id AND revision = :expected`。
    """
    from sqlalchemy import update

    pk = _pk_column(model)
    stmt = (
        update(model)
        .where(pk == entity_id, model.revision == expected_revision)
        .values(**values, revision=expected_revision + 1)
    )
    result = session.execute(stmt)
    if result.rowcount == 0:
        raise RevisionConflictError(model.__name__, entity_id, expected_revision)
    return True


class Repository:
    """仓储基类：持有 session（默认取事务栈顶），公共审计列填默认值。

    子类声明 `model`。`add()` 在 flush 前补 created_at/created_by/
    updated_at/updated_by（存在才填，06 §1：NOT NULL 审计四列）。
    """

    model: type

    def __init__(self, session: Any | None = None) -> None:
        self.session = session or current_session()
        if self.session is None:
            raise RuntimeError("Repository 需要显式 session 或 @transactional 上下文")

    @staticmethod
    def _actor() -> str:
        from backend.shared.common.logging import request_id_var

        _ = request_id_var  # 占位：操作者来源后续接 AuthContext（03 §6）
        return "system"

    def _fill_audit_defaults(self, obj: Any) -> None:
        from backend.shared.common.timeutil import utcnow

        now = utcnow()
        actor = self._actor()
        for col, val in (
            ("created_at", now),
            ("created_by", actor),
            ("updated_at", now),
            ("updated_by", actor),
        ):
            if getattr(obj, col, None) is None and hasattr(obj, col):
                setattr(obj, col, val)

    def add(self, obj: Any) -> Any:
        """登记新增实体并填公共审计列默认值（不强制 flush，交由事务边界统一 flush）。"""
        self._fill_audit_defaults(obj)
        self.session.add(obj)
        return obj

    def touch(self, obj: Any) -> Any:
        """更新实体时刷新 updated_at/updated_by（revision 自增仍走 guarded_update）。"""
        from backend.shared.common.timeutil import utcnow

        if hasattr(obj, "updated_at"):
            obj.updated_at = utcnow()
        if hasattr(obj, "updated_by"):
            obj.updated_by = self._actor()
        return obj
