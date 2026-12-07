"""TopologyContract 的 core 实现（M2-AG-01 / 02 §8.4、07 工具清单）。

agent 只经 shared/contracts 调用；本文件是组合根绑定进 `contract_impl("topology")`
的真实现。职责边界：

- 身份：只接收 run_token，经 AuthorizationService 权威解析（deny-only），
  函数权限 `tool:graph:query`。
- 只读：只走 GraphEngine 的预置有参模板通道（禁任意 Cypher），强制活动
  build_id（GRAPH 发布指针），max_depth 按模板上限截断并标注 truncated。
- 数据范围（AC-02）：用户存在显式 ASSET 授权时裁剪返回节点；起点/终点不可见即拒。
- 业务逻辑唯一实现在 core Service/Engine；本文件只做鉴权 + 模板映射 + 投影。
"""

from __future__ import annotations

from typing import Any

from backend.core.engines.graph.engine import GraphEngine
from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.release.service import ReleaseService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional

# 02 §8.4 预置有参模板（template_id → 关系/方向/深度上限/默认深度）
TEMPLATES: dict[str, dict[str, Any]] = {
    "deps_reverse": {
        "relationship": "DEPENDS_ON", "direction": "in",
        "max_depth": 3, "default_depth": 3,
    },
    "impact_downstream": {
        "relationship": "DEPENDS_ON", "direction": "out",
        "max_depth": 2, "default_depth": 2,
    },
    "path_between": {
        "relationship": "DEPENDS_ON", "direction": "both",
        "max_depth": 4, "default_depth": 4,
    },
    "neighbors": {
        "relationship": "DEPENDS_ON", "direction": "both",
        "max_depth": 1, "default_depth": 1,
    },
}


class TopologyContractAdapter:
    """TopologyContract Protocol 的进程内实现（工具 graph.query）。"""

    def __init__(self, engine: Any = None, active_provider: Any = None) -> None:
        self._engine = engine
        self._active_provider = active_provider

    def _engine_or_default(self) -> Any:
        if self._engine is None:
            self._engine = GraphEngine()
        return self._engine

    def _active_build_id(self, session: Any) -> int | None:
        if self._active_provider is not None:
            return self._active_provider()
        pointer = ReleaseService().latest_pointer("GRAPH")
        if pointer is None:
            return None
        release = ReleaseService().get_release(int(pointer["release_id"]))
        return int(release["object_ref"])

    def query_template(
        self, template_id: str, params: dict[str, Any], run_token: str,
    ) -> dict[str, Any]:
        ctx = AuthorizationService().resolve_auth_context(run_token)
        if "tool:graph:query" not in ctx.permission_codes:
            raise ApiError("AUTH-1403", details={"required": ["tool:graph:query"]})

        template_id = str(template_id)
        template = TEMPLATES.get(template_id)
        if template is None:
            raise ApiError("COMMON-0422", details={
                "field": "template_id",
                "reason": f"not_registered:{template_id}",
                "allowed": list(TEMPLATES),
                "hint": "params 需含 asset_key（资产键，如 order-api）"})
        params = params or {}
        relationship = str(params.get("relationship") or template["relationship"])

        if template_id == "path_between":
            from_id = _required_int(params, "from_id")
            to_id = _required_int(params, "to_id")
            max_depth = _depth(params, template)
        else:
            from_id = to_id = None
            asset_id = _required_int(params, "asset_id")
            max_depth = (1 if template_id == "neighbors"
                         else _depth(params, template))

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            scope = AuthorizationService.explicit_resource_scope(
                session, ctx.user_id, "ASSET")
            build_id = self._active_build_id(session)
            if build_id is None:
                raise ApiError("COMMON-0404", details={
                    "resource": "graph_build", "reason": "no_active_build"})
            engine = self._engine_or_default()

            if template_id == "path_between":
                assert from_id is not None and to_id is not None
                _assert_visible(scope, from_id)
                _assert_visible(scope, to_id)
                result = engine.query_path_between(
                    from_id, to_id, relationship, max_depth, build_id=build_id)
                if scope is not None:
                    result = _clip_to_scope(result, set(scope))
                return {
                    **result,
                    "template_id": template_id,
                    "relationship": relationship,
                    "direction": template["direction"],
                    "max_depth": max_depth,
                    "build_id": build_id,
                    "from_asset_id": from_id,
                    "to_asset_id": to_id,
                    "auth_scope": sorted(scope) if scope is not None else None,
                }

            assert asset_id is not None
            _assert_visible(scope, asset_id)
            if template_id == "neighbors":
                result = _neighbors(engine, asset_id, relationship, build_id)
            else:
                result = engine.query_path(
                    asset_id, relationship, template["direction"], max_depth,
                    build_id=build_id,
                )
            if scope is not None:
                result = _clip_to_scope(result, set(scope))
            return {
                **result,
                "template_id": template_id,
                "relationship": relationship,
                "direction": template["direction"],
                "max_depth": max_depth,
                "build_id": build_id,
                "start_asset_id": asset_id,
                "auth_scope": sorted(scope) if scope is not None else None,
            }

        return _run()


