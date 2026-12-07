"""business/metric：指标口径归一（M1-MT-02；方案 §9/§9.1、01 §4）。

- ingest_samples：批量幂等写入，委托 infrastructure 层 MetricStore（不直写样本表）。
- query：归一口径 —— metric_definition.missing_policy 决定缺失处理
  （LAST=前值 carry / UNKNOWN=None / ZERO=0），按 sample_period_s 生成期望网格，
  时间窗与点数上限超限 MET-1005；指标不存在 MT-1001。
- aggregate_1h：从 sample 聚合写 aggregate（MetricStore.aggregate，P1-21 覆盖同桶）。
"""

from __future__ import annotations

import logging
from datetime import UTC, timedelta
from typing import Any

from sqlalchemy import select

from backend.core.infrastructure.metricstore import STORE
from backend.core.modules.metric.models import MetricDefinition
from backend.shared.common.errors import ApiError

logger = logging.getLogger(__name__)

MAX_POINTS = 5000
MAX_WINDOW_DAYS = 30


def _as_utc(dt: Any) -> Any:
    """naive 视为 UTC 补 tzinfo（API 进出参 ISO 8601，README §4.1）。"""

    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


class MetricService:
    """指标域 Service（Router / worker 只经本类）。"""

    store = STORE

    # ── 定义 ───────────────────────────────────────────────────────────────
    @staticmethod
    def get_definition(session: Any, metric_id: int) -> MetricDefinition:
        md = session.get(MetricDefinition, int(metric_id))
        if md is None:
            raise ApiError("MT-1001", details={"metric_id": metric_id})
        return md

    @staticmethod
    def list_definitions(session: Any, *, enabled: bool | None = None) -> list[dict]:
        """指标口径目录（下拉选择用；只读，不含 query_template 等内部字段）。"""
        stmt = select(MetricDefinition).order_by(MetricDefinition.metric_id)
        if enabled is not None:
            stmt = stmt.where(MetricDefinition.enabled.is_(bool(enabled)))
        rows = session.execute(stmt).scalars().all()
        return [{
            "metric_id": int(r.metric_id),
            "name": r.name,
            "display_name": r.display_name,
            "unit": r.unit,
            "sample_period_s": int(r.sample_period_s),
            "source_type": r.source_type,
            "aggregation": r.aggregation,
            "missing_policy": r.missing_policy,
            "enabled": bool(r.enabled),
        } for r in rows]

    @staticmethod
    def resolve_definition(session: Any, name: str) -> MetricDefinition:
        md = session.execute(
            select(MetricDefinition).where(MetricDefinition.name == name)
        ).scalar_one_or_none()
        if md is None:
            raise ApiError("MT-1001", details={"metric_name": name})
        return md

    # ── MT-02 ingest ───────────────────────────────────────────────────────
    def ingest_samples(self, session: Any, samples: list[dict]) -> int:
        """批量幂等写入（重放同批 → 覆盖同值，不产生重复行）。"""
        return self.store.write_batch(session, samples)

    # ── MT-02 query（归一口径）────────────────────────────────────────────
    def query(
        self,
        session: Any,
        *,
        metric_id: int,
        asset_id: int,
        start: Any,
        end: Any,
        max_points: int = MAX_POINTS,
    ) -> dict:
        """按资产 + 时间窗查询并按 missing_policy 归一输出。

        expected 网格 = ceil((end-start)/sample_period_s) 个点；实点按 ts 对齐；
        缺失点按策略填充：LAST→前值、ZERO→0、UNKNOWN→None。超限 MET-1005。
        """
        md = self.get_definition(session, metric_id)
        start, end = _as_utc(start), _as_utc(end)
        if end - start > timedelta(days=MAX_WINDOW_DAYS) or max_points > MAX_POINTS:
            raise ApiError("MET-1005", details={
                "max_window_days": MAX_WINDOW_DAYS, "max_points": MAX_POINTS,
            })
        raw = self.store.query(session, {
            "metric_id": metric_id, "asset_id": asset_id,
            "start": start, "end": end, "max_points": max_points,
        })
        period = max(int(md.sample_period_s or 60), 1)
        step = timedelta(seconds=period)
        actual = {p["ts"]: p for p in raw["points"]}
        points: list[dict] = []
        policy = (md.missing_policy or "UNKNOWN").upper()
        last = None
        cur = start
        while cur < end:
            hit = actual.get(cur)
            if hit is not None:
                value: Any = hit["value"]
                quality = hit["quality"]
                last = value
            elif policy == "LAST":
                value, quality = last, "ESTIMATED"
            elif policy == "ZERO":
                value, quality = 0.0, "ESTIMATED"
            else:  # UNKNOWN
                value, quality = None, "MISSING"
            points.append({"ts": cur, "value": value, "quality": quality})
            cur = cur + step
            if len(points) >= max_points:
                break
        return {
            "metric_id": metric_id, "metric_name": md.name, "unit": md.unit,
            "asset_id": asset_id, "missing_policy": policy,
            "aggregation": md.aggregation,
            "start": start, "end": end, "points": points,
            "raw_count": len(raw["points"]),
        }

    # ── MT-02 aggregate_1h ─────────────────────────────────────────────────
    def aggregate_1h(self, session: Any, *, metric_id: int, asset_id: int,
                     start: Any, end: Any) -> dict:
        """从 metric_sample 聚合 1H 桶写入 metric_aggregate（口径取 definition.aggregation）。"""
        md = self.get_definition(session, metric_id)
        start, end = _as_utc(start), _as_utc(end)
        return self.store.aggregate(session, {
            "metric_id": metric_id, "asset_id": asset_id,
            "start": start, "end": end, "func": md.aggregation,
        })

    # ── 采集降频登记（MT-03；被监控库高负载降频，方案 §9）────────────────
    THROTTLE_KEY = "throttle"
    BASE_PERIOD_S = 60
    THROTTLE_MAX_S = 300
    THROTTLE_THRESHOLD = 3

    @classmethod
    def note_collect_failure(cls, datasource: Any, reason: str) -> int:
        """连续超时/失败 ≥N 次 → 周期×2 上限 5min（降频登记进 sync_cursor_json）。"""

        cursor = dict(datasource.sync_cursor_json or {})
        th = dict(cursor.get(cls.THROTTLE_KEY) or {})
        fails = int(th.get("consecutive_failures", 0)) + 1
        period = cls.BASE_PERIOD_S
        if fails >= cls.THROTTLE_THRESHOLD:
            period = min(cls.BASE_PERIOD_S * (2 ** (fails - cls.THROTTLE_THRESHOLD + 1)),
                         cls.THROTTLE_MAX_S)
        th.update(consecutive_failures=fails, period_s=period, last_reason=str(reason)[:128])
        cursor[cls.THROTTLE_KEY] = th
        datasource.sync_cursor_json = cursor
        logger.warning(
            "metric.collect 降频登记 datasource=%s failures=%s period_s=%s reason=%s",
            datasource.datasource_id, fails, period, reason,
        )
        return period

    @classmethod
    def note_collect_success(cls, datasource: Any) -> int:
        """成功 → 复位降频（周期恢复基线）。"""
        cursor = dict(datasource.sync_cursor_json or {})
        cursor.pop(cls.THROTTLE_KEY, None)
        datasource.sync_cursor_json = cursor
        return cls.BASE_PERIOD_S
