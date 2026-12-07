"""partition.maintainer（BEAT_REGISTRY 已登记，06 §13.5/§13.6 分区运维约定）。

滚动预建未来 2 个周分区 + DROP 超过保留期的到期分区
（metric_sample 30 天 / metric_aggregate 180 天，06 §17）。
缺区处置（越界捕获→补建→重放）在 RelationalMetricStore.write_batch 写入路径。
"""

from __future__ import annotations

import logging

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

PARTITION_TABLES = ("metric_sample", "metric_aggregate")


@celery_app.task(base=ContextTask, name="partition.maintainer")
def partition_maintainer() -> dict:
    """滚动运维全部分区表；返回 {table: {created, dropped}}。"""
    from backend.core.modules.metric.partitioning import rolling_maintain
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        conn = current_session().connection()
        return {t: rolling_maintain(conn, t) for t in PARTITION_TABLES}

    return _run()
