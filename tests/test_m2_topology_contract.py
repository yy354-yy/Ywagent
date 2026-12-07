"""M2-AG-01 图谱有参模板契约测试（graph.query；真金仓 + fake GraphEngine）。

覆盖：
- 模板白名单：未登记 template_id / 缺 asset_id / 非法 max_depth → COMMON-0422；
- 函数权限缺失 → AUTH-1403（deny-only）；
- 无活动 GRAPH build（发布指针缺失）→ COMMON-0404，不落任意 Cypher；
- 深度按模板上限截断（deps_reverse ≤3、impact_downstream ≤2）并回传实际深度；
- 显式 ASSET 授权：起点不可见即拒；命中节点裁剪 + truncated/coverage_note 标注；
- 无显式授权（或通配）→ 不额外裁剪；
- graph.query 经 ToolExecutor 进程内调用，摘要只带模板与节点数。

Neo4j 不参与：GraphEngine 由 fake 注入，仅验证契约层口径（真图谱查询见
test_asset_topology.py::test_query_path_depth_limit_and_truncation）。
"""

from __future__ import annotations

import uuid

import pytest

from backend.agent.tools.executor import ToolExecutor, bind_default_tools, declare_default_tools
from backend.agent.tools.registry import ToolRegistry
from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.topology.contracts import TEMPLATES, TopologyContractAdapter
from backend.shared.common.errors import ApiError
from backend.shared.contracts import contracts
from tests import m2ac_common as common

pytestmark = pytest.mark.usefixtures("kingbase_engine")

BUILD_ID = 730_001


