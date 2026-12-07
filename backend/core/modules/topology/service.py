"""topology 域 Service（M1-AS-02；06 §9.4、04 §7、方案 §4.3 七步、02 §8.3）。

import_assets_yaml 全流程（同事务 + Neo4j 批次写）：
1. YAML 解析与校验（asset_type 首期六类、关系白名单 DEPENDS_ON/CALLS/
   DEPLOYED_ON/CONTAINS/CONNECTS_TO、端点存在性）；
2. 业务库建 graph_build(BUILDING) 记录（分配 build_id）；
3. 资产登记（复用 asset.service；已存在按唯一键复用）；
4. Neo4j 写入带 build_id 的节点与关系（GraphAdapter，MERGE ON CREATE）；
5. 状态机 BUILDING → VALIDATING，计数校验（节点/边 vs 输入）；
6. 校验通过 → READY；失败 → FAILED + cleanup_build（未清干净置 orphan_flag）；
7. publish=True：release_record(GRAPH, object_ref=build_id) 经 ReleaseService.activate
   发布（READY→PUBLISHED + 指针切换 + 激活历史，同事务）→ active_build_id 可查。

状态机守卫见 BUILD_TRANSITIONS；非法迁移 → TOP-1004。
Router 只做参数校验与调用本类（AGENTS.md 原则 6）。
"""

from __future__ import annotations

import logging
from typing import Any

import yaml as pyyaml

from backend.core.engines.graph.engine import (
    NODE_LABELS,
    RELATION_TYPES,
    GraphEngine,
)
from backend.core.modules.asset.service import AssetService
from backend.core.modules.audit.service import record
from backend.core.modules.release.service import ReleaseService
from backend.core.modules.topology.models import GraphBuild
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import current_session, transactional
from backend.shared.persistence.biz_no import next_biz_no

logger = logging.getLogger(__name__)

ST_BUILDING = "BUILDING"
ST_VALIDATING = "VALIDATING"
ST_READY = "READY"
ST_FAILED = "FAILED"
ST_ABORTED = "ABORTED"
ST_PURGING = "PURGING"
ST_PURGED = "PURGED"

# 04 §7 状态机迁移表（M1 只走 BUILDING→VALIDATING→READY+激活；ABORTED/清理在 M3，
# 迁移表完整登记供守卫拒绝非法迁移）
BUILD_TRANSITIONS: dict[str, set[str]] = {
    ST_BUILDING: {ST_VALIDATING, ST_ABORTED, ST_FAILED},
    ST_VALIDATING: {ST_READY, ST_FAILED},
    ST_READY: {ST_ABORTED, ST_PURGING},
    ST_FAILED: set(),
    ST_ABORTED: set(),
    ST_PURGING: {ST_PURGED},
    ST_PURGED: set(),
}

EVT_BUILD_READY = "graph_build_ready"
EVT_BUILD_FAILED = "graph_build_failed"
EVT_BUILD_PUBLISHED = "graph_build_published"
EVT_BUILD_ABORTED = "graph_build_aborted"
EVT_BUILD_PURGED = "graph_build_purged"


def _current() -> Any:
    session = current_session()
    if session is None:
        raise RuntimeError("TopologyService 需在 @transactional 上下文中调用")
    return session


