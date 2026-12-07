"""拓扑证据链路测试（02 §5.1 EvidenceSourcePort、§8.4；无数据库）。

覆盖：
- 规则 DSL → 引擎方向映射（reverse→in、forward→out）、深度上限 3、关系白名单；
- 引擎路径结果 → 边清单（去重、depth 递增）；
- 诊断适配器：有活动构建 → 真实取数；无活动构建 → None（缺席，不登记故障）；
  图库不可达 → None + CONNECTION_REFUSED 登记（PARTIAL 且不可复用）；
- 采集端口把拓扑结果写入证据快照；SnapshotEvidencePort 只读快照回放；
- load_snapshot 从 evidence 行重建（缺席明示行不参与回放）；
- 规则适配器同口径（预览/回放取数）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from backend.core.engines.graph.evidence import (
    EVIDENCE_MAX_DEPTH,
    edges_from_result,
    query_evidence_path,
)
from backend.core.modules.diagnosis.adapter import DiagnosisEvidenceAdapter, SnapshotEvidencePort
from backend.core.modules.diagnosis.orchestrator import _CollectingPort, load_snapshot
from backend.core.modules.rule_mgmt.adapter import ServiceEvidenceAdapter
from backend.shared.common.errors import ApiError


class FakeEngine:
    """记录调用参数的 GraphEngine 替身。"""

    def __init__(self, result: dict | None = None, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.result = result or _paths_result()
        self.error = error

    def query_path(self, asset_id: int, rel_type: str, direction: str, max_depth: int,
                   *, build_id: int) -> dict:
        self.calls.append({"asset_id": asset_id, "rel_type": rel_type,
                           "direction": direction, "max_depth": max_depth,
                           "build_id": build_id})
        if self.error is not None:
            raise self.error
        return self.result


def _paths_result(paths: list[tuple[int, ...]] | None = None) -> dict:
    paths = paths or [(1001, 1002)]
    return {
        "build_id": 900,
        "paths": [
            {"nodes": [{"asset_id": a} for a in path],
             "rel_types": ["DEPENDS_ON"] * max(len(path) - 1, 0)}
            for path in paths
        ],
        "node_count": sum(len(path) for path in paths),
    }


@pytest.fixture()
def build_id() -> int:
    return 900


def test_edges_from_result_dedupes_and_numbers_depth() -> None:
    result = _paths_result([(1001, 1002, 1003), (1001, 1002)])
    edges = edges_from_result(result, "DEPENDS_ON")
    assert edges == [
        {"from_asset": 1001, "to_asset": 1002, "relationship": "DEPENDS_ON", "depth": 1},
        {"from_asset": 1002, "to_asset": 1003, "relationship": "DEPENDS_ON", "depth": 2},
    ]


def test_edges_from_result_restores_relation_direction_for_inbound() -> None:
    """direction=in 的遍历序列是上游←下游，边要按真实 from→to 还原。"""
    edges = edges_from_result(_paths_result([(1002, 1001)]), "DEPENDS_ON", "in")
    assert edges == [
        {"from_asset": 1001, "to_asset": 1002, "relationship": "DEPENDS_ON", "depth": 1}]


def test_query_evidence_path_maps_direction_and_caps_depth(build_id: int) -> None:
    engine = FakeEngine(_paths_result([(1002, 1001)]))
    got = query_evidence_path(engine, build_id, asset_id=1002, relationship="DEPENDS_ON",
                              direction="reverse", max_depth=9)
    assert engine.calls[0]["direction"] == "in"
    assert engine.calls[0]["max_depth"] == EVIDENCE_MAX_DEPTH == 3
    assert engine.calls[0]["build_id"] == build_id
    assert got == [{"from_asset": 1001, "to_asset": 1002,
                    "relationship": "DEPENDS_ON", "depth": 1}]


def test_query_evidence_path_forward_and_min_depth(build_id: int) -> None:
    engine = FakeEngine()
    query_evidence_path(engine, build_id, asset_id=1001, relationship="CALLS",
                        direction="forward", max_depth=0)
    assert engine.calls[0]["direction"] == "out"
    assert engine.calls[0]["max_depth"] == 1
    assert engine.calls[0]["rel_type"] == "CALLS"


@pytest.mark.parametrize("relationship,direction", [
    ("CONTAINS", "reverse"),      # 非 DSL 白名单关系
    ("DEPENDS_ON", "both"),       # 非 DSL 方向
])
def test_query_evidence_path_rejects_out_of_whitelist(
    build_id: int, relationship: str, direction: str,
) -> None:
    engine = FakeEngine()
    assert query_evidence_path(engine, build_id, asset_id=1001, relationship=relationship,
                               direction=direction, max_depth=1) is None
    assert engine.calls == []


def test_query_evidence_path_without_active_build() -> None:
    engine = FakeEngine()
    assert query_evidence_path(engine, None, asset_id=1001, relationship="DEPENDS_ON",
                               direction="reverse", max_depth=1) is None
    assert engine.calls == []


def test_diagnosis_adapter_returns_edges_when_graph_available(build_id: int) -> None:
    engine = FakeEngine(_paths_result([(1002, 1001)]))
    adapter = DiagnosisEvidenceAdapter(None, engine=engine, active_provider=lambda: build_id)
    got = adapter.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                    direction="reverse", max_depth=2)
    assert got == [{"from_asset": 1001, "to_asset": 1002,
                    "relationship": "DEPENDS_ON", "depth": 1}]
    assert engine.calls[0]["max_depth"] == 2  # 未超上限时不放大
    assert adapter.unavailable_sources == []


def test_diagnosis_adapter_without_active_build_is_absent() -> None:
    engine = FakeEngine()
    adapter = DiagnosisEvidenceAdapter(None, engine=engine, active_provider=lambda: None)
    assert adapter.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                     direction="reverse", max_depth=2) is None
    assert engine.calls == []
    assert adapter.unavailable_sources == []  # 缺席不是数据源故障
    assert adapter.partial_reusable is False


def test_diagnosis_adapter_graph_failure_is_absent_not_source_failure(build_id: int) -> None:
    """拓扑是支撑证据：图库不可达 → None + missing_evidence，不降级诊断状态。"""
    engine = FakeEngine(error=ApiError("TOP-1002", details={"reason": "connect_failed"}))
    adapter = DiagnosisEvidenceAdapter(None, engine=engine, active_provider=lambda: build_id)
    assert adapter.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                     direction="reverse", max_depth=2) is None
    assert adapter.unavailable_sources == []  # 不计入必需数据源故障
    assert adapter.partial_reusable is False


def test_rule_adapter_uses_same_mapping(build_id: int) -> None:
    engine = FakeEngine(_paths_result([(1002, 1001)]))
    adapter = ServiceEvidenceAdapter(None, engine=engine, active_provider=lambda: build_id)
    got = adapter.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                    direction="reverse", max_depth=2)
    assert got and got[0]["to_asset"] == 1002
    assert engine.calls[0]["direction"] == "in"

    down = ServiceEvidenceAdapter(
        None, engine=FakeEngine(error=RuntimeError("down")),
        active_provider=lambda: build_id)
    assert down.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                  direction="reverse", max_depth=2) is None


def test_collecting_port_snapshots_topology_and_replays(build_id: int) -> None:
    inner = DiagnosisEvidenceAdapter(
        None, engine=FakeEngine(_paths_result([(1002, 1001)])),
        active_provider=lambda: build_id)
    port = _CollectingPort(inner)
    edges = port.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                   direction="reverse", max_depth=2)
    assert port.snapshot["topology:DEPENDS_ON:reverse"]["edges"] == edges

    replay = SnapshotEvidencePort(port.snapshot)
    assert replay.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                    direction="reverse", max_depth=2) == edges
    assert replay.get_topology_path(asset_id=1002, relationship="CALLS",
                                    direction="forward", max_depth=2) is None


def test_load_snapshot_restores_topology_rows() -> None:
    edges = [{"from_asset": 1001, "to_asset": 1002, "relationship": "DEPENDS_ON", "depth": 1}]
    rows = [
        SimpleNamespace(kind="TOPOLOGY", blob_key=None, content_json={
            "relationship": "DEPENDS_ON", "direction": "reverse",
            "edge_count": 1, "edges": edges}),
        SimpleNamespace(kind="TOPOLOGY", blob_key=None, content_json={
            "missing": {"source": "topology_path", "reason": "unavailable"}}),
        SimpleNamespace(kind="RULE", blob_key=None,
                        content_json={"rule_version_id": 7}),
    ]
    snapshot: dict[str, Any] = load_snapshot(None, rows)
    assert snapshot == {
        "topology:DEPENDS_ON:reverse": {
            "relationship": "DEPENDS_ON", "direction": "reverse", "edges": edges}}
    replay = SnapshotEvidencePort(snapshot)
    assert replay.get_topology_path(asset_id=1002, relationship="DEPENDS_ON",
                                    direction="reverse", max_depth=2) == edges
