"""outbox 扫描类 beat 任务（06 §13.10）：dispatch_scan / sent_timeout。

- outbox.dispatch：单条投递（purpose 由 OutboxEngine 内部路由；队列在 TASK_ROUTES/唤醒侧）。
- outbox.dispatch_scan：补投 PENDING 超期与失租 DISPATCHING（失租转 NEED_RECONCILIATION）。
- outbox.sent_timeout：SENT 且 sent_timeout_at 到期 → NEED_RECONCILIATION。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text

from backend.core.engines.task.outbox import OutboxEngine
from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app


def dispatch_scan(session: Any, stale_s: int = 60) -> dict:
    """补投 PENDING 超期 + 失租 DISPATCHING 处置。"""
    stale = session.execute(
        text(
            """
            SELECT outbox_id, purpose FROM outbox
            WHERE status = 'PENDING'
              AND (next_attempt_at IS NULL OR next_attempt_at <= now())
              AND updated_at < now() - make_interval(secs => :stale)
            LIMIT 200
            """
        ),
        {"stale": stale_s},
    ).fetchall()
    lost = session.execute(
        text(
            "SELECT outbox_id FROM outbox WHERE status = 'DISPATCHING' "
            "AND lease_until IS NOT NULL AND lease_until < now() LIMIT 200"
        )
    ).fetchall()
    for (outbox_id,) in lost:
        session.execute(
            text(
                "UPDATE outbox SET status='NEED_RECONCILIATION', lease_owner=NULL, lease_until=NULL, "
                "last_error='dispatch_lease_lost', revision=revision+1, updated_at=now() "
                "WHERE outbox_id=:oid AND status='DISPATCHING'"
            ),
            {"oid": outbox_id},
        )
    session.commit()
    _wake_outbox(stale)
    return {"redelivered": len(stale), "reconciled": len(lost)}


def sent_timeout_scan(session: Any) -> int:
    """SENT 超时 → NEED_RECONCILIATION（04 §2）。"""
    result = session.execute(
        text(
            "UPDATE outbox SET status='NEED_RECONCILIATION', last_error='sent_timeout', "
            "revision=revision+1, updated_at=now() "
            "WHERE status='SENT' AND sent_timeout_at IS NOT NULL AND sent_timeout_at < now()"
        )
    )
    session.commit()
    return result.rowcount


def _wake_outbox(rows: list) -> None:
    try:
        from backend.core.engines.task.outbox import PURPOSE_QUEUES

        for outbox_id, purpose in rows:
            celery_app.send_task(
                "outbox.dispatch", args=[outbox_id],
                queue=PURPOSE_QUEUES.get(purpose, "q.outbound"),
            )
    except Exception:
        logging.getLogger(__name__).debug("wake_outbox failed", exc_info=True)


@celery_app.task(base=ContextTask, name="outbox.dispatch")
def outbox_dispatch(outbox_id: int) -> str:
    from backend.shared.persistence import current_session, transactional

    @transactional()
    def _run() -> str:
        return OutboxEngine(current_session()).dispatch(outbox_id)

    return _run()


@celery_app.task(base=ContextTask, name="outbox.dispatch_scan")
def outbox_dispatch_scan() -> dict:
    from backend.shared.persistence import current_session, transactional

    @transactional()
    def _run() -> dict:
        return dispatch_scan(current_session())

    return _run()


@celery_app.task(base=ContextTask, name="outbox.sent_timeout")
def outbox_sent_timeout() -> int:
    from backend.shared.persistence import current_session, transactional

    @transactional()
    def _run() -> int:
        return sent_timeout_scan(current_session())

    return _run()
