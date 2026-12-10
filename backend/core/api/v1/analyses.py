"""诊断分析 REST 端点（M1-DG-06；07 §2.0/§3）——Router 只做参数校验与 Service 调用。

- GET /api/v1/incidents/{incident_id}/analyses     分析列表（含复用链）
- GET /api/v1/analyses/{run_id}                    分析详情
- GET /api/v1/analyses/{run_id}/evidence           证据清单
- GET /api/v1/analyses/{run_id}/factcard           事实卡 DTO（后端直接渲染）
- POST /api/v1/analyses/{run_id}/replays           historical 回放（差异）

权限码：diagnosis:read（shared/security/permissions.py 已登记）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.core.modules.diagnosis.service import DiagnosisService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(tags=["diagnosis"])

_svc = DiagnosisService()


@router.get("/incidents/{incident_id}/analyses")
def list_analyses(incident_id: int,
                  user: AuthContext = Depends(require_permission("diagnosis:read"))) -> dict:
    """事件分析列表（含复用链 reused_of_run_id / superseded_by_run_id）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return {"items": _svc.list_incident_runs(current_session(), incident_id)}

    return {"data": _run()}


@router.get("/analyses/{run_id}")
def get_analysis(run_id: int,
                 user: AuthContext = Depends(require_permission("diagnosis:read"))) -> dict:
    """分析详情。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_run(current_session(), run_id)

    return {"data": _run()}


@router.get("/analyses/{run_id}/evidence")
def list_evidence(run_id: int,
                  user: AuthContext = Depends(require_permission("diagnosis:read"))) -> dict:
    """证据清单（content_json 摘要；大对象给 blob_key）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return {"items": _svc.list_evidence(current_session(), run_id)}

    return {"data": _run()}


@router.get("/analyses/{run_id}/factcard")
def get_fact_card(run_id: int,
                  user: AuthContext = Depends(require_permission("diagnosis:read"))) -> dict:
    """事实卡 DTO（07 §3：故障时间/对象标识/根因状态/影响/指标数值/处置记录）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.build_fact_card(current_session(), run_id)

    return _run()


class ReplayBody(BaseModel):
    start: str | None = None
    end: str | None = None


@router.post("/analyses/{run_id}/replays")
def replay_analysis(run_id: int, payload: ReplayBody,
                    user: AuthContext = Depends(require_permission("diagnosis:read"))) -> dict:
    """historical 回放：仅用已存证据重跑 evaluator，返回与原结论差异（02 §6.4）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        new_window = None
        if payload.start and payload.end:
            new_window = {"start": payload.start, "end": payload.end}
        return _svc.replay_historical(current_session(), run_id, new_window)

    return {"data": _run()}
