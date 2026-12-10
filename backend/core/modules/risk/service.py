"""risk 域 Service（M4-05；03 §23、06 §13.8–13.9）。

- 指标配置：登记取数指标、趋势窗口、预测时限、恢复阈值与资产范围（CAS 更新）；
- 预测：取窗口内样本 → 样本不足/跨度过短/无正趋势/波动过大/拟合过弱时
  **不外推**并记录原因；否则线性外推预计触线时间，同一指标×资产只保留一条
  ACTIVE（刷新该行，不重复堆积）；
- 结果回判：触线 → HIT（记录提前量）；预测时点后仍未触线 → MISSED；
  超过时限仍无结论 → EXPIRED；
- 依赖只经 `MetricService` 只读访问，不直连对方表结构；资产表已下线（M4-56），
  资产范围改由环境或 `metric_sample.asset_id` 推出。
"""

from __future__ import annotations

import statistics
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from backend.core.modules.metric.service import MetricService
from backend.core.modules.risk.models import RiskForecast, RiskIndicatorConfig
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import iso_utc, utcnow
from backend.shared.persistence.base import guarded_update

MIN_SAMPLES = 3
MIN_R2 = 0.30
MAX_CV = 0.50
MIN_SPAN_RATIO = 0.50
MISSED_GRACE_S = 300

ST_ACTIVE = "ACTIVE"
ST_HIT = "HIT"
ST_MISSED = "MISSED"
ST_EXPIRED = "EXPIRED"


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _num(value: Any) -> float:
    return float(value or 0)


