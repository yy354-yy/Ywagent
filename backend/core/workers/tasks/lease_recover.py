"""job.lease_recover（beat，06 §13.10）：扫 RUNNING 且 lease_until < now()。

四分支（06 §13.1 租约回收）：
- 已请求取消且未开始外部写 → CANCELED（不得把"已取消"的 job 复活成待执行）；
- 无副作用且有预算 → PENDING（清租约，交 pending_rescan 重投）；
- 已开始外部写（side_effect_started_at 非空）→ UNKNOWN（禁自动重执行，人工对账）；
- 预算耗尽（attempts >= max_attempts）→ FAILED。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from backend.core.engines.task.engine import CANCELED, FAILED, PENDING, UNKNOWN, TaskEngine
from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app


def recover_lost_leases(session: Any) -> list[dict]:
    """扫描并回收失租 job（可单测；beat 任务为薄包装）。"""
    rows = session.execute(
        text(
            """
            SELECT job_id FROM job
            WHERE status = 'RUNNING' AND lease_until IS NOT NULL AND lease_until < now()
            ORDER BY job_id
            """
        )
    ).fetchall()
    engine = TaskEngine(session)
    results: list[dict] = []
    for (job_id,) in rows:
        job = engine._load_job(job_id)
        side_effect = job.get("side_effect_started_at") is not None
        budget_exhausted = job["attempts"] >= job["max_attempts"]
        if side_effect:
            engine.transition(job_id, UNKNOWN)
            results.append({"job_id": job_id, "to": UNKNOWN})
        elif job.get("cancel_requested"):
            # 先判取消：协作退出没跑完就失租了，直接落终态
            engine.transition(job_id, CANCELED)
            results.append({"job_id": job_id, "to": CANCELED})
        elif budget_exhausted:
            engine.transition(
                job_id, FAILED,
                params={"retryable": False, "error_summary": "lease_lost_budget_exhausted"},
            )
            results.append({"job_id": job_id, "to": FAILED})
        else:
            engine.transition(job_id, PENDING)
            results.append({"job_id": job_id, "to": PENDING})
    session.commit()
    return results


@celery_app.task(base=ContextTask, name="job.lease_recover")
def lease_recover() -> list[dict]:
    from backend.shared.persistence import transactional

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence import current_session

        return recover_lost_leases(current_session())

    return _run()
