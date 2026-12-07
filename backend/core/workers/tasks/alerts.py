"""alert.* 维护任务（M1-AL；BEAT_REGISTRY: delivery.rescan）。

delivery.rescan（q.maintenance，60s，单活）：
- 扫描 `delivery_processing` 中滞留 PENDING（或到期 next_retry_at）的待办；
- 存在滞留即投递一次 `episode.merge`（该任务按 FOR UPDATE SKIP LOCKED 批量领取，
  因此"投一次"等价于"补投这批"），返回滞留条数便于观测。

设计口径：主记录（delivery_processing）权威，队列消息只是唤醒信号；
因此本任务重复投递是安全的（episode.merge 自带领取锁 + 幂等归并）。
"""

from __future__ import annotations

import logging

from sqlalchemy import text

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app
from backend.core.workers.queues import QUEUE_EPISODE

logger = logging.getLogger(__name__)


def _wake_episode_merge() -> None:
    """投递一次 episode.merge（唤醒信号；失败只记日志，由下一轮 rescan 兜底）。"""
    try:
        celery_app.send_task("episode.merge", queue=QUEUE_EPISODE)
    except Exception:  # noqa: BLE001 — 投递失败不能影响接收主流程/扫描
        logger.warning("cannot wake episode.merge", exc_info=True)


@celery_app.task(base=ContextTask, name="delivery.rescan")
def delivery_rescan(stale_s: int = 30) -> int:
    """滞留 PENDING 待办补投；返回本次观测到的滞留条数。"""
    from backend.shared.persistence.base import transactional

    @transactional()
    def _scan() -> int:
        from backend.shared.persistence.base import current_session

        session = current_session()
        assert session is not None
        stale = int(session.execute(text(
            "SELECT count(*) FROM public.delivery_processing "
            "WHERE processing_state = 'PENDING' "
            "AND (next_retry_at IS NULL OR next_retry_at <= now()) "
            "AND created_at < now() - make_interval(secs => :s)"
        ), {"s": max(0, int(stale_s))}).scalar() or 0)
        return stale

    stale = _scan()
    if stale:
        logger.warning("delivery backlog detected pending=%s, waking episode.merge", stale)
        _wake_episode_merge()
    return stale
