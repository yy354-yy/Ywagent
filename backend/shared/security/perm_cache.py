"""权限快照缓存（M0-ID-04 / 03 §20）：perm_version 键控、TTL 3s、deny-only。

- deny-only（02 §4.3）：本缓存只保存「权威查询成功」的结果；
  权威查询失败时调用方必须拒绝，禁止用旧快照放行（deps.require_permission 落实）。
- Redis 不可用时降级为进程内 TTL 缓存；`invalidate(user_id)` 为广播接口预留位
  （Redis pub/sub 接入后在此发布，多进程部署时各进程订阅失效）。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

DEFAULT_TTL_S = 3.0

_lock = threading.Lock()
_store: dict[str, tuple[float, "PermSnapshot"]] = {}
_broadcast_hook: "callable[[str], None] | None" = None


@dataclass(frozen=True)
class PermSnapshot:
    """一次权威查询得到的权限快照（03 §20 resolve 返回）。"""

    user_id: int
    perm_version: int
    permission_codes: frozenset[str] = field(default_factory=frozenset)
    roles: tuple[str, ...] = ()


def get(user_id: int) -> PermSnapshot | None:
    """取未过期快照；无/过期返回 None（调用方走权威查询）。"""
    now = time.monotonic()
    with _lock:
        entry = _store.get(str(user_id))
        if entry is None:
            return None
        expires_at, snap = entry
        if now >= expires_at:
            _store.pop(str(user_id), None)
            return None
        return snap


def put(snapshot: PermSnapshot, ttl_s: float = DEFAULT_TTL_S) -> None:
    """缓存一次权威查询成功的结果（仅成功结果入缓存 —— deny-only 前提）。"""
    with _lock:
        _store[str(snapshot.user_id)] = (time.monotonic() + ttl_s, snapshot)


def invalidate(user_id: int) -> None:
    """失效单用户缓存（本进程），并触发广播钩子（多进程广播预留）。"""
    with _lock:
        _store.pop(str(user_id), None)
    if _broadcast_hook is not None:
        _broadcast_hook(str(user_id))


def clear() -> None:
    """清空进程内缓存（测试用）。"""
    with _lock:
        _store.clear()
