"""M3-03 图谱构建工作台（五 Tab 预览 / 发布 / 中止 / 浏览 / 旧版本清理）集成测试。

真金仓 + 真 Neo4j；前缀 TESTGW（created_by=pytest-m3gw），用例后按 build_id 清理批次，
金仓数据由 conftest 按前缀清理。
"""

from __future__ import annotations

import time
import uuid
from datetime import timedelta

import jwt
import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from neo4j import GraphDatabase
from sqlalchemy import text

from backend.core.infrastructure.neo4j.adapter import GraphAdapter, reset_driver_singleton
from backend.core.modules.asset.service import AssetService
from backend.core.modules.incident.models import Incident
from backend.core.modules.topology.service import TopologyService
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m3gw"

YAML_TMPL = """
assets:
  - asset_type: DatabaseInstance
    name: {db}
    source_type: TESTGW-cmdb
    external_key: {db_key}
    environment: TESTGW
  - asset_type: Service
    name: {svc}
    source_type: TESTGW-cmdb
    external_key: {svc_key}
    environment: TESTGW
  - asset_type: Host
    name: {host}
    source_type: TESTGW-cmdb
    external_key: {host_key}
    environment: TESTGW
relations:
  - type: DEPENDS_ON
    from: {svc_key}
    to: {db_key}
    environment: TESTGW
  - type: DEPLOYED_ON
    from: {svc_key}
    to: {host_key}
    environment: TESTGW
"""


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _yaml(uid: str | None = None) -> str:
    u = uid or _uid()
    return YAML_TMPL.format(
        db=f"TESTGW-db-{u}", db_key=f"TESTGW-dbkey-{u}",
        svc=f"TESTGW-svc-{u}", svc_key=f"TESTGW-svckey-{u}",
        host=f"TESTGW-host-{u}", host_key=f"TESTGW-hostkey-{u}",
    )


@pytest.fixture(scope="module")
def neo4j_adapter():
    adapter = GraphAdapter()
    with GraphDatabase.driver(
        adapter._uri, auth=(adapter._user, adapter._password)
    ) as driver:
        driver.execute_query("MATCH (n {build_id: 'TESTGW'}) DETACH DELETE n")
    yield adapter
    reset_driver_singleton()


_created_builds: list[int] = []


def _track(build_id: int | None) -> int:
    if build_id:
        _created_builds.append(int(build_id))
        return int(build_id)
    return 0


