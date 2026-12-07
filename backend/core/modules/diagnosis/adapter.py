"""诊断域证据取数适配器（EvidenceSourcePort 进程内实现；复用 rule_mgmt/adapter 模式）。

- live 诊断：经 MetricService 公开接口取指标、alert_episode 只读 SQL 取发作计数
  （与 rule_mgmt.adapter 同口径）；拓扑经 GraphEngine 的有参通道取路径（活动
  GRAPH 构建 + 规则 DSL 的方向/深度），无活动构建 → 缺席登记 missing_evidence；
- 与 rule_mgmt.adapter 的差异：取数失败时记录 unavailable_sources 登记项
  （原因码 DIAG-1101~1106，04 §5 PARTIAL 判据），供编排器判定 PARTIAL/
  partial_reusable；对 Evaluator 仍按端口契约返回 None（三值置 UNKNOWN）。

任何取数异常都不外抛：失败 → None + 原因码登记。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from backend.core.engines.graph.evidence import query_evidence_path
from backend.core.modules.metric.service import MetricService
from backend.shared.common.errors import ApiError

logger = logging.getLogger(__name__)

# 持久性缺失（partial_reusable=TRUE）/瞬时错误（FALSE）原因码分类（04 §5）
PERSISTENT_REASONS = {"DATASOURCE_NOT_CONFIGURED", "METRIC_PURGED", "ASSET_UNMAPPED"}
TRANSIENT_REASONS = {"TIMEOUT", "CONNECTION_REFUSED", "CIRCUIT_OPEN"}


class DiagnosisEvidenceAdapter:
    """EvidenceSourcePort 实现 + 失败数据源登记（live 模式）。"""

    metric_service = MetricService()

    def __init__(self, session: Any, engine: Any = None, active_provider: Any = None) -> None:
        self._session = session
        self._engine = engine
        self._active_provider = active_provider
        self.unavailable_sources: list[dict] = []

    def _mark_unavailable(self, source: str, reason: str, **extra: Any) -> None:
        entry = {"source": source, "reason": reason}
        entry.update(extra)
        if entry not in self.unavailable_sources:
            self.unavailable_sources.append(entry)

    # ── 指标序列 ───────────────────────────────────────────────────────
    def get_metric_series(self, *, metric_name: str, asset_id: int,
                          start: datetime, end: datetime) -> dict | None:
        try:
            md = self.metric_service.resolve_definition(self._session, metric_name)
            got = self.metric_service.query(
                self._session, metric_id=md.metric_id, asset_id=asset_id,
                start=start, end=end,
            )
            return self._normalize(got)
        except Exception as exc:  # noqa: BLE001 — 失败置 UNKNOWN，不外抛
            reason = "DATASOURCE_NOT_CONFIGURED" if isinstance(exc, ApiError) else "TIMEOUT"
            logger.warning("diagnosis evidence: metric query failed metric=%s reason=%s",
                           metric_name, reason)
            self._mark_unavailable(f"metric:{metric_name}", reason, asset_id=asset_id)
            return None

    @staticmethod
    def _normalize(got: dict | None) -> dict | None:
        """点时间统一 tz-aware UTC（naive 视为 UTC），保证与窗口比较一致。"""
        if got is None:
            return None
        pts = []
        for p in got.get("points", []):
            ts = p["ts"]
            if isinstance(ts, datetime) and ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            pts.append({**p, "ts": ts})
        return {**got, "points": pts}

    # ── 告警 episode（alert_episode 只读 SQL，TODO M3 收敛为 alert Service 方法）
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
            params: dict[str, Any] = {"alert_type": alert_type, "start": start, "end": end}
            if asset_id is not None:
                sql += " AND asset_id = :asset_id"
                params["asset_id"] = asset_id
            row = self._session.execute(text(sql), params).one()
            return {"count": int(row.cnt or 0), "max_severity": None,
                    "last_triggered_at": row.last_ts}
        except Exception:
            logger.warning("diagnosis evidence: episode query failed type=%s", alert_type,
                           exc_info=True)
            self._mark_unavailable(f"alert:{alert_type}", "TIMEOUT", asset_id=asset_id)
            return None

    # ── 拓扑路径（活动 GRAPH 构建 + 规则 DSL 方向/深度）────────────────────
    def get_topology_path(self, *, asset_id: int, relationship: str,
                          direction: str, max_depth: int) -> list[dict] | None:
        """取拓扑路径；无活动构建或图库不可达 → None。

        拓扑是支撑证据（02 §5.3）：不可得由 Evaluator 登记 missing_evidence，
        不计入 unavailable_sources——诊断状态不因此降级（M1 口径保持）。
        """
        try:
            build_id = self._active_build_id()
        except Exception:  # noqa: BLE001 — 指针读取失败按缺席处理，不外抛
            logger.warning("diagnosis evidence: graph pointer read failed", exc_info=True)
            return None
        if build_id is None:
            return None  # 无活动 GRAPH 发布 → 缺席
        try:
            return query_evidence_path(
                self._engine_or_default(), build_id, asset_id=asset_id,
                relationship=relationship, direction=direction, max_depth=max_depth)
        except Exception:  # noqa: BLE001 — 图库不可达 → 缺席（三值置 UNKNOWN）
            logger.warning("diagnosis evidence: topology query failed rel=%s asset=%s",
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

    @property
    def partial_reusable(self) -> bool:
        """全部失败原因码属于持久性缺失 → 可复用（04 §5）。"""
        if not self.unavailable_sources:
            return False
        return all(u["reason"] in PERSISTENT_REASONS for u in self.unavailable_sources)


class SnapshotEvidencePort:
    """historical 回放端口：仅用已存证据快照重算（02 §6.4，不重新取数）。"""

    def __init__(self, snapshot: dict) -> None:
        self._snapshot = snapshot

    def get_metric_series(self, *, metric_name: str, asset_id: int,
                          start: datetime, end: datetime) -> dict | None:
        key = f"metric:{metric_name}"
        entry = self._snapshot.get(key)
        if entry is None:
            return None  # 指标历史被清理/快照缺失 → UNKNOWN + "缺失"标注（02 §6.4 用例 5）
        return {"metric_name": metric_name, "points": entry.get("points", [])}

    def get_episode(self, *, alert_type: str, asset_id: int | None,
                    start: datetime, end: datetime,
                    severity_min: str | None = None) -> dict | None:
        key = f"alert:{alert_type}"
        entry = self._snapshot.get(key)
        if entry is None:
            return None
        return {"count": int(entry.get("count") or 0), "max_severity": None}

    def get_topology_path(self, *, asset_id: int, relationship: str,
                          direction: str, max_depth: int) -> list[dict] | None:
        """回放只读已存快照（02 §6.4）；快照无该声明 → None（缺席标注）。"""
        entry = self._snapshot.get(f"topology:{relationship}:{direction}")
        if entry is None:
            return None
        return list(entry.get("edges") or [])
