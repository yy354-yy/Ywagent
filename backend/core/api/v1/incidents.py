"""事件域 REST 端点（M1-IN-04；07 §2.0/§2.7）——Router 只做参数校验与 Service 调用。

- GET  /api/v1/incidents                 分页（filter status/business）
- GET  /api/v1/incidents/{id}            详情（发作列表 + 最新状态 + 复核记录）
- GET  /api/v1/incidents/review-cases    已复核案例分页（知识库案例入库下拉）
- POST /api/v1/incidents/{id}/split      人工拆分（M1-IN-05；父子关系 + 审计 +
                                          expected_revision 乐观锁）
- POST /api/v1/incidents/{id}/reviews    复核（expected_revision 乐观锁；
                                         冲突 409 COMMON-1409 提示重新加载；
                                         MERGED 只读 409 INC-1004）
权限码：incident:read / incident:review（shared/security/permissions.py 登记）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.incident.service import IncidentService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/incidents", tags=["incident"])

_svc = IncidentService()


class ReviewIn(BaseModel):
    """复核请求体（07 §2.7）。"""

    actual_root_cause: str = Field(min_length=1)
    cause_code: str | None = None
    basis: str | None = None
    disposal_result: str | None = None
    expected_revision: int = Field(ge=1)
    reviewer: str | None = Field(default=None, max_length=128)


class MergeIn(BaseModel):
    target_incident_id: str = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=1000)
    expected_revision: int = Field(ge=1)


class SplitIn(BaseModel):
    """人工拆分请求体（07 §2.7，M1-IN-05）。"""

    incident_alert_ids: list[int] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=1000)
    expected_revision: int = Field(ge=1)


@router.post("/{incident_ref}/split")
def split_incident(
    incident_ref: str,
    body: SplitIn,
    user: AuthContext = Depends(require_permission("incident:manage")),
) -> dict:
    """人工拆分：选定发作迁入新事件，父子关系可追溯，同事务审计（M1-IN-05）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.split_incident(
            current_session(), incident_ref, body.incident_alert_ids,
            expected_revision=body.expected_revision, reason=body.reason,
            actor=user.username or "api",
        )

    return {"data": _run()}


@router.post("/{incident_ref}/merge")
def merge_incident(
    incident_ref: str,
    body: MergeIn,
    user: AuthContext = Depends(require_permission("incident:manage")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.merge_incidents(
            current_session(), incident_ref, body.target_incident_id,
            expected_revision=body.expected_revision, reason=body.reason, actor=user.username or "api",
        )

    return {"data": _run()}


@router.get("")
def list_incidents(
    status: str | None = Query(default=None, max_length=16),
    business: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("incident:read")),
) -> dict:
    """事件分页列表（07 §2.7：按调用身份与发布范围裁剪，M1 先按权限码放行）。"""
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.list_incidents(
            current_session(), status=status, business=business,
            page=page, page_size=page_size,
        )

    data = _run()
    return {"data": data["items"], "page": data["page"], "page_size": data["page_size"],
            "total": data["total"]}


@router.get("/review-cases")
def list_review_cases(
    keyword: str | None = Query(default=None, max_length=128),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("incident:read")),
) -> dict:
    """已复核案例分页（知识库「案例入库」下拉选择，避免手填 review_id）。"""
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.list_review_cases(
            current_session(), keyword=keyword, page=page, page_size=page_size,
        )

    data = _run()
    return {"data": data["items"], "page": data["page"], "page_size": data["page_size"],
            "total": data["total"]}


@router.get("/{incident_ref}")
def get_incident(
    incident_ref: str,
    user: AuthContext = Depends(require_permission("incident:read")),
) -> dict:
    """事件详情（发作列表 + 最新状态）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        iid = _svc.resolve_incident_ref(session, incident_ref)
        return _svc.get_incident(session, iid)

    return {"data": _run()}


@router.post("/{incident_ref}/reviews")
def submit_review(
    incident_ref: str,
    body: ReviewIn,
    user: AuthContext = Depends(require_permission("incident:review")),
) -> dict:
    """人工复核：CAS 乐观锁 + review_record 同事务 + 审计（04 §4 / 03 §2.4）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        iid = _svc.resolve_incident_ref(session, incident_ref)
        record = _svc.submit_review(
            session, iid,
            reviewer=body.reviewer or (user.username or "operator"),
            actual_root_cause=body.actual_root_cause,
            basis=body.basis,
            disposal_result=body.disposal_result,
            cause_code=body.cause_code,
            expected_revision=body.expected_revision,
            created_by=user.username or "api",
        )
        return {"review_id": record.review_id, "incident_id": record.incident_id}

    return {"data": _run()}
