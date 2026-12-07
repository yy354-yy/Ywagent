"""GraphAdapter：Neo4j 唯一通道（M1-AS-03；02 §8 接口协议）。

- driver：GraphDatabase.driver(bolt uri, auth) + verify_connectivity（惰性单例）；
  `http://` / `https://` 连接改走 Neo4j HTTP Transaction API（http_transport），
  其余行为一致；
- write_build：MERGE ON CREATE 写入带 build_id 的节点与关系（幂等重放安全）；
- query_path：有参模板 Cypher（禁任意 Cypher，方案 §12.3）；关系类型白名单，
  max_depth ≤ 4、返回节点上限 200，超限截断并标注 truncated: true（TOP-1003）；
- query_path_between：两资产间最短路径（双向，path_between 模板，深度 ≤4）；
- cleanup_build：只删 build_id 匹配的批次（build_id 不匹配即删，批次隔离）。

Neo4j 不可达 → TOP-1002；参数非法（关系类型不在白名单/深度超限）→ COMMON-0422。
"""

from __future__ import annotations

import logging
from typing import Any

from backend.settings import get_settings
from backend.shared.common.errors import ApiError

from .http_transport import HttpSession, is_http_uri

logger = logging.getLogger(__name__)

# 关系字典白名单（方案 §4.1；MANAGED_BY/LOCATED_IN 为属性列不建边）
RELATION_TYPES: tuple[str, ...] = (
    "DEPENDS_ON", "CALLS", "DEPLOYED_ON", "CONTAINS", "CONNECTS_TO",
)

# 节点标签白名单（首期六类，方案 §4.1；与 backend.core.modules.asset.models.ASSET_TYPES 一致）
NODE_LABELS: tuple[str, ...] = (
    "BusinessSystem", "Application", "Service",
    "Host", "DatabaseInstance", "Middleware",
)

QUERY_MAX_DEPTH = 4          # 查询模板深度上限（02 §8.4：path_between≤4，其余模板更小）
QUERY_MAX_NODES = 200        # 返回节点上限（截断标注 truncated:true）

_driver: Any = None
_driver_key: tuple[Any, ...] | None = None
_connection_provider: Any = None


def set_connection_provider(provider: Any) -> None:
    """组合根注入活动连接解析器（M4-14）：返回 {uri,user,password,database} 或 None。"""
    global _connection_provider
    _connection_provider = provider


