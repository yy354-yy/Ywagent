"""指标 REST 端点（M1-MT-02；方案 §10.3 GET /api/v1/metrics/query）——
Router 只做参数校验与 Service 调用。

权限码：metric:read（shared/security/permissions.py 已登记）。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query

from backend.core.modules.metric.service import MetricService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/metrics", tags=["metric"])

_svc = MetricService()


def _parse_ts(value: str, field: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        from backend.shared.common.errors import ApiError

        raise ApiError("COMMON-0422", details={"field": field, "reason": "bad_iso8601"}) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


@router.get("/definitions")
def list_definitions(
    enabled: bool | None = Query(default=None),
    user: AuthContext = Depends(require_permission("metric:read")),
) -> dict:
    """指标口径目录（风险指标配置等的下拉数据源）。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_definitions(current_session(), enabled=enabled)

    return {"data": _run()}


@router.get("/query")
def query_metric(
    metric_id: int = Query(ge=1),
    asset_id: int = Query(ge=1),
    start: str = Query(...),
    end: str = Query(...),
    max_points: int = Query(default=1000, ge=1, le=5000),
    user: AuthContext = Depends(require_permission("metric:read")),
) -> dict:
    """按对象标识 + 时间窗 + 归一口径查询样本（缺失按 missing_policy 填充）。"""
    start_dt, end_dt = _parse_ts(start, "start"), _parse_ts(end, "end")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.query(
            current_session(), metric_id=metric_id, asset_id=asset_id,
            start=start_dt, end=end_dt, max_points=max_points,
        )

    return {"data": _run()}
