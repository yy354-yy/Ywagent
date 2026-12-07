"""规则域证据取数适配器（EvidenceSourcePort 进程内实现，AGENTS 原则 7）。

- 指标：经 MetricService.query（modules/metric/service 公开接口，归一口径）；
- 告警 episode：经 alert 域公开模型查询（alert_episode，跨模块只读）；
- 拓扑：经 GraphEngine 有参通道取路径（活动 GRAPH 构建 + 规则 DSL 方向/深度）。

任何异常都不外抛：取数失败 → 返回 None（三值逻辑置 UNKNOWN，绝不当 FALSE）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import text

from backend.core.engines.graph.evidence import query_evidence_path
from backend.core.modules.metric.service import MetricService

logger = logging.getLogger(__name__)

# episode.severity 不存在告警模型中（四级在 standard_fields/trigger 层）——M1 简版
# 直接按 alert_type + 资产计数，severity 过滤由调用方在窗口条件里承担。
_SEVERITY_RANK = {"info": 0, "warning": 1, "high": 2, "critical": 3}


class ServiceEvidenceAdapter:
    """EvidenceSourcePort 实现（经 Service 公开接口，拆服务时换 HTTP）。"""

    metric_service = MetricService()

    def __init__(self, session: Any, engine: Any = None, active_provider: Any = None) -> None:
        self._session = session
        self._engine = engine
        self._active_provider = active_provider

    # ── 指标序列 ───────────────────────────────────────────────────────
    def get_metric_series(self, *, metric_name: str, asset_id: int,
                          start: datetime, end: datetime) -> dict | None:
        try:
            md = self.metric_service.resolve_definition(self._session, metric_name)
            return self.metric_service.query(
                self._session, metric_id=md.metric_id, asset_id=asset_id,
                start=start, end=end,
            )
        except Exception:
            logger.warning("rule evidence: metric query failed metric=%s", metric_name,
                           exc_info=True)
            return None

    # ── 告警 episode（原生 SQL 只读 alert_episode：modules 横向只经 Service，
    #    alert 域 M1 无按类型查询接口，先以只读 SQL 承接，TODO M3 收敛为 Service 方法）
    def get_episode(self, *, alert_type: str, asset_id: int | None,
                    start: datetime, end: datetime,
                    severity_min: str | None = None) -> dict | None:
        try:
            sql = (
                "SELECT count(*) AS cnt, max(last_triggered_at) AS last_ts "
                "FROM public.alert_episode "
                "WHERE alert_type = :alert_type "
                "AND first_triggered_at <= :end AND last_triggered_at >= :start"
            )
            params = {"alert_type": alert_type, "start": start, "end": end}
            if asset_id is not None:
                sql += " AND asset_id = :asset_id"
                params["asset_id"] = asset_id
            row = self._session.execute(text(sql), params).one()
            return {"count": int(row.cnt or 0), "max_severity": None,
                    "last_triggered_at": row.last_ts}
        except Exception:
            logger.warning("rule evidence: episode query failed type=%s", alert_type,
                           exc_info=True)
            return None

    # ── 拓扑路径（活动 GRAPH 构建 + 规则 DSL 方向/深度；缺席 → missing_evidence）──
    def get_topology_path(self, *, asset_id: int, relationship: str,
                          direction: str, max_depth: int) -> list[dict] | None:
        try:
            build_id = self._active_build_id()
        except Exception:
            logger.warning("rule evidence: graph pointer read failed", exc_info=True)
            return None
        if build_id is None:
            return None  # 无活动构建 → 缺席（由 Evaluator 登记 missing_evidence）
        try:
            return query_evidence_path(
                self._engine_or_default(), build_id, asset_id=asset_id,
                relationship=relationship, direction=direction, max_depth=max_depth)
        except Exception:
            logger.warning("rule evidence: topology query failed rel=%s asset=%s",
                           relationship, asset_id, exc_info=True)
            return None

    def _engine_or_default(self) -> Any:
        if self._engine is None:
            from backend.core.engines.graph.engine import GraphEngine

            self._engine = GraphEngine()
        return self._engine

    def _active_build_id(self) -> int | None:
        if self._active_provider is not None:
            return self._active_provider()
        from backend.core.modules.release.service import ReleaseService

        service = ReleaseService()
        pointer = service.latest_pointer("GRAPH")
        if pointer is None:
            return None
        return int(service.get_release(int(pointer["release_id"]))["object_ref"])
