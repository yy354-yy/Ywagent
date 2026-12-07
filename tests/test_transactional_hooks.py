"""@transactional 的 after_commit 钩子（TaskEngine/Outbox 投递依赖）。

回归背景：钩子登记在 session.info["after_commit"]，但事务包装器此前从未执行，
导致 API 内 submit 的 job 永远 PENDING、Celery 从未收到任务（知识入库卡 UPLOADED）。
"""

from __future__ import annotations

import pytest

from backend.shared.persistence.base import current_session, transactional

pytestmark = pytest.mark.usefixtures("kingbase_engine")


def test_after_commit_hooks_run_on_success() -> None:
    calls: list[str] = []

    @transactional()
    def _run() -> str:
        session = current_session()
        session.info.setdefault("after_commit", []).append(lambda: calls.append("a"))
        session.info.setdefault("after_commit", []).append(lambda: calls.append("b"))
        return "ok"

    assert _run() == "ok"
    assert calls == ["a", "b"]


def test_after_commit_hooks_skipped_on_rollback() -> None:
    calls: list[str] = []

    @transactional()
    def _boom() -> None:
        session = current_session()
        session.info.setdefault("after_commit", []).append(lambda: calls.append("x"))
        raise RuntimeError("rollback")

    with pytest.raises(RuntimeError):
        _boom()
    assert calls == []


def test_after_commit_hook_failure_does_not_break_caller() -> None:
    @transactional()
    def _run() -> str:
        session = current_session()

        def _bad() -> None:
            raise RuntimeError("delivery down")

        session.info.setdefault("after_commit", []).append(_bad)
        return "committed"

    assert _run() == "committed"


def test_after_commit_hooks_fire_only_at_outermost_boundary() -> None:
    calls: list[int] = []

    @transactional()
    def _inner() -> None:
        current_session().info.setdefault("after_commit", []).append(lambda: calls.append(1))

    @transactional()
    def _outer() -> None:
        _inner()
        assert calls == []          # 内层不提交、不触发
        current_session().info.setdefault("after_commit", []).append(lambda: calls.append(2))

    _outer()
    assert calls == [1, 2]
