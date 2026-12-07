"""Celery worker 入口（01 §6：celery -A backend.worker worker -Q <队列列表>）。

占位入口文件：真实启动为
    celery -A backend.worker worker -Q q.task,q.task.long
"""

from backend.core.workers.celery_app import celery_app  # noqa: F401
