# -*- coding: utf-8 -*-
"""Item71 收口：服务重启后孤儿 RUNNING run/node 自动收敛 + 终态关闭残留节点。

使用内存 SQLite 构造 agent_run/agent_node_run，不连接/写入业务库。
"""

from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


def _runtime_and_sm():
    from backend.agent.models import AgentBase
    from backend.agent.runtime.runtime import AgentRuntime
    from backend.agent.sse.bus import SseBus

    engine = create_engine("sqlite://")
    AgentBase.metadata.create_all(engine)
    sm = sessionmaker(bind=engine, expire_on_commit=False)
    runtime = AgentRuntime(sm, SseBus(), None, object())
    return runtime, sm, engine


def test_recover_orphan_runs_marks_running_run_and_node_failed() -> None:
    from backend.agent.models import AgentNodeRun, AgentRun

    runtime, sm, engine = _runtime_and_sm()
    try:
        with sm() as s, s.begin():
            s.add_all([
                AgentRun(run_id=101, public_id="TESTORPH000000000000000101",
                         capability="AUTO", status="RUNNING", perm_version=1,
                         sse_last_seq=0, lease_owner="old-api",
                         created_by="pytest-item71-orphan"),
                AgentRun(run_id=102, public_id="TESTORPH000000000000000102",
                         capability="AUTO", status="RUNNING", perm_version=1,
                         sse_last_seq=0, lease_owner="other",
                         created_by="pytest-item71-orphan"),
                AgentNodeRun(node_run_id=201, run_id=101, node_id="artifact_generate",
                             attempt=1, status="RUNNING",
                             created_by="pytest-item71-orphan"),
                AgentNodeRun(node_run_id=202, run_id=102, node_id="artifact_generate",
                             attempt=1, status="RUNNING",
                             created_by="pytest-item71-orphan"),
            ])

        # 仅传测试 run_ids，模拟限定范围收敛
        result = runtime.recover_orphan_runs(run_ids=[101, 102])
        assert result == {"runs": 2, "nodes": 2}

        with sm() as s:
            r1 = s.get(AgentRun, 101)
            r2 = s.get(AgentRun, 102)
            n1 = s.get(AgentNodeRun, 201)
            n2 = s.get(AgentNodeRun, 202)
            for r in (r1, r2):
                assert r.status == "FAILED" and r.finished_at is not None
                assert r.lease_owner is None and r.lease_until is None
                assert str((r.error_json or {}).get("code")) == "AGENT-1420"
            for n in (n1, n2):
                assert n.status == "FAILED" and n.ended_at is not None
                assert str((n.error_json or {}).get("code")) == "AGENT-1420"

        # 再次收敛（幂等）不再命中 RUNNING 行
        assert runtime.recover_orphan_runs(run_ids=[101, 102]) == {"runs": 0, "nodes": 0}
    finally:
        engine.dispose()


def test_recover_orphan_runs_closes_running_node_under_terminal_run() -> None:
    """取消/失败终态 run 下残留的 RUNNING 节点也应在启动收敛时关闭。"""
    from backend.agent.models import AgentNodeRun, AgentRun

    runtime, sm, engine = _runtime_and_sm()
    try:
        with sm() as s, s.begin():
            s.add_all([
                AgentRun(run_id=103, public_id="TESTORPH000000000000000103",
                         capability="AUTO", status="CANCELED", perm_version=1,
                         sse_last_seq=0, created_by="pytest-item71-orphan"),
                AgentNodeRun(node_run_id=203, run_id=103, node_id="artifact_generate",
                             attempt=1, status="RUNNING",
                             created_by="pytest-item71-orphan"),
            ])

        assert runtime.recover_orphan_runs(run_ids=[103]) == {"runs": 0, "nodes": 1}
        with sm() as s:
            n = s.get(AgentNodeRun, 203)
            assert n.status == "FAILED" and n.ended_at is not None
            assert str((n.error_json or {}).get("code")) == "AGENT-1420"
    finally:
        engine.dispose()


def test_mark_terminal_closes_leftover_running_node() -> None:
    from backend.agent.models import AgentNodeRun, AgentRun

    runtime, sm, engine = _runtime_and_sm()
    try:
        with sm() as s, s.begin():
            s.add_all([
                AgentRun(run_id=104, public_id="TESTORPH000000000000000104",
                         capability="AUTO", status="RUNNING", perm_version=1,
                         sse_last_seq=0, created_by="pytest-item71-orphan"),
                AgentNodeRun(node_run_id=204, run_id=104, node_id="artifact_generate",
                             attempt=1, status="RUNNING",
                             created_by="pytest-item71-orphan"),
            ])

        runtime._mark_terminal(104, "CANCELED", cancel_reason="USER")
        with sm() as s:
            r = s.execute(select(AgentRun).where(AgentRun.run_id == 104)).scalar_one()
            n = s.execute(
                select(AgentNodeRun).where(AgentNodeRun.run_id == 104)
            ).scalar_one()
            assert r.status == "CANCELED" and r.cancel_reason == "USER"
            assert n.status == "FAILED" and n.ended_at is not None
            assert str((n.error_json or {}).get("code")) == "AGENT-1420"
    finally:
        engine.dispose()
