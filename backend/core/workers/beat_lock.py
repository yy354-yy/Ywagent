"""beat 周期任务单活分布式锁（M0-TK-08；06 §13.10 运行约定）。

约定：全部周期任务 single_active，Redis 锁 `lock:beat:{任务码}`，TTL = 周期 × 2
（兜底：进程崩溃后锁自动过期，不会被永久占用）。任务结束时按 token 比对释放，
避免误删其他实例刚获取的锁。

接入方式：`ContextTask.__call__` 按 Celery 任务名查 BEAT_REGISTRY，若登记为
周期任务则自动获取锁；同一周期内另一个 beat 实例直接跳过（返回 skipped 结果，
不执行业务扫描）。Redis 未配置/不可达时降级为放行并记 warning——单机开发与
单元测试不因基础设施缺失而阻塞，生产部署必须配置 Redis（TECH_STACK）。

测试注入：`set_beat_lock_client(fake)` 可替换客户端；`reset_beat_lock_client()`
恢复默认（测试清理用）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_PERIOD_S = 300
_RELEASE_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) else return 0 end"
)

_client: Any = None


def set_beat_lock_client(client: Any) -> None:
    """注入 Redis 客户端（测试/组合根；None 表示恢复默认工厂）。"""
    global _client
    _client = client


def reset_beat_lock_client() -> None:
    set_beat_lock_client(None)


def _get_client() -> Any:
    """取 Redis 客户端；未配置 Redis 返回 None（调用方降级放行）。"""
    global _client
    if _client is not None:
        return _client
    try:
        from backend.settings import get_settings

        url = get_settings().redis_url
        if not url:
            return None
        import redis as redis_lib

        _client = redis_lib.Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=3, socket_timeout=3)
        return _client
    except Exception:
        logger.warning("beat lock: Redis 不可用，周期任务单活锁降级放行", exc_info=True)
        return None


def _release(client: Any, key: str, token: str) -> None:
    try:
        client.eval(_RELEASE_LUA, 1, key, token)
    except Exception:
        logger.debug("beat lock release failed key=%s", key, exc_info=True)


@contextmanager
def beat_single_active(task_code: str, period_s: int = DEFAULT_PERIOD_S) -> Iterator[bool]:
    """获取 `lock:beat:{task_code}`；yield True=本实例执行，False=其他实例在跑。"""
    client = _get_client()
    if client is None:
        yield True
        return
    key = f"lock:beat:{task_code}"
    token = uuid.uuid4().hex
    ttl = max(int(period_s or DEFAULT_PERIOD_S) * 2, 5)
    try:
        acquired = bool(client.set(key, token, nx=True, ex=ttl))
    except Exception:
        logger.warning("beat lock acquire failed task=%s（降级放行）", task_code, exc_info=True)
        yield True
        return
    if not acquired:
        logger.info("beat lock held task=%s（本实例跳过）", task_code)
        yield False
        return
    try:
        yield True
    finally:
        _release(client, key, token)
