"""智能体自主查询（M4-29）：SQL 防线、数据源开关、只读执行与脱敏。"""

from __future__ import annotations

import uuid

import pytest

from backend.core.modules.datasource.service import (
    DataSourceService,
    free_query_policy,
)
from backend.core.modules.datasource.sql_templates import validate_free_sql
from backend.shared.common.errors import ApiError
from backend.shared.free_query_policy import DEFAULT_GLOBAL_FREE_QUERY

OPERATOR = "pytest-fq"


def _patch_global_enabled(monkeypatch, **overrides):
    policy = {**DEFAULT_GLOBAL_FREE_QUERY, **overrides}
    monkeypatch.setattr(
        DataSourceService, "_global_free_query_policy",
        staticmethod(lambda session: dict(policy)))


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _invalid_reason(call) -> str:
    with pytest.raises(ApiError) as exc:
        call()
    assert exc.value.code == "COMMON-0422"
    return str((exc.value.details or {}).get("reason"))


def test_sql_guard_allows_single_select():
    sql = "SELECT id, name FROM public.orders WHERE id > 10"
    assert validate_free_sql(sql, []) == sql


def test_sql_guard_rejects_write_placeholder_comment_and_multi_statement():
    assert _invalid_reason(
        lambda: validate_free_sql("UPDATE orders SET name = 'x'", [])) == "select_only"
    assert _invalid_reason(
        lambda: validate_free_sql("SELECT * FROM orders WHERE id = :id", [])) == \
        "placeholders_not_allowed"
    assert _invalid_reason(
        lambda: validate_free_sql("SELECT * FROM orders -- comment", [])) == \
        "comments_not_allowed"
    assert _invalid_reason(
        lambda: validate_free_sql("SELECT 1; SELECT 2", [])) == \
        "single_statement_required"


def test_sql_guard_rejects_system_and_blocked_tables():
    assert _invalid_reason(
        lambda: validate_free_sql("SELECT * FROM pg_catalog.pg_user", [])) == \
        "system_table_not_allowed"
    assert _invalid_reason(
        lambda: validate_free_sql("SELECT * FROM public.users", ["users"])) == \
        "table_blocked"
    assert _invalid_reason(
        lambda: validate_free_sql("SELECT * FROM users", ["public.users"])) == \
        "table_blocked"


def test_policy_defaults_on_and_caps_values():
    class _DS:
        params_json = {}

    policy = free_query_policy(_DS())
    assert policy["enabled"] is True
    assert policy["max_rows"] == 200 and policy["timeout_s"] == 10
    assert policy["blocked_tables"] == []

    class _Wide:
        params_json = {"free_query": {
            "enabled": False, "blocked_tables": ["users", "Users"],
            "max_rows": 9999, "timeout_s": 999,
        }}

    capped = free_query_policy(
        _Wide(), global_policy={**DEFAULT_GLOBAL_FREE_QUERY,
                                "max_rows": 500, "timeout_s": 30})
    assert capped["enabled"] is True  # 旧 enabled=false 运行期忽略
    assert capped["max_rows"] == 500 and capped["timeout_s"] == 30
    assert capped["blocked_tables"] == ["users"]

    default_capped = free_query_policy(_Wide())
    assert default_capped["max_rows"] == 200 and default_capped["timeout_s"] == 10


def test_tool_catalog_contains_free_query_tools():
    from backend.agent.tools.executor import default_tool_names
    from backend.shared.contracts.contracts import DEFAULT_TOOL_NAMES

    names = default_tool_names()
    assert set(names) == set(DEFAULT_TOOL_NAMES)
    assert {"datasource.list_tables", "datasource.list_columns",
            "datasource.query"} <= set(names)


def _mk_datasource(db, *, enabled: bool, blocked: list[str] | None = None) -> int:
    from backend.core.modules.datasource.models import Datasource
    from backend.shared.common.ids import new_public_id

    ds = Datasource(
        public_id=new_public_id(), name=f"TESTFQ-{_uid()}", type="TABLE",
        params_json={
            "driver": "postgresql", "host": "127.0.0.1", "port": 5432,
            "database": "demo", "user": "readonly",
            "free_query": {
                "enabled": enabled, "blocked_tables": blocked or [],
                "max_rows": 5, "timeout_s": 3,
            },
        },
        status="ACTIVE", created_by=OPERATOR,
    )
    db.add(ds)
    db.flush()
    return int(ds.datasource_id)


