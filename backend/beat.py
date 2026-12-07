"""单活 beat 入口（目录树约定：beat.py，登记表见 06 §13.10）。

真实启动：python -m celery -A backend.core.workers.celery_app beat（单实例 + 分布式锁兜底）。
"""

from backend.core.workers.celery_app import celery_app  # noqa: F401
from backend.core.workers.schedules import build_beat_schedule  # noqa: F401
