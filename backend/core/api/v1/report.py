"""报表 REST 端点（M3-09；07 §2 `GET /reports/{code}`，03 §18 六项口径）。

- GET  /api/v1/reports/metrics   口径登记表（六项，含 formula_json 口径声明）
- GET  /api/v1/reports           全部启用口径总览（一次计算）
- GET  /api/v1/reports/{code}    单项口径计算（时间窗 + business/environment 范围）

Router 只做参数校验与 Service 调用（AGENTS.md 原则 6）；聚合逻辑全在
core/modules/report/service.py。权限码：report:read。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query

from backend.core.modules.report.service import ReportService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/reports", tags=["report"])

_svc = ReportService()


def _parse_ts(value: str, field: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ApiError("COMMON-0422", details={"field": field, "reason": "bad_iso8601"}) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


@router.get("/metrics")
def list_metrics(
    _user: AuthContext = Depends(require_permission("report:read")),
) -> dict:
    """报表口径登记表（六项）。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_metrics(current_session())

    rows = _run()
    return {"data": rows}


@router.get("")
def compute_all(
    start: str = Query(...),
    end: str = Query(...),
    business: str | None = Query(default=None, max_length=64),
    environment: str | None = Query(default=None, max_length=64),
    user: AuthContext = Depends(require_permission("report:read")),
) -> dict:
    """全部启用口径总览（单项失败不阻断其它项）。"""
    start_dt, end_dt = _parse_ts(start, "start"), _parse_ts(end, "end")

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.compute_all(
            current_session(), start=start_dt, end=end_dt,
            business=business, environment=environment,
            perm_version=user.perm_version,
        )

    return {"data": _run()}


@router.get("/{code}")
def compute_metric(
    code: str,
    start: str = Query(...),
    end: str = Query(...),
    business: str | None = Query(default=None, max_length=64),
    environment: str | None = Query(default=None, max_length=64),
    user: AuthContext = Depends(require_permission("report:read")),
) -> dict:
    """单项口径计算（03 §18；结果按资产范围 + perm_version 缓存）。"""
    start_dt, end_dt = _parse_ts(start, "start"), _parse_ts(end, "end")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.compute(
            current_session(), code, start=start_dt, end=end_dt,
            business=business, environment=environment,
            perm_version=user.perm_version,
        )

    return {"data": _run()}
