"""m4_0032 全局自主查询开关：金仓数据库/API 集成测试（默认按 DB 门禁跳过）。

覆盖：迁移表与种子行、GET/PUT API（权限/CAS/统一错误信封/同事务审计）、
服务层读取真实全局配置并与旧数据源 free_query 合并、全局关闭后的门禁联动。
本文件不会写远端库：只有测试 DB 写门禁显式开启时才执行。
"""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.responses import ORJSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.bootstrap.composition import bind_security
from backend.shared.common.errors import ApiError
from backend.shared.free_query_policy import DEFAULT_GLOBAL_FREE_QUERY
from backend.shared.security import perm_cache
from tests import m2ac_common as common

pytestmark = pytest.mark.usefixtures("kingbase_engine")
USER = "TESTASSTFQP"
OPERATOR = "TESTASSTFQP-op"
PATH = "/api/v1/assistant/free-query-policy"


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _client() -> TestClient:
    from backend.core.api.v1.assistant import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


@pytest.fixture(autouse=True)
def _bind_security_and_cache():
    bind_security()
    perm_cache.clear()
    yield
    perm_cache.clear()


@pytest.fixture(autouse=True)
def _cleanup(kingbase_engine):
    yield
    with kingbase_engine.begin() as conn:
        conn.execute(text("DELETE FROM public.audit_log WHERE created_by LIKE :p"),
                     {"p": f"{USER}-%"})
    common.cleanup(kingbase_engine)


def _auth(kingbase_engine, perms: list[str]) -> tuple[str, str, str]:
    username = f"{USER}-{_uid()}"
    user_id, jti = common.make_user(kingbase_engine, username, perms)
    token = common.mint_token(user_id, jti)
    return username, token, f"Bearer {token}"


def test_m4_0032_table_columns_and_seed_row(sessionmaker_):
    expected_columns = {
        "config_key", "value_json", "revision", "created_at",
        "created_by", "updated_at", "updated_by",
    }
    with sessionmaker_() as db:
        columns = set(db.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'assistant_global_config'"
        )).scalars().all())
        assert columns == expected_columns
        row = db.execute(text(
            "SELECT config_key, value_json, revision, created_by, updated_by, "
            "created_at, updated_at FROM public.assistant_global_config "
            "WHERE config_key = 'free_query'"
        )).mappings().one()
    value = row["value_json"]
    if isinstance(value, str):
        value = json.loads(value)
    assert row["config_key"] == "free_query"
    assert value == DEFAULT_GLOBAL_FREE_QUERY
    assert int(row["revision"]) == 1
    assert row["created_by"] == "system" and row["updated_by"] == "system"
    assert row["created_at"] is not None and row["updated_at"] is not None


def test_api_get_put_cas_audit_and_restore(kingbase_engine, sessionmaker_):
    username, _token, auth_header = _auth(kingbase_engine, ["assistant:manage"])
    client = _client()
    headers = {"Authorization": auth_header}

    resp = client.get(PATH, headers=headers)
    assert resp.status_code == 200, resp.text
    initial = resp.json()["data"]
    assert initial["enabled"] is True
    assert initial["max_rows"] == 200 and initial["timeout_s"] == 10
    assert initial["blocked_tables"] == []
    assert initial["revision"] >= 1
    assert initial["updated_at"] is not None and initial["updated_by"] is not None

    payload = {
        "enabled": False,
        "blocked_tables": ["Users", "public.Orders", "users"],
        "max_rows": 50,
        "timeout_s": 5,
        "expected_revision": initial["revision"],
    }
    try:
        resp = client.put(PATH, headers=headers, json=payload)
        assert resp.status_code == 200, resp.text
        updated = resp.json()["data"]
        assert updated["enabled"] is False
        assert updated["blocked_tables"] == ["Users", "public.Orders"]
        assert updated["max_rows"] == 50 and updated["timeout_s"] == 5
        assert updated["revision"] == initial["revision"] + 1
        assert updated["updated_by"] == username

        # 同事务审计：before/after/revision + created_by=operator
        with sessionmaker_() as db:
            audit = db.execute(text(
                "SELECT event_code, object_type, object_id, detail_json, created_by "
                "FROM public.audit_log WHERE event_code = "
                "'assistant_free_query_policy_updated' AND created_by = :u "
                "ORDER BY audit_id DESC LIMIT 1"
            ), {"u": username}).mappings().one()
        detail = audit["detail_json"]
        if isinstance(detail, str):
            detail = json.loads(detail)
        assert audit["object_type"] == "assistant_config"
        assert audit["object_id"] == "free_query"
        assert audit["created_by"] == username
        assert detail["before"]["enabled"] is True
        assert detail["after"]["enabled"] is False
        assert detail["revision"] == updated["revision"]

        # CAS 冲突 → COMMON-1409，且 revision 不变
        stale = {**payload, "enabled": True, "expected_revision": initial["revision"]}
        resp = client.put(PATH, headers=headers, json=stale)
        assert resp.status_code == 409, resp.text
        body = resp.json()
        assert body["code"] == "COMMON-1409"
        assert body["details"]["expected"] == initial["revision"]
        assert body["details"]["actual"] == updated["revision"]
        with sessionmaker_() as db:
            row = db.execute(text(
                "SELECT revision, value_json FROM public.assistant_global_config "
                "WHERE config_key = 'free_query'"
            )).mappings().one()
        assert int(row["revision"]) == updated["revision"]
        value = row["value_json"]
        if isinstance(value, str):
            value = json.loads(value)
        assert value["enabled"] is False
    finally:
        # 恢复默认开启策略，避免影响同库其他测试
        with sessionmaker_() as db, db.begin():
            row = db.execute(text(
                "SELECT revision FROM public.assistant_global_config "
                "WHERE config_key = 'free_query'"
            )).mappings().one()
            db.execute(text(
                "UPDATE public.assistant_global_config SET value_json = :v::json, "
                "revision = :r, updated_by = 'system', updated_at = now() "
                "WHERE config_key = 'free_query'"
            ), {"v": json.dumps(DEFAULT_GLOBAL_FREE_QUERY), "r": int(row["revision"]) + 1})
        with sessionmaker_() as db, db.begin():
            db.execute(text("DELETE FROM public.audit_log WHERE created_by = :u"),
                       {"u": username})


