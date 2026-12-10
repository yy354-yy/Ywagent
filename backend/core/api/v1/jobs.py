"""任务域 REST 端点（03 §17、02 §9、07 §2.0/§2.8，M0-TK-06）。

Router 只做参数校验 + TaskService 调用（AGENTS.md 原则 6）；
权限码 job:read / job:retry / job:cancel / job:reconcile（03 §20 登记）。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from backend.core.modules.task.service import TaskService
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/jobs", tags=["task"])


class ReconcileIn(BaseModel):
    """job 人工对账入参（07 §2.8）：conclusion=CONFIRMED/ABANDONED（RETRY 走 /retry）。"""

    conclusion: Literal["CONFIRMED", "RETRY", "ABANDONED"]
    basis: str = Field(min_length=1, max_length=2000)
    external_ref: str | None = Field(default=None, max_length=128)
    expected_revision: int = Field(ge=1)


class CancelIn(BaseModel):
    reason: str = Field(default="manual_cancel", min_length=1, max_length=256)


class BatchDeleteIn(BaseModel):
    job_ids: list[int] = Field(min_length=1, max_length=200)


@router.get("")
def list_jobs(
    status: str | None = Query(default=None, max_length=16),
    type: str | None = Query(default=None, alias="type", max_length=64),
    queue: str | None = Query(default=None, max_length=32),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    deleted: bool = Query(default=False, description="true=只看已删除（可恢复）"),
    user: AuthContext = Depends(require_permission("job:read")),
) -> dict:
    """任务分页列表（任务中心）：默认排除软删除记录。"""
    data = TaskService().list_jobs(
        status=status, job_type=type, queue=queue, page=page, page_size=page_size,
        deleted=deleted,
    )
    return {"data": data["items"], "page": data["page"], "page_size": data["page_size"],
            "total": data["total"]}


@router.get("/{job_id}")
def get_job(
    job_id: int,
    user: AuthContext = Depends(require_permission("job:read")),
) -> dict:
    """任务详情（含 revision，仅查询口径，07 §2.8）。"""
    return {"data": TaskService().get_job(job_id)}


@router.post("/{job_id}/retry", status_code=202)
def retry_job(
    job_id: int,
    user: AuthContext = Depends(require_permission("job:retry")),
) -> dict:
    """重试：仅终态 FAILED（07 §2.8）；UNKNOWN → 409 JOB-1409 先对账。"""
    return {"data": TaskService().retry_job(job_id, user.username or "operator")}


@router.post("/{job_id}/cancel", status_code=202)
def cancel_job(
    job_id: int,
    body: CancelIn | None = None,
    user: AuthContext = Depends(require_permission("job:cancel")),
) -> dict:
    """取消：PENDING/RETRYING 直接 CANCELED；RUNNING 置 cancel_requested 检查点退出。"""
    reason = body.reason if body is not None else "manual_cancel"
    return {"data": TaskService().cancel_job(job_id, reason, user.username or "operator")}


@router.post("/{job_id}/reconcile")
def reconcile_job(
    job_id: int,
    body: ReconcileIn,
    user: AuthContext = Depends(require_permission("job:reconcile")),
) -> dict:
    """UNKNOWN 人工对账：留痕 reconciliation_record + 驱动 UNKNOWN→SUCCEEDED/FAILED。

    并发对账唯一约束裁决：后到者 409 COMMON-1409（提示重新加载）。
    """
    return {"data": TaskService().reconcile_job(
        job_id,
        expected_revision=body.expected_revision,
        conclusion=body.conclusion,
        basis=body.basis,
        external_ref=body.external_ref,
        operator=user.username or "operator",
    )}


@router.delete("/{job_id}")
def delete_job(
    job_id: int,
    user: AuthContext = Depends(require_permission("job:delete")),
) -> dict:
    """删除单条任务记录：仅 PENDING/终态；软删除（M4-63），可在「已删除」视图恢复。"""
    return {"data": TaskService().delete_job(job_id, user.username or "operator")}


@router.post("/{job_id}/restore")
def restore_job(
    job_id: int,
    user: AuthContext = Depends(require_permission("job:delete")),
) -> dict:
    """恢复已软删除的任务记录（M4-63）。"""
    return {"data": TaskService().restore_job(job_id, user.username or "operator")}


@router.post("/batch-delete")
def batch_delete_jobs(
    body: BatchDeleteIn,
    user: AuthContext = Depends(require_permission("job:delete")),
) -> dict:
    """批量删除任务记录：逐条校验状态，部分成功语义（rejected 带原因）。"""
    return {"data": TaskService().delete_jobs(
        body.job_ids, user.username or "operator")}
