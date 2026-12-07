"""工单域 REST 端点（M1-WO-04；07 §2.0 tickets 端点）——Router 只做校验与 Service 调用。

- GET  /api/v1/tickets                 分页（filter status/incident_id）
- GET  /api/v1/tickets/{id}            详情（含 updates 列表）
- POST /api/v1/tickets/{id}/status     状态流转 body {to, expected_revision}
                                       （CAS 冲突 409 COMMON-1409；非法迁移 409 WO-1004）
- POST /api/v1/tickets/{id}/append     追加证据 body {analysis_version, payload}
权限码：ticket:read / ticket:write / ticket:close（shared/security/permissions.py 登记）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.ticket.service import WorkOrderService
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/tickets", tags=["ticket"])

_svc = WorkOrderService()


class StatusIn(BaseModel):
    """状态流转请求体（04 §9 主状态机；CAS expected_revision）。"""

    to: str = Field(min_length=4, max_length=16)
    expected_revision: int = Field(ge=1)


class AppendIn(BaseModel):
    """追加证据请求体（APPEND:{...}:analysis_v{N}，同键幂等）。"""

    analysis_version: int = Field(ge=1)
    payload: dict | None = None


@router.get("")
def list_tickets(
    status: str | None = Query(default=None, max_length=16),
    incident_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("ticket:read")),
) -> dict:
    """工单分页列表。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.list_orders(current_session(), status=status,
                                incident_id=incident_id, page=page, page_size=page_size)

    data = _run()
    return {"data": data["items"], "page": data["page"], "page_size": data["page_size"],
            "total": data["total"]}


@router.get("/{ticket_ref}")
def get_ticket(
    ticket_ref: str,
    user: AuthContext = Depends(require_permission("ticket:read")),
) -> dict:
    """工单详情（含 updates 操作流水）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        oid = _svc.resolve_order_ref(session, ticket_ref)
        return _svc.get_order(session, oid)

    return {"data": _run()}


@router.post("/{ticket_ref}/status")
def change_status(
    ticket_ref: str,
    body: StatusIn,
    user: AuthContext = Depends(require_permission("ticket:write")),
) -> dict:
    """状态流转：数据驱动状态机 + CAS（冲突 409）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        oid = _svc.resolve_order_ref(session, ticket_ref)
        order = _svc.apply_transition(
            session, oid, body.to, expected_revision=body.expected_revision,
            actor=user.username or "api")
        return {"work_order_id": order.work_order_id, "status": order.status,
                "revision": order.revision}

    return {"data": _run()}


@router.post("/{ticket_ref}/append")
def append_evidence(
    ticket_ref: str,
    body: AppendIn,
    user: AuthContext = Depends(require_permission("ticket:write")),
) -> dict:
    """追加证据（APPEND 键同键幂等；CLOSED/CANCELED 单 WO-1004）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        oid = _svc.resolve_order_ref(session, ticket_ref)
        return _svc.append_evidence(
            session, oid, analysis_version=body.analysis_version,
            payload=body.payload, actor=user.username or "api")

    return {"data": _run()}


@router.post("/{ticket_ref}/close")
def close_ticket(
    ticket_ref: str,
    body: StatusIn,
    user: AuthContext = Depends(require_permission("ticket:close")),
) -> dict:
    """关单（RESOLVED → CLOSED；同事务写 CLOSE outbox 键，BUILTIN 回写终态）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        oid = _svc.resolve_order_ref(session, ticket_ref)
        order = _svc.apply_transition(
            session, oid, "CLOSED", expected_revision=body.expected_revision,
            actor=user.username or "api")
        return {"work_order_id": order.work_order_id, "status": order.status,
                "revision": order.revision}

    return {"data": _run()}


# ---- 工单目标（M4-06 外部 HTTP 通道） ---------------------------------------
target_router = APIRouter(prefix="/ticket-targets", tags=["ticket"])


class TargetIn(BaseModel):
    target_code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    channel: str = Field(default="BUILTIN", pattern="^(BUILTIN|HTTP)$")
    params: dict | None = None


class TargetPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None
    params: dict | None = None
    expected_revision: int = Field(ge=1)


@target_router.get("")
def list_ticket_targets(
    _user: AuthContext = Depends(require_permission("ticket:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc.list_targets(current_session())

    return {"data": _run()}


@target_router.post("")
def create_ticket_target(
    body: TargetIn,
    user: AuthContext = Depends(require_permission("ticket:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.create_target(
            current_session(), target_code=body.target_code, name=body.name,
            channel=body.channel, params=body.params,
            operator=user.username or "api")

    return {"data": _run()}


@target_router.get("/{target_id}")
def get_ticket_target(
    target_id: int,
    _user: AuthContext = Depends(require_permission("ticket:read")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc.get_target(current_session(), target_id)

    return {"data": _run()}


@target_router.patch("/{target_id}")
def update_ticket_target(
    target_id: int,
    body: TargetPatchIn,
    user: AuthContext = Depends(require_permission("ticket:manage")),  # noqa: B008
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude={"expected_revision"}, exclude_none=True)
        return _svc.update_target(
            current_session(), target_id,
            expected_revision=body.expected_revision, patch=patch,
            operator=user.username or "api")

    return {"data": _run()}