def test_api_requires_assistant_manage_permission(kingbase_engine):
    _username, _token, auth_header = _auth(kingbase_engine, [])
    client = _client()
    headers = {"Authorization": auth_header}
    resp = client.get(PATH, headers=headers)
    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "AUTH-1403"
    resp = client.put(PATH, headers=headers, json={
        "enabled": True, "blocked_tables": [], "max_rows": 200,
        "timeout_s": 10, "expected_revision": 1})
    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "AUTH-1403"


def test_service_reads_real_global_policy_and_merges_legacy_datasource(
        kingbase_engine, sessionmaker_):
    from backend.core.modules.assistant.models import AssistantGlobalConfig
    from backend.core.modules.assistant.service import AssistantService
    from backend.core.modules.datasource.models import Datasource
    from backend.core.modules.datasource.service import DataSourceService
    from backend.shared.common.ids import new_public_id
    from backend.shared.persistence.base import transactional

    operator = f"{USER}-{_uid()}"
    ds_id = None
    try:
        with sessionmaker_() as db, db.begin():
            ds = Datasource(
                public_id=new_public_id(), name=f"{USER}-ds-{_uid()}",
                type="TABLE", status="ACTIVE", created_by=operator,
                params_json={
                    "driver": "postgresql", "host": "127.0.0.1", "port": 5432,
                    "database": "demo", "user": "readonly",
                    "free_query": {
                        "enabled": False, "blocked_tables": ["legacy_tbl"],
                        "max_rows": 3, "timeout_s": 2,
                    },
                },
            )
            db.add(ds)
            db.flush()
            ds_id = int(ds.datasource_id)

        with sessionmaker_() as db:
            gp = AssistantService().get_free_query_policy(db)
            assert gp["enabled"] is True
            items = [item for item in DataSourceService.agent_datasources(db)
                     if item["datasource_id"] == ds_id]
        assert len(items) == 1
        assert items[0]["max_rows"] == min(int(gp["max_rows"]), 3)
        assert items[0]["timeout_s"] == min(int(gp["timeout_s"]), 2)

        @transactional()
        def flip_off():
            svc = AssistantService()
            view = svc.free_query_policy_view()
            return svc.update_free_query_policy(
                {**DEFAULT_GLOBAL_FREE_QUERY, "enabled": False},
                operator=operator, expected_revision=view["revision"])

        flipped = flip_off()
        assert flipped["enabled"] is False
        with sessionmaker_() as db:
            with pytest.raises(ApiError) as exc:
                DataSourceService.agent_list_tables(db, None)
        assert exc.value.code == "DS-1001"
        assert exc.value.details["reason"] == "free_query_not_enabled"
        assert "智能体配置" in exc.value.details["hint"]
    finally:
        with sessionmaker_() as db, db.begin():
            row = db.get(AssistantGlobalConfig, "free_query")
            if row is not None:
                row.value_json = dict(DEFAULT_GLOBAL_FREE_QUERY)
                row.revision = int(row.revision) + 1
                row.updated_by = "system"
            if ds_id is not None:
                db.execute(text("DELETE FROM public.datasource WHERE datasource_id = :id"),
                           {"id": ds_id})
        with sessionmaker_() as db, db.begin():
            db.execute(text("DELETE FROM public.audit_log WHERE created_by = :u"),
                       {"u": operator})
