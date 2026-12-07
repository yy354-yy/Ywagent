"""图谱引擎（M1-AS-03；02 §8：Neo4j 唯一通道、build_id 查询约束、有参模板查询）。

A.1 已验证项落地：
- 全部节点/边携带 build_id 属性；查询必须携带 build_id（查询批次隔离）；
- 预置有参模板（deps_reverse/impact_downstream 同通道 query_path），
  禁任意 Cypher；max_depth ≤ 3、返回节点上限 100、截断标注 truncated:true；
- Neo4j 不可达 → TOP-1002（关系不可核实，不升级判定，方案 §13）。

模块间调用只经 Service 层；本引擎只依赖 infrastructure/neo4j adapter。
"""

from __future__ import annotations

from backend.core.infrastructure.neo4j.adapter import (
    NODE_LABELS,
    QUERY_MAX_DEPTH,
    QUERY_MAX_NODES,
    RELATION_TYPES,
    GraphAdapter,
    reset_driver_singleton,
)


class GraphEngine:
    """图谱引擎门面（topology/诊断链路共用同一 query 通道，02 §8.4）。"""

    def __init__(self, adapter: GraphAdapter | None = None) -> None:
        self._adapter = adapter

    def _adapter_or_default(self) -> GraphAdapter:
        if self._adapter is None:
            self._adapter = GraphAdapter()
        return self._adapter

    def write_build(self, build_id: int, nodes: list[dict], edges: list[dict]) -> dict:
        """写入带 build_id 的批次（MERGE ON CREATE 幂等）。"""
        return self._adapter_or_default().write_build(build_id, nodes, edges)

    def validate(self, build_id: int, expected: dict) -> dict:
        """批次计数校验（节点/边 vs 输入，方案 §4.3 步骤 3）。"""
        actual = self._adapter_or_default().count_build(build_id)
        return {
            "actual": actual,
            "passed": actual["node_count"] == expected.get("node_count")
            and actual["edge_count"] == expected.get("edge_count"),
        }

    def query_path(self, start_asset_id: int, rel_type: str, direction: str,
                   max_depth: int, *, build_id: int) -> dict:
        """有参路径查询（build_id 必带；限深 ≤4、节点 ≤200、截断标注）。"""
        return self._adapter_or_default().query_path(
            start_asset_id, rel_type, direction, max_depth, build_id=build_id)

    def query_path_between(self, from_asset_id: int, to_asset_id: int,
                           rel_type: str, max_depth: int, *, build_id: int) -> dict:
        """两资产间最短路径（path_between；build_id 必带、双向、限深 ≤4）。"""
        return self._adapter_or_default().query_path_between(
            from_asset_id, to_asset_id, rel_type, max_depth, build_id=build_id)

    def cleanup_build(self, build_id: int) -> dict:
        """批次清理（校验失败/中止/过期回收，build_id 不匹配即删）。"""
        return self._adapter_or_default().cleanup_build(build_id)

    def read_build(self, build_id: int, limit: int = 500) -> dict:
        """读取批次节点/边（拓扑浏览 Tab；只读、上限 500、截断标注）。"""
        return self._adapter_or_default().read_build(build_id, limit=limit)


__all__ = [
    "NODE_LABELS",
    "QUERY_MAX_DEPTH",
    "QUERY_MAX_NODES",
    "RELATION_TYPES",
    "GraphAdapter",
    "GraphEngine",
    "reset_driver_singleton",
]
