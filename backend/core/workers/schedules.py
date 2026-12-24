"""beat 周期任务统一登记表（01 §6 强制约定 + 06 §13.10）。

约定：全部周期任务必须登记进本表（与 06 §13.10 逐行对应，CI 比对）；
新增或调整周期任务先改登记表再改代码。schedule_s=0 表示动态周期
（按业务登记值，如 metric_definition.sampling_period_s / 规则评估周期），
不进入静态 beat_schedule。骨架阶段仅 M0 任务注册生效，其余为预登记。

运行约定：全部任务 single_active=TRUE，Redis 锁 `lock:beat:{任务码}`
（TTL = 周期 × 2）兜底；扫描类任务统一在 q.maintenance。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BeatEntry:
    """登记表条目（06 §13.10：任务码/周期/幂等键/并发限制/漏跑补偿/负责人/阶段）。"""

    task_code: str        # 任务码（与 workers/tasks/ 一任务类型一文件对应）
    schedule_s: int       # 周期（秒）；0 = 动态周期，不进静态 beat_schedule
    idempotency_key: str  # 幂等键
    concurrency: str      # 并发限制（单活 / 每表串行 / 每数据源单活 / 分批 N 行）
    catchup: str          # 漏跑补偿策略（none | latest | backlog | 按水位）
    owner: str            # 负责人（A 平台/任务，B 告警/探针，C 诊断/智能体，D 前端）
    stage: str            # 落地里程碑（M0~M4）


# 06 §13.10 登记表（逐行对应；M0 条目在 build_beat_schedule 中生效）
BEAT_REGISTRY: list[BeatEntry] = [
    BeatEntry("job.lease_recover", 60, "扫描条件自幂等（CAS 迁移）", "单活", "backlog", "A", "M0"),
    BeatEntry("job.pending_rescan", 60, "job:{id}:token{n}", "单活", "backlog", "A", "M0"),
    BeatEntry("job.retry_due", 30, "job:{id}:attempt{n}", "单活", "backlog", "A", "M0"),
    BeatEntry("outbox.dispatch_scan", 30, "outbox:{id}:attempt{n}", "单活", "backlog", "A", "M0"),
    BeatEntry("outbox.sent_timeout", 60, "CAS 迁移", "单活", "backlog", "A", "M0"),
    BeatEntry("outbox.reconcile_query", 300, "outbox:{id}:rq{n}", "单活", "backlog", "A", "M1"),
    BeatEntry("partition.maintainer", 86400, "partition:{表}:{分区名}", "每表串行", "latest", "A", "M1"),
    BeatEntry("delivery.rescan", 60, "delivery:{id}:attempt{n}", "单活", "backlog", "B", "M1"),
    BeatEntry("episode.recovery_confirm_scan", 30, "episode:{id}:rev{r}", "单活", "backlog", "B", "M1"),
    BeatEntry("episode.no_recovery_scan", 600, "episode:{id}:rev{r}", "单活", "backlog", "B", "M1"),
    BeatEntry("incident.auto_close_scan", 600, "incident:{id}:rev{r}", "单活", "backlog", "B", "M1"),
    BeatEntry("probe.heartbeat_scan", 60, "probe:{id}:rev{r}", "单活", "backlog", "B", "M1"),
    BeatEntry("probe.offline_scan", 60, "probe:{id}:rev{r}", "单活", "backlog", "B", "M1"),
    BeatEntry("probe.credential_expire_scan", 3600, "probe_cred:{id}", "单活", "backlog", "B", "M1"),
    BeatEntry("alert.receive_log_purge", 86400, "purge:alert_receive_log:{date}", "单活", "latest", "B", "M1"),
    BeatEntry("alert.archive", 86400, "archive:alert_delivery:{month}", "分批 1000 行", "backlog", "B", "M1"),
    BeatEntry("metric.collect", 0, "metric:{ds_id}:{bucket}", "每数据源单活", "none", "B", "M1"),
    BeatEntry("metric.aggregate", 300, "UX(asset_id,metric_def_id,period,bucket)", "单活", "backlog", "B", "M1"),
    BeatEntry("document.index_consistency", 86400, "kc:{date}", "单活", "latest", "C", "M2"),
    BeatEntry("agent_run.lease_recover", 60, "CAS 迁移", "单活", "backlog", "C", "M2"),
    BeatEntry("agent.archive", 86400, "archive:{表}:{run_id}", "分批 500 行", "backlog", "C", "M2"),
    BeatEntry("datasource.error_retry", 600, "ds:{id}:rev{r}", "单活", "backlog", "B", "M3"),
    BeatEntry("graph.build_purge", 86400, "graph_build:{id}", "单活", "latest", "C", "M3"),
    BeatEntry("absence_rule_evaluator", 0, "rule_version:{id}:asset:{id}:absence:{seq}", "同规则同资产单活", "backlog", "C", "M3"),
    BeatEntry("risk.forecast", 3600, "risk:{indicator}:{asset}:{hour}", "单活", "backlog", "C", "M4"),
    BeatEntry("risk.missed_scan", 3600, "risk:{indicator}:{asset}:{hour}", "单活", "backlog", "C", "M4"),
    BeatEntry("agent_artifact.purge", 90 * 86400, "purge:agent_artifact:{date}", "单活", "latest", "C", "M4"),
]

# 任务码 → 登记项（ContextTask 单活锁接入用，M0-TK-08）
BEAT_BY_CODE: dict[str, BeatEntry] = {entry.task_code: entry for entry in BEAT_REGISTRY}


def build_beat_schedule(stage: str = "M0") -> dict:
    """登记表 → celery beat_schedule。

    仅纳入指定阶段（默认 M0）且周期为静态（schedule_s > 0）的任务；
    扫描类任务路由 q.maintenance，其余默认 q.task（01 §6）。
    """
    from backend.core.workers.queues import QUEUE_MAINTENANCE, QUEUE_TASK

    maintenance = {
        "job.lease_recover", "job.pending_rescan", "job.retry_due",
        "outbox.dispatch_scan", "outbox.sent_timeout", "delivery.rescan",
        "partition.maintainer", "probe.heartbeat_scan", "probe.offline_scan",
        "probe.credential_expire_scan", "alert.receive_log_purge",
        "alert.archive", "agent.archive", "document.index_consistency",
        "graph.build_purge", "agent_artifact.purge",
    }
    schedule: dict = {}
    for entry in BEAT_REGISTRY:
        if entry.stage != stage or entry.schedule_s <= 0:
            continue
        queue = QUEUE_MAINTENANCE if entry.task_code in maintenance else QUEUE_TASK
        schedule[entry.task_code] = {
            "task": entry.task_code,
            "schedule": entry.schedule_s,
            "options": {"queue": queue},
        }
    return schedule