class TopologyService:
    """图谱导入/构建/发布 Service。"""

    # ------------------------------------------------------------ 状态机
    @transactional()
    def transition_build(self, build_id: int, to_status: str, *,
                         operator: str = "system",
                         validate_report: dict | None = None) -> dict:
        """graph_build 状态迁移（04 §7 迁移表守卫；非法迁移 → TOP-1004）。"""
        session = _current()
        build = self._build_or_404(session, int(build_id))
        if to_status not in BUILD_TRANSITIONS.get(build.status, set()):
            raise ApiError("TOP-1004", details={
                "reason": "illegal_transition",
                "from": build.status, "to": to_status,
                "build_id": int(build_id)})
        build.status = to_status
        build.updated_at = utcnow()
        build.updated_by = operator
        if validate_report is not None:
            build.validate_report_json = validate_report
        return self._view(build)

    # ------------------------------------------------------------ YAML 导入
    @transactional()
    def import_assets_yaml(self, yaml_text: str, *, publish: bool = False,
                           operator: str = "system") -> dict:
        """YAML 导入 → 构建 → 校验 → READY（publish=True 时同事务发布）。"""
        return self.import_spec(
            self._parse_yaml(yaml_text), publish=publish, operator=operator)

    @transactional()
    def import_spec(self, doc: dict, *, publish: bool = False,
                    operator: str = "system") -> dict:
        """已解析的 assets/relations 规格 → 构建 → 校验 →（可选）发布。

        关系接入（relation_sources）与 YAML 导入共用本方法，保证批次隔离、
        校验与回滚语义只有一份实现。
        """
        session = _current()
        assets_spec = doc.get("assets") or []
        relations_spec = doc.get("relations") or []
        if not isinstance(assets_spec, list) or not assets_spec:
            raise ApiError("COMMON-0422", details={"field": "assets",
                                                   "reason": "empty_or_missing"})
        if not isinstance(relations_spec, list):
            raise ApiError("COMMON-0422", details={"field": "relations"})

        # 步骤 1：校验（类型枚举 + 关系白名单 + 端点存在性）
        keys: set[tuple[str, str]] = set()
        for item in assets_spec:
            self._validate_asset_spec(item, keys)
        for rel in relations_spec:
            self._validate_relation_spec(rel, keys)

        # 步骤 2：业务库建 BUILDING 记录（分配 build_id）
        biz_no = next_biz_no(session, "BLD")
        build = GraphBuild(
            public_id=new_public_id(), biz_no=biz_no,
            status=ST_BUILDING, source_snapshot_id=None,
            created_by=operator, updated_by=operator,
        )
        session.add(build)
        session.flush()
        build_id = int(build.build_id)

        # 步骤 3：资产登记（已存在复用；否则经 AssetService 公开接口登记）
        asset_service = AssetService()
        key_to_asset: dict[tuple[str, str], dict] = {}
        for item in assets_spec:
            key = (str(item["external_key"]), str(item.get("environment") or "default"))
            existing = asset_service.find_asset(
                str(item["source_type"]), key[0], environment=key[1])
            if existing is not None:
                view = existing
            else:
                view = asset_service.register_asset(
                    str(item["asset_type"]), str(item["name"]),
                    str(item["source_type"]), str(item["external_key"]),
                    environment=key[1], business=item.get("business"),
                    managed_by=item.get("managed_by"),
                    located_in=item.get("located_in"),
                    aliases=item.get("aliases"), build_id=build_id,
                    origin="CMDB", operator=operator,
                )
            key_to_asset[key] = view

        # 步骤 4：Neo4j 写入带 build_id 的批次
        engine = GraphEngine()
        nodes = []
        for spec in assets_spec:
            view = key_to_asset[(str(spec["external_key"]),
                                 str(spec.get("environment") or "default"))]
            nodes.append({
                "asset_type": view["asset_type"],
                "asset_id": int(view["asset_id"]),
                "name": str(spec["name"]),
                "environment": str(spec.get("environment") or "default"),
                "managed_by": spec.get("managed_by"),
                "located_in": spec.get("located_in"),
            })
        edges = [{
            "rel_type": str(rel["type"]),
            "from_asset_id": key_to_asset[
                (str(rel["from"]), str(rel.get("environment") or "default"))]["asset_id"],
            "to_asset_id": key_to_asset[
                (str(rel["to"]), str(rel.get("environment") or "default"))]["asset_id"],
            "fault_propagate": bool(rel.get("fault_propagate", False)),
        } for rel in relations_spec]
        try:
            engine.write_build(build_id, nodes, edges)
        except ApiError:
            self._fail_build(session, build, operator, "neo4j_write_failed")
            raise

        # 步骤 5：BUILDING → VALIDATING + 计数校验
        self._guarded_transition(build, ST_VALIDATING, operator,
                                 {"node_count": len(nodes), "edge_count": len(edges)})
        report = engine.validate(build_id, {"node_count": len(nodes),
                                            "edge_count": len(edges)})
        if not report["passed"]:
            self._fail_build(session, build, operator, "count_mismatch", report)
            raise ApiError("COMMON-0422", details={
                "reason": "graph_validate_failed", "report": report,
                "build_id": build_id})
        self._guarded_transition(build, ST_READY, operator, report)
        build.node_count = int(report["actual"]["node_count"])
        build.edge_count = int(report["actual"]["edge_count"])
        record(
            session,
            event_code=EVT_BUILD_READY,
            subject_type="GRAPH_BUILD",
            subject_id=build.public_id,
            object_type="graph_build",
            object_id=str(build_id),
            detail={"node_count": build.node_count, "edge_count": build.edge_count},
            created_by=operator,
        )

        result: dict = self._view(build)

        # 步骤 7：显式发布（READY → release.activate 同事务）
        if publish:
            published = self.publish_build(
                build_id, expected_revision=int(build.revision), operator=operator)
            result.update({
                "release_id": published.get("release_id"),
                "release_public_id": published.get("release_public_id"),
                "release_version": published.get("release_version"),
                "published_at": published.get("activated_at"),
                "revision": published.get("revision", build.revision),
            })
        return result

    # ------------------------------------------------------------ 五 Tab 预览（M3-03）
    @transactional()
    def preview_yaml(self, yaml_text: str, *, operator: str = "system") -> dict:
        """数据预览/资产匹配/关系预览（只读，不建 build、不写 Neo4j）。

        返回 assets（含匹配结果 REUSE/NEW）、relations（含端点校验）、summary 与 issues。
        """
        doc = self._parse_yaml(yaml_text)
        assets_spec = doc.get("assets") or []
        relations_spec = doc.get("relations") or []
        issues: list[dict] = []
        if not isinstance(assets_spec, list) or not assets_spec:
            issues.append({"code": "COMMON-0422", "path": "assets",
                           "message": "assets 不能为空"})
            assets_spec = []
        if not isinstance(relations_spec, list):
            issues.append({"code": "COMMON-0422", "path": "relations",
                           "message": "relations 必须是数组"})
            relations_spec = []

        asset_service = AssetService()
        keys: set[tuple[str, str]] = set()
        assets_view: list[dict] = []
        for idx, item in enumerate(assets_spec):
            try:
                self._validate_asset_spec(item, keys)
            except ApiError as exc:
                issues.append({"code": exc.code, "path": f"assets[{idx}]",
                               "message": str(exc.details)})
                if not isinstance(item, dict):
                    continue
                key = (str(item.get("external_key") or ""),
                       str(item.get("environment") or "default"))
            else:
                key = (str(item["external_key"]),
                       str(item.get("environment") or "default"))
            existing = asset_service.find_asset(
                str(item.get("source_type") or ""), key[0], environment=key[1])
            assets_view.append({
                "external_key": key[0], "environment": key[1],
                "asset_type": item.get("asset_type"), "name": item.get("name"),
                "source_type": item.get("source_type"),
                "business": item.get("business"),
                "matched": existing is not None,
                "asset_id": int(existing["asset_id"]) if existing else None,
                "action": "REUSE" if existing else "NEW",
            })

        relations_view: list[dict] = []
        for idx, rel in enumerate(relations_spec):
            valid = True
            try:
                self._validate_relation_spec(rel, keys)
            except ApiError as exc:
                valid = False
                issues.append({"code": exc.code, "path": f"relations[{idx}]",
                               "message": str(exc.details)})
            if not isinstance(rel, dict):
                continue
            relations_view.append({
                "from": rel.get("from"), "to": rel.get("to"),
                "type": rel.get("type"),
                "environment": str(rel.get("environment") or "default"),
                "fault_propagate": bool(rel.get("fault_propagate", False)),
                "valid": valid,
            })

        matched = sum(1 for a in assets_view if a["matched"])
        return {
            "assets": assets_view,
            "relations": relations_view,
            "summary": {
                "asset_count": len(assets_view),
                "relation_count": len(relations_view),
                "matched_count": matched,
                "new_count": len(assets_view) - matched,
                "issue_count": len(issues),
            },
            "issues": issues,
            "ready_to_build": not issues,
        }

    # ------------------------------------------------------------ 构建记录（M3-03）
    def list_builds(self, session: Any, *, status: str | None = None,
                    page: int = 1, page_size: int = 20) -> dict:
        """构建记录 Tab：按状态过滤，新构建在前；附带 ACTIVE/SUPERSEDED 投影。"""
        from sqlalchemy import func, select

        stmt = select(GraphBuild)
        count_stmt = select(func.count()).select_from(GraphBuild)
        if status:
            stmt = stmt.where(GraphBuild.status == str(status))
            count_stmt = count_stmt.where(GraphBuild.status == str(status))
        total = int(session.execute(count_stmt).scalar_one())
        rows = session.execute(
            stmt.order_by(GraphBuild.build_id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        active_ref = self._active_ref(session)
        return {
            "items": [{**self._view(b), "projection": self._projection(b, active_ref)}
                      for b in rows],
            "page": page, "page_size": page_size, "total": total,
        }

    @transactional()
    def get_build(self, build_id: int) -> dict:
        """构建详情（发布前检查用：计数/校验报告/revision/投影）。"""
        session = _current()
        build = self._build_or_404(session, int(build_id))
        return {**self._view(build),
                "projection": self._projection(build, self._active_ref(session))}

    # ------------------------------------------------------------ 发布 / 中止
    @transactional()
    def publish_build(self, build_id: int, *, expected_revision: int,
                      operator: str = "system") -> dict:
        """READY 批次显式发布：CAS + release 快照激活 + 指针切换（同事务）。

        失败即整体回滚，旧活动版本继续可用（TOP-1001 语义）。
        """
        session = _current()
        build = self._build_or_404(session, int(build_id))
        if build.status != ST_READY:
            raise ApiError("TOP-1004", details={
                "reason": f"publish_requires_READY:status={build.status}",
                "build_id": int(build_id)})
        if int(expected_revision) != int(build.revision):
            raise ApiError("COMMON-1409", details={
                "resource": "graph_build", "id": str(build_id),
                "expected_revision": expected_revision,
                "actual_revision": int(build.revision)})

        active_ref = self._active_ref(session)
        if active_ref == str(build_id):
            return {**self._view(build), "activation_id": None,
                    "projection": "ACTIVE",
                    "activated_at": (build.published_at or utcnow()).isoformat()}

        release_service = ReleaseService()
        created = release_service.create_release(
            "GRAPH", str(build_id),
            {"build_id": int(build_id), "node_count": int(build.node_count),
             "edge_count": int(build.edge_count), "biz_no": build.biz_no},
            operator=operator, biz_no=build.biz_no,
        )
        activated = release_service.activate(
            "GRAPH", str(build_id), int(created["release_id"]), operator=operator)

        now = utcnow()
        build.published_at = now
        build.superseded_at = None
        build.revision += 1
        build.updated_at = now
        build.updated_by = operator
        if active_ref is not None:
            previous = session.get(GraphBuild, int(active_ref))
            if previous is not None:
                previous.superseded_at = now
                previous.updated_at = now
                previous.updated_by = operator
        record(
            session,
            event_code=EVT_BUILD_PUBLISHED,
            subject_type="GRAPH_BUILD",
            subject_id=build.public_id,
            object_type="graph_build",
            object_id=str(build_id),
            detail={"release_id": int(created["release_id"]),
                    "release_version": int(created["version"]),
                    "previous_build_id": int(active_ref) if active_ref else None},
            created_by=operator,
        )
        return {**self._view(build),
                "release_id": int(created["release_id"]),
                "release_public_id": created["public_id"],
                "release_version": int(created["version"]),
                "activation_id": int(created["release_id"]),
                "activated_at": activated.get("activated_at"),
                "projection": "ACTIVE"}

    @transactional()
    def abort_build(self, build_id: int, *, expected_revision: int,
                    operator: str = "system") -> dict:
        """人工中止（BUILDING/READY → ABORTED）：清理批次 + 审计（04 §7）。"""
        session = _current()
        build = self._build_or_404(session, int(build_id))
        if ST_ABORTED not in BUILD_TRANSITIONS.get(build.status, set()):
            raise ApiError("TOP-1004", details={
                "reason": f"abort_not_allowed:status={build.status}",
                "build_id": int(build_id)})
        if int(expected_revision) != int(build.revision):
            raise ApiError("COMMON-1409", details={
                "resource": "graph_build", "id": str(build_id),
                "expected_revision": expected_revision,
                "actual_revision": int(build.revision)})
        if self._active_ref(session) == str(build_id):
            raise ApiError("TOP-1004", details={
                "reason": "abort_active_build", "build_id": int(build_id)})
        cleanup: dict = {}
        try:
            cleanup = GraphEngine().cleanup_build(int(build_id))
            build.orphan_flag = bool(cleanup.get("deleted_nodes", 0) > 0)
        except ApiError as exc:
            build.orphan_flag = True
            cleanup = {"failed": True, "reason": exc.code}
        build.status = ST_ABORTED
        build.revision += 1
        build.updated_at = utcnow()
        build.updated_by = operator
        record(
            session,
            event_code=EVT_BUILD_ABORTED,
            subject_type="GRAPH_BUILD",
            subject_id=build.public_id,
            object_type="graph_build",
            object_id=str(build_id),
            detail={"cleanup": cleanup, "orphan_flag": build.orphan_flag},
            created_by=operator,
        )
        return {**self._view(build), "projection": "ABORTED", "cleanup": cleanup}

    # ------------------------------------------------------------ 拓扑浏览
    @transactional()
    def read_graph(self, build_id: int | None = None, *, limit: int = 500) -> dict:
        """拓扑浏览 Tab：读取指定/活动批次的节点与边（只读、上限 500）。"""
        session = _current()
        target = int(build_id) if build_id is not None else None
        if target is None:
            # M4-14：默认连接可指定拓扑浏览默认图谱；失效/已清理则回落活动发布。
            from backend.core.modules.topology.connection import GraphConnectionService

            preferred = GraphConnectionService().default_build_id()
            if preferred is not None:
                row = session.get(GraphBuild, int(preferred))
                if row is not None and row.status == ST_READY:
                    target = int(preferred)
            if target is None:
                active_ref = self._active_ref(session)
                if active_ref is None:
                    return {"build_id": None, "nodes": [], "edges": [],
                            "node_count": 0, "edge_count": 0, "truncated": False}
                target = int(active_ref)
        self._build_or_404(session, target)
        return GraphEngine().read_build(target, limit=limit)

    # ------------------------------------------------------------ 旧版本清理
    @transactional()
    def purge_expired(self, *, retention_days: int = 30,
                      operator: str = "system") -> dict:
        """beat graph.build_purge：清理非 ACTIVE 且超保留期的 READY 批次（05 §17）。"""
        from datetime import timedelta

        from sqlalchemy import select

        from backend.core.modules.incident.service import IncidentService

        session = _current()
        cutoff = utcnow() - timedelta(days=max(1, int(retention_days)))
        active_ref = self._active_ref(session)
        candidates = session.execute(
            select(GraphBuild).where(GraphBuild.status == ST_READY)
        ).scalars().all()
        purged: list[int] = []
        skipped: list[dict] = []
        for build in candidates:
            if str(build.build_id) == active_ref:
                continue
            superseded = build.superseded_at or build.published_at or build.created_at
            if superseded is not None and superseded > cutoff:
                continue
            open_incidents = IncidentService().count_open_by_build(
                session, int(build.build_id))
            if open_incidents:
                skipped.append({"build_id": int(build.build_id),
                                "references": {"open_incidents": open_incidents}})
                continue
            build.status = ST_PURGING
            build.updated_at = utcnow()
            build.updated_by = operator
            session.flush()
            try:
                cleanup = GraphEngine().cleanup_build(int(build.build_id))
            except ApiError as exc:
                build.orphan_flag = True
                skipped.append({"build_id": int(build.build_id),
                                "error": exc.code})
                continue
            build.status = ST_PURGED
            build.orphan_flag = False
            build.updated_at = utcnow()
            purged.append(int(build.build_id))
            record(
                session,
                event_code=EVT_BUILD_PURGED,
                subject_type="GRAPH_BUILD",
                subject_id=build.public_id,
                object_type="graph_build",
                object_id=str(build.build_id),
                detail={"cleanup": cleanup},
                created_by=operator,
            )
        return {"purged": purged, "skipped": skipped,
                "retention_days": max(1, int(retention_days))}

    # ------------------------------------------------------------ 活动指针
    @transactional()
    def active_topology(self) -> dict:
        """GET /topology/active：active_build_id 与统计（无活动版本返回 null）。

        GRAPH 活动指针以 object_ref=build_id 存在；取最新激活的 GRAPH 指针。
        """
        session = _current()
        release_service = ReleaseService()
        pointer = release_service.latest_pointer("GRAPH")
        if pointer is None:
            return {"active_build_id": None, "release_id": None,
                    "node_count": None, "edge_count": None}
        release = release_service.get_release(int(pointer["release_id"]))
        build = self._build_or_404(session, int(release["object_ref"]))
        return {
            "active_build_id": int(build.build_id),
            "build_public_id": build.public_id,
            "release_id": int(pointer["release_id"]),
            "release_version": release["version"],
            "status": build.status,
            "node_count": int(build.node_count),
            "edge_count": int(build.edge_count),
            "activated_at": pointer["activated_at"],
        }

    # ------------------------------------------------------------ 内部
    @staticmethod
    def _parse_yaml(yaml_text: str) -> dict:
        try:
            doc = pyyaml.safe_load(yaml_text)
        except pyyaml.YAMLError as exc:
            raise ApiError("COMMON-0422", details={
                "reason": "yaml_parse_failed", "error": str(exc)}) from exc
        if not isinstance(doc, dict):
            raise ApiError("COMMON-0422", details={"reason": "yaml_root_not_object"})
        return doc

    @staticmethod
    def _validate_asset_spec(item: Any, keys: set[tuple[str, str]]) -> None:
        if not isinstance(item, dict):
            raise ApiError("COMMON-0422", details={"field": "assets",
                                                   "reason": "item_not_object"})
        for field in ("asset_type", "name", "source_type", "external_key"):
            if not item.get(field):
                raise ApiError("COMMON-0422", details={
                    "field": field, "reason": "missing"})
        if str(item["asset_type"]) not in NODE_LABELS:
            raise ApiError("COMMON-0422", details={
                "field": "asset_type", "reason": f"not_in_first_six:{item['asset_type']}"})
        key = (str(item["external_key"]), str(item.get("environment") or "default"))
        if key in keys:
            raise ApiError("COMMON-0422", details={
                "reason": "duplicate_external_key", "key": key[0]})
        keys.add(key)

    @staticmethod
    def _validate_relation_spec(rel: Any, keys: set[tuple[str, str]]) -> None:
        if not isinstance(rel, dict):
            raise ApiError("COMMON-0422", details={"field": "relations",
                                                   "reason": "item_not_object"})
        if str(rel.get("type") or "") not in RELATION_TYPES:
            raise ApiError("COMMON-0422", details={
                "field": "type", "reason": f"not_in_whitelist:{rel.get('type')}",
                "whitelist": list(RELATION_TYPES)})
        env = str(rel.get("environment") or "default")
        for side in ("from", "to"):
            key = (str(rel.get(side) or ""), env)
            if key not in keys:
                raise ApiError("COMMON-0422", details={
                    "reason": f"unknown_endpoint:{side}", "external_key": key[0]})

    @staticmethod
    def _guarded_transition(build: GraphBuild, to_status: str, operator: str,
                            validate_report: dict | None = None) -> None:
        if to_status not in BUILD_TRANSITIONS.get(build.status, set()):
            raise ApiError("TOP-1004", details={
                "reason": "illegal_transition", "from": build.status, "to": to_status})
        build.status = to_status
        build.updated_at = utcnow()
        build.updated_by = operator
        if validate_report is not None:
            build.validate_report_json = validate_report

    def _fail_build(self, session: Any, build: GraphBuild, operator: str,
                    reason: str, report: dict | None = None) -> None:
        """校验失败/写失败 → FAILED + cleanup_build；未清干净置 orphan_flag。"""
        engine = GraphEngine()
        cleanup: dict = {}
        try:
            cleanup = engine.cleanup_build(int(build.build_id))
            build.orphan_flag = bool(cleanup.get("deleted_nodes", 0) > 0)
        except ApiError:
            build.orphan_flag = True  # 清理未完成 → 对账任务处理（04 §7）
        if build.status == ST_BUILDING:
            build.status = ST_FAILED
        elif ST_FAILED in BUILD_TRANSITIONS.get(build.status, set()):
            build.status = ST_FAILED
        build.updated_at = utcnow()
        build.updated_by = operator
        build.validate_report_json = {"failed": True, "reason": reason,
                                      "cleanup": cleanup, **(report or {})}
        record(
            session,
            event_code=EVT_BUILD_FAILED,
            subject_type="GRAPH_BUILD",
            subject_id=build.public_id,
            object_type="graph_build",
            object_id=str(build.build_id),
            detail={"reason": reason, "orphan_flag": build.orphan_flag},
            created_by=operator,
        )
        session.flush()

    @staticmethod
    def _build_or_404(session: Any, build_id: int) -> GraphBuild:
        build = session.get(GraphBuild, int(build_id))
        if build is None:
            raise ApiError("COMMON-0404", details={"build_id": int(build_id)})
        return build

    @staticmethod
    def _view(build: GraphBuild) -> dict:
        return {
            "build_id": int(build.build_id), "public_id": build.public_id,
            "biz_no": build.biz_no, "status": build.status,
            "node_count": int(build.node_count),
            "edge_count": int(build.edge_count),
            "revision": int(build.revision),
            "orphan_flag": bool(build.orphan_flag),
            "validate_report_json": build.validate_report_json,
            "published_at": build.published_at.isoformat() if build.published_at else None,
            "superseded_at": (build.superseded_at.isoformat()
                              if build.superseded_at else None),
            "created_at": build.created_at.isoformat() if build.created_at else None,
            "created_by": build.created_by,
        }

    @staticmethod
    def _active_ref(session: Any) -> str | None:
        """当前活动 GRAPH 批次的 object_ref（build_id 字符串）；无则 None。"""
        pointer = ReleaseService().latest_pointer("GRAPH")
        return pointer["object_ref"] if pointer else None

    @staticmethod
    def _projection(build: GraphBuild, active_ref: str | None) -> str:
        if str(build.build_id) == active_ref:
            return "ACTIVE"
        if build.status == ST_READY and (build.published_at or build.superseded_at):
            return "SUPERSEDED"
        return build.status
