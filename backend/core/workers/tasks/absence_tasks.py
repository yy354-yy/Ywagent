"""absence_rule_evaluator（M3-06；02 §5.6 / 06 §13.10 周期任务）。

- 扫描启用中的 `trigger.absence` 规则，按规则 scope ∩ ACTIVE 资产确定覆盖集合；
- 按"最后样本时间"数据水位判四态（有样本 / 健康但窗口无样本 / 查询失败 / 迟到补数）；
- 同一 (rule_version, asset, absence_episode_seq) 重复评估不新开期，迟到补数触发
  该期历史重算（幂等键不变）；
- 评估周期 = `max(window_s, ABSENCE_MIN_PERIOD_S)`，按最近一次评估时间节流。

登记（周期/幂等键/并发）见 `core/workers/schedules.py::BEAT_REGISTRY`。
"""

from __future__ import annotations

import logging

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(base=ContextTask, name="absence_rule_evaluator")
def absence_rule_evaluator() -> dict:
    """全量评估到期缺席规则；返回 {evaluated_rules, skipped_assets, triggered, recomputed}。"""
    from backend.core.modules.rule_mgmt.service import RuleService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict:
        return RuleService().evaluate_due_absences()

    result = _run()
    if result["triggered"] or result["recomputed"]:
        logger.info("absence_rule_evaluator rules=%s triggered=%s recomputed=%s",
                    result["evaluated_rules"], result["triggered"], result["recomputed"])
    return result
