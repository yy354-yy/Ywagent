"""M2-AG-05 MCP 五个 server 薄封装测试（无数据库：契约实现注入 fake）。

覆盖：
- 白名单：incident/knowledge/metric/sql/topology 各自只暴露 02 §3.3 表中
  mcp_server 非空的工具；rule.list/get 仅进程内，任何 server 都拿不到；
- 结果一致性：同一 args + run_token 下，MCP 调用与进程内 ToolExecutor 调用
  逐字段一致（status/result/summary/truncated）；
- 身份只经 run_token：入参 Schema 必填 run_token（+ args），不含 user_id/perm_version；
- 失败映射（07 §6）：缺权限/令牌无效 → FORBIDDEN；契约未装配 → SERVICE_ERROR；
  非 ApiError 异常 → COMMON-0500，且不拖垮 server 进程；
- 未登记工具由 SDK 拒绝（ToolError），不落执行器。
"""

from __future__ import annotations

import json
from typing import Any

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from backend.agent.mcp import SERVERS, incident, knowledge, metric, sql, topology
from backend.agent.mcp._common import build_registry, create_server, error_payload, whitelist
from backend.agent.tools.executor import ToolExecutor
from backend.bootstrap.mcp import main
from backend.shared.common.errors import ApiError
from backend.shared.contracts import AuthContext, contracts

ALL_PERMS = frozenset({
    "tool:incident:read", "tool:evidence:read", "tool:ticket:read",
    "tool:knowledge:read", "tool:metric:read", "tool:graph:query",
    "tool:datasource:query",
})

#: 02 §3.3：server → 白名单工具（顺序即登记顺序）
EXPECTED: dict[str, list[str]] = {
    "incident_mcp": ["incident.search", "incident.get", "evidence.get", "ticket.search"],
    "knowledge_mcp": ["knowledge.search"],
    "metric_mcp": ["metric.query"],
    "topology_mcp": ["graph.query"],
    "sql_mcp": ["datasource.sql_template", "datasource.list_tables",
                "datasource.list_columns", "datasource.query"],
}

#: 工具 → 一次合法调用参数（与 ToolSpec.input_schema.required 对齐）
ARGS: dict[str, dict[str, Any]] = {
    "incident.search": {"q": {"asset_id": 1001}},
    "incident.get": {"incident_id": "INC-20261202-000001"},
    "evidence.get": {"incident_id": "INC-20261202-000001", "analysis_version": 2},
    "ticket.search": {"q": {"status": "OPEN"}},
    "knowledge.search": {"query": "CPU 使用率突增"},
    "metric.query": {"req": {"metric_code": "cpu_usage"}},
    "graph.query": {"template_id": "deps_reverse", "params": {"asset_id": 1001}},
    "datasource.sql_template": {"template_code": "recent_alerts", "params": {}},
    "datasource.list_tables": {},
    "datasource.list_columns": {"table": "orders"},
    "datasource.query": {"sql": "SELECT 1 AS ok"},
}

#: 领域 fake 返回（含各摘要模板引用的键）
RESULT: dict[str, Any] = {
    "total": 3, "analysis_version": 2, "version": 1,
    "node_count": 2, "row_count": 5,
}


class _Domain:
    """任意契约方法的 fake：记录调用并返回固定 dict。"""

    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.result = RESULT if result is None else result
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return self.result

        return call


class _Boom:
    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args, **kwargs):
            raise RuntimeError("boom")

        return call


@pytest.fixture()
def wired():
    """绑定 5 个域 fake + AuthContext 实现，结束后恢复全局注册点。"""
    saved = dict(contracts._contract_impls)
    saved_auth = contracts._authorization_impl
    domains = {name: _Domain() for name in ("incident", "knowledge", "metric", "topology", "datasource")}
    for name, impl in domains.items():
        contracts.bind_contract_impl(name, impl)
    contracts.bind_authorization(lambda token: _ctx(ALL_PERMS))
    try:
        yield domains
    finally:
        contracts._contract_impls.clear()
        contracts._contract_impls.update(saved)
        contracts.bind_authorization(saved_auth)


def _ctx(perms: frozenset[str]) -> AuthContext:
    return AuthContext(user_id=1, permission_codes=perms, perm_version=1)


def _server(server_name: str):
    registry = build_registry()
    return create_server(server_name, registry=registry, executor=ToolExecutor(registry))


def _call(server, tool: str, args: dict[str, Any], token: str = "tok") -> dict[str, Any]:
    result = anyio.run(lambda: server.call_tool(tool, {"run_token": token, "args": args}))
    return json.loads(result.content[0].text)


def test_registry_whitelist_matches_02_3_3() -> None:
    registry = build_registry()
    for server_name, expected in EXPECTED.items():
        assert [s.name for s in whitelist(registry, server_name)] == expected
    exposed = {s.name for s in registry.specs() if s.mcp_server}
    assert exposed == set(ARGS)
    # rule.* 仅进程内，不在任何 server 白名单
    assert whitelist(registry, "incident_mcp") + whitelist(registry, "knowledge_mcp")
    assert not any(s.name.startswith("rule.") for s in registry.specs() if s.mcp_server)


