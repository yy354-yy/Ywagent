"""agent_artifact.purge：到期智能体文件清理（beat 每 90 天，q.maintenance）。

默认保留 90 天（OPS_AGENT_ARTIFACT_RETENTION_DAYS 可调）；先删除 MinIO 对象，
再删除 agent_artifact 记录；对象删除失败时保留记录，下一轮自动重试。
"""

from __future__ import annotations

import logging

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(base=ContextTask, name="agent_artifact.purge")
def agent_artifact_purge(
    retention_days: int | None = None,
    batch_size: int | None = None,
) -> dict:
    from backend.core.modules.agent_artifact.service import AgentArtifactService

    result = AgentArtifactService().purge_expired(
        retention_days=retention_days, batch_size=batch_size)
    if result.get("scanned") or result.get("failed"):
        logger.info(
            "agent_artifact.purge scanned=%s deleted=%s failed=%s retention_days=%s",
            result.get("scanned"), result.get("deleted"), result.get("failed"),
            result.get("retention_days"))
    return result
