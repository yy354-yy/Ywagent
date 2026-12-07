"""M1-AS-01/02/03 + M1-RL-01 资产/图谱/发布集成测试（真金仓 + 真 Neo4j）。

前缀 TESTAS（created_by=pytest-m1as），用例后清理（conftest）；
Neo4j 测试前 MATCH (n {build_id:'TESTAS'}) DETACH DELETE n，用例后按 build_id 批次清理。

覆盖：
- resolve 三分支：唯一命中 / MULTI（直键+别名双命中）/ ZERO→pending + 人工绑定；
- 导入→BUILDING→VALIDATING→READY（计数校验）→PUBLISH→active_build_id 可查；
- 激活历史一条（PUBLISH）；rollback 指针切回 + 历史只增不改；
- query_path：限深（depth>3 按 3 截断并标注 truncated）、build_id 隔离（另一批次为空）；
- graph_build 状态机非法迁移拒（TOP-1004）；
- 端点权限（topology:read/publish）。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi.testclient import TestClient
from neo4j import GraphDatabase
from sqlalchemy import text

from backend.core.infrastructure.neo4j.adapter import QUERY_MAX_DEPTH, GraphAdapter
from backend.core.modules.asset.service import AssetService
from backend.core.modules.release.service import ReleaseService
from backend.core.modules.topology.service import TopologyService
from backend.shared.common.errors import ApiError
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m1as"

YAML_TMPL = """
assets:
  - asset_type: DatabaseInstance
    name: {db}
    source_type: TESTAS-cmdb
    external_key: {db_key}
    environment: TESTAS
  - asset_type: Service
    name: {svc}
    source_type: TESTAS-cmdb
    external_key: {svc_key}
    environment: TESTAS
  - asset_type: Host
    name: {host}
    source_type: TESTAS-cmdb
    external_key: {host_key}
    environment: TESTAS
relations:
  - type: DEPENDS_ON
    from: {svc_key}
    to: {db_key}
    environment: TESTAS
  - type: DEPLOYED_ON
    from: {svc_key}
    to: {host_key}
    environment: TESTAS
