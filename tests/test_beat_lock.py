"""M0-TK-08 beat 单活分布式锁单测（06 §13.10 运行约定）。

覆盖：同任务第二实例跳过、结束后释放、TTL = 周期×2、按 token 释放不误删、
非周期任务不受锁影响、ContextTask 自动接入。
"""

from __future__ import annotations

import pytest

from backend.core.workers.base import ContextTask
from backend.core.workers.beat_lock import (
    _release,
    beat_single_active,
    reset_beat_lock_client,
    set_beat_lock_client,
)


class FakeRedis:
    """最小 Redis 语义（SET NX EX / EVAL 比对删除）。"""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        if ex is not None:
            self.ttls[key] = int(ex)
        return True

    def get(self, key):
        return self.data.get(key)

    def delete(self, key):
        self.data.pop(key, None)

    def eval(self, script, numkeys, key, token):
        if self.data.get(key) == token:
            self.data.pop(key, None)
            return 1
        return 0


@pytest.fixture()
def fake_redis():
    client = FakeRedis()
    set_beat_lock_client(client)
    yield client
    reset_beat_lock_client()


def test_second_instance_skipped_and_lock_released(fake_redis):
    with beat_single_active("job.pending_rescan", 60) as first:
        assert first is True
        assert fake_redis.ttls["lock:beat:job.pending_rescan"] == 120  # 周期 × 2
        with beat_single_active("job.pending_rescan", 60) as second:
            assert second is False
    assert "lock:beat:job.pending_rescan" not in fake_redis.data
    with beat_single_active("job.pending_rescan", 60) as third:
        assert third is True


def test_release_only_own_token(fake_redis):
    key = "lock:beat:job.retry_due"
    fake_redis.set(key, "other-instance", nx=True, ex=60)
    _release(fake_redis, key, "my-token")
    assert fake_redis.data[key] == "other-instance"  # 不误删他人锁


class _BeatTask(ContextTask):
    name = "job.pending_rescan"

    def run(self):
        return "ran"


class _NonBeatTask(ContextTask):
    name = "job.execute"

    def run(self):
        return "ran"


def _call(cls):
    from backend.core.workers.celery_app import celery_app

    task = cls()
    task.bind(celery_app)
    return task()


def test_context_task_auto_single_active(fake_redis):
    assert _call(_BeatTask) == "ran"
    fake_redis.set("lock:beat:job.pending_rescan", "other", nx=True, ex=120)
    skipped = _call(_BeatTask)
    assert skipped == {"skipped": True, "reason": "beat_lock_held",
                       "task": "job.pending_rescan"}
    # 非周期任务不经锁，照常执行
    assert _call(_NonBeatTask) == "ran"
