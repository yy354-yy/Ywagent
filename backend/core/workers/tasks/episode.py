"""episode.merge / episode.recovery_confirm_scan / episode.no_recovery_scan
（M1-AL-03/04；02 §4 P1-5、06 §4.3b、04 §3）。

q.episode 消费：领取 delivery_processing(PENDING)（FOR UPDATE SKIP LOCKED +
locked_by/locked_until），按指纹 UPSERT alert_episode（open_key 可空激活键口径），
处理恢复确认窗（RECOVERY_PENDING/窗内复发/窗外复发开新发作），置 DONE。
主记录权威，队列消息只是唤醒信号；漏投由 beat delivery.rescan 补投。

确认窗推进（beat episode.recovery_confirm_scan，BEAT_REGISTRY 已登记）：
RECOVERY_PENDING 且 recovery_deadline_at < now → RECOVERED(reason=RECOVERY_MSG)。
无恢复超时（beat episode.no_recovery_scan）：OPEN 且 no_recovery_deadline_at < now
→ RECOVERED(reason=TIMEOUT)；M1 简化：到期提示仅告警日志，通知通道留 P2。
两扫描均回调事件域状态重算（04 §4 守卫量化）。
"""

from __future__ import annotations

import logging

from sqlalchemy import select, text

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app
from backend.shared.common.timeutil import utcnow

logger = logging.getLogger(__name__)


@celery_app.task(base=ContextTask, name="episode.merge")
def episode_merge() -> int:
    """领取并归并一批 PENDING 待办；返回处理条数。"""
    from backend.core.modules.alert.service import AlertService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:
        import socket

        worker_id = f"episode.merge@{socket.gethostname()}"
        return AlertService().merge_pending_deliveries(worker_id=worker_id)

    return _run()


def _confirm_episode_states(session, episode_ids: list[int]) -> int:
    """回调事件域状态重算（episode 状态变化 → incident 守卫量化，04 §4）。"""
    from backend.core.modules.incident.service import IncidentService

    svc = IncidentService()
    changed = 0
    for eid in episode_ids:
        iid = session.execute(
            text("SELECT incident_id FROM public.alert_episode WHERE episode_id = :eid"),
            {"eid": eid},
        ).scalar()
        if iid:
            svc.on_episode_status_changed(session, int(iid))
            changed += 1
    return changed


@celery_app.task(base=ContextTask, name="episode.recovery_confirm_scan")
def episode_recovery_confirm_scan() -> int:
    """RECOVERY_PENDING 且 recovery_deadline_at < now → RECOVERED（04 §3 确认窗）。"""
    from backend.core.modules.alert.models import AlertEpisode
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:

        from backend.shared.persistence.base import current_session
        session = current_session()
        assert session is not None
        now = utcnow()
        rows = session.execute(
            select(AlertEpisode)
            .where(
                AlertEpisode.status == "RECOVERY_PENDING",
                AlertEpisode.recovery_deadline_at < now,
            )
            .with_for_update(skip_locked=True)
        ).scalars().all()
        closed: list[int] = []
        for ep in rows:
            ep.status = "RECOVERED"
            ep.recovered_at = now
            ep.recovered_reason = "RECOVERY_MSG"
            ep.open_key = None  # 激活键终态置 NULL（06 §1.1 R1；窗外复发开新发作）
            closed.append(ep.episode_id)
        if not closed:
            return 0
        return _confirm_episode_states(session, closed)

    return _run()


@celery_app.task(base=ContextTask, name="episode.no_recovery_scan")
def episode_no_recovery_scan() -> int:
    """OPEN 且 no_recovery_deadline_at < now → RECOVERED(reason=TIMEOUT)。

    M1 简化：到期提示仅写告警日志（logger.warning），通知通道（outbox NOTIFY）
    留 P2 接入；04 §3 / 03 §1.4。
    """
    from backend.core.modules.alert.models import AlertEpisode
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:
        from backend.shared.persistence.base import current_session
        session = current_session()
        assert session is not None
        now = utcnow()
        rows = session.execute(
            select(AlertEpisode)
            .where(
                AlertEpisode.status == "OPEN",
                AlertEpisode.no_recovery_deadline_at < now,
            )
            .with_for_update(skip_locked=True)
        ).scalars().all()
        closed: list[int] = []
        for ep in rows:
            logger.warning(
                "episode.no_recovery_timeout episode=%s source=%s alert_type=%s "
                "no_recovery_deadline_at=%s（M1 简化：告警日志提示，通知通道留 P2）",
                ep.public_id, ep.source_id, ep.alert_type, ep.no_recovery_deadline_at,
            )
            ep.status = "RECOVERED"
            ep.recovered_at = now
            ep.recovered_reason = "TIMEOUT"
            ep.open_key = None
            closed.append(ep.episode_id)
        if not closed:
            return 0
        return _confirm_episode_states(session, closed)

    return _run()