"""


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _yaml(uid: str) -> str:
    return YAML_TMPL.format(
        db=f"TESTAS-db-{uid}", db_key=f"TESTAS-dbkey-{uid}",
        svc=f"TESTAS-svc-{uid}", svc_key=f"TESTAS-svckey-{uid}",
        host=f"TESTAS-host-{uid}", host_key=f"TESTAS-hostkey-{uid}",
    )


@pytest.fixture(scope="module")
def neo4j_adapter():
    adapter = GraphAdapter()
    # 任务卡口径：批次标记预清理（历史遗留标记）
    with GraphDatabase.driver(
        adapter._uri, auth=(adapter._user, adapter._password)
    ) as driver:
        driver.execute_query("MATCH (n {build_id: 'TESTAS'}) DETACH DELETE n")
    yield adapter
    from backend.core.infrastructure.neo4j.adapter import reset_driver_singleton

    reset_driver_singleton()


_created_builds: list[int] = []


def _track(build_id: int | None) -> None:
    if build_id:
        _created_builds.append(int(build_id))


@pytest.fixture(autouse=True)
def _neo4j_batch_cleanup(neo4j_adapter):
    """用例后清理本用例写入的 Neo4j 批次（build_id 不匹配即删）。"""
    _created_builds.clear()
    yield
    for bid in _created_builds:
        try:
            neo4j_adapter.cleanup_build(bid)
        except ApiError:
            pass
    _created_builds.clear()


@pytest.fixture(autouse=True)
def _admin_resolver():
    """注入权威权限解析器：topology:read/publish + asset:manage。"""
    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(
                {"topology:read", "topology:publish", "asset:manage", "topology:build"}),
        )
    set_authorization_resolver(_resolver)
    perm_cache.clear()
    yield
    set_authorization_resolver(None)
    perm_cache.clear()


def _admin_client() -> TestClient:
    from fastapi import FastAPI

    from backend.core.api.v1.topology import router as topology_router
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    token = jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": "pytest-m1as",
         "jti": f"t-{uuid.uuid4().hex[:8]}",
         "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )
    app = FastAPI()
    app.include_router(topology_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


# ---------------------------------------------------------------- resolve 三分支

def test_resolve_unique_and_alias(sessionmaker_) -> None:
    svc = AssetService()
    created = svc.register_asset(
        "Service", f"TESTAS-svc-{_uid()}", "TESTAS-cmdb", f"TESTAS-key-{_uid()}",
        environment="TESTAS", aliases=[f"TESTAS-alias-{_uid()}"], operator=OPERATOR,
    )
    hit = svc.resolve_asset(created["source_type"], created["external_key"],
                            environment="TESTAS", operator=OPERATOR)
    assert hit == created["asset_id"]


def test_resolve_multi_branch_writes_pending(sessionmaker_) -> None:
    svc = AssetService()
    uid = _uid()
    a = svc.register_asset("Service", f"TESTAS-a-{uid}", "TESTAS-cmdb",
                           f"TESTAS-multikey-{uid}", environment="TESTAS",
                           operator=OPERATOR)
    b = svc.register_asset("DatabaseInstance", f"TESTAS-b-{uid}", "TESTAS-cmdb",
                           f"TESTAS-other-{uid}", environment="TESTAS",
                           operator=OPERATOR)
    # 别名与 a 的外部唯一键同名（同 source_type 登记）→ 同键双命中 → MULTI
    svc.add_alias(b["asset_id"], f"TESTAS-multikey-{uid}", "TESTAS-cmdb",
                  operator=OPERATOR)
    resolved = svc.resolve_asset("TESTAS-cmdb", f"TESTAS-multikey-{uid}",
                                 environment="TESTAS", operator=OPERATOR)
    assert resolved is None  # MULTI → 返回 None
    _ = a
    with sessionmaker_() as s:
        row = s.execute(text(
            "SELECT reason, status FROM public.asset_match_pending "
            "WHERE external_key = :k AND source_type = 'TESTAS-cmdb' "
            "AND status = 'PENDING' AND reason = 'MULTI'"
        ), {"k": f"TESTAS-multikey-{uid}"}).first()
    assert row is not None, "MULTI 分支应写 pending"


def test_resolve_zero_branch_and_bind(sessionmaker_) -> None:
    svc = AssetService()
    missing = f"TESTAS-zero-{_uid()}"
    resolved = svc.resolve_asset("TESTAS-cmdb", missing, environment="TESTAS",
                                 raw={"labels": {"job": missing}},
                                 operator=OPERATOR)
    assert resolved is None
    pending = svc.list_pending()
    row = next(p for p in pending if p["external_key"] == missing)
    assert row["reason"] == "ZERO" and row["status"] == "PENDING"
    asset = svc.register_asset("Host", f"TESTAS-host-{_uid()}", "TESTAS-cmdb",
                               f"TESTAS-bindkey-{_uid()}", environment="TESTAS",
                               operator=OPERATOR)
    bound = svc.bind_pending(row["pending_id"], asset["asset_id"], operator=OPERATOR)
    assert bound["status"] == "RESOLVED"
    assert bound["resolved_asset_id"] == asset["asset_id"]


# ---------------------------------------------------------------- 导入与发布

def test_import_to_ready_and_publish_and_active(neo4j_adapter, sessionmaker_) -> None:
    svc = TopologyService()
    uid = _uid()
    built = svc.import_assets_yaml(_yaml(uid), publish=False, operator=OPERATOR)
    _track(built["build_id"])
    assert built["status"] == "READY"
    assert built["node_count"] == 3 and built["edge_count"] == 2

    counts = neo4j_adapter.count_build(built["build_id"])
    assert counts == {"node_count": 3, "edge_count": 2}

    release_service = ReleaseService()
    created = release_service.create_release(
        "GRAPH", str(built["build_id"]),
        {"build_id": built["build_id"]}, operator=OPERATOR,
    )
    activated = release_service.activate(
        "GRAPH", str(built["build_id"]), created["release_id"], operator=OPERATOR)
    assert activated["status"] == "PUBLISHED"

    active = svc.active_topology()
    assert active["active_build_id"] == built["build_id"]
    assert active["release_id"] == created["release_id"]

    # 激活历史一条（PUBLISH）
    with sessionmaker_() as s:
        n_hist = s.execute(text(
            "SELECT count(*) FROM public.release_activation_history "
            "WHERE release_id = :rid AND operation_type = 'PUBLISH'"
        ), {"rid": created["release_id"]}).scalar()
    assert n_hist == 1


def test_full_import_with_publish_flag(neo4j_adapter, sessionmaker_) -> None:
    svc = TopologyService()
    built = svc.import_assets_yaml(_yaml(_uid()), publish=True, operator=OPERATOR)
    _track(built["build_id"])
    assert built["status"] == "READY"
    assert "release_id" in built
    active = svc.active_topology()
    assert active["active_build_id"] == built["build_id"]
    with sessionmaker_() as s:
        status = s.execute(text(
            "SELECT status FROM public.release_record WHERE release_id = :rid"
        ), {"rid": built["release_id"]}).scalar()
    assert status == "PUBLISHED"


def test_rollback_switches_pointer_history_append_only(neo4j_adapter, sessionmaker_) -> None:
    """同对象两个 release：v1 → v2 → 回滚 v1；指针切回、历史只增不改。"""
    svc = TopologyService()
    release_service = ReleaseService()
    built = svc.import_assets_yaml(_yaml(_uid()), publish=False, operator=OPERATOR)
    _track(built["build_id"])
    ref = str(built["build_id"])
    r1 = release_service.create_release("GRAPH", ref,
                                        {"build_id": built["build_id"], "v": 1},
                                        operator=OPERATOR)
    release_service.activate("GRAPH", ref, r1["release_id"], operator=OPERATOR)
    r2 = release_service.create_release("GRAPH", ref,
                                        {"build_id": built["build_id"], "v": 2},
                                        operator=OPERATOR)
    release_service.activate("GRAPH", ref, r2["release_id"], operator=OPERATOR)
    assert release_service.active_release_id("GRAPH", ref) == r2["release_id"]
    with sessionmaker_() as s:
        v1_before = s.execute(text(
            "SELECT status, published_at IS NOT NULL FROM public.release_record "
            "WHERE release_id = :rid"
        ), {"rid": r1["release_id"]}).first()

    rolled = release_service.rollback("GRAPH", ref, r1["release_id"], operator=OPERATOR)
    assert rolled["active_release_id"] == r1["release_id"]
    assert rolled["previous_release_id"] == r2["release_id"]
    assert release_service.active_release_id("GRAPH", ref) == r1["release_id"]

    with sessionmaker_() as s:
        rows = s.execute(text(
            "SELECT operation_type, operator FROM public.release_activation_history "
            "WHERE object_type = 'GRAPH' AND object_ref = :ref ORDER BY activation_id"
        ), {"ref": ref}).all()
        v1_after = s.execute(text(
            "SELECT status FROM public.release_record WHERE release_id = :rid"
        ), {"rid": r1["release_id"]}).scalar()
    assert [r[0] for r in rows] == ["PUBLISH", "PUBLISH", "ROLLBACK"]
    assert rows[-1][1] == OPERATOR
    # 不改历史记录：回滚后 release_record 行状态保持（指针才是权威投影）
    assert v1_before[0] == "SUPERSEDED" and v1_after == "SUPERSEDED"


# ---------------------------------------------------------------- query_path

def test_query_path_depth_limit_and_truncation(neo4j_adapter) -> None:
    # 4 层链：D-DEPENDS_ON->C->B->A（in 方向自 D 逆推）
    uid = _uid()
    svc = AssetService()
    ids = {}
    for i, t in enumerate(("D", "C", "B", "A")):
        a = svc.register_asset("Service", f"TESTAS-q{i}-{uid}", "TESTAS-cmdb",
                               f"TESTAS-q{i}-{uid}", environment="TESTAS",
                               operator=OPERATOR)
        ids[t] = int(a["asset_id"])
    # 依赖链：C-DEPENDS_ON->D、B->C、A->B；in 方向自 D 逆推上游
    nodes = [{"asset_type": "Service", "asset_id": aid, "name": f"n{t}",
              "environment": "TESTAS"} for t, aid in ids.items()]
    edges = [{"rel_type": "DEPENDS_ON", "from_asset_id": ids["C"],
              "to_asset_id": ids["D"]},
             {"rel_type": "DEPENDS_ON", "from_asset_id": ids["B"],
              "to_asset_id": ids["C"]},
             {"rel_type": "DEPENDS_ON", "from_asset_id": ids["A"],
              "to_asset_id": ids["B"]}]
    build_id = 990_000_000 + int(uid[:6], 16) % 90_000_000
    neo4j_adapter.write_build(build_id, nodes, edges)
    _track(build_id)

    r2 = neo4j_adapter.query_path(ids["D"], "DEPENDS_ON", "in", 2, build_id=build_id)
    assert r2["truncated"] is False and r2["max_depth"] == 2
    reached = {n["asset_id"] for p in r2["paths"] for n in p["nodes"]}
    assert ids["C"] in reached and ids["B"] in reached and ids["A"] not in reached

    r5 = neo4j_adapter.query_path(ids["D"], "DEPENDS_ON", "in", 5, build_id=build_id)
    assert r5["max_depth"] == QUERY_MAX_DEPTH  # 限深 ≤4
    assert r5["truncated"] is True
    assert r5["coverage_note"]

    between = neo4j_adapter.query_path_between(
        ids["D"], ids["A"], "DEPENDS_ON", 4, build_id=build_id)
    assert between["max_depth"] == 4 and between["paths"]
    assert {n["asset_id"] for n in between["paths"][0]["nodes"]} == set(ids.values())

    with pytest.raises(ApiError) as ei:
        neo4j_adapter.query_path(ids["D"], "HACKS", "in", 2, build_id=build_id)
    assert ei.value.code == "COMMON-0422"


def test_query_path_build_id_isolation(neo4j_adapter, sessionmaker_) -> None:
    uid = _uid()
    svc = TopologyService()
    b1 = svc.import_assets_yaml(_yaml(uid), publish=False, operator=OPERATOR)
    b2 = svc.import_assets_yaml(_yaml(_uid()), publish=False, operator=OPERATOR)
    _track(b1["build_id"]); _track(b2["build_id"])
    # b1 的起点资产（uid 精确键）用 b2 的批次约束查询 → 空（build_id 隔离）
    with sessionmaker_() as s:
        aid = s.execute(text(
            "SELECT asset_id FROM public.asset "
            "WHERE external_key = :k AND environment = 'TESTAS'"
        ), {"k": f"TESTAS-dbkey-{uid}"}).scalar()
    r = neo4j_adapter.query_path(int(aid), "DEPENDS_ON", "in", 2, build_id=b2["build_id"])
    assert r["paths"] == [] and r["node_count"] == 0
    # 同批次查询有结果（对照）
    r_same = neo4j_adapter.query_path(int(aid), "DEPENDS_ON", "in", 2,
                                      build_id=b1["build_id"])
    assert r_same["node_count"] > 0


# ---------------------------------------------------------------- 状态机

def test_graph_build_illegal_transition_rejected(neo4j_adapter) -> None:
    svc = TopologyService()
    built = svc.import_assets_yaml(_yaml(_uid()), publish=False, operator=OPERATOR)
    _track(built["build_id"])
    with pytest.raises(ApiError) as ei:
        svc.transition_build(built["build_id"], "VALIDATING", operator=OPERATOR)
    assert ei.value.code == "TOP-1004"  # READY → VALIDATING 不在迁移表
    with pytest.raises(ApiError) as ei2:
        svc.transition_build(built["build_id"], "PURGED", operator=OPERATOR)
    assert ei2.value.code == "TOP-1004"


def test_import_validation_rejects_bad_type_and_relation(neo4j_adapter) -> None:
    svc = TopologyService()
    bad_type = _yaml(_uid()).replace("DatabaseInstance", "K8sCluster")
    with pytest.raises(ApiError) as ei:
        svc.import_assets_yaml(bad_type, publish=False, operator=OPERATOR)
    assert ei.value.code == "COMMON-0422"
    bad_rel = _yaml(_uid()).replace("DEPENDS_ON", "OWNS")
    with pytest.raises(ApiError) as ei2:
        svc.import_assets_yaml(bad_rel, publish=False, operator=OPERATOR)
    assert ei2.value.code == "COMMON-0422"


# ---------------------------------------------------------------- 端点与权限

def test_topology_api_endpoints(neo4j_adapter, sessionmaker_) -> None:
    client = _admin_client()
    uid = _uid()
    resp = client.post("/api/v1/topology/import-yaml",
                       json={"yaml": _yaml(uid), "publish": True})
    assert resp.status_code == 200, resp.text
    body = resp.json()["data"]
    _track(body["build_id"])
    assert body["status"] == "READY"
    resp2 = client.get("/api/v1/topology/active")
    assert resp2.status_code == 200
    assert resp2.json()["data"]["active_build_id"] == body["build_id"]

    # 端点链路 operator=AuthContext 兜底（username 不入快照）→ 显式清理本用例行
    ref = str(body["build_id"])
    with sessionmaker_() as s, s.begin():
        s.execute(text(
            "DELETE FROM public.release_activation_history WHERE release_id IN "
            "(SELECT release_id FROM public.release_record "
            "WHERE object_type='GRAPH' AND object_ref=:ref)"), {"ref": ref})
        s.execute(text(
            "DELETE FROM public.release_active_pointer WHERE release_id IN "
            "(SELECT release_id FROM public.release_record "
            "WHERE object_type='GRAPH' AND object_ref=:ref)"), {"ref": ref})
        s.execute(text(
            "DELETE FROM public.release_record "
            "WHERE object_type='GRAPH' AND object_ref=:ref"), {"ref": ref})
        s.execute(text("DELETE FROM public.graph_build WHERE build_id::text=:ref"),
                  {"ref": ref})
        s.execute(text(
            "DELETE FROM public.audit_log WHERE object_id=:ref "
            "AND event_code IN ('release_activated','graph_build_ready')"),
            {"ref": ref})


def test_topology_api_permission_denied() -> None:
    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"topology:read"}),  # 无 publish 权限
        )
    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        client = _admin_client()
        resp = client.post("/api/v1/topology/import-yaml",
                           json={"yaml": _yaml(_uid()), "publish": False})
        assert resp.status_code == 403
        assert resp.json()["code"] == "AUTH-1403"
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