def _required_int(params: dict[str, Any], field: str) -> int:
    if params.get(field) is None:
        raise ApiError("COMMON-0422", details={"field": field, "reason": "missing"})
    try:
        return int(params[field])
    except (TypeError, ValueError) as exc:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "not_integer"}) from exc


def _depth(params: dict[str, Any], template: dict[str, Any]) -> int:
    raw_depth = params.get("max_depth")
    if raw_depth is None:
        raw_depth = template["default_depth"]
    try:
        requested = int(raw_depth)
    except (TypeError, ValueError) as exc:
        raise ApiError("COMMON-0422", details={
            "field": "max_depth", "reason": "not_integer"}) from exc
    # 模板上限截断（02 §8.4：禁超深遍历）；负数/0 视作 1，避免非法 Cypher 深度。
    return max(1, min(requested, int(template["max_depth"])))


def _assert_visible(scope: list[int] | None, asset_id: int) -> None:
    if scope is not None and int(asset_id) not in scope:
        raise ApiError("AUTH-1403", details={
            "reason": "asset_scope", "asset_id": int(asset_id)})


def _neighbors(engine: Any, asset_id: int, relationship: str, build_id: int) -> dict:
    """neighbors 模板：一跳出/入合并（同一 query_path 通道，禁额外 Cypher）。"""
    out = engine.query_path(asset_id, relationship, "out", 1, build_id=build_id)
    incoming = engine.query_path(asset_id, relationship, "in", 1, build_id=build_id)
    paths: list[dict] = []
    seen: set[int] = set()
    fingerprints: set[tuple] = set()
    for source in (out, incoming):
        for path in source.get("paths") or []:
            nodes = path.get("nodes") or []
            key = (tuple(n.get("asset_id") for n in nodes),
                   tuple(path.get("rel_types") or []))
            if key in fingerprints:
                continue
            fingerprints.add(key)
            paths.append(path)
            for node in nodes:
                if node.get("asset_id") is not None:
                    seen.add(int(node["asset_id"]))
    truncated = bool(out.get("truncated")) or bool(incoming.get("truncated"))
    return {
        "build_id": build_id,
        "rel_type": relationship,
        "direction": "both",
        "max_depth": 1,
        "paths": paths,
        "node_count": len(seen),
        "truncated": truncated,
        "coverage_note": out.get("coverage_note") or incoming.get("coverage_note"),
    }


def _clip_to_scope(result: dict[str, Any], allowed: set[int]) -> dict[str, Any]:
    """按显式 ASSET 授权裁剪路径节点：不可见节点替换为占位，保留路径形态。"""
    clipped: list[dict[str, Any]] = []
    seen: set[int] = set()
    hidden_total = 0
    truncated = bool(result.get("truncated"))
    for path in result.get("paths") or []:
        original = path.get("nodes") or []
        nodes: list[dict[str, Any]] = []
        for node in original:
            asset_id = node.get("asset_id")
            if asset_id is None or int(asset_id) in allowed:
                nodes.append(node)
                if asset_id is not None:
                    seen.add(int(asset_id))
            else:
                hidden_total += 1
                nodes.append({
                    "hidden": True,
                    "label": node.get("asset_type") or node.get("label"),
                })
        clipped.append({**path, "nodes": nodes})
    note = result.get("coverage_note")
    if hidden_total:
        truncated = True
        note = f"路径经过 {hidden_total} 个无权查看的节点"
    return {
        **result,
        "paths": clipped,
        "node_count": len(seen),
        "truncated": truncated,
        "coverage_note": note,
    }


__all__ = ["TEMPLATES", "TopologyContractAdapter"]
