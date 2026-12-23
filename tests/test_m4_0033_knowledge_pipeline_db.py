"""m4_0033 知识流水线：金仓数据库/服务集成测试（默认按 DB 写门禁跳过）。

覆盖：迁移表列/索引/默认流水线种子、Service CRUD/CAS/唯一性/审计。
本文件不写远端库：只有测试 DB 写门禁显式开启时才执行，并在结束时清理测试数据。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from backend.core.modules.knowledge.models import (
    KnowledgePipeline,
    KnowledgePipelineRun,
)
from backend.core.modules.knowledge.service import KnowledgeService
from backend.shared.common.errors import ApiError

pytestmark = pytest.mark.usefixtures("kingbase_engine")
OP_PREFIX = "TESTKP"


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def test_m4_0033_schema_columns_indexes_and_default_seed(sessionmaker_):
    with sessionmaker_() as db:
        columns = {}
        for table in ("knowledge_pipeline", "knowledge_pipeline_run"):
            columns[table] = set(db.execute(text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t"
            ), {"t": table}).scalars().all())
        assert columns["knowledge_pipeline"] == {
            c.name for c in KnowledgePipeline.__table__.columns}
        assert columns["knowledge_pipeline_run"] == {
            c.name for c in KnowledgePipelineRun.__table__.columns}

        indexes = {
            row[0] for row in db.execute(text(
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename IN "
                "('knowledge_pipeline', 'knowledge_pipeline_run')"
            )).all()
        }
        assert {
            "ix_knowledge_pipeline_status",
            "ix_knowledge_pipeline_run_pipeline_id",
            "ix_knowledge_pipeline_run_document_id",
            "ix_knowledge_pipeline_run_doc_version_id",
            "ix_knowledge_pipeline_run_status",
        } <= indexes
        row = db.execute(text(
            "SELECT public_id, name, description, model_route_key, enabled, "
            "is_default, policy_json, status, revision, created_by, updated_by "
            "FROM public.knowledge_pipeline "
            "WHERE public_id = 'kp_default_000000000000001'"
        )).mappings().one()
        versions = set(db.execute(text(
            "SELECT version_num FROM public.alembic_version")).scalars().all())
    policy = row["policy_json"]
    if isinstance(policy, str):
        policy = json.loads(policy)
    assert row["public_id"] == "kp_default_000000000000001"
    assert row["name"] == "默认知识流水线"
    assert row["model_route_key"] is None
    assert row["enabled"] is True and row["is_default"] is True
    assert row["status"] == "ACTIVE"
    # 开箱可用：种子必须带完整 nested canonical 策略（默认 128/0/512、回退 FALLBACK）
    assert isinstance(policy, dict) and policy != {}
    assert policy["allowed_modes"] and policy["defaults"]["chunk_size"] == 128
    assert policy["defaults"]["overlap"] == 0
    assert policy["defaults"]["parent_size"] == 512
    assert policy["bounds"]["chunk_size_min"] == 32
    assert policy["bounds"]["chunk_size_max"] == 4096
    assert policy["bounds"]["parent_size_min"] == 32
    assert policy["bounds"]["parent_size_max"] == 32768
    assert policy["bounds"]["overlap_max_ratio"] == 0.5
    assert policy["bounds"]["separator_max_length"] == 8
    assert policy["llm_failure_policy"] == "FALLBACK"
    assert int(row["revision"]) == 1
    assert row["created_by"] == "system" and row["updated_by"] == "system"
    assert "m4_0033_knowledge_pipeline" in versions


def test_m4_0033_service_crud_cas_permission_and_audit(kingbase_engine, sessionmaker_):
    svc = KnowledgeService()
    sfx = _uid()
    operator = f"{OP_PREFIX}-{sfx}"
    name = f"{OP_PREFIX}-pipeline-{sfx}"
    pipeline_id = None
    try:
        with sessionmaker_() as db, db.begin():
            created = svc.create_pipeline(
                db, name=name, description="dB 集成", created_by=operator,
                policy={"allowed_modes": ["GENERAL"], "chunk_size_min": 64})
            pipeline_id = int(created["pipeline_id"])
            assert created["revision"] == 1
            assert created["enabled"] is True and created["status"] == "ACTIVE"
            assert created["policy"]["allowed_modes"] == ["GENERAL"]

        # 名称唯一冲突
        with sessionmaker_() as db:
            with pytest.raises(ApiError) as exc:
                svc.create_pipeline(db, name=name, created_by=operator)
            assert exc.value.code == "COMMON-1409"
            assert exc.value.details["reason"] == "name_exists"

        # CAS 冲突：期望版本与当前不一致
        with sessionmaker_() as db:
            with pytest.raises(ApiError) as exc:
                svc.update_pipeline(
                    db, pipeline_id, patch={"description": "x"},
                    expected_revision=99, updated_by=operator)
            assert exc.value.code == "COMMON-1409"
            assert exc.value.details["current_revision"] == 1

        with sessionmaker_() as db, db.begin():
            updated = svc.update_pipeline(
                db, pipeline_id, patch={"description": "更新", "enabled": False},
                expected_revision=1, updated_by=operator)
            assert updated["revision"] == 2
            assert updated["enabled"] is False and updated["status"] == "DISABLED"

        with sessionmaker_() as db:
            with pytest.raises(ApiError) as exc:
                svc.update_pipeline(
                    db, pipeline_id, patch={"description": "并发"},
                    expected_revision=1, updated_by=operator)
            assert exc.value.code == "COMMON-1409"
            assert exc.value.details["current_revision"] == 2

        with sessionmaker_() as db:
            got = svc.get_pipeline(db, pipeline_id)
            opts = svc.pipeline_options(db)
            runs = svc.list_pipeline_runs(db, pipeline_id=pipeline_id)
        assert got["name"] == name and got["revision"] == 2
        assert got["status"] == "DISABLED"
        assert any(r["route_key"] is None for r in opts["model_routes"])
        assert runs["total"] == 0 and runs["items"] == []

        with sessionmaker_() as db:
            events = list(db.execute(text(
                "SELECT event_code, created_by FROM public.audit_log "
                "WHERE created_by = :op ORDER BY audit_id"
            ), {"op": operator}).all())
        assert [e[0] for e in events] == [
            "knowledge_pipeline_created", "knowledge_pipeline_updated"]
    finally:
        with kingbase_engine.begin() as conn:
            conn.execute(text(
                "DELETE FROM public.audit_log WHERE created_by = :op"),
                {"op": operator})
            if pipeline_id is not None:
                conn.execute(text(
                    "DELETE FROM public.knowledge_pipeline_run "
                    "WHERE pipeline_id = :pid"), {"pid": pipeline_id})
                conn.execute(text(
                    "DELETE FROM public.knowledge_pipeline "
                    "WHERE pipeline_id = :pid"), {"pid": pipeline_id})


def test_m4_0033_failed_run_resume_supports_worker_auto_retry(kingbase_engine, sessionmaker_):
    """P0-3 真实库状态机：RUNNING→FAILED（mark terminal）→自动重试 resume→RUNNING。"""
    from backend.core.modules.knowledge.pipeline import (
        mark_pipeline_run_failed,
        resume_pipeline_run,
    )

    sfx = _uid()
    op = f"{OP_PREFIX}-run-{sfx}"
    run_id = None
    vid = 990000000 + int(sfx, 16) % 1000000
    try:
        with sessionmaker_() as db, db.begin():
            run = KnowledgePipelineRun(
                public_id=f"TESTRUN{sfx}"[:26], pipeline_id=1,
                pipeline_revision=1, document_id=vid, doc_version_id=vid,
                job_id=None, generation=1, trigger="UPLOAD", status="RUNNING",
                stage="PARSE", decision_json={}, chunk_config_json={},
                revision=1, created_by=op, updated_by=op)
            db.add(run)
            db.flush()
            run_id = int(run.run_id)

        mark_pipeline_run_failed(run_id, vid, "KB-1001", "transient boom")
        with sessionmaker_() as db:
            failed = db.get(KnowledgePipelineRun, run_id)
            assert failed.status == "FAILED"
            assert failed.error_code == "KB-1001"
            assert failed.error_summary and "transient boom" in failed.error_summary
            assert failed.finished_at is not None
            assert int(failed.revision) == 2

        # 版本不匹配不恢复
        assert resume_pipeline_run(run_id, vid + 1) is False
        # 自动重试入口：恢复 RUNNING 并清错误/结束时间，后续阶段回写才会继续生效
        assert resume_pipeline_run(run_id, vid) is True
        with sessionmaker_() as db:
            resumed = db.get(KnowledgePipelineRun, run_id)
            assert resumed.status == "RUNNING"
            assert resumed.error_code is None and resumed.error_summary is None
            assert resumed.finished_at is None
            assert resumed.stage == "PARSE"
            assert int(resumed.revision) == 3
            assert resumed.updated_by == "worker"
        # 已 RUNNING 时幂等 no-op
        assert resume_pipeline_run(run_id, vid) is False
    finally:
        if run_id is not None:
            with kingbase_engine.begin() as conn:
                conn.execute(text(
                    "DELETE FROM public.knowledge_pipeline_run WHERE run_id = :r"),
                    {"r": run_id})