class GraphAdapter:
    """Neo4j 构建写入 / 有参查询 / 批次清理（02 §8 GraphAdapter 协议）。"""

    def __init__(self, uri: str | None = None, user: str | None = None,
                 password: str | None = None, database: str | None = None) -> None:
        self._explicit_uri = uri
        self._explicit_user = user
        self._explicit_password = password
        self._explicit_database = database

    # ------------------------------------------------------------ 连接
    def _connection_config(self) -> dict[str, Any]:
        """显式参数 → 数据库活动连接 → 环境变量（M4-14）。

        活动连接解析失败（凭据缺失等）直接 TOP-1002；provider 内部异常
        （如未迁移）回落到环境变量，保持旧部署可用。
        """
        if self._explicit_uri and self._explicit_password:
            return {
                "uri": self._explicit_uri,
                "user": self._explicit_user or "neo4j",
                "password": self._explicit_password,
                "database": self._explicit_database,
            }
        provider = _connection_provider
        if provider is not None:
            try:
                resolved = provider()
            except ApiError:
                raise
            except Exception as exc:  # noqa: BLE001 - 解析器故障不阻断环境变量回退
                logger.warning("graph connection provider failed: %s", type(exc).__name__)
                resolved = None
            if resolved:
                return {
                    "uri": resolved["uri"],
                    "user": resolved.get("user") or "neo4j",
                    "password": resolved["password"],
                    "database": resolved.get("database"),
                }
        cfg = get_settings()
        uri = self._explicit_uri or cfg.neo4j_uri
        password = self._explicit_password or cfg.neo4j_password
        if not uri or not password:
            raise ApiError("TOP-1002", details={"reason": "neo4j_not_configured"})
        return {
            "uri": uri,
            "user": self._explicit_user or cfg.neo4j_user,
            "password": password,
            "database": self._explicit_database,
        }

    # 兼容既有测试的只读访问（M4-14 重构后连接参数动态解析）
    @property
    def _uri(self) -> str:
        return self._connection_config()["uri"]

    @property
    def _user(self) -> str:
        return self._connection_config()["user"]

    @property
    def _password(self) -> str:
        return self._connection_config()["password"]

    def _driver(self) -> Any:
        global _driver, _driver_key
        config = self._connection_config()
        if is_http_uri(config["uri"]):
            raise ApiError("TOP-1002", details={
                "reason": "http_uri_requires_http_transport",
                "hint": "http(s) 连接由 HttpSession 处理，不应创建 Bolt driver",
            })
        key = (config["uri"], config["user"], config["password"], config["database"])
        if _driver is None or _driver_key != key:
            if _driver is not None:
                try:
                    _driver.close()
                except Exception as exc:  # noqa: BLE001 - 切换时关闭失败不阻断新连接
                    logger.debug("neo4j driver close failed: %s", type(exc).__name__)
            from neo4j import GraphDatabase

            _driver = GraphDatabase.driver(
                config["uri"], auth=(config["user"], config["password"]))
            _driver_key = key
        try:
            _driver.verify_connectivity()
        except Exception as exc:
            raise ApiError("TOP-1002", details={"reason": str(exc)}) from exc
        self._database = config.get("database")
        return _driver

    def _session(self) -> Any:
        config = self._connection_config()
        database = config.get("database")
        self._database = database
        if is_http_uri(config["uri"]):
            # 内网/托管环境只开放 HTTP 端口：走 Neo4j HTTP Transaction API
            return HttpSession(config["uri"], config["user"], config["password"], database)
        driver = self._driver()
        return driver.session(database=database) if database else driver.session()

    # ------------------------------------------------------------ 构建写入
    def write_build(self, build_id: int, nodes: list[dict], edges: list[dict]) -> dict:
        """MERGE ON CREATE 写入节点与关系（均带 build_id 属性，02 §8.2）。

        nodes: [{asset_type, asset_id, name, environment, managed_by?, located_in?}]
          —— asset_id 为平台 asset_id（int）；节点键 (build_id, asset_id) 唯一。
        edges: [{rel_type, from_asset_id, to_asset_id}]
        返回 {node_count, edge_count}（实际写入计数）。
        """
        with self._session() as session:
            def _tx(tx: Any) -> dict:
                n = 0
                for node in nodes:
                    label = node["asset_type"]
                    if label not in NODE_LABELS:
                        raise ApiError("COMMON-0422", details={
                            "field": "asset_type", "reason": f"not_in_whitelist:{label}"})
                    tx.run(
                        "MERGE (a:" + label + " {build_id: $build_id, asset_id: $asset_id}) "
                        "ON CREATE SET a.name = $name, a.environment = $environment, "
                        "a.managed_by = $managed_by, a.located_in = $located_in",
                        build_id=int(build_id), asset_id=int(node["asset_id"]),
                        name=node.get("name") or "",
                        environment=node.get("environment") or "default",
                        managed_by=node.get("managed_by"),
                        located_in=node.get("located_in"),
                    )
                    n += 1
                e = 0
                for edge in edges:
                    rel_type = edge["rel_type"]
                    if rel_type not in RELATION_TYPES:
                        raise ApiError("COMMON-0422", details={
                            "field": "rel_type", "reason": f"not_in_whitelist:{rel_type}"})
                    tx.run(
                        "MATCH (x {build_id: $build_id, asset_id: $from_id}) "
                        "MATCH (y {build_id: $build_id, asset_id: $to_id}) "
                        "MERGE (x)-[r:" + rel_type + " {build_id: $build_id}]->(y) "
                        "ON CREATE SET r.fault_propagate = $fault_propagate",
                        build_id=int(build_id),
                        from_id=int(edge["from_asset_id"]), to_id=int(edge["to_asset_id"]),
                        fault_propagate=edge.get("fault_propagate", False),
                    )
                    e += 1
                return {"node_count": n, "edge_count": e}

            return session.execute_write(_tx)

    # ------------------------------------------------------------ 计数校验
    def count_build(self, build_id: int) -> dict:
        """批次节点/边计数（VALIDATING 阶段与输入比对，方案 §4.3 步骤 3）。"""
        with self._session() as session:
            nodes = session.run(
                "MATCH (n {build_id: $bid}) RETURN count(n) AS c", bid=int(build_id)
            ).single()["c"]
            edges = session.run(
                "MATCH ()-[r {build_id: $bid}]->() RETURN count(r) AS c", bid=int(build_id)
            ).single()["c"]
            return {"node_count": int(nodes), "edge_count": int(edges)}

    # ------------------------------------------------------------ 有参查询
    def query_path(
        self, start_asset_id: int, rel_type: str, direction: str, max_depth: int,
        *, build_id: int,
    ) -> dict:
        """预置有参模板（deps_reverse/impact_downstream 同通道；02 §8.4）。

        - rel_type 限白名单；direction ∈ out/in；max_depth ≤ 4（超限按 4 截断执行
          并在结果标注）；节点上限 200，超限 truncated: true（TOP-1003 语义）。
        """
        if rel_type not in RELATION_TYPES:
            raise ApiError("COMMON-0422", details={
                "field": "rel_type", "reason": f"not_in_whitelist:{rel_type}"})
        if direction not in ("out", "in"):
            raise ApiError("COMMON-0422", details={
                "field": "direction", "reason": f"must_be_out_or_in:{direction}"})
        depth = min(int(max_depth), QUERY_MAX_DEPTH)
        depth_limited = int(max_depth) > QUERY_MAX_DEPTH
        pattern = (
            f"(start)-[:{rel_type}*1..{depth}]->()" if direction == "out"
            else f"(start)<-[:{rel_type}*1..{depth}]-()"
        )
        cypher = (
            "MATCH (start {build_id: $bid, asset_id: $aid}) "
            "MATCH p = " + pattern + " "
            "WITH p LIMIT $max_paths "
            "WITH p, nodes(p) AS ns "
            "RETURN [n IN ns | {asset_id: n.asset_id, asset_type: labels(n)[0], "
            "name: n.name, environment: n.environment}] AS node_list, "
            "[rel IN relationships(p) | type(rel)] AS rel_types"
        )
        with self._session() as session:
            rows = session.run(
                cypher, bid=int(build_id), aid=int(start_asset_id),
                max_paths=QUERY_MAX_NODES + 1,
            ).data()
        truncated = False
        paths: list[dict] = []
        seen_nodes: set[int] = set()
        for row in rows:
            if len(seen_nodes) >= QUERY_MAX_NODES:
                truncated = True
                break
            for node in row["node_list"]:
                if node.get("asset_id") is not None:
                    seen_nodes.add(int(node["asset_id"]))
            paths.append({
                "nodes": row["node_list"][:QUERY_MAX_NODES],
                "rel_types": row["rel_types"],
            })
        if len(rows) > len(paths):
            truncated = True
        return {
            "build_id": int(build_id),
            "start_asset_id": int(start_asset_id),
            "rel_type": rel_type, "direction": direction, "max_depth": depth,
            "paths": paths,
            "node_count": len(seen_nodes),
            "truncated": truncated or depth_limited,
            "coverage_note": (
                f"查询深度被限制为 {depth} 或节点数超过 {QUERY_MAX_NODES}，结果已截断"
            ) if (truncated or depth_limited) else None,
        }

    def query_path_between(
        self, from_asset_id: int, to_asset_id: int, rel_type: str,
        max_depth: int, *, build_id: int,
    ) -> dict:
        """两资产间最短路径（path_between 模板；双向、深度 ≤4，02 §8.4）。"""
        if rel_type not in RELATION_TYPES:
            raise ApiError("COMMON-0422", details={
                "field": "rel_type", "reason": f"not_in_whitelist:{rel_type}"})
        depth = max(1, min(int(max_depth), QUERY_MAX_DEPTH))
        depth_limited = int(max_depth) > QUERY_MAX_DEPTH
        cypher = (
            "MATCH (a {build_id: $bid, asset_id: $from_id}), "
            "(b {build_id: $bid, asset_id: $to_id}) "
            "MATCH p = shortestPath((a)-[:" + rel_type + f"*1..{depth}]-(b)) "
            "RETURN [n IN nodes(p) | {asset_id: n.asset_id, asset_type: labels(n)[0], "
            "name: n.name, environment: n.environment}] AS node_list, "
            "[rel IN relationships(p) | type(rel)] AS rel_types"
        )
        with self._session() as session:
            rows = session.run(
                cypher, bid=int(build_id), from_id=int(from_asset_id),
                to_id=int(to_asset_id),
            ).data()
        paths: list[dict] = []
        seen_nodes: set[int] = set()
        truncated = False
        for row in rows:
            nodes = row["node_list"]
            if len(nodes) > QUERY_MAX_NODES:
                nodes = nodes[:QUERY_MAX_NODES]
                truncated = True
            for node in nodes:
                if node.get("asset_id") is not None:
                    seen_nodes.add(int(node["asset_id"]))
            paths.append({"nodes": nodes, "rel_types": row["rel_types"]})
        return {
            "build_id": int(build_id),
            "from_asset_id": int(from_asset_id),
            "to_asset_id": int(to_asset_id),
            "rel_type": rel_type, "direction": "both", "max_depth": depth,
            "paths": paths,
            "node_count": len(seen_nodes),
            "truncated": truncated or depth_limited,
            "coverage_note": (
                f"查询深度被限制为 {depth}，结果已截断"
            ) if depth_limited else None,
        }

    # ------------------------------------------------------------ 批次读取（M3-03 拓扑浏览）
    def read_build(self, build_id: int, limit: int = 500) -> dict:
        """读取指定 build_id 批次的节点与边（拓扑浏览/数据预览 Tab）。

        只读；limit 上限 500，超出截断并标注 truncated: true。
        """
        cap = max(1, min(int(limit), 500))
        with self._session() as session:
            nodes = session.run(
                "MATCH (n {build_id: $bid}) "
                "RETURN n.asset_id AS asset_id, labels(n)[0] AS asset_type, "
                "n.name AS name, n.environment AS environment ORDER BY n.asset_id "
                "LIMIT $cap",
                bid=int(build_id), cap=cap + 1,
            ).data()
            edges = session.run(
                "MATCH (a {build_id: $bid})-[r]->(b {build_id: $bid}) "
                "RETURN a.asset_id AS from_asset_id, b.asset_id AS to_asset_id, "
                "type(r) AS rel_type, r.fault_propagate AS fault_propagate "
                "ORDER BY from_asset_id, to_asset_id LIMIT $cap",
                bid=int(build_id), cap=cap + 1,
            ).data()
        node_truncated = len(nodes) > cap
        edge_truncated = len(edges) > cap
        return {
            "build_id": int(build_id),
            "nodes": [
                {"asset_id": int(n["asset_id"]), "asset_type": n["asset_type"],
                 "name": n.get("name"), "environment": n.get("environment")}
                for n in nodes[:cap]
            ],
            "edges": [
                {"from_asset_id": int(e["from_asset_id"]),
                 "to_asset_id": int(e["to_asset_id"]),
                 "rel_type": e["rel_type"],
                 "fault_propagate": bool(e.get("fault_propagate"))}
                for e in edges[:cap]
            ],
            "node_count": min(len(nodes), cap),
            "edge_count": min(len(edges), cap),
            "truncated": node_truncated or edge_truncated,
            "limit": cap,
        }

    # ------------------------------------------------------------ 批次清理
    def cleanup_build(self, build_id: int) -> dict:
        """清理指定 build_id 批次（build_id 不匹配即删；06 §13.1 批次带 build_id 可清理）。"""
        with self._session() as session:
            nodes = session.run(
                "MATCH (n {build_id: $bid}) DETACH DELETE n RETURN count(n) AS c",
                bid=int(build_id),
            ).single()["c"]
            return {"build_id": int(build_id), "deleted_nodes": int(nodes)}


def reset_driver_singleton() -> None:
    """测试/切换钩子：清空进程级 driver 单例与签名（切换 Neo4j 目标后调用）。"""
    global _driver, _driver_key
    if _driver is not None:
        try:
            _driver.close()
        except Exception as exc:  # noqa: BLE001 —— 关闭失败只记录类型，不掩盖原异常
            logger.debug("neo4j driver close failed: %s", type(exc).__name__)
    _driver = None
    _driver_key = None