class FakeEngine:
    """记录调用参数的 GraphEngine 替身（返回固定路径结果）。"""

    def __init__(self, result: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.result = result or _paths_result()

    def query_path(self, asset_id, rel_type, direction, max_depth, *, build_id):
        self.calls.append({
            "method": "query_path", "asset_id": int(asset_id),
            "rel_type": rel_type, "direction": direction,
            "max_depth": int(max_depth), "build_id": int(build_id),
        })
        return self.result

    def query_path_between(self, from_asset_id, to_asset_id, rel_type, max_depth,
                           *, build_id):
        self.calls.append({
            "method": "query_path_between", "from_id": int(from_asset_id),
            "to_id": int(to_asset_id), "rel_type": rel_type,
            "max_depth": int(max_depth), "build_id": int(build_id),
        })
        return self.result


def _paths_result(nodes: tuple[int, ...] = (1001, 1002), truncated: bool = False) -> dict:
    return {
        "build_id": BUILD_ID,
        "start_asset_id": nodes[0] if nodes else 0,
        "rel_type": "DEPENDS_ON", "direction": "in", "max_depth": 3,
        "paths": [{
            "nodes": [
                {"asset_id": aid, "asset_type": "Service",
                 "name": f"TESTAS-n{aid}", "environment": "TESTAS"}
                for aid in nodes
            ],
            "rel_types": ["DEPENDS_ON"] * max(len(nodes) - 1, 0),
        }],
        "node_count": len(nodes),
        "truncated": truncated,
        "coverage_note": "引擎侧截断" if truncated else None,
    }


def _adapter(engine: FakeEngine, build_id: int | None = BUILD_ID) -> TopologyContractAdapter:
    return TopologyContractAdapter(engine=engine, active_provider=lambda: build_id)


@pytest.fixture()
def cleanup(kingbase_engine):
    yield
    common.cleanup(kingbase_engine)


def _make_token(kingbase_engine, perms: list[str], prefix: str = "TESTASST") -> tuple[int, str]:
    uid, jti = common.make_user(kingbase_engine, prefix + "GQ" + uuid.uuid4().hex[:8], perms)
    return uid, common.mint_token(uid, jti)


@pytest.fixture()
def user(kingbase_engine, cleanup):
    return _make_token(kingbase_engine, ["tool:graph:query"])


@pytest.fixture()
def bound():
    from backend.bootstrap.composition import _bind_agent_contracts, bind_security

    bind_security()
    _bind_agent_contracts()
    return contracts


def test_templates_are_whitelisted_with_depth_caps() -> None:
    assert set(TEMPLATES) == {
        "deps_reverse", "impact_downstream", "path_between", "neighbors"}
    assert TEMPLATES["deps_reverse"]["direction"] == "in"
    assert TEMPLATES["deps_reverse"]["max_depth"] == 3
    assert TEMPLATES["impact_downstream"]["direction"] == "out"
    assert TEMPLATES["impact_downstream"]["max_depth"] == 2
    assert TEMPLATES["path_between"]["direction"] == "both"
    assert TEMPLATES["path_between"]["max_depth"] == 4
    assert TEMPLATES["neighbors"]["max_depth"] == 1


def test_unknown_template_rejected(user) -> None:
    _, token = user
    with pytest.raises(ApiError) as exc:
        _adapter(FakeEngine()).query_template("MATCH_ALL", {"asset_id": 1001}, token)
    assert exc.value.code == "COMMON-0422"
    assert exc.value.details["field"] == "template_id"


@pytest.mark.parametrize("params,field", [
    ({}, "asset_id"),
    ({"asset_id": "not-a-number"}, "asset_id"),
    ({"asset_id": 1001, "max_depth": "deep"}, "max_depth"),
])
def test_invalid_params_rejected(user, params, field) -> None:
    _, token = user
    engine = FakeEngine()
    with pytest.raises(ApiError) as exc:
        _adapter(engine).query_template("deps_reverse", params, token)
    assert exc.value.code == "COMMON-0422"
    assert exc.value.details["field"] == field
    assert engine.calls == []


def test_permission_denied(kingbase_engine, cleanup) -> None:
    _, token = _make_token(kingbase_engine, ["topology:read"])
    engine = FakeEngine()
    with pytest.raises(ApiError) as exc:
        _adapter(engine).query_template("deps_reverse", {"asset_id": 1001}, token)
    assert exc.value.code == "AUTH-1403"
    assert exc.value.details["required"] == ["tool:graph:query"]
    assert engine.calls == []


def test_no_active_build_rejected(user) -> None:
    _, token = user
    engine = FakeEngine()
    with pytest.raises(ApiError) as exc:
        _adapter(engine, build_id=None).query_template(
            "deps_reverse", {"asset_id": 1001}, token)
    assert exc.value.code == "COMMON-0404"
    assert exc.value.details["reason"] == "no_active_build"
    assert engine.calls == []


@pytest.mark.parametrize("template_id,requested,expected_depth,expected_dir", [
    ("deps_reverse", 9, 3, "in"),
    ("deps_reverse", 2, 2, "in"),
    ("deps_reverse", 0, 1, "in"),
    ("impact_downstream", 9, 2, "out"),
])
def test_depth_clipped_to_template_cap(user, template_id, requested, expected_depth, expected_dir) -> None:
    _, token = user
    engine = FakeEngine()
    got = _adapter(engine).query_template(
        template_id, {"asset_id": 1001, "max_depth": requested}, token)
    assert got["max_depth"] == expected_depth
    assert engine.calls == [{
        "method": "query_path", "asset_id": 1001,
        "rel_type": "DEPENDS_ON", "direction": expected_dir,
        "max_depth": expected_depth, "build_id": BUILD_ID,
    }]


def _scripted_query_path(engine, by_direction):
    def _query(asset_id, rel_type, direction, max_depth, *, build_id):
        engine.calls.append({
            "method": "query_path", "asset_id": int(asset_id),
            "rel_type": rel_type, "direction": direction,
            "max_depth": int(max_depth), "build_id": int(build_id),
        })
        return by_direction[direction]

    return _query


def test_path_between_depth_and_params(user) -> None:
    _, token = user
    engine = FakeEngine(_paths_result((1001, 1002)))
    got = _adapter(engine).query_template("path_between", {
        "from_id": 1001, "to_id": 1002, "max_depth": 9,
    }, token)
    assert got["max_depth"] == 4
    assert got["from_asset_id"] == 1001 and got["to_asset_id"] == 1002
    assert engine.calls == [{
        "method": "query_path_between", "from_id": 1001, "to_id": 1002,
        "rel_type": "DEPENDS_ON", "max_depth": 4, "build_id": BUILD_ID,
    }]


def test_path_between_requires_both_endpoints(user) -> None:
    _, token = user
    engine = FakeEngine()
    with pytest.raises(ApiError) as exc:
        _adapter(engine).query_template("path_between", {"from_id": 1001}, token)
    assert exc.value.code == "COMMON-0422"
    assert exc.value.details["field"] == "to_id"
    assert engine.calls == []


def test_neighbors_merges_both_directions(user) -> None:
    _, token = user
    out = _paths_result((1001, 2001))
    incoming = _paths_result((1001, 2002))
    engine = FakeEngine(out)
    engine.query_path = _scripted_query_path(engine, {"out": out, "in": incoming})
    got = _adapter(engine).query_template("neighbors", {
        "asset_id": 1001, "max_depth": 9,
    }, token)
    assert got["max_depth"] == 1 and got["direction"] == "both"
    assert [c["direction"] for c in engine.calls] == ["out", "in"]
    reached = {n["asset_id"] for p in got["paths"] for n in p["nodes"]
               if not n.get("hidden")}
    assert reached == {1001, 2001, 2002}


def test_no_explicit_scope_returns_unclipped(user) -> None:
    _, token = user
    engine = FakeEngine(_paths_result((1001, 1002)))
    got = _adapter(engine).query_template("deps_reverse", {"asset_id": 1001}, token)
    assert got["auth_scope"] is None
    assert got["node_count"] == 2
    assert got["truncated"] is False
    assert [n["asset_id"] for p in got["paths"] for n in p["nodes"]] == [1001, 1002]


def test_explicit_scope_clips_nodes(user) -> None:
    uid, token = user
    AuthorizationService().grant(
        "USER", uid, "DATA", "ASSET", resource_id=1001, operator=common.CREATOR)
    engine = FakeEngine(_paths_result((1001, 1002)))
    got = _adapter(engine).query_template("deps_reverse", {"asset_id": 1001}, token)
    assert got["auth_scope"] == [1001]
    assert got["node_count"] == 1
    assert got["truncated"] is True
    assert "路径经过 1 个无权查看的节点" in (got["coverage_note"] or "")
    nodes = got["paths"][0]["nodes"]
    assert nodes[0]["asset_id"] == 1001
    assert nodes[1] == {"hidden": True, "label": "Service"}


def test_explicit_scope_hides_start_asset(user) -> None:
    uid, token = user
    AuthorizationService().grant(
        "USER", uid, "DATA", "ASSET", resource_id=1002, operator=common.CREATOR)
    engine = FakeEngine(_paths_result((1001, 1002)))
    with pytest.raises(ApiError) as exc:
        _adapter(engine).query_template("deps_reverse", {"asset_id": 1001}, token)
    assert exc.value.code == "AUTH-1403"
    assert exc.value.details == {"reason": "asset_scope", "asset_id": 1001}
    assert engine.calls == []


def test_wildcard_scope_does_not_clip(user) -> None:
    uid, token = user
    AuthorizationService().grant(
        "USER", uid, "DATA", "ASSET", resource_id=None, operator=common.CREATOR)
    engine = FakeEngine(_paths_result((1001, 1002)))
    got = _adapter(engine).query_template("deps_reverse", {"asset_id": 1001}, token)
    assert got["auth_scope"] is None
    assert got["node_count"] == 2
    assert got["truncated"] is False


@pytest.fixture()
def graph_releases(sessionmaker_):
    """GRAPH 发布记录清理（本文件用例自建，不依赖 conftest 的 TESTAS 前缀）。"""
    refs: list[str] = []
    yield refs
    if not refs:
        return
    from sqlalchemy import text

    with sessionmaker_() as s, s.begin():
        for ref in refs:
            s.execute(text(
                "DELETE FROM release_activation_history "
                "WHERE object_type = 'GRAPH' AND object_ref = :r"), {"r": ref})
            s.execute(text(
                "DELETE FROM release_active_pointer "
                "WHERE object_type = 'GRAPH' AND object_ref = :r"), {"r": ref})
            s.execute(text(
                "DELETE FROM release_record "
                "WHERE object_type = 'GRAPH' AND object_ref = :r"), {"r": ref})


def test_active_build_id_resolved_from_release_pointer(user, graph_releases) -> None:
    """active_provider 缺省时走 ReleaseService 活动指针（GRAPH），免任意 build_id 注入。"""
    from backend.core.modules.release.service import ReleaseService

    _, token = user
    marker = 730_500 + int(uuid.uuid4().hex[:4], 16)
    ref = str(marker)
    graph_releases.append(ref)
    release = ReleaseService().create_release(
        "GRAPH", ref, {"build_id": marker}, operator=common.CREATOR)
    ReleaseService().activate("GRAPH", ref, release["release_id"], operator=common.CREATOR)

    engine = FakeEngine()
    got = TopologyContractAdapter(engine=engine, active_provider=None).query_template(
        "deps_reverse", {"asset_id": 1001}, token)
    assert engine.calls and engine.calls[0]["build_id"] == marker
    assert got["build_id"] == marker


def test_graph_query_tool_via_executor(user, bound, sessionmaker_) -> None:
    _, token = user
    original = contracts.contract_impl("topology")
    contracts.bind_contract_impl("topology", _adapter(FakeEngine(_paths_result((1001, 1002)))))
    try:
        registry = ToolRegistry()
        declare_default_tools(registry)
        bind_default_tools(registry)
        assert registry.unbound() == []
        executor = ToolExecutor(registry, sessionmaker_)
        out = _run(executor, "graph.query", {
            "template_id": "deps_reverse",
            "params": {"asset_id": 1001, "max_depth": 9},
        }, token)
        assert out["status"] == "OK"
        assert out["result"]["max_depth"] == 3
        assert out["result"]["build_id"] == BUILD_ID
        assert out["summary"] == "图谱模板 deps_reverse 返回 2 个节点"
    finally:
        contracts.bind_contract_impl("topology", original)


def test_graph_query_tool_requires_permission(kingbase_engine, bound, cleanup, sessionmaker_) -> None:
    _, token = _make_token(kingbase_engine, ["topology:read"])
    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    executor = ToolExecutor(registry, sessionmaker_)
    with pytest.raises(ApiError) as exc:
        _run(executor, "graph.query", {
            "template_id": "deps_reverse", "params": {"asset_id": 1001},
        }, token)
    assert exc.value.code == "AUTH-1403"


def _run(executor: ToolExecutor, name: str, args: dict, token: str) -> dict:
    import anyio

    return anyio.run(executor.execute, name, args, token, None)