@pytest.fixture(autouse=True)
def _neo4j_batch_cleanup(neo4j_adapter):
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
    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(
                {"topology:read", "topology:publish", "topology:build", "asset:manage"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    yield
    set_authorization_resolver(None)
    perm_cache.clear()


def _build(publish: bool = False) -> dict:
    built = TopologyService().import_assets_yaml(
        _yaml(), publish=publish, operator=OPERATOR)
    _track(built["build_id"])
    return built


def _run(fn):
    from backend.shared.persistence.base import current_session, transactional

    @transactional()
    def _inner():
        return fn(current_session())

    return _inner()


# ---------------------------------------------------------------- 五 Tab 预览

def test_preview_marks_matched_and_new_without_writing() -> None:
    svc = TopologyService()
    uid = _uid()
    AssetService().register_asset(
        "DatabaseInstance", f"TESTGW-db-{uid}", "TESTGW-cmdb",
        f"TESTGW-dbkey-{uid}", environment="TESTGW", operator=OPERATOR)

    preview = svc.preview_yaml(_yaml(uid), operator=OPERATOR)
    summary = preview["summary"]
    assert summary["asset_count"] == 3
    assert summary["matched_count"] == 1 and summary["new_count"] == 2
    assert [a["action"] for a in preview["assets"]].count("REUSE") == 1
    assert preview["ready_to_build"] is True

    bad = _yaml(_uid()).replace("type: DEPLOYED_ON", "type: NOT_A_RELATION")
    preview_bad = svc.preview_yaml(bad, operator=OPERATOR)
    assert preview_bad["ready_to_build"] is False
    assert any("relations[1]" in i["path"] for i in preview_bad["issues"])

    # 只读：预览不应产生 graph_build 记录
    count = _run(lambda s: int(s.execute(text(
        "SELECT count(*) FROM graph_build WHERE created_by = :o"
    ), {"o": OPERATOR}).scalar_one()))
    assert count == 0


# ---------------------------------------------------------------- 发布 / 投影

def test_list_publish_supersede_and_cas() -> None:
    svc = TopologyService()
    b1 = _build()
    b2 = _build()

    listed = _run(lambda s: svc.list_builds(s, status="READY", page=1, page_size=50))
    ids = {item["build_id"] for item in listed["items"]}
    assert {b1["build_id"], b2["build_id"]} <= ids
    assert listed["items"][0]["build_id"] >= listed["items"][-1]["build_id"]

    with pytest.raises(ApiError) as stale:
        svc.publish_build(b1["build_id"], expected_revision=99, operator=OPERATOR)
    assert stale.value.code == "COMMON-1409"

    first = svc.publish_build(b1["build_id"], expected_revision=1, operator=OPERATOR)
    assert first["projection"] == "ACTIVE" and first["revision"] == 2
    assert first["activation_id"] == first["release_id"]

    second = svc.publish_build(b2["build_id"], expected_revision=1, operator=OPERATOR)
    assert second["projection"] == "ACTIVE"

    old = svc.get_build(b1["build_id"])
    assert old["projection"] == "SUPERSEDED"
    assert old["superseded_at"] is not None
    assert old["status"] == "READY"  # 状态列只记生命周期

    active = svc.active_topology()
    assert active["active_build_id"] == b2["build_id"]


def test_abort_requires_non_active_and_blocks_publish() -> None:
    svc = TopologyService()
    built = _build()

    aborted = svc.abort_build(built["build_id"], expected_revision=1, operator=OPERATOR)
    assert aborted["status"] == "ABORTED" and aborted["revision"] == 2
    assert "cleanup" in aborted

    with pytest.raises(ApiError) as again:
        svc.abort_build(built["build_id"], expected_revision=2, operator=OPERATOR)
    assert again.value.code == "TOP-1004"

    with pytest.raises(ApiError) as pub:
        svc.publish_build(built["build_id"], expected_revision=2, operator=OPERATOR)
    assert pub.value.code == "TOP-1004"

    active = svc.active_topology()
    if active["active_build_id"] is not None:
        with pytest.raises(ApiError) as act:
            svc.abort_build(active["active_build_id"],
                            expected_revision=svc.get_build(
                                active["active_build_id"])["revision"],
                            operator=OPERATOR)
        assert act.value.code == "TOP-1004"


# ---------------------------------------------------------------- 拓扑浏览

def test_read_graph_nodes_edges_and_404() -> None:
    svc = TopologyService()
    built = _build(publish=True)
    graph = svc.read_graph(built["build_id"], limit=100)
    assert graph["build_id"] == built["build_id"]
    assert graph["node_count"] == 3 and graph["edge_count"] == 2
    assert {n["asset_type"] for n in graph["nodes"]} == {
        "DatabaseInstance", "Service", "Host"}
    assert {e["rel_type"] for e in graph["edges"]} == {"DEPENDS_ON", "DEPLOYED_ON"}

    active_graph = svc.read_graph()
    assert active_graph["build_id"] == built["build_id"]

    with pytest.raises(ApiError) as missing:
        svc.read_graph(99999999)
    assert missing.value.code == "COMMON-0404"


# ---------------------------------------------------------------- 旧版本清理

def test_purge_expired_skips_recent_active_and_referenced() -> None:
    svc = TopologyService()
    active = _build(publish=True)
    stale = _build()
    referenced = _build()
    recent = _build()

    def _age(build_id: int) -> None:
        _run(lambda s: s.execute(text(
            "UPDATE public.graph_build SET created_at = :ts, published_at = :ts, "
            "superseded_at = :ts WHERE build_id = :bid"
        ), {"ts": utcnow() - timedelta(days=90), "bid": build_id}))

    _age(stale["build_id"])
    _age(referenced["build_id"])

    def _incident() -> None:
        _run(lambda s: s.add(Incident(
            public_id=new_public_id(), biz_no=f"TESTGW{uuid.uuid4().hex[:12]}",
            title="TESTGW referenced build", status="ACTIVE",
            build_id=referenced["build_id"], created_by=OPERATOR,
        )))

    _incident()

    result = svc.purge_expired(retention_days=30, operator=OPERATOR)
    assert stale["build_id"] in result["purged"]
    skipped_ids = {s["build_id"] for s in result["skipped"]}
    assert referenced["build_id"] in skipped_ids
    assert active["build_id"] not in result["purged"]
    assert recent["build_id"] not in result["purged"]

    assert svc.get_build(stale["build_id"])["status"] == "PURGED"
    assert svc.get_build(active["build_id"])["status"] == "READY"


# ---------------------------------------------------------------- REST + beat

def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def test_topology_rest_endpoints_and_beat_registration() -> None:
    from fastapi import FastAPI

    from backend.core.api.v1.topology import router as topology_router
    from backend.core.workers.schedules import BEAT_BY_CODE

    assert BEAT_BY_CODE["graph.build_purge"].stage == "M3"

    app = FastAPI()
    app.include_router(topology_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    client = TestClient(app, raise_server_exceptions=True)
    hdr = {"Authorization": f"Bearer {_token()}"}

    pv = client.post("/api/v1/topology/preview", headers=hdr, json={"yaml": _yaml()})
    assert pv.status_code == 200
    assert pv.json()["data"]["summary"]["asset_count"] == 3

    imp = client.post("/api/v1/topology/import-yaml", headers=hdr,
                      json={"yaml": _yaml(), "publish": False})
    assert imp.status_code == 200
    build_id = _track(imp.json()["data"]["build_id"])

    lst = client.get("/api/v1/topology/builds", headers=hdr,
                     params={"page": 1, "page_size": 50})
    assert lst.status_code == 200
    body = lst.json()
    assert body["total"] >= 1
    row = next(r for r in body["data"] if r["build_id"] == build_id)
    assert row["status"] == "READY" and row["revision"] == 1

    pub = client.post(f"/api/v1/topology/builds/{build_id}/publish", headers=hdr,
                      json={"expected_revision": 1})
    assert pub.status_code == 200
    assert pub.json()["data"]["projection"] == "ACTIVE"

    detail = client.get(f"/api/v1/topology/builds/{build_id}", headers=hdr)
    assert detail.status_code == 200
    assert detail.json()["data"]["projection"] == "ACTIVE"

    graph = client.get("/api/v1/topology/graph", headers=hdr,
                       params={"build_id": build_id})
    assert graph.status_code == 200
    assert graph.json()["data"]["node_count"] == 3