class RiskService:
    """风险指标配置与预测（Router / worker 只经本类）。"""

    # ── 指标配置 ───────────────────────────────────────────────────────────
    def list_indicators(self, session: Any) -> list[dict]:
        rows = session.execute(
            select(RiskIndicatorConfig).order_by(RiskIndicatorConfig.indicator_id)
        ).scalars().all()
        return [self._config_view(r) for r in rows]

    def get_indicator(self, session: Any, indicator_id: int) -> dict:
        return self._config_view(self._indicator_or_404(session, indicator_id))

    def create_indicator(
        self, session: Any, *, name: str, metric_def_id: int,
        asset_scope: dict | None = None, trend_window_s: int = 3600,
        forecast_horizon_s: int = 86400, recover_threshold: float = 90,
        unit: str = "%", sampling_period_s: int = 60, enabled: bool = True,
        operator: str = "system",
    ) -> dict:
        name = (name or "").strip()
        if not name:
            raise ApiError("COMMON-0422", details={"field": "name"})
        exists = session.execute(
            select(RiskIndicatorConfig.indicator_id)
            .where(RiskIndicatorConfig.name == name)
        ).scalar_one_or_none()
        if exists is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "risk_indicator_config", "name": name})
        MetricService.get_definition(session, metric_def_id)
        self._validate_windows(trend_window_s, forecast_horizon_s, sampling_period_s)
        row = RiskIndicatorConfig(
            public_id=new_public_id(),
            name=name[:128],
            metric_def_id=int(metric_def_id),
            asset_scope_json=asset_scope or {},
            trend_window_s=int(trend_window_s),
            forecast_horizon_s=int(forecast_horizon_s),
            recover_threshold=float(recover_threshold),
            unit=(unit or "%")[:16],
            sampling_period_s=int(sampling_period_s),
            enabled=bool(enabled),
            created_by=operator,
            updated_by=operator,
        )
        session.add(row)
        session.flush()
        return self._config_view(row)

    def update_indicator(
        self, session: Any, indicator_id: int, *, expected_revision: int,
        patch: dict, operator: str = "system",
    ) -> dict:
        row = self._indicator_or_404(session, indicator_id)
        values: dict[str, Any] = {}
        for key in ("name", "asset_scope_json", "trend_window_s",
                    "forecast_horizon_s", "recover_threshold", "unit",
                    "sampling_period_s", "enabled"):
            if key in patch and patch[key] is not None:
                values[key] = patch[key]
        if "name" in values:
            values["name"] = str(values["name"]).strip()[:128]
            dup = session.execute(
                select(RiskIndicatorConfig.indicator_id).where(
                    RiskIndicatorConfig.name == values["name"],
                    RiskIndicatorConfig.indicator_id != int(indicator_id))
            ).scalar_one_or_none()
            if dup is not None:
                raise ApiError("COMMON-0409", details={
                    "resource": "risk_indicator_config", "name": values["name"]})
        trend = int(values.get("trend_window_s", row.trend_window_s))
        horizon = int(values.get("forecast_horizon_s", row.forecast_horizon_s))
        period = int(values.get("sampling_period_s", row.sampling_period_s))
        self._validate_windows(trend, horizon, period)
        if "recover_threshold" in values:
            values["recover_threshold"] = float(values["recover_threshold"])
        values["updated_at"] = utcnow()
        values["updated_by"] = operator
        guarded_update(session, RiskIndicatorConfig, indicator_id,
                       int(expected_revision), values)
        session.flush()
        return self.get_indicator(session, indicator_id)

    @staticmethod
    def _validate_windows(trend_s: int, horizon_s: int, period_s: int) -> None:
        if period_s < 5:
            raise ApiError("COMMON-0422", details={"field": "sampling_period_s", "min": 5})
        if trend_s < period_s * MIN_SAMPLES:
            raise ApiError("COMMON-0422", details={
                "field": "trend_window_s",
                "reason": "must_cover_at_least_samples", "min": period_s * MIN_SAMPLES})
        if horizon_s < period_s:
            raise ApiError("COMMON-0422", details={
                "field": "forecast_horizon_s", "min": period_s})

    @staticmethod
    def _config_view(row: RiskIndicatorConfig) -> dict:
        return {
            "indicator_id": int(row.indicator_id),
            "public_id": row.public_id,
            "name": row.name,
            "metric_def_id": int(row.metric_def_id),
            "asset_scope": row.asset_scope_json or {},
            "trend_window_s": int(row.trend_window_s),
            "forecast_horizon_s": int(row.forecast_horizon_s),
            "recover_threshold": float(row.recover_threshold),
            "unit": row.unit,
            "sampling_period_s": int(row.sampling_period_s),
            "enabled": bool(row.enabled),
            "revision": int(row.revision),
        }

    @staticmethod
    def _indicator_or_404(session: Any, indicator_id: int) -> RiskIndicatorConfig:
        row = session.get(RiskIndicatorConfig, int(indicator_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "risk_indicator_config", "indicator_id": indicator_id})
        return row

    def _scope_assets(self, session: Any, row: RiskIndicatorConfig) -> list[int]:
        """M4-56：无资产表，对象范围来自已有指标采样。

        - 显式 `asset_ids`：直接使用（对象标识来自外部键哈希，不再校验存活）；
        - 环境：按 `alert_episode.environment` 反查对象；
        - 其他：全部有采样的对象。
        """
        scope = row.asset_scope_json or {}
        explicit = scope.get("asset_ids") or []
        if explicit:
            return [int(a) for a in explicit]
        environment = scope.get("environment")
        if environment:
            rows = session.execute(text(
                "SELECT DISTINCT asset_id FROM public.alert_episode "
                " WHERE environment = :env AND asset_id IS NOT NULL"
            ), {"env": str(environment)}).scalars().all()
            if rows:
                return [int(r) for r in rows]
        rows = session.execute(text(
            "SELECT DISTINCT asset_id FROM public.metric_sample WHERE asset_id IS NOT NULL"
        )).scalars().all()
        return [int(r) for r in rows]

    # ── 预测 ───────────────────────────────────────────────────────────────
    def run_indicator(self, session: Any, indicator_id: int, *,
                      now: datetime | None = None, operator: str = "system") -> dict:
        row = self._indicator_or_404(session, indicator_id)
        if not row.enabled:
            raise ApiError("COMMON-0409", details={
                "resource": "risk_indicator_config",
                "indicator_id": indicator_id, "status": "DISABLED"})
        return self._run_one(session, row, now or utcnow(), operator)

    def run_all(self, session: Any, *, now: datetime | None = None,
                operator: str = "system") -> dict:
        moment = now or utcnow()
        rows = session.execute(
            select(RiskIndicatorConfig)
            .where(RiskIndicatorConfig.enabled.is_(True))
            .order_by(RiskIndicatorConfig.indicator_id)
        ).scalars().all()
        results = [self._run_one(session, row, moment, operator) for row in rows]
        return {
            "indicators": len(results),
            "created": sum(r["created"] for r in results),
            "updated": sum(r["updated"] for r in results),
            "skipped": sum(len(r["skipped"]) for r in results),
            "results": results,
        }

    def _run_one(self, session: Any, row: RiskIndicatorConfig,
                 now: datetime, operator: str) -> dict:
        now = _as_utc(now)
        asset_ids = self._scope_assets(session, row)
        created = updated = 0
        skipped: list[dict] = []
        for asset_id in asset_ids:
            outcome, reason = self._forecast_asset(session, row, asset_id, now, operator)
            if outcome == "created":
                created += 1
            elif outcome == "updated":
                updated += 1
            else:
                skipped.append({"asset_id": asset_id, "reason": reason})
        session.flush()
        return {
            "indicator_id": int(row.indicator_id),
            "name": row.name,
            "assets": len(asset_ids),
            "created": created,
            "updated": updated,
            "skipped": skipped,
        }

    def _forecast_asset(self, session: Any, row: RiskIndicatorConfig,
                        asset_id: int, now: datetime,
                        operator: str) -> tuple[str | None, str | None]:
        start = now - timedelta(seconds=int(row.trend_window_s))
        samples = session.execute(text(
            "SELECT ts, value_num FROM public.metric_sample "
            "WHERE metric_id = :m AND asset_id = :a AND quality = 'OK' "
            "  AND ts >= :start AND ts <= :now ORDER BY ts"
        ), {"m": int(row.metric_def_id), "a": int(asset_id),
            "start": start, "now": now}).mappings().all()
        if len(samples) < MIN_SAMPLES:
            return None, "insufficient_samples"

        first_ts = _as_utc(samples[0]["ts"])
        last_ts = _as_utc(samples[-1]["ts"])
        span_s = (last_ts - first_ts).total_seconds()
        min_span = min(float(row.trend_window_s) * MIN_SPAN_RATIO,
                       float(row.sampling_period_s) * (MIN_SAMPLES - 1))
        if span_s <= 0 or span_s < min_span:
            return None, "insufficient_span"

        xs = [(_as_utc(s["ts"]) - first_ts).total_seconds() for s in samples]
        ys = [_num(s["value_num"]) for s in samples]
        slope, intercept, r2 = _linear_fit(xs, ys)
        mean = statistics.fmean(ys)
        cv = (statistics.pstdev(ys) / mean) if mean > 0 else None
        if cv is not None and cv > MAX_CV:
            return None, "noisy_samples"
        if slope <= 0:
            return None, "no_positive_trend"
        if r2 < MIN_R2:
            return None, "weak_fit"

        threshold = float(row.recover_threshold)
        last_value = ys[-1]
        horizon_s = float(row.forecast_horizon_s)
        if last_value >= threshold:
            predicted = now
            reason = "already_exceeded"
        else:
            seconds_to_touch = (threshold - last_value) / slope
            if seconds_to_touch > horizon_s:
                return None, "beyond_horizon"
            predicted = last_ts + timedelta(seconds=seconds_to_touch)
            reason = "linear_extrapolation"

        basis = {
            "method": "linear",
            "reason": reason,
            "slope_per_s": round(slope, 8),
            "slope_per_hour": round(slope * 3600, 6),
            "intercept": round(intercept, 6),
            "r2": round(r2, 4),
            "cv": round(cv, 4) if cv is not None else None,
            "samples": len(samples),
            "last_value": round(last_value, 6),
            "threshold": round(threshold, 6),
            "unit": row.unit,
        }
        window = {
            "start": iso_utc(start), "end": iso_utc(now),
            "first_sample_at": iso_utc(first_ts),
            "last_sample_at": iso_utc(last_ts),
            "sampling_period_s": int(row.sampling_period_s),
        }

        existing = session.execute(
            select(RiskForecast).where(
                RiskForecast.indicator_config_id == int(row.indicator_id),
                RiskForecast.asset_id == int(asset_id),
                RiskForecast.status == ST_ACTIVE,
            ).order_by(RiskForecast.forecast_id.desc())
        ).scalars().first()
        if existing is not None:
            existing.predicted_touch_at = predicted
            existing.basis_json = basis
            existing.window_json = window
            existing.updated_at = now
            existing.updated_by = operator
            return "updated", None

        forecast = RiskForecast(
            public_id=new_public_id(),
            indicator_config_id=int(row.indicator_id),
            asset_id=int(asset_id),
            forecast_created_at=now,
            predicted_touch_at=predicted,
            basis_json=basis,
            window_json=window,
            status=ST_ACTIVE,
            potential_impact_json={
                "nodes": [], "note": "graph_propagation_pending"},
            created_by=operator,
            updated_by=operator,
        )
        session.add(forecast)
        return "created", None

    # ── 结果回判 ───────────────────────────────────────────────────────────
    def list_forecasts(
        self, session: Any, *, status: str | None = None,
        indicator_id: int | None = None, asset_id: int | None = None,
        limit: int = 200,
    ) -> list[dict]:
        stmt = select(RiskForecast)
        if status:
            stmt = stmt.where(RiskForecast.status == status)
        if indicator_id:
            stmt = stmt.where(RiskForecast.indicator_config_id == int(indicator_id))
        if asset_id:
            stmt = stmt.where(RiskForecast.asset_id == int(asset_id))
        rows = session.execute(
            stmt.order_by(RiskForecast.forecast_id.desc()).limit(max(1, min(limit, 1000)))
        ).scalars().all()
        return [self._forecast_view(r) for r in rows]

    def evaluate_forecasts(self, session: Any, *,
                           now: datetime | None = None) -> dict:
        moment = _as_utc(now or utcnow())
        rows = session.execute(
            select(RiskForecast).where(RiskForecast.status == ST_ACTIVE)
        ).scalars().all()
        hit = missed = expired = 0
        for row in rows:
            config = session.get(RiskIndicatorConfig, int(row.indicator_config_id))
            if config is None or not row.predicted_touch_at or not config.enabled:
                row.status = ST_EXPIRED
                expired += 1
                continue
            predicted = _as_utc(row.predicted_touch_at)
            created = _as_utc(row.forecast_created_at)
            search_from = min(predicted, created)
            cross = session.execute(text(
                "SELECT ts, value_num FROM public.metric_sample "
                "WHERE metric_id = :m AND asset_id = :a AND quality = 'OK' "
                "  AND ts >= :p AND ts <= :now ORDER BY ts LIMIT 1"
            ), {"m": int(config.metric_def_id), "a": int(row.asset_id),
                "p": search_from, "now": moment}).mappings().first()
            if cross is not None and _num(cross["value_num"]) >= float(config.recover_threshold):
                row.status = ST_HIT
                row.hit_at = _as_utc(cross["ts"])
                row.lead_time_s = max(0, int(
                    (row.hit_at - created).total_seconds()))
                hit += 1
            elif moment >= predicted + timedelta(
                    seconds=MISSED_GRACE_S + int(config.sampling_period_s) * 2):
                row.status = ST_MISSED
                missed += 1
            elif moment >= _as_utc(row.forecast_created_at) + timedelta(
                    seconds=int(config.forecast_horizon_s) * 2):
                row.status = ST_EXPIRED
                expired += 1
        session.flush()
        return {"evaluated": len(rows), "hit": hit,
                "missed": missed, "expired": expired}

    @staticmethod
    def _forecast_view(row: RiskForecast) -> dict:
        return {
            "forecast_id": int(row.forecast_id),
            "public_id": row.public_id,
            "indicator_config_id": int(row.indicator_config_id),
            "asset_id": int(row.asset_id),
            "forecast_created_at": iso_utc(_as_utc(row.forecast_created_at)),
            "predicted_touch_at": iso_utc(_as_utc(row.predicted_touch_at))
            if row.predicted_touch_at else None,
            "basis": row.basis_json or {},
            "window": row.window_json or {},
            "status": row.status,
            "hit_at": iso_utc(_as_utc(row.hit_at)) if row.hit_at else None,
            "lead_time_s": int(row.lead_time_s) if row.lead_time_s is not None else None,
            "potential_impact": row.potential_impact_json or {},
        }


def _linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """最小二乘线性拟合，返回 (slope, intercept, r2)；退化时 slope=0。"""
    n = len(xs)
    if n < 2:
        return 0.0, ys[0] if ys else 0.0, 0.0
    mean_x = statistics.fmean(xs)
    mean_y = statistics.fmean(ys)
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, mean_y, 0.0
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
    return slope, intercept, max(0.0, min(1.0, r2))
