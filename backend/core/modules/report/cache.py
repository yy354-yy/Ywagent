"""报表结果缓存（M3-09；03 §18：结果缓存在 Redis，键按资产范围与 perm_version 分）。

- 只缓存成功计算结果；报表是周期聚合，TTL 取短值（默认 30s）避免数据陈旧；
- Redis 不可用（未配置/连接失败）时直接跳过缓存，降级为实时计算，不阻断报表；
- 键结构：report:cache:{code}:{scope_hash}:{perm_version}:{start}:{end}
  scope_hash = sha1(json({business,environment}))，保证不同资产范围不串结果。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_TTL_S = 30

_lock = threading.Lock()
_client: Any = None
_client_ready = False


def _get_client() -> Any:
    """惰性创建 Redis 客户端；不可用返回 None（连接失败后不再重试，避免每请求阻塞）。"""
    global _client, _client_ready
    if _client_ready:
        return _client
    with _lock:
        if _client_ready:
            return _client
        try:
            import redis as redis_lib

            from backend.settings import get_settings

            url = get_settings().redis_url
            if not url:
                _client, _client_ready = None, True
                return None
            client = redis_lib.Redis.from_url(
                url, socket_connect_timeout=0.5, socket_timeout=0.5
            )
            client.ping()
            _client, _client_ready = client, True
        except Exception as exc:  # noqa: BLE001 —— 缓存是不可用即降级的外围能力
            logger.debug("report cache disabled: %s", exc)
            _client, _client_ready = None, True
    return _client


def reset() -> None:
    """重置进程内缓存客户端（测试用）。"""
    global _client, _client_ready
    with _lock:
        _client, _client_ready = None, False


def scope_hash(*, business: str | None, environment: str | None) -> str:
    raw = json.dumps(
        {"business": business, "environment": environment},
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def make_key(
    code: str, *, scope: str, perm_version: int, start: str, end: str
) -> str:
    return f"report:cache:{code}:{scope}:{int(perm_version)}:{start}:{end}"


def get_json(key: str) -> dict | None:
    client = _get_client()
    if client is None:
        return None
    try:
        raw = client.get(key)
    except Exception as exc:  # noqa: BLE001
        logger.debug("report cache get failed: %s", exc)
        return None
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def set_json(key: str, payload: dict, ttl_s: int = DEFAULT_TTL_S) -> None:
    client = _get_client()
    if client is None:
        return
    try:
        client.set(key, json.dumps(payload, ensure_ascii=False), ex=max(1, int(ttl_s)))
    except Exception as exc:  # noqa: BLE001
        logger.debug("report cache set failed: %s", exc)
