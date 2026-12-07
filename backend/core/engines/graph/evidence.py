"""拓扑证据投影（规则/诊断共用，02 §5.1 EvidenceSourcePort、§8.4）。

规则 DSL 的拓扑声明（`topology.relationship/direction/max_depth`）与图谱引擎的
有参查询参数不同名：DSL 用 reverse/forward，引擎用 in/out。本模块只做这层确定性
映射与结果投影，不含业务判断：

- 关系类型限 DSL schema 白名单（DEPENDS_ON/CALLS/DEPLOYED_ON）；
- 深度按 DSL 上限 3 截断，避免规则声明把图库拖入深遍历；
- 引擎 path 结果 → `[{from_asset, to_asset, relationship, depth}]`，按出现顺序去重；
- 无活动 build_id / 关系或方向不合法 → None（调用方按"证据缺席"处理）。
"""

from __future__ import annotations

from itertools import pairwise
from typing import Any

#: 规则 DSL 方向 → 引擎方向
DIRECTION_MAP: dict[str, str] = {"reverse": "in", "forward": "out"}

#: 规则 DSL 深度上限（diagnostic-rule.schema.json topology.max_depth ≤ 3）
EVIDENCE_MAX_DEPTH = 3

#: 规则 DSL 允许的拓扑关系（schema enum）
EVIDENCE_RELATIONSHIPS = frozenset({"DEPENDS_ON", "CALLS", "DEPLOYED_ON"})


def edges_from_result(
    result: dict[str, Any], relationship: str, engine_direction: str = "out",
) -> list[dict[str, Any]]:
    """引擎路径结果 → 去重后的边清单（按关系真实方向：from --rel--> to）。

    引擎返回的节点序列是**遍历顺序**：direction=out 与关系方向一致；direction=in
    （start ←rel← 上游）时需把相邻两点对调，恢复 from→to 的真实朝向。
    """
    edges: list[dict[str, Any]] = []
    seen: set[tuple[int, int, int]] = set()
    for path in result.get("paths") or []:
        nodes = path.get("nodes") or []
        for depth, (left, right) in enumerate(pairwise(nodes), start=1):
            if engine_direction == "in":
                left, right = right, left
            edge = {
                "from_asset": int(left["asset_id"]),
                "to_asset": int(right["asset_id"]),
                "relationship": relationship,
                "depth": depth,
            }
            key = (edge["from_asset"], edge["to_asset"], depth)
            if key in seen:
                continue
            seen.add(key)
            edges.append(edge)
    return edges


def query_evidence_path(
    engine: Any,
    build_id: int | None,
    *,
    asset_id: int,
    relationship: str,
    direction: str,
    max_depth: int,
) -> list[dict[str, Any]] | None:
    """按规则 DSL 声明取拓扑路径；不可得（无活动构建/参数不合法）→ None。

    空列表表示"已核实无依赖路径"，与 None（缺席）语义不同。
    """
    if build_id is None:
        return None
    relationship = str(relationship)
    if relationship not in EVIDENCE_RELATIONSHIPS:
        return None
    engine_direction = DIRECTION_MAP.get(str(direction))
    if engine_direction is None:
        return None
    depth = max(1, min(int(max_depth or 1), EVIDENCE_MAX_DEPTH))
    result = engine.query_path(
        int(asset_id), relationship, engine_direction, depth, build_id=int(build_id))
    return edges_from_result(result, relationship, engine_direction)


__all__ = [
    "DIRECTION_MAP",
    "EVIDENCE_MAX_DEPTH",
    "EVIDENCE_RELATIONSHIPS",
    "edges_from_result",
    "query_evidence_path",
]
