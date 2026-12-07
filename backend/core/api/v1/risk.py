"""风险预警 REST 端点（M4-05；03 §23、07 §2 risk /risk-indicators、/risk-forecasts）。

- GET    /api/v1/risk-indicators              指标配置列表
- POST   /api/v1/risk-indicators              登记指标配置（取数口径/窗口/时限/阈值）
- GET    /api/v1/risk-indicators/{id}         详情
- PATCH  /api/v1/risk-indicators/{id}         更新（CAS expected_revision）
- POST   /api/v1/risk-indicators/{id}/run     立即对单个指标执行预测
- GET    /api/v1/risk-forecasts               预测结果（可按 status/指标/资产过滤）
- POST   /api/v1/risk-forecasts/evaluate      回判 HIT/MISSED/EXPIRED（周期任务同入口）

权限码：risk:read（读）/ risk:manage（维护与执行）。
Router 只做参数校验与 Service 调用（AGENTS.md 原则 6）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.risk.service import (
    ST_ACTIVE,
    ST_EXPIRED,
    ST_HIT,
    ST_MISSED,
    RiskService,
)
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(tags=["risk"])

_svc = RiskService()

_FORECAST_STATUS = f"^({ST_ACTIVE}|{ST_HIT}|{ST_MISSED}|{ST_EXPIRED})$"


class RiskIndicatorIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    metric_def_id: int = Field(ge=1)
    asset_scope: dict = Field(default_factory=dict)
    trend_window_s: int = Field(default=3600, ge=5)
    forecast_horizon_s: int = Field(default=86400, ge=5)
    recover_threshold: float = Field(default=90)
    unit: str = Field(default="%", max_length=16)
    sampling_period_s: int = Field(default=60, ge=5)
    enabled: bool = True


class RiskIndicatorPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    asset_scope: dict | None = None
    trend_window_s: int | None = Field(default=None, ge=5)
    forecast_horizon_s: int | None = Field(default=None, ge=5)
    recover_threshold: float | None = None
    unit: str | None = Field(default=None, max_length=16)
    sampling_period_s: int | None = Field(default=None, ge=5)
    enabled: bool | None = None
    expected_revision: int = Field(ge=1)


@router.get("/risk-indicators")
def list_indicators(
    _user: AuthContext = Depends(require_permission("risk:read")),  # noqa: B008
) -> dict:
    """指标配置列表。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_indicators(current_session())

    return {"data": _run()}


@router.post("/risk-indicators")
def create_indicator(
    body: RiskIndicatorIn,
    user: AuthContext = Depends(require_permission("risk:manage")),  # noqa: B008
) -> dict:
    """登记指标配置（名称唯一；metric_def_id 必须存在）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_indicator(
            current_session(), name=body.name, metric_def_id=body.metric_def_id,
            asset_scope=body.asset_scope, trend_window_s=body.trend_window_s,
            forecast_horizon_s=body.forecast_horizon_s,
            recover_threshold=body.recover_threshold, unit=body.unit,
            sampling_period_s=body.sampling_period_s, enabled=body.enabled,
            operator=user.username or "api",
        )

    return {"data": _run()}


@router.get("/risk-indicators/{indicator_id}")
def get_indicator(
    indicator_id: int,
    _user: AuthContext = Depends(require_permission("risk:read")),  # noqa: B008
) -> dict:
    """指标配置详情。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_indicator(current_session(), indicator_id)

    return {"data": _run()}


@router.patch("/risk-indicators/{indicator_id}")
def update_indicator(
    indicator_id: int,
    body: RiskIndicatorPatchIn,
    user: AuthContext = Depends(require_permission("risk:manage")),  # noqa: B008
) -> dict:
    """更新指标配置（CAS：revision 不匹配 → 409）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude={"expected_revision"}, exclude_none=True)
        if "asset_scope" in patch:
            patch["asset_scope_json"] = patch.pop("asset_scope")
        return _svc.update_indicator(
            current_session(), indicator_id,
            expected_revision=body.expected_revision, patch=patch,
            operator=user.username or "api",
        )

    return {"data": _run()}


@router.post("/risk-indicators/{indicator_id}/run")
def run_indicator(
    indicator_id: int,
    user: AuthContext = Depends(require_permission("risk:manage")),  # noqa: B008
) -> dict:
    """立即执行单个指标的预测（停用指标 409）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.run_indicator(
            current_session(), indicator_id, operator=user.username or "api")

    return {"data": _run()}


@router.get("/risk-forecasts")
def list_forecasts(
    status: str | None = Query(default=None, pattern=_FORECAST_STATUS),
    indicator_id: int | None = Query(default=None, ge=1),
    asset_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=200, ge=1, le=1000),
    _user: AuthContext = Depends(require_permission("risk:read")),  # noqa: B008
) -> dict:
    """预测结果列表（按创建时间倒序）。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_forecasts(
            current_session(), status=status, indicator_id=indicator_id,
            asset_id=asset_id, limit=limit)


    return {"data": _run()}


@router.post("/risk-forecasts/evaluate")
def evaluate_forecasts(
    _user: AuthContext = Depends(require_permission("risk:manage")),  # noqa: B008
) -> dict:
    """回判全部 ACTIVE 预测：HIT（记录提前量）/ MISSED / EXPIRED。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.evaluate_forecasts(current_session())

    return {"data": _run()}
