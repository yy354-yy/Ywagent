"""Celery 应用实例（01 §6 进程模型：worker/beat 同一镜像不同启动命令）。

broker 取 OPS_REDIS_URL；缺省内存 broker 仅供本地骨架自检，生产必须配置 Redis。
"""

from __future__ import annotations

from celery import Celery

from backend.core.workers.queues import TASK_ROUTES
from backend.core.workers.schedules import build_beat_schedule
from backend.settings import get_settings

settings = get_settings()

celery_app = Celery(
    "yw_agent",
    broker=settings.redis_url or "memory://",
    backend=settings.redis_url or "cache+memory://",
    include=["backend.core.workers.tasks"],
)

celery_app.conf.update(
    task_default_queue="q.task",
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_routes=TASK_ROUTES,
    task_acks_late=True,            # 任务失租/崩溃语义见 02 §9
    worker_prefetch_multiplier=1,
    beat_schedule={
        **build_beat_schedule(),
        "document.index_consistency": build_beat_schedule("M2")["document.index_consistency"],
        "agent_artifact.purge": build_beat_schedule("M4")["agent_artifact.purge"],
    },
    broker_transport_options={"visible_timeout": 3600} if settings.redis_url else {},
)

if __name__ == "__main__":
    celery_app.start()