@pytest.mark.usefixtures("kingbase_engine")
def test_global_off_rejects_query(sessionmaker_, monkeypatch):
    _patch_global_enabled(monkeypatch, enabled=False)
    with sessionmaker_() as db:
        ds_id = _mk_datasource(db, enabled=False)
        db.commit()
        with pytest.raises(ApiError) as exc:
            DataSourceService.run_free_query(
                db, ds_id, "SELECT id FROM orders", actor=OPERATOR)
        assert exc.value.code == "DS-1001"
        assert exc.value.details["reason"] == "free_query_not_enabled"
        assert "智能体配置" in exc.value.details["hint"]
        assert "允许智能体自主查询（只读）" in exc.value.details["hint"]


@pytest.mark.usefixtures("kingbase_engine")
def test_free_query_executes_readonly_masks_and_limits(sessionmaker_, monkeypatch):
    _patch_global_enabled(monkeypatch)
    calls: dict[str, object] = {}

    def fake_execute(ds, sql_text, params, timeout_s, max_rows):  # noqa: ANN001
        calls.update(sql=sql_text, timeout=timeout_s, max_rows=max_rows, params=params)
        return {
            "columns": ["id", "password"],
            "rows": [{"id": 1, "password": "secret"}],
            "truncated": False,
        }

    monkeypatch.setattr(
        "backend.core.modules.datasource.service._execute_table_query", fake_execute)

    with sessionmaker_() as db:
        ds_id = _mk_datasource(db, enabled=True, blocked=["users"])
        db.commit()
        result = DataSourceService.run_free_query(
            db, ds_id, "SELECT id, password FROM public.orders", actor=OPERATOR)
        db.commit()

    assert calls["max_rows"] == 5 and calls["timeout"] == 3
    assert calls["params"] == {}
    assert result["row_count"] == 1
    assert result["rows"][0]["password"] == "******"
    assert result["datasource_id"] == ds_id


@pytest.mark.usefixtures("kingbase_engine")
def test_free_query_requires_explicit_source_when_multiple(sessionmaker_, monkeypatch):
    _patch_global_enabled(monkeypatch)
    with sessionmaker_() as db:
        _mk_datasource(db, enabled=True)
        _mk_datasource(db, enabled=True)
        db.commit()
        with pytest.raises(ApiError) as exc:
            DataSourceService.run_free_query(
                db, None, "SELECT 1 AS ok", actor=OPERATOR)
        assert exc.value.code == "COMMON-0422"
        assert exc.value.details["reason"] == "required"
        assert len(exc.value.details["candidates"]) >= 2


def test_datasource_id_accepts_only_numeric_hint():
    """模型可能把库名误填进 datasource_id：非纯数字视为未指定，不能抛 ValueError。"""
    from backend.agent.tools.executor import _optional_id

    assert _optional_id(None) is None
    assert _optional_id("") is None
    assert _optional_id("test") is None
    assert _optional_id(" 12 ") == 12
    assert _optional_id(7) == 7


def test_compose_tool_unavailable_skips_model(monkeypatch):
    """工具不可用时确定性降级：不调生成模型，避免缺证据编造数值。"""
    import anyio

    from backend.agent.runtime import graph as graph_mod

    class _Boom:
        def chat_stream(self, *args, **kwargs):  # pragma: no cover - 被调用即失败
            raise AssertionError("tool_unavailable 时不得调用模型")

    monkeypatch.setattr(graph_mod.contracts, "resolve_model_gateway", lambda: _Boom())
    emitted: list[tuple[str, dict]] = []
    ctx = graph_mod.RunContext(
        run_pk=1, run_public_id="r", session_public_id="s", capability="AUTO",
        resolved_capability="TOOL", message_text="查一下有哪些表")
    ctx.emit = lambda event, payload, restricted=True: emitted.append((event, payload))
    ctx.state["tool_unavailable"] = {"tool": "datasource.list_tables", "code": "COMMON-0500"}

    anyio.run(graph_mod.ComposeNode().execute, ctx)
    assert ctx.state["explanation_mode"] == "FALLBACK_SUMMARY"
    assert "暂时无法获取" in ctx.state["text"]
    assert "COMMON-0500" not in ctx.state["text"]
    assert any(e[0] == "text.delta" for e in emitted)


def test_metadata_table_guard_matches_sql_guard():
    """字段查看与 SQL 查询共用防线：系统表/黑名单表连字段结构都不返回。"""
    from backend.core.modules.datasource.sql_templates import assert_table_allowed

    assert_table_allowed("public", "orders", ["public.users"])
    for schema, table in (("information_schema", "tables"), ("pg_catalog", "pg_user"),
                          ("public", "users"), (None, "users")):
        assert _invalid_reason(
            lambda s=schema, t=table: assert_table_allowed(s, t, ["public.users"])
        ) in ("table_blocked", "system_table_not_allowed")
