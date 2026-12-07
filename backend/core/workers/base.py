"""Celery 任务基类（M0-SH-04）：任务执行前恢复 request_id 到 logging contextvars。

约定（README §4.6、01 §8.1）：
- HTTP 侧 request_id 由中间件从 X-Request-ID 写入 contextvars；
- Celery 侧从任务参数（request_id / job_id / outbox_id）或 job 记录恢复；
- 任务结束后 reset contextvar，避免 worker 复用线程/协程时串号。
"""

from __future__ import annotations

import logging
from typing import Any

from celery import Task

from backend.shared.common.logging import request_id_var

logger = logging.getLogger(__name__)


def _restore_from_job_record(job_id: Any) -> str | None:
    """尝试从 job 记录读 request_id；任何失败都静默降级（骨架期 job 表可能无该列）。"""
    if job_id is None:
        return None
    try:
        from sqlalchemy import text

        from backend.shared.persistence import current_session

        session = current_session()
        row = session.execute(
            text("SELECT request_id FROM job WHERE job_id = :jid"),
            {"jid": job_id},
        ).fetchone()
        if row and row[0]:
            return str(row[0])
    except Exception:
        logger.debug("restore request_id from job record failed", exc_info=True)
    return None


# 任务码级单活锁只适用于全部实例共享同一把锁的并发口径；
# 按资源分片（每数据源单活/同规则同资产单活）与分批任务需在任务体内用
# 资源维度锁，不能用任务码级锁，否则不同分片之间会互相跳过（06 §13.10）。
_CODE_LEVEL_LOCKS = frozenset({"单活", "每表串行"})


class ContextTask(Task):  # type: ignore[misc]
    """所有 worker 任务的基类：run 前恢复 request_id，beat 任务自动获取单活锁。

    M0-TK-08：任务名命中 BEAT_REGISTRY 且并发口径为「单活 / 每表串行」时，
    执行体包在 `lock:beat:{任务码}` 内；另一 beat 实例持锁期间本实例跳过
    （返回 skipped 结果，不跑业务扫描）。按资源分片的任务（每数据源单活等）
    不在此处加锁，由任务体按资源键自行加锁。
    """

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        request_id = (
            kwargs.get("request_id")
            or kwargs.get("job_id") and _restore_from_job_record(kwargs["job_id"])
            or (args and _restore_from_job_record(args[0]))
            or "-"
        )
        token = request_id_var.set(str(request_id))
        try:
            from backend.core.workers.beat_lock import beat_single_active
            from backend.core.workers.schedules import BEAT_BY_CODE

            entry = BEAT_BY_CODE.get(str(self.name or ""))
            if entry is None or entry.concurrency not in _CODE_LEVEL_LOCKS:
                return super().__call__(*args, **kwargs)
            with beat_single_active(entry.task_code, entry.schedule_s) as acquired:
                if not acquired:
                    return {"skipped": True, "reason": "beat_lock_held",
                            "task": entry.task_code}
                return super().__call__(*args, **kwargs)
        finally:
            request_id_var.reset(token)
