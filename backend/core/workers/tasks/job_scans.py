"""job.pending_rescan / job.retry_due（beat，06 §13.10）：队列消息丢失兜底。

- pending_rescan：PENDING 超 60s 未领（含 submit 后投递失败）→ 重新投递唤醒信号。
- retry_due：RETRYING 且 next_retry_at 到期 → 投递唤醒信号（claim WHERE 过滤到期）。
- 两者补投前先 `sweep_cancel_requested`：把已请求取消的 PENDING/RETRYING 落
  CANCELED，否则失租回收回来的"已取消任务"会被重新执行。
- 唤醒信号按 job.type 投递（submit 的投递口径一致：type 就是 Celery 任务名），
  过去固定发 `job.execute` 而 worker 未注册该任务，导致兜底补投静默失效。

job/outbox 主记录为权威，队列消息只是唤醒信号（02 §9.1）。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _sweep_cancels(session: Any) -> int:
    from backend.core.engines.task.engine import TaskEngine

    done = TaskEngine(session).sweep_cancel_requested()
    if done:
        # 兜底扫描直接落 CANCELED 的 job 同样要收敛其流水线 run/版本，否则
        # 取消标志被失租回收后 run 仍 RUNNING 卡死 retry/replan。
        try:
            from backend.core.modules.knowledge.pipeline import sync_canceled_job_run

            for job_id in done:
                try:
                    sync_canceled_job_run(session, int(job_id), "任务已取消")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("cancel sweep converge run failed job=%s: %s",
                                   job_id, exc)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cancel sweep knowledge converge unavailable: %s", exc)
        logger.info("cancel sweep: %s job(s) → CANCELED", len(done))
    return len(done)


def rescan_pending(session: Any, stale_s: int = 60) -> int:
    """补投超时 PENDING 任务；返回补投条数。"""
    _sweep_cancels(session)
    rows = session.execute(
        text(
            """
            SELECT job_id, queue, type FROM job
            WHERE status = 'PENDING'
              AND deleted_at IS NULL
              AND cancel_requested = false
              AND (lease_until IS NULL OR lease_until < now())
              AND updated_at < now() - make_interval(secs => :stale)
            LIMIT 200
            """
        ),
        {"stale": stale_s},
    ).fetchall()
    _wake(rows)
    return len(rows)


def wake_retry_due(session: Any) -> int:
    """唤醒到期 RETRYING 任务；返回条数。"""
    _sweep_cancels(session)
    rows = session.execute(
        text(
            """
            SELECT job_id, queue, type FROM job
            WHERE status = 'RETRYING'
              AND deleted_at IS NULL
              AND cancel_requested = false
              AND next_retry_at IS NOT NULL AND next_retry_at <= now()
            LIMIT 200
            """
        )
    ).fetchall()
    _wake(rows)
    return len(rows)


def _wake(rows: list) -> None:
    try:

        for row in rows:
            job_id, queue = int(row[0]), row[1]
            task_type = row[2]
            if not task_type:
                logger.warning("skip wake job=%s: empty type", job_id)
                continue
            celery_app.send_task(task_type, args=[job_id], queue=queue or "q.task")
    except Exception:
        logging.getLogger(__name__).debug("wake failed", exc_info=True)


@celery_app.task(base=ContextTask, name="job.pending_rescan")
def pending_rescan() -> int:
    from backend.shared.persistence import current_session, transactional

    @transactional()
    def _run() -> int:
        return rescan_pending(current_session())

    return _run()


@celery_app.task(base=ContextTask, name="job.retry_due")
def retry_due() -> int:
    from backend.shared.persistence import current_session, transactional

    @transactional()
    def _run() -> int:
        return wake_retry_due(current_session())

    return _run()
