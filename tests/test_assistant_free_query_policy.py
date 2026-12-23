"""智能体自主查询全局策略（m4_0032）：纯函数、服务视图/CAS、数据源兼容与总闸。

本文件不依赖数据库，不设置模块级 DB fixture；所有用例在 DB/Redis 置空的默认
无库门禁下真实执行（不 skip）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from backend.core.modules.assistant import service as assistant_service_mod
from backend.core.modules.assistant.models import AssistantGlobalConfig
from backend.core.modules.assistant.service import (
    FREE_QUERY_CONFIG_KEY,
    AssistantService,
)
from backend.core.modules.datasource import service as ds_service
from backend.core.modules.datasource.service import DataSourceService, free_query_policy
from backend.core.modules.datasource.sql_templates import (
    assert_table_allowed,
    is_table_allowed,
)
from backend.shared.common.errors import ApiError
from backend.shared.free_query_policy import (
    DEFAULT_GLOBAL_FREE_QUERY,
    FREE_QUERY_MAX_ROWS_CAP,
    FREE_QUERY_TIMEOUT_CAP,
    MAX_BLOCKED_TABLES,
    merge_effective_policy,
    normalize_global_policy,
    validate_global_policy,
)

OPERATOR = "pytest-fqp"


def _valid_payload(**overrides):
    payload = {
        "enabled": True,
        "blocked_tables": [],
        "max_rows": 200,
        "timeout_s": 10,
    }
    payload.update(overrides)
    return payload


def _invalid_details(payload):
    with pytest.raises(ApiError) as exc:
        validate_global_policy(payload)
    assert exc.value.code == "COMMON-0422"
    details = exc.value.details or {}
    assert {"field", "reason", "allowed"} <= set(details)
    return details


def _global_off():
    return {**DEFAULT_GLOBAL_FREE_QUERY, "enabled": False}


def _global_on(**overrides):
    return {**DEFAULT_GLOBAL_FREE_QUERY, **overrides}


class _FakeSession:
    """最小事务 session：支持 AssistantService 的 get/add/flush 与并发插入冲突。"""

    def __init__(self, *, fail_row_flush: bool = False):
        self.row = None
        self.added: list[object] = []
        self.flushes = 0
        self.get_calls: list[tuple[object, bool]] = []
        self.fail_row_flush = fail_row_flush
        self._row_flush_failed = False

    def get(self, model, key, with_for_update=False):  # noqa: ANN001, ANN201
        self.get_calls.append((key, with_for_update))
        return self.row if key == FREE_QUERY_CONFIG_KEY else None

    def add(self, obj):  # noqa: ANN001
        self.added.append(obj)

    def flush(self):
        self.flushes += 1
        if (
            self.fail_row_flush
            and not self._row_flush_failed
            and any(isinstance(o, AssistantGlobalConfig) for o in self.added)
        ):
            self._row_flush_failed = True
            raise IntegrityError(
                "INSERT INTO assistant_global_config ...", {},
                Exception("duplicate key value violates unique constraint"),
            )


class _FakeScalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _FakeScalars(self._rows)


class _RowsSession:
    def __init__(self, rows):
        self.rows = rows
        self.execute_calls = 0

    def execute(self, stmt):  # noqa: ANN001
        self.execute_calls += 1
        return _FakeResult(self.rows)


class _DS:
    def __init__(self, *, params=None, datasource_id=270, name="演示库",
                 type_="TABLE", status="ACTIVE"):
        self.datasource_id = datasource_id
        self.name = name
        self.type = type_
        self.status = status
        self.egress_purpose = None
        self.params_json = params if params is not None else {}


# ── 纯函数：默认值 / 校验边界 / 规范化 / 合并 ────────────────────────────────
def test_defaults_are_global_enabled_with_expected_limits():
    assert DEFAULT_GLOBAL_FREE_QUERY == {
        "enabled": True, "blocked_tables": [], "max_rows": 200, "timeout_s": 10}
    assert normalize_global_policy(None) == DEFAULT_GLOBAL_FREE_QUERY
    assert normalize_global_policy({}) == DEFAULT_GLOBAL_FREE_QUERY
    assert validate_global_policy(_valid_payload()) == DEFAULT_GLOBAL_FREE_QUERY


def test_validate_boundaries_1_500_and_1_30_and_dedupe():
    for value in (1, FREE_QUERY_MAX_ROWS_CAP):
        assert validate_global_policy(_valid_payload(max_rows=value))["max_rows"] == value
    for value in (1, FREE_QUERY_TIMEOUT_CAP):
        assert validate_global_policy(_valid_payload(timeout_s=value))["timeout_s"] == value
    cleaned = validate_global_policy(_valid_payload(blocked_tables=[
        " Users ", "public.Orders", "users", "PUBLIC.ORDERS", "a.b"]))
    assert cleaned["blocked_tables"] == ["Users", "public.Orders", "a.b"]


def test_validate_rejects_out_of_range_and_non_integer_and_bool():
    assert _invalid_details(_valid_payload(max_rows=0))["field"] == "max_rows"
    assert _invalid_details(_valid_payload(max_rows=501))["field"] == "max_rows"
    assert _invalid_details(_valid_payload(timeout_s=0))["field"] == "timeout_s"
    assert _invalid_details(_valid_payload(timeout_s=31))["field"] == "timeout_s"
    for value in (True, False, "10", 10.0, None):
        assert _invalid_details(_valid_payload(max_rows=value))["reason"] == \
            "must_be_integer"
        assert _invalid_details(_valid_payload(timeout_s=value))["reason"] == \
            "must_be_integer"
    assert _invalid_details(_valid_payload(enabled=1))["reason"] == "must_be_bool"
    assert _invalid_details(_valid_payload(enabled="true"))["reason"] == "must_be_bool"


def test_validate_rejects_bad_blocked_tables_and_missing_or_non_object():
    assert _invalid_details(_valid_payload(blocked_tables="users"))["reason"] == \
        "must_be_list"
    assert _invalid_details(_valid_payload(blocked_tables=None))["reason"] == \
        "must_be_list"
    too_many = [f"t{i}" for i in range(MAX_BLOCKED_TABLES + 1)]
    assert _invalid_details(_valid_payload(blocked_tables=too_many))["reason"] == \
        "too_many"
    for bad in (123, "", "   ", "a" * 129, ".users", "a.b.c", "bad-name",
                "1abc", "a.b-c", "users-1"):
        details = _invalid_details(_valid_payload(blocked_tables=[bad]))
        assert details["field"] == "blocked_tables"
        assert details["reason"] in (
            "item_must_be_string", "empty_identifier", "identifier_too_long",
            "invalid_identifier")
    for key in ("enabled", "blocked_tables", "max_rows", "timeout_s"):
        payload = _valid_payload()
        payload.pop(key)
        details = _invalid_details(payload)
        assert details["field"] == key and details["reason"] == "required"
    assert _invalid_details(["not", "object"])["field"] == "policy"


def test_normalize_sanitizes_bad_stored_policy_with_defaults_and_caps():
    raw = {
        "enabled": "yes",
        "blocked_tables": [" Users ", "bad-name", "users", "public.orders", 123],
        "max_rows": 9999,
        "timeout_s": 0,
    }
    normalized = normalize_global_policy(raw)
    assert normalized["enabled"] is True
    assert normalized["blocked_tables"] == ["Users", "public.orders"]
    assert normalized["max_rows"] == FREE_QUERY_MAX_ROWS_CAP
    assert normalized["timeout_s"] == 1
    assert normalize_global_policy({"max_rows": "big", "timeout_s": None}) == \
        {"enabled": True, "blocked_tables": [], "max_rows": 200, "timeout_s": 10}
    assert normalize_global_policy({"enabled": False})["enabled"] is False


def test_merge_ignores_legacy_enabled_and_unions_blocked_with_case_dedupe():
    merged = merge_effective_policy(
        {"enabled": True, "blocked_tables": ["Users", "public.orders"],
         "max_rows": 300, "timeout_s": 20},
        {"enabled": False,
         "blocked_tables": ["users", " Legacy_Tbl ", "bad-name", 123,
                            "a.b.c", "PUBLIC.ORDERS"],
         "max_rows": 150, "timeout_s": 5},
    )
    assert merged == {
        "enabled": True,
        "blocked_tables": ["Users", "public.orders", "Legacy_Tbl"],
        "max_rows": 150,
        "timeout_s": 5,
    }


def test_merge_uses_min_limits_and_ignores_invalid_legacy_values():
    global_policy = {"enabled": True, "blocked_tables": [],
                     "max_rows": 300, "timeout_s": 20}
    for legacy_max, legacy_timeout in ((400, 25), (0, 0), (-1, -2),
                                       ("x", "y"), (True, False), (None, None)):
        merged = merge_effective_policy(global_policy, {
            "enabled": True, "max_rows": legacy_max, "timeout_s": legacy_timeout})
        assert merged["max_rows"] == 300 and merged["timeout_s"] == 20
    capped = merge_effective_policy(
        {"enabled": True, "blocked_tables": [], "max_rows": 999,
         "timeout_s": 999},
        {"enabled": True, "max_rows": 9999, "timeout_s": 999},
    )
    assert capped["max_rows"] == 500 and capped["timeout_s"] == 30
    off = merge_effective_policy(
        {"enabled": False, "blocked_tables": [], "max_rows": 200, "timeout_s": 10},
        {"enabled": True, "max_rows": 50, "timeout_s": 5},
    )
    assert off["enabled"] is False
    assert off["max_rows"] == 50 and off["timeout_s"] == 5


def test_is_table_allowed_and_assert_table_allowed_cover_system_and_blocked():
    assert is_table_allowed("public", "orders", ["public.users"]) is True
    assert is_table_allowed("public", "users", ["users"]) is False
    assert is_table_allowed("public", "users", ["public.users"]) is False
    assert is_table_allowed(None, "users", ["public.users"]) is False
    assert is_table_allowed("pg_catalog", "pg_user", []) is False
    assert is_table_allowed("public", "sys", []) is False
    with pytest.raises(ApiError) as exc:
        assert_table_allowed("pg_catalog", "pg_user", [])
    assert exc.value.details["reason"] == "system_table_not_allowed"
    with pytest.raises(ApiError) as exc:
        assert_table_allowed("public", "users", ["public.users"])
    assert exc.value.details["reason"] == "table_blocked"


# ── AssistantService：全局配置 view/update 缺行与 CAS ────────────────────────
def test_policy_view_and_get_return_defaults_when_row_missing():
    svc = AssistantService()
    session = _FakeSession()
    assert svc.get_free_query_policy(session) == DEFAULT_GLOBAL_FREE_QUERY
    view = svc.free_query_policy_view(session)
    assert view == {
        **DEFAULT_GLOBAL_FREE_QUERY,
        "revision": 0, "updated_at": None, "updated_by": None,
    }


def test_policy_view_reads_row():
    svc = AssistantService()
    now = datetime.now(timezone.utc)
    session = _FakeSession()
    session.row = AssistantGlobalConfig(
        config_key=FREE_QUERY_CONFIG_KEY,
        value_json={"enabled": False, "blocked_tables": ["users", "bad-name"],
                    "max_rows": 77, "timeout_s": 13},
        revision=4, updated_at=now, updated_by="alice",
    )
    view = svc.free_query_policy_view(session)
    assert view["enabled"] is False
    assert view["blocked_tables"] == ["users"]
    assert view["max_rows"] == 77 and view["timeout_s"] == 13
    assert view["revision"] == 4 and view["updated_at"] == now
    assert view["updated_by"] == "alice"


def test_update_missing_row_cas_then_create_and_audit(monkeypatch):
    svc = AssistantService()
    session = _FakeSession()
    monkeypatch.setattr(assistant_service_mod, "current_session", lambda: session)
    with pytest.raises(ApiError) as exc:
        svc.update_free_query_policy(_valid_payload(), operator=OPERATOR, expected_revision=1)
    assert exc.value.code == "COMMON-1409"
    assert exc.value.details["expected"] == 1 and exc.value.details["actual"] == 0
    assert session.added == []

    result = svc.update_free_query_policy(_valid_payload(), operator=OPERATOR,
                                          expected_revision=0)
    assert len(session.get_calls) == 2
    assert all(call == (FREE_QUERY_CONFIG_KEY, True) for call in session.get_calls)
    assert result["revision"] == 1 and result["updated_by"] == OPERATOR
    assert result["updated_at"] is not None
    rows = [obj for obj in session.added if isinstance(obj, AssistantGlobalConfig)]
    assert len(rows) == 1 and rows[0].revision == 1
    audits = [obj for obj in session.added if obj.__class__.__name__ == "AuditLog"]
    assert len(audits) == 1
    audit = audits[0]
    assert audit.event_code == "assistant_free_query_policy_updated"
    assert audit.object_type == "assistant_config"
    assert audit.object_id == FREE_QUERY_CONFIG_KEY
    assert audit.created_by == OPERATOR
    assert audit.detail_json == {
        "before": None, "after": DEFAULT_GLOBAL_FREE_QUERY, "revision": 1}


def test_update_existing_row_cas_conflict_and_success_audit(monkeypatch):
    svc = AssistantService()
    old_time = datetime.now(timezone.utc) - timedelta(minutes=1)
    session = _FakeSession()
    session.row = AssistantGlobalConfig(
        config_key=FREE_QUERY_CONFIG_KEY,
        value_json={"enabled": True, "blocked_tables": ["users"],
                    "max_rows": 100, "timeout_s": 7},
        revision=3, updated_at=old_time, updated_by="old",
    )
    monkeypatch.setattr(assistant_service_mod, "current_session", lambda: session)
    with pytest.raises(ApiError) as exc:
        svc.update_free_query_policy(_valid_payload(), operator=OPERATOR, expected_revision=2)
    assert exc.value.code == "COMMON-1409"
    assert exc.value.details["expected"] == 2 and exc.value.details["actual"] == 3
    assert session.row.revision == 3 and session.added == []
    assert session.get_calls == [(FREE_QUERY_CONFIG_KEY, True)]  # CAS 行锁

    payload = _valid_payload(enabled=False,
                             blocked_tables=["PUBLIC.users", "public.USERS"],
                             max_rows=50, timeout_s=5)
    result = svc.update_free_query_policy(payload, operator=OPERATOR, expected_revision=3)
    assert result["enabled"] is False
    assert result["blocked_tables"] == ["PUBLIC.users"]
    assert result["revision"] == 4 and result["updated_by"] == OPERATOR
    assert result["updated_at"] > old_time
    assert session.row.revision == 4
    audits = [obj for obj in session.added if obj.__class__.__name__ == "AuditLog"]
    assert len(audits) == 1
    assert audits[0].detail_json["before"] == {
        "enabled": True, "blocked_tables": ["users"],
        "max_rows": 100, "timeout_s": 7}
    assert audits[0].detail_json["after"]["enabled"] is False
    assert audits[0].detail_json["revision"] == 4

    # expected_revision=None 不校验 CAS，仍正常递增。
    result2 = svc.update_free_query_policy(_valid_payload(), operator=OPERATOR)
    assert result2["revision"] == 5
    assert all(locked for _key, locked in session.get_calls)


@pytest.mark.parametrize("expected_revision", [0, None])
def test_update_missing_row_concurrent_insert_conflict_maps_to_common_1409(
    monkeypatch, expected_revision,
):
    svc = AssistantService()
    session = _FakeSession(fail_row_flush=True)
    monkeypatch.setattr(assistant_service_mod, "current_session", lambda: session)
    with pytest.raises(ApiError) as exc:
        svc.update_free_query_policy(
            _valid_payload(), operator=OPERATOR, expected_revision=expected_revision)
    assert exc.value.code == "COMMON-1409"
    assert exc.value.details == {
        "resource": "assistant_global_config",
        "config_key": FREE_QUERY_CONFIG_KEY,
        "expected_revision": 0,
        "current_revision": 1,
        "expected": 0,
        "actual": 1,
        "reason": "concurrent_insert",
    }
    assert session.get_calls == [(FREE_QUERY_CONFIG_KEY, True)]
    audits = [obj for obj in session.added if obj.__class__.__name__ == "AuditLog"]
    assert audits == []  # 插入冲突不得写审计/返回成功


# ── PUT 请求契约：四字段必填 + 非对象拒绝（COMMON-0422） ─────────────────────
def _policy_test_app(monkeypatch, called: list[str]):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    import backend.shared.security.deps as deps
    from backend.core.api.v1 import assistant as assistant_api_mod
    from backend.shared.common.errors import ApiError as ErrorEnvelope

    monkeypatch.setattr(
        deps, "_resolve_request_identity",
        lambda request: SimpleNamespace(
            username="pytest-admin",
            permission_codes=frozenset({"assistant:manage"}),
        ),
    )
    monkeypatch.setattr(assistant_api_mod, "_svc", lambda: called.append("svc"))
    app = FastAPI()

    @app.exception_handler(ErrorEnvelope)
    async def _handle(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    app.include_router(assistant_api_mod.router, prefix="/api/v1")
    return app


def test_policy_request_model_requires_all_four_fields_and_object():
    from pydantic import ValidationError

    from backend.core.api.v1.assistant import FreeQueryPolicyIn

    body = FreeQueryPolicyIn.model_validate({
        **_valid_payload(), "expected_revision": 1})
    assert body.model_dump(exclude={"expected_revision"}) == DEFAULT_GLOBAL_FREE_QUERY
    assert body.expected_revision == 1

    for field in ("enabled", "blocked_tables", "max_rows", "timeout_s"):
        missing = {key: value for key, value in _valid_payload().items()
                   if key != field}
        with pytest.raises(ApiError) as exc:
            FreeQueryPolicyIn.model_validate(missing)
        assert exc.value.code == "COMMON-0422"
        assert exc.value.details == {"field": field, "reason": "required"}

    for bad in ([], "not-object", 1, None):
        with pytest.raises(ApiError) as exc:
            FreeQueryPolicyIn.model_validate(bad)
        assert exc.value.code == "COMMON-0422"
        assert exc.value.details == {"field": "body", "reason": "required"}

    with pytest.raises(ValidationError):
        FreeQueryPolicyIn.model_validate({
            **_valid_payload(), "expected_revision": "bad"})


def test_policy_put_missing_fields_returns_common_0422_without_service_call(monkeypatch):
    import json

    from fastapi.testclient import TestClient

    called: list[str] = []
    app = _policy_test_app(monkeypatch, called)
    client = TestClient(app, raise_server_exceptions=True)
    path = "/api/v1/assistant/free-query-policy"

    for field in ("enabled", "blocked_tables", "max_rows", "timeout_s"):
        missing = {key: value for key, value in _valid_payload().items()
                   if key != field}
        missing["expected_revision"] = 1
        resp = client.put(path, json=missing)
        assert resp.status_code == 422, resp.text
        payload = resp.json()
        assert payload["code"] == "COMMON-0422"
        assert payload["details"] == {"field": field, "reason": "required"}

    for bad in ([], [{"enabled": True}], "not-object", None):
        resp = client.put(
            path, content=json.dumps(bad),
            headers={"Content-Type": "application/json"})
        assert resp.status_code == 422, resp.text
        payload = resp.json()
        assert payload["code"] == "COMMON-0422"
        assert payload["details"] == {"field": "body", "reason": "required"}

    assert called == []  # 校验失败不得调用 Service/更新配置版本


# ── 数据源兼容：旧 enabled 忽略、阻断并集/上限取小、update 保留旧字段 ─────────
def test_free_query_policy_defaults_on_and_merges_legacy():
    assert free_query_policy(_DS()) == {
        "enabled": True, "blocked_tables": [], "max_rows": 200, "timeout_s": 10}
    assert free_query_policy(_DS(), global_policy=_global_off())["enabled"] is False
    legacy_off = _DS(params={"free_query": {
        "enabled": False, "blocked_tables": ["Users", "bad-name"],
        "max_rows": 9999, "timeout_s": 999}})
    merged = free_query_policy(
        legacy_off, global_policy=_global_on(blocked_tables=["public.orders"],
                                             max_rows=300, timeout_s=20))
    assert merged == {
        "enabled": True,
        "blocked_tables": ["public.orders", "Users"],
        "max_rows": 300,
        "timeout_s": 20,
    }


def test_check_free_query_params_keeps_legacy_validation():
    ds_service._check_free_query_params(None)
    ds_service._check_free_query_params({
        "enabled": False, "blocked_tables": ["users"], "max_rows": 5, "timeout_s": 3})
    for bad, reason in (
        ("not-object", "must_be_object"),
        ({"enabled": "no"}, "must_be_bool"),
        ({"enabled": True, "blocked_tables": "users"}, "must_be_list"),
        ({"enabled": True, "blocked_tables": [""]}, "invalid_identifier"),
        ({"enabled": True, "max_rows": True}, "not_integer"),
        ({"enabled": True, "timeout_s": 31}, None),
    ):
        with pytest.raises(ApiError) as exc:
            ds_service._check_free_query_params(bad)
        assert exc.value.code == "COMMON-0422"
        if reason is not None:
            assert exc.value.details["reason"] == reason


def test_update_preserves_legacy_free_query_when_omitted_and_explicit_wins(monkeypatch):
    legacy = {"enabled": False, "blocked_tables": ["users"],
              "max_rows": 50, "timeout_s": 5}
    old_ds = _DS(params={"driver": "postgresql", "host": "127.0.0.1", "port": 5432,
                         "database": "demo", "user": "readonly",
                         "free_query": legacy})
    captured: list[tuple[dict, int]] = []
    checked: list[dict] = []

    class _Session:
        def flush(self):
            pass

    monkeypatch.setattr(DataSourceService, "get",
                        staticmethod(lambda session, datasource_id: old_ds))
    monkeypatch.setattr(DataSourceService, "_check_table_params",
                        staticmethod(lambda params, purpose, actor: checked.append(params)))
    monkeypatch.setattr(ds_service, "guarded_update",
                        lambda session, model, datasource_id, expected_revision, allowed:
                        captured.append((allowed, expected_revision)))
    monkeypatch.setattr(ds_service.AuditRecorder, "record",
                        staticmethod(lambda *args, **kwargs: None))

    new_params = {"driver": "postgresql", "host": "127.0.0.1", "port": 5432,
                  "database": "demo", "user": "readonly"}
    DataSourceService.update(_Session(), 270, values={"params_json": new_params},
                             expected_revision=7, updated_by=OPERATOR)
    assert "free_query" not in new_params  # 不修改调用方原字典
    saved = captured[0][0]["params_json"]
    assert saved["free_query"] == legacy
    assert checked[-1]["free_query"] == legacy
    assert captured[0][1] == 7

    explicit = {"enabled": True, "blocked_tables": ["orders"],
                "max_rows": 20, "timeout_s": 4}
    explicit_params = {**new_params, "free_query": explicit}
    DataSourceService.update(_Session(), 270, values={"params_json": explicit_params},
                             expected_revision=8, updated_by=OPERATOR)
    assert captured[1][0]["params_json"]["free_query"] == explicit

    # 显式 null：从保存结果中移除 free_query key，其他 params 键保持不变，调用方字典不被修改。
    clear_params = {**new_params, "free_query": None}
    DataSourceService.update(_Session(), 270, values={"params_json": clear_params},
                             expected_revision=9, updated_by=OPERATOR)
    assert clear_params["free_query"] is None  # 不修改调用方原字典
    saved_clear = captured[2][0]["params_json"]
    assert saved_clear == new_params and "free_query" not in saved_clear
    assert checked[-1] == new_params and "free_query" not in checked[-1]
    assert captured[2][1] == 9
    # 回读/运行期语义：free_query 键已移除，旧限制不再参与合并，取全局默认。
    assert free_query_policy(_DS(params=saved_clear)) == DEFAULT_GLOBAL_FREE_QUERY


def test_update_explicit_free_query_null_clear_works_without_old_legacy_key(monkeypatch):
    base = {"driver": "postgresql", "host": "127.0.0.1", "port": 5432,
            "database": "demo", "user": "readonly"}
    old_ds = _DS(params=dict(base))
    captured: list[tuple[dict, int]] = []
    checked: list[dict] = []

    class _Session:
        def flush(self):
            pass

    monkeypatch.setattr(DataSourceService, "get",
                        staticmethod(lambda session, datasource_id: old_ds))
    monkeypatch.setattr(DataSourceService, "_check_table_params",
                        staticmethod(lambda params, purpose, actor: checked.append(params)))
    monkeypatch.setattr(ds_service, "guarded_update",
                        lambda session, model, datasource_id, expected_revision, allowed:
                        captured.append((allowed, expected_revision)))
    monkeypatch.setattr(ds_service.AuditRecorder, "record",
                        staticmethod(lambda *args, **kwargs: None))

    params = {**base, "free_query": None}
    DataSourceService.update(_Session(), 270, values={"params_json": params},
                             expected_revision=5, updated_by=OPERATOR)
    assert params["free_query"] is None  # 调用方原字典保留
    saved = captured[0][0]["params_json"]
    assert saved == base and "free_query" not in saved
    assert checked[-1] == base
    assert free_query_policy(_DS(params=saved)) == DEFAULT_GLOBAL_FREE_QUERY


# ── 数据源服务总闸与联动（monkeypatch，无 DB） ──────────────────────────────
def _patch_global(monkeypatch, policy):
    monkeypatch.setattr(DataSourceService, "_global_free_query_policy",
                        staticmethod(lambda session: policy))


def test_global_off_rejects_all_free_query_entry_points_with_hint(monkeypatch):
    _patch_global(monkeypatch, _global_off())
    session = object()
    calls = (
        lambda: DataSourceService.agent_list_tables(session, None),
        lambda: DataSourceService.agent_list_tables(session, 270),
        lambda: DataSourceService.agent_list_columns(session, None, "public", "orders"),
        lambda: DataSourceService.agent_list_columns(session, 270, "public", "orders"),
        lambda: DataSourceService.run_free_query(session, None, "SELECT 1 AS ok"),
        lambda: DataSourceService.run_free_query(session, 270, "SELECT 1 AS ok"),
    )
    for call in calls:
        with pytest.raises(ApiError) as exc:
            call()
        assert exc.value.code == "DS-1001"
        details = exc.value.details
        assert details["reason"] == "free_query_not_enabled"
        assert "智能体配置" in details["hint"]
        assert "允许智能体自主查询（只读）" in details["hint"]


def test_agent_datasources_global_off_empty_and_on_includes_legacy_off(monkeypatch):
    ds_legacy_off = _DS(params={
        "driver": "postgresql", "database": "demo",
        "free_query": {"enabled": False, "blocked_tables": ["legacy_tbl"],
                       "max_rows": 150, "timeout_s": 5}})
    _patch_global(monkeypatch, _global_off())
    off_session = _RowsSession([ds_legacy_off])
    assert DataSourceService.agent_datasources(off_session) == []
    assert off_session.execute_calls == 0

    _patch_global(monkeypatch, _global_on(blocked_tables=["global_tbl"],
                                          max_rows=300, timeout_s=20))
    on_session = _RowsSession([ds_legacy_off])
    items = DataSourceService.agent_datasources(on_session)
    assert items == [{
        "datasource_id": 270, "name": "演示库", "database": "demo",
        "driver": "postgresql", "max_rows": 150, "timeout_s": 5,
    }]
    assert DataSourceService.agent_datasources(
        _RowsSession([ds_legacy_off]), allowed_ids={999}) == []
    assert DataSourceService.agent_datasources(
        _RowsSession([ds_legacy_off]), allowed_ids={270})[0]["datasource_id"] == 270


def test_list_tables_filters_union_blocked_and_system_and_ignores_legacy_off(monkeypatch):
    ds = _DS(params={
        "driver": "postgresql", "database": "demo",
        "free_query": {"enabled": False, "blocked_tables": ["legacy_tbl"],
                       "max_rows": 150, "timeout_s": 5}})
    _patch_global(monkeypatch, _global_on(blocked_tables=["global_tbl"],
                                          max_rows=300, timeout_s=20))
    monkeypatch.setattr(DataSourceService, "get",
                        staticmethod(lambda session, datasource_id: ds))
    from backend.core.modules.datasource import schema as schema_mod

    monkeypatch.setattr(schema_mod, "list_tables", lambda ds, schema=None, limit=200: {
        "datasource_id": 270, "driver": "postgresql",
        "tables": [
            {"schema": "public", "name": "orders"},
            {"schema": "public", "name": "legacy_tbl"},
            {"schema": "public", "name": "global_tbl"},
            {"schema": "pg_catalog", "name": "pg_user"},
            {"schema": "public", "name": "customers"},
        ],
    })
    payload = DataSourceService.agent_list_tables(object(), 270, schema="public")
    assert payload["tables"] == [
        {"schema": "public", "name": "orders"},
        {"schema": "public", "name": "customers"},
    ]
    assert payload["table_count"] == 2


def test_list_columns_and_run_query_use_effective_policy_and_old_off_allowed(monkeypatch):
    ds = _DS(params={
        "driver": "postgresql", "database": "demo",
        "free_query": {"enabled": False, "blocked_tables": ["legacy_tbl"],
                       "max_rows": 150, "timeout_s": 5}})
    _patch_global(monkeypatch, _global_on(blocked_tables=["global_tbl"],
                                          max_rows=300, timeout_s=20))
    monkeypatch.setattr(DataSourceService, "get",
                        staticmethod(lambda session, datasource_id: ds))
    from backend.core.modules.datasource import schema as schema_mod

    columns_calls: list[str] = []

    def fake_columns(ds, schema, table):  # noqa: ANN001
        columns_calls.append(table)
        return {"datasource_id": 270, "schema": schema, "table": table,
                "columns": [{"name": "id", "type": "int", "nullable": False}]}

    monkeypatch.setattr(schema_mod, "list_columns", fake_columns)
    for blocked in ("legacy_tbl", "global_tbl"):
        with pytest.raises(ApiError) as exc:
            DataSourceService.agent_list_columns(object(), 270, "public", blocked)
        assert exc.value.code == "COMMON-0422"
        assert exc.value.details["reason"] == "table_blocked"
    assert columns_calls == []
    assert DataSourceService.agent_list_columns(
        object(), 270, "public", "orders")["column_count"] == 1
    assert columns_calls == ["orders"]

    exec_calls: list[dict] = []

    def fake_execute(ds, sql_text, params, timeout_s, max_rows):  # noqa: ANN001
        exec_calls.append({"sql": sql_text, "timeout": timeout_s, "max_rows": max_rows})
        return {"columns": ["id", "password"],
                "rows": [{"id": 1, "password": "secret"}], "truncated": False}

    monkeypatch.setattr(ds_service, "_execute_table_query", fake_execute)
    monkeypatch.setattr(ds_service.AuditRecorder, "record",
                        staticmethod(lambda *args, **kwargs: None))
    result = DataSourceService.run_free_query(
        object(), 270, "SELECT id, password FROM public.orders", actor="agent:1")
    assert exec_calls == [{
        "sql": "SELECT id, password FROM public.orders",
        "timeout": 5, "max_rows": 150}]
    assert result["row_count"] == 1 and result["rows"][0]["password"] == "******"
    for blocked in ("legacy_tbl", "global_tbl"):
        with pytest.raises(ApiError) as exc:
            DataSourceService.run_free_query(
                object(), 270, f"SELECT id FROM public.{blocked}", actor="agent:1")
        assert exc.value.code == "COMMON-0422"
        assert exc.value.details["reason"] == "table_blocked"


# ── 迁移/模型结构（不执行迁移、不连库） ─────────────────────────────────────
def test_migration_revision_chain_and_model_columns():
    import importlib

    mod = importlib.import_module(
        "backend.core.migrations.versions.m4_0032_free_query_global_policy")
    assert mod.revision == "m4_0032_free_query_global_policy"
    assert mod.down_revision == "m4_0031_builtin_roles"
    columns = set(AssistantGlobalConfig.__table__.columns.keys())
    assert columns == {
        "config_key", "value_json", "revision", "created_at",
        "created_by", "updated_at", "updated_by",
    }
    assert AssistantGlobalConfig.__tablename__ == "assistant_global_config"
    pk = [c.name for c in AssistantGlobalConfig.__table__.primary_key.columns]
    assert pk == ["config_key"]
