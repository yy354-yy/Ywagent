"""risk 周期任务（M4-05；03 §23 / 06 §13.10 周期任务）。

- `risk.forecast`：扫描启用的风险指标 → 按资产取窗口样本 → 线性外推预计触线
  时间；样本不足/跨度不足/波动过大/无正趋势/拟合过弱/超时限时**不外推**并
  记录原因（降级不阻断其它指标）；
- `risk.missed_scan`：回判 ACTIVE 预测 → HIT（记录提前量）/MISSED（计误报）/
  EXPIRED（不计误报）。

周期、幂等键与并发登记见 `core/workers/schedules.py::BEAT_REGISTRY`；
队列路由见 `core/workers/queues.py::TASK_ROUTES`（q.risk）。
"""

from __future__ import annotations

import logging

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(base=ContextTask, name="risk.forecast")
def risk_forecast() -> dict:
    """全量指标预测；返回 {indicators, created, updated, skipped, results}。"""
    from backend.core.modules.risk.service import RiskService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict:
        return RiskService().run_all(operator="worker:risk.forecast")

    result = _run()
    if result["created"] or result["updated"] or result["skipped"]:
        logger.info("risk.forecast indicators=%s created=%s updated=%s skipped=%s",
                    result["indicators"], result["created"],
                    result["updated"], result["skipped"])
    return result


@celery_app.task(base=ContextTask, name="risk.missed_scan")
def risk_missed_scan() -> dict:
    """回判 ACTIVE 预测；返回 {evaluated, hit, missed, expired}。"""
    from backend.core.modules.risk.service import RiskService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict:
        return RiskService().evaluate_forecasts()

    result = _run()
    if result["hit"] or result["missed"] or result["expired"]:
        logger.info("risk.missed_scan evaluated=%s hit=%s missed=%s expired=%s",
                    result["evaluated"], result["hit"],
                    result["missed"], result["expired"])
    return result
