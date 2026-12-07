"""M2-SSE-01 SseBus 单测（真 Redis redis://192.168.27.129:16379/0；TESTM2 键清理）。

覆盖：publish/replay、`0-{seq}` 显式 ID、续传语义（after_seq=N 从 N+1 开始）、
乱序/重复 seq 拒绝、缓冲过期 TTL。
"""

from __future__ import annotations

import os
import time

import pytest

REDIS_URL = os.environ.get("OPS_REDIS_URL", "redis://192.168.27.129:16379/0")


@pytest.fixture()
def redis_client():
    import redis as redis_lib

    try:
        client = redis_lib.Redis.from_url(REDIS_URL, decode_responses=True)
        client.ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Redis 不可达，跳过 SseBus 集成测试: {exc}")
    yield client
    for key in client.scan_iter("sse:run:TESTM2*"):
        client.delete(key)


def _bus(ttl_s: int | None = None, client=None):
    from backend.agent.sse.bus import SseBus

    return SseBus(redis_client=client, ttl_s=ttl_s)


def test_publish_and_replay_full(redis_client) -> None:
    bus = _bus(client=redis_client)
    run_id = f"TESTM2{int(time.time())}"
    assert bus.publish(run_id, 1, "run.started", {"capability": "QA"}) == "0-1"
    bus.publish(run_id, 2, "node.started", {"node_id": "retrieval"})
    bus.publish(run_id, 3, "text.delta", {"text": "根因分析中"})

    events = bus.replay(run_id, 0)
    assert [(e.sequence, e.event) for e in events] == [
        (1, "run.started"), (2, "node.started"), (3, "text.delta")]
    assert events[0].payload["capability"] == "QA"
    assert events[2].payload["text"] == "根因分析中"


def test_replay_after_seq_resume(redis_client) -> None:
    """Last-Event-ID: 7 → XRANGE (0-7 +，从 8 起续播（07 §4）。"""
    bus = _bus(client=redis_client)
    run_id = f"TESTM2r{int(time.time())}"
    for seq in range(1, 6):
        bus.publish(run_id, seq, "text.delta", {"text": str(seq)})
    events = bus.replay(run_id, 2)
    assert [e.sequence for e in events] == [3, 4, 5]
    assert bus.replay(run_id, 5) == []  # 已到末尾
    assert bus.replay(run_id, 10**6) == []


def test_publish_rejects_non_monotonic_seq(redis_client) -> None:
    """重复/回退 seq：Redis 拒绝 XADD，收敛为 ValueError（去重防护）。"""
    bus = _bus(client=redis_client)
    run_id = f"TESTM2d{int(time.time())}"
    bus.publish(run_id, 1, "run.started", {})
    with pytest.raises(ValueError):
        bus.publish(run_id, 1, "run.started", {})  # 完全重复
    with pytest.raises(ValueError):
        bus.publish(run_id, 0, "run.started", {})  # 回退
    # 乱序不合法，但跳跃（1→2 合法；1→5 亦合法，不回退即可）
    bus.publish(run_id, 5, "node.started", {})
    assert [e.sequence for e in bus.replay(run_id, 0)] == [1, 5]


def test_buffer_ttl_expire(redis_client) -> None:
    """缓冲过期：publish 后 EXPIRE 生效（ttl 注入 1s）。"""
    bus = _bus(ttl_s=1, client=redis_client)
    run_id = f"TESTM2e{int(time.time())}"
    bus.publish(run_id, 1, "run.started", {})
    assert redis_client.exists(bus.key(run_id))
    time.sleep(1.3)
    assert not redis_client.exists(bus.key(run_id))  # 过期 → replay 为空（三场景语义）
    assert bus.replay(run_id, 0) == []


def test_default_ttl_from_settings() -> None:
    from backend.agent.sse.bus import SseBus
    from backend.settings import get_settings

    bus = SseBus()
    assert bus._ttl() == get_settings().sse_buffer_ttl_s  # 默认 3600（1h，settings 可配）
    bus2 = SseBus(ttl_s=1800)
    assert bus2._ttl() == 1800  # 终态后 1800s 收紧口径（07 §4）
