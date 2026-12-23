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
            "policy_json, status, revision, created_by, updated_by "
            "FROM public.knowledge_pipeline "
            "WHERE public_id = 'kp_default_000000000000001'"
        )).mappings().one()
        versions = set(db.execute(text(
            "SELECT version_num FROM public.alembic_version")).scalars().all())
    policy = row["policy_json"]
    if isinstance(policy, str):
        policy = json.loads(policy)
    assert policy == {}
    assert row["public_id"] == "kp_default_000000000000001"
    assert row["name"] == "默认知识流水线"
    assert row["model_route_key"] is None
    assert row["enabled"] is True and row["status"] == "ACTIVE"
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
