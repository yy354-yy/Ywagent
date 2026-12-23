"""business/task：任务中心 Service（M0-TK-06）——Router 与引擎间的薄门面。

Router 只做参数校验 + 本 Service 调用（AGENTS.md 原则 6）；
状态机/CAS/对账唯一约束裁决全部在 TaskEngine（core/engines/task）。
写操作经 @transactional(REQUIRED) 开启事务边界；引擎内部 commit 兼容
（submit/reconcile 自带提交点），异常由事务边界统一回滚。
"""

from __future__ import annotations

import logging

from backend.core.engines.task.engine import TaskEngine
from backend.core.modules.audit.service import record
from backend.shared.persistence.base import transactional

logger = logging.getLogger(__name__)


class TaskService:
    """任务中心用例编排（薄门面）。"""

    @transactional()
    def list_jobs(self, *, status: str | None = None, job_type: str | None = None,
                  queue: str | None = None, page: int = 1, page_size: int = 20,
                  deleted: bool = False) -> dict:
        return TaskEngine().list_jobs(
            status=status, job_type=job_type, queue=queue,
            page=page, page_size=page_size, deleted=deleted,
        )

    @transactional()
    def get_job(self, job_id: int) -> dict:
        return TaskEngine().get_job(job_id)

    @transactional()
    def retry_job(self, job_id: int, operator: str) -> dict:
        new_id = TaskEngine().retry_job(job_id, operator)
        return {"job_id": new_id}

    @transactional()
    def cancel_job(self, job_id: int, reason: str, operator: str) -> dict:
        engine = TaskEngine()
        result = engine.request_cancel(job_id, reason, operator)
        if result == "CANCELED":
            # 取消已直接落终态（PENDING/RETRYING/租约过期 RUNNING）：同一事务内
            # 收敛关联的 knowledge_pipeline_run / 未完成 document_version，避免
            # run 停留 RUNNING 导致 retry/replan/reprocess 被活动运行永久拒绝。
            try:
                from backend.core.modules.knowledge.service import (
                    converge_canceled_knowledge_job,
                )

                converge_canceled_knowledge_job(
                    engine.session, job_id, reason or "任务被取消")
            except Exception as exc:  # noqa: BLE001 — 非知识任务/旧库无流水线表时不阻断取消
                logger.warning("cancel converge knowledge run failed job=%s: %s",
                               job_id, exc)
        return {"job_id": job_id, "status": result}

    def _record_job_audit(self, engine: TaskEngine, event_code: str,
                          job_id: int, operator: str) -> None:
        """任务删除/恢复留痕（M4-63）：同事务写 audit_log，业务回滚则审计回滚。"""
        job = engine.get_job(job_id)
        record(
            engine.session,
            event_code=event_code,
            subject_type="USER",
            subject_id=operator,
            object_type="job",
            object_id=str(job["job_id"]),
            detail={
                "public_id": job.get("public_id"),
                "type": job.get("type"),
                "status": job.get("status"),
                "business_key": job.get("business_key"),
                "queue": job.get("queue"),
            },
            created_by=operator,
        )

    @transactional()
    def delete_job(self, job_id: int, operator: str) -> dict:
        """删除单条任务记录（仅 PENDING/终态；软删除，可恢复）。"""
        engine = TaskEngine()
        result = engine.delete_job(job_id, operator)
        self._record_job_audit(engine, "job_deleted", job_id, operator)
        return result

    @transactional()
    def restore_job(self, job_id: int, operator: str) -> dict:
        """恢复软删除的任务记录（M4-63）。"""
        engine = TaskEngine()
        result = engine.restore_job(job_id, operator)
        self._record_job_audit(engine, "job_restored", job_id, operator)
        return result

    @transactional()
    def delete_jobs(self, job_ids: list[int], operator: str) -> dict:
        """批量删除任务记录（逐条校验，部分成功语义）。"""
        engine = TaskEngine()
        result = engine.delete_jobs(job_ids, operator)
        for jid in result["deleted"]:
            self._record_job_audit(engine, "job_deleted", jid, operator)
        return result

    @transactional()
    def reconcile_job(self, job_id: int, *, expected_revision: int, conclusion: str,
                      basis: str, external_ref: str | None, operator: str) -> dict:
        final = TaskEngine().reconcile_job(
            job_id, expected_revision, conclusion, basis, external_ref, operator
        )
        return {"job_id": job_id, "status": final, "conclusion": conclusion,
                "reconciled_by": operator}

    @transactional()
    def reconcile_outbox(self, outbox_id: int, *, expected_revision: int, conclusion: str,
                         basis: str, external_ref: str | None, operator: str) -> dict:
        status = TaskEngine().reconcile_outbox(
            outbox_id, expected_revision, conclusion, basis, external_ref, operator
        )
        return {"outbox_id": outbox_id, "status": status, "conclusion": conclusion,
                "reconciled_by": operator}
