"""M2-AG-06 只读 SQL 模板测试（真金仓 + fake 外部执行器）。

覆盖：
- sqlglot 校验：只允许单条 SELECT/CTE，拒绝 DML/DDL、多语句、注释、SELECT INTO、
  非命名占位符；
- 模板 CRUD + 修订号 CAS；占位符必须在 JSON Schema properties 中声明；
- 参数 Schema 不合法 → DS-1004；模板未启用/不存在 → COMMON-0404；
- 执行边界：max_rows 截断、脱敏列掩码、参数绑定、只读错误映射；
- DataSourceContract 权限与 DATASOURCE 数据范围；
- datasource.sql_template 经 ToolExecutor 的摘要与越权拒绝。

外部库连接不真实建立：`_execute_table_query` 由 fake 注入；真实连接器只走
driver 分支，需外部库与 OPS_EGRESS_PRIVATE_ALLOW 配合（部署验收另行执行）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

import backend.core.modules.datasource.service as ds_service
from backend.agent.tools.executor import ToolExecutor, bind_default_tools, declare_default_tools
from backend.agent.tools.registry import ToolRegistry
from backend.bootstrap.composition import _bind_agent_contracts, bind_security
from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.datasource.models import Datasource
from backend.core.modules.datasource.service import DataSourceService
from backend.shared.common.errors import ApiError
from backend.shared.contracts import contracts
from tests import m2ac_common as common

pytestmark = pytest.mark.usefixtures("kingbase_engine")

SQL = "SELECT id, name, status FROM users WHERE status = :status LIMIT 5"
SCHEMA = {
    "type": "object",
    "properties": {"status": {"type": "string", "maxLength": 16}},
    "required": ["status"],
}


def _code() -> str:
    return "TESTSQL" + uuid.uuid4().hex[:10]


@pytest.fixture()
def cleanup(kingbase_engine):
    yield
    common.cleanup(kingbase_engine)


@pytest.fixture()
def db(sessionmaker_):
    session = sessionmaker_()
    yield session
    session.rollback()
    session.close()


@pytest.fixture()
def ds(db):
    row = Datasource(
        public_id="TESTDS" + uuid.uuid4().hex[:20],
        name="TESTDS-sql-" + uuid.uuid4().hex[:8],
        type="TABLE",
        params_json={"driver": "postgresql", "host": "db.example.com", "port": 5432,
                     "database": "ops", "user": "readonly"},
        egress_purpose="DATASOURCE", status="ACTIVE", created_by="pytest-m2sql",
        updated_by="pytest-m2sql",
    )
    db.add(row)
    db.flush()
    return row


def _create(db, ds, *, status="ENABLED", code=None, sql_text=SQL, schema=None,
            max_rows=200, mask_columns=None):
    return DataSourceService.create_template(
        db, code=code or _code(), datasource_id=int(ds.datasource_id),
        sql_text=sql_text, params_schema_json=SCHEMA if schema is None else schema,
        max_rows=max_rows, timeout_s=5, mask_columns_json=mask_columns or ["name"],
        status=status, created_by="pytest-m2sql",
    )


# ---------------------------------------------------------------- sqlglot 校验

@pytest.mark.parametrize("sql_text", [
    "UPDATE users SET status = 'x'",
    "DELETE FROM users",
    "INSERT INTO users (id) VALUES (1)",
    "DROP TABLE users",
    "SELECT 1; DROP TABLE users",
    "SELECT * FROM users -- comment",
    "SELECT * FROM users /* comment */",
    "SELECT * INTO copy_users FROM users",
    "SELECT * FROM users WHERE id = ?",
    "SELECT * FROM users WHERE id = $1",
])
def test_reject_non_template_sql(sql_text) -> None:
    with pytest.raises(ApiError) as exc:
        ds_service.validate_template_definition(sql_text, SCHEMA)
    assert exc.value.code == "COMMON-0422"


def test_accept_single_select_and_cte() -> None:
    names = ds_service.validate_template_definition(SQL, SCHEMA)
    assert names == ["status"]
    cte = ("WITH active AS (SELECT * FROM users WHERE status = :status) "
           "SELECT id, name FROM active")
    assert ds_service.validate_template_definition(cte, SCHEMA) == ["status"]


# ---------------------------------------------------------------- CRUD / 校验

def test_create_template_rejects_undeclared_placeholder(db, ds) -> None:
    with pytest.raises(ApiError) as exc:
        _create(db, ds, sql_text="SELECT * FROM users WHERE id = :uid")
    assert exc.value.code == "COMMON-0422"
    assert exc.value.details["reason"] == "undeclared_placeholders"


def test_create_template_rejects_non_table_datasource(db, ds) -> None:
    ds.type = "HTTP"
    db.flush()
    with pytest.raises(ApiError) as exc:
        _create(db, ds)
    assert exc.value.code == "COMMON-0422"
    assert exc.value.details["reason"] == "must_be_table_datasource"


@pytest.mark.parametrize("max_rows,timeout_s", [(0, 5), (1001, 5), (10, 0), (10, 61)])
def test_create_template_rejects_limits(db, ds, max_rows, timeout_s) -> None:
    with pytest.raises(ApiError) as exc:
        DataSourceService.create_template(
            db, code=_code(), datasource_id=int(ds.datasource_id), sql_text=SQL,
            params_schema_json=SCHEMA, max_rows=max_rows, timeout_s=timeout_s,
            created_by="pytest-m2sql",
        )
    assert exc.value.code == "COMMON-0422"


def test_template_crud_and_revision_cas(db, ds) -> None:
    code = _code()
    row = _create(db, ds, code=code, status="DRAFT")
    assert row.status == "DRAFT"
    rev = int(row.revision)

    updated = DataSourceService.update_template(
        db, code, values={"status": "ENABLED", "max_rows": 50},
        expected_revision=rev, updated_by="pytest-m2sql",
    )
    assert updated.status == "ENABLED" and updated.max_rows == 50
    assert int(updated.revision) == rev + 1

    with pytest.raises(ApiError) as exc:
        DataSourceService.update_template(
            db, code, values={"status": "DISABLED"},
            expected_revision=rev, updated_by="pytest-m2sql")
    assert exc.value.code == "COMMON-1409"

    listed = DataSourceService.list_templates(db, status="ENABLED")
    assert any(r.code == code for r in listed["items"])
    assert DataSourceService.get_template(db, code).status == "ENABLED"

    DataSourceService.delete_template(db, code, deleted_by="pytest-m2sql")
    with pytest.raises(ApiError) as exc2:
        DataSourceService.get_template(db, code)
    assert exc2.value.code == "COMMON-0404"


# ---------------------------------------------------------------- 执行边界

@pytest.fixture()
def fake_query(monkeypatch):
    calls: list[dict] = []
    rows = [
        {"id": 1, "name": "alice", "status": "active"},
        {"id": 2, "name": "bob", "status": "active"},
        {"id": 3, "name": "carol", "status": "active"},
    ]

    def _fake(ds, sql_text, params, timeout_s, max_rows):
        calls.append({"sql": sql_text, "params": dict(params),
                      "timeout_s": timeout_s, "max_rows": max_rows})
        return {"columns": ["id", "name", "status"],
                "rows": [dict(r) for r in rows[:max_rows]],
                "truncated": len(rows) > max_rows}

    monkeypatch.setattr(ds_service, "_execute_table_query", _fake)
    return calls


def test_run_template_truncates_and_masks(db, ds, fake_query) -> None:
    code = _create(db, ds, code=_code(), max_rows=2, mask_columns=["name"]).code
    result = DataSourceService.run_template(db, code, {"status": "active"})
    assert result["template_code"] == code
    assert result["row_count"] == 2 and result["truncated"] is True
    assert result["rows"][0]["name"] == "******"
    assert result["rows"][0]["id"] == 1
    assert fake_query[0]["params"] == {"status": "active"}
    assert fake_query[0]["timeout_s"] == 5 and fake_query[0]["max_rows"] == 2


def test_run_template_invalid_params(db, ds, fake_query) -> None:
    code = _create(db, ds, code=_code()).code
    with pytest.raises(ApiError) as exc:
        DataSourceService.run_template(db, code, {"status": 123})
    assert exc.value.code == "DS-1004"
    assert not fake_query


def test_run_template_disabled_or_unknown(db, ds, fake_query) -> None:
    code = _create(db, ds, code=_code(), status="DRAFT").code
    with pytest.raises(ApiError) as exc:
        DataSourceService.run_template(db, code, {"status": "active"})
    assert exc.value.code == "COMMON-0404"
    with pytest.raises(ApiError) as exc2:
        DataSourceService.run_template(db, "TESTSQL-missing", {"status": "active"})
    assert exc2.value.code == "COMMON-0404"


def test_run_template_maps_timeout(db, ds, monkeypatch) -> None:
    code = _create(db, ds, code=_code()).code

    def _timeout(*a, **kw):
        raise ApiError("DS-1003")

    monkeypatch.setattr(ds_service, "_execute_table_query", _timeout)
    with pytest.raises(ApiError) as exc:
        DataSourceService.run_template(db, code, {"status": "active"})
    assert exc.value.code == "DS-1003"


# ---------------------------------------------------------------- 契约 / 工具

def _token(kingbase_engine, perms=("tool:datasource:query",)) -> tuple[int, str]:
    uid, jti = common.make_user(
        kingbase_engine, "TESTASSTSQL" + uuid.uuid4().hex[:8], list(perms))
    return uid, common.mint_token(uid, jti)


@pytest.fixture()
def bound():
    bind_security()
    _bind_agent_contracts()
    return contracts


def test_contract_datasource_scope(kingbase_engine, cleanup, db, ds, fake_query, bound) -> None:
    code = _create(db, ds, code=_code()).code
    db.commit()
    uid, token = _token(kingbase_engine)
    AuthorizationService().grant(
        "USER", uid, "DATA", "DATASOURCE", resource_id=int(ds.datasource_id) + 9999,
        operator=common.CREATOR)
    with pytest.raises(ApiError) as exc:
        contracts.contract_impl("datasource").run_template(
            code, {"status": "active"}, token)
    assert exc.value.code == "AUTH-1403"
    assert exc.value.details["reason"] == "datasource_scope"


def test_contract_and_tool_success(kingbase_engine, cleanup, db, ds, fake_query,
                                   bound, sessionmaker_) -> None:
    code = _create(db, ds, code=_code(), max_rows=2, mask_columns=["name"]).code
    db.commit()
    _, token = _token(kingbase_engine)
    direct = contracts.contract_impl("datasource").run_template(
        code, {"status": "active"}, token)
    assert direct["row_count"] == 2 and direct["rows"][0]["name"] == "******"

    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    assert registry.unbound() == []
    executor = ToolExecutor(registry, sessionmaker_)
    import anyio

    out = anyio.run(executor.execute, "datasource.sql_template", {
        "template_code": code, "params": {"status": "active"},
    }, token, None)
    assert out["status"] == "OK"
    assert out["result"]["row_count"] == 2
    assert out["summary"] == f"SQL 模板 {code} 返回 2 行"


def test_tool_permission_denied(kingbase_engine, cleanup, db, ds, fake_query,
                                bound, sessionmaker_) -> None:
    code = _create(db, ds, code=_code()).code
    _, token = _token(kingbase_engine, perms=("datasource:read",))
    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    executor = ToolExecutor(registry, sessionmaker_)
    import anyio

    with pytest.raises(ApiError) as exc:
        anyio.run(executor.execute, "datasource.sql_template", {
            "template_code": code, "params": {"status": "active"},
        }, token, None)
    assert exc.value.code == "AUTH-1403"


# ---------------------------------------------------------------- 迁移表结构

def test_sql_template_table_columns(sessionmaker_) -> None:
    with sessionmaker_() as s:
        cols = {r[0] for r in s.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='sql_query_template'"
        )).all()}
    assert {"code", "datasource_id", "sql_text", "params_schema_json", "max_rows",
            "timeout_s", "mask_columns_json", "status", "revision"} <= cols
