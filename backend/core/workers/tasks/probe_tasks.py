"""probe.offline_scan（M1-AL-07；04 §10 探针状态机，beat 扫描）。

- ACTIVE：last_heartbeat_at < now − 3×report_period_s → OFFLINE（offline_since）；
- OFFLINE：仍无心跳 → consecutive_missed 累计（迟滞恢复由心跳端点计数）；
- PENDING_REGISTER：一次性凭证过期未消费 → EXPIRED（管理员重签回 PENDING_REGISTER）。

恢复路径不在本任务：OFFLINE→ACTIVE 由心跳端点连续 2 次正常心跳触发（04 §10）。
"""

from __future__ import annotations

import logging

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(base=ContextTask, name="probe.offline_scan")
def probe_offline_scan() -> int:
    """探针离线/过期扫描；返回本轮状态迁移数。"""
    from backend.core.modules.probe.service import ProbeService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:
        return ProbeService().offline_scan()

    changed = _run()
    if changed:
        logger.info("probe.offline_scan transitions=%s", changed)
    return changed
