"""graph.build_purge（M3-03；04 §7 / 05 §17 旧版本清理，beat 每日扫描）。

- 扫描 READY 且非 ACTIVE、超过 retention_days 的批次；
- 引用检查（未结 incident / 资产当前指针）通过后 → PURGING → 清理 Neo4j 批次 → PURGED；
- 清理失败保留 PURGING 并置 orphan_flag，交对账处理。

周期与幂等键登记见 `core/workers/schedules.py::BEAT_REGISTRY`。
"""

from __future__ import annotations

import logging

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30


@celery_app.task(base=ContextTask, name="graph.build_purge")
def graph_build_purge() -> dict:
    """旧版本清理；返回 {purged, skipped, retention_days}。"""
    from backend.core.modules.topology.service import TopologyService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict:
        return TopologyService().purge_expired(retention_days=RETENTION_DAYS)

    result = _run()
    if result["purged"] or result["skipped"]:
        logger.info("graph.build_purge purged=%s skipped=%s",
                    result["purged"], len(result["skipped"]))
    return result
