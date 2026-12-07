"""M0-DB-06 单测：Alembic 基线迁移全循环（金仓实库）。

upgrade head → downgrade base → upgrade head；结束态保留 head。
"""

from __future__ import annotations

import os

import pytest

from tests.conftest import DSN

# 破坏性开关：本用例会 downgrade base（整库重建），只能在一次性库上跑。
# 日常 `pytest tests` 必须跳过，否则会清空开发库（admin/模型供应商/数据源等）。
_ALLOW_DESTRUCTIVE = os.environ.get("OPS_ALLOW_MIGRATION_TEST") == "1"
_DESTRUCTIVE_SKIP = pytest.mark.skipif(
    not _ALLOW_DESTRUCTIVE,
    reason="迁移全循环会整库重建；仅在一次性库上设 OPS_ALLOW_MIGRATION_TEST=1 运行",
)

M2_TABLES = {
    "knowledge_document", "document_version", "chunk", "chunk_term", "knowledge_set",
    "knowledge_set_member", "agent_run", "agent_node_run", "tool_invocation", "candidate_set",
}


def _run(revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    os.environ["OPS_DB_DSN"] = DSN
    cfg = Config("alembic.ini")
    command.upgrade(cfg, revision) if revision != "base" else command.downgrade(cfg, "base")


def _tables(engine) -> set[str]:
    from sqlalchemy import inspect

    return set(inspect(engine).get_table_names())


@_DESTRUCTIVE_SKIP
@pytest.mark.usefixtures("kingbase_engine")
def test_alembic_full_cycle(kingbase_engine) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config("alembic.ini")

    # 起点回 base，确保从零可升级
    command.downgrade(cfg, "base")
    assert "job" not in _tables(kingbase_engine)

    command.upgrade(cfg, "head")
    tables = _tables(kingbase_engine)
    for t in ("sys_user", "biz_no_seq", "job", "session_state", "message", "alembic_version"):
        assert t in tables, f"缺少基线表 {t}"
    assert M2_TABLES <= tables

    # downgrade base：全部回滚
    command.downgrade(cfg, "base")
    tables = _tables(kingbase_engine)
    for t in ("sys_user", "biz_no_seq", "job", "session_state", "message"):
        assert t not in tables, f"downgrade 残留表 {t}"
    assert not M2_TABLES.intersection(tables)

    # 再升级到 head（结束态 = head）
    command.upgrade(cfg, "head")
    assert M2_TABLES | {"job", "session_state"} <= _tables(kingbase_engine)


@pytest.mark.usefixtures("kingbase_engine")
def test_baseline_constraints(kingbase_engine) -> None:
    """基线结构与关键唯一约束核对。"""
    from sqlalchemy import inspect

    insp = inspect(kingbase_engine)
    job_cols = {c["name"] for c in insp.get_columns("job")}
    assert {
        "job_id", "public_id", "biz_no", "type", "business_key", "status",
        "idempotency_key", "lease_owner", "lease_until", "heartbeat_at",
        "execution_token", "next_retry_at", "max_attempts", "attempts",
        "cancel_requested", "revision", "checkpoint_json", "error_summary",
        "side_effect_started_at", "created_at", "created_by", "updated_at", "updated_by",
    } <= job_cols

    job_ux = {i["name"] for i in insp.get_indexes("job")}
    assert "ux_job_idempotency_key" in job_ux
    msg_ux = {tuple(i["column_names"]) for i in insp.get_indexes("message")}
    assert ("session_id", "client_message_id") in msg_ux

    fks = insp.get_foreign_keys("message")
    assert any(fk["referred_table"] == "session_state" for fk in fks)