@pytest.mark.parametrize("server_name", list(EXPECTED))
def test_server_exposes_only_whitelisted_tools(wired, server_name: str) -> None:
    server = _server(server_name)
    names = [tool.name for tool in anyio.run(server.list_tools)]
    assert names == EXPECTED[server_name]
    assert server.name == server_name


@pytest.mark.parametrize("server_name,tool", [(s, t) for s, ts in EXPECTED.items() for t in ts])
def test_mcp_result_identical_to_in_process(wired, server_name: str, tool: str) -> None:
    registry = build_registry()
    executor = ToolExecutor(registry)
    server = create_server(server_name, registry=registry, executor=executor)
    args = ARGS[tool]

    in_process = anyio.run(executor.execute, tool, args, "tok", None)
    over_mcp = _call(server, tool, args)

    assert over_mcp.pop("duration_ms") >= 0
    assert in_process.pop("duration_ms") >= 0
    assert over_mcp == in_process
    assert over_mcp["status"] == "OK"


def test_contract_args_reach_domain_impl(wired) -> None:
    server = _server("metric_mcp")
    _call(server, "metric.query", {"req": {"metric_code": "cpu_usage"}})
    calls = wired["metric"].calls
    assert calls and calls[0][0] == "query_metric"
    assert calls[0][1][0] == {"metric_code": "cpu_usage"}


def test_input_schema_has_no_self_reported_identity(wired) -> None:
    for server_name in EXPECTED:
        for tool in anyio.run(_server(server_name).list_tools):
            schema = tool.input_schema
            assert schema["required"] == ["run_token", "args"]
            assert set(schema["properties"]) == {"run_token", "args", "run_id"}
            assert "user_id" not in schema["properties"]
            assert "perm_version" not in schema["properties"]


def test_permission_denied_is_forbidden_envelope(wired) -> None:
    contracts.bind_authorization(lambda token: _ctx(frozenset({"tool:evidence:read"})))
    payload = _call(_server("incident_mcp"), "incident.get", ARGS["incident.get"])
    assert payload == {"status": "FORBIDDEN", "error_code": "AUTH-1403", "summary": None}


def test_invalid_run_token_is_forbidden(wired) -> None:
    def _reject(token: str) -> AuthContext:
        raise ApiError("AUTH-1403", details={"reason": "run_token_invalid"})

    contracts.bind_authorization(_reject)
    payload = _call(_server("knowledge_mcp"), "knowledge.search", ARGS["knowledge.search"])
    assert payload["status"] == "FORBIDDEN"
    assert payload["error_code"] == "AUTH-1403"


def test_missing_required_arg_returns_validation(wired) -> None:
    payload = _call(_server("topology_mcp"), "graph.query", {"template_id": "deps_reverse"})
    assert payload == {"status": "VALIDATION", "error_code": "COMMON-0422", "summary": None}


def test_unbound_contract_is_service_error(wired) -> None:
    contracts._contract_impls.pop("metric")
    payload = _call(_server("metric_mcp"), "metric.query", ARGS["metric.query"])
    assert payload["status"] == "SERVICE_ERROR"
    assert payload["error_code"] == "COMMON-0503"


def test_unexpected_exception_is_service_error_and_server_survives(wired) -> None:
    contracts.bind_contract_impl("metric", _Boom())
    server = _server("metric_mcp")
    payload = _call(server, "metric.query", ARGS["metric.query"])
    assert payload == {"status": "SERVICE_ERROR", "error_code": "COMMON-0500", "summary": None}
    contracts.bind_contract_impl("metric", _Domain())
    assert _call(server, "metric.query", ARGS["metric.query"])["status"] == "OK"


def test_unknown_tool_rejected_by_sdk(wired) -> None:
    server = _server("incident_mcp")
    with pytest.raises(ToolError):
        anyio.run(lambda: server.call_tool("rule.list", {"run_token": "tok", "args": {}}))


def test_error_payload_status_mapping() -> None:
    assert error_payload(ApiError("AUTH-1403"))["status"] == "FORBIDDEN"
    assert error_payload(ApiError("TOOL-1403"))["status"] == "FORBIDDEN"
    assert error_payload(ApiError("TOOL-1504"))["status"] == "TIMEOUT"
    assert error_payload(ApiError("TOOL-1422"))["status"] == "VALIDATION"
    assert error_payload(ApiError("DS-1004"))["status"] == "SERVICE_ERROR"
    assert error_payload(ApiError("DS-1004"))["error_code"] == "DS-1004"


def test_server_names_match_directories() -> None:
    assert SERVERS == {
        "incident": "incident_mcp", "knowledge": "knowledge_mcp",
        "metric": "metric_mcp", "sql": "sql_mcp", "topology": "topology_mcp",
    }
    for module, key in ((incident, "incident"), (knowledge, "knowledge"),
                        (metric, "metric"), (sql, "sql"), (topology, "topology")):
        assert module.SERVER_NAME == SERVERS[key]


def test_main_requires_server_name(capsys) -> None:
    assert main([]) == 2
    assert "用法" in capsys.readouterr().err
