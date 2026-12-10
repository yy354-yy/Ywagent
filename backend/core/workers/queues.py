"""队列常量（01 §6 队列规划：Celery queue → 消费 worker 组）。

v1.4：删除 q.notify。通知统一走 outbox(purpose=NOTIFY)。
M4-55：工单下线，q.ticket 改名 q.outbound（outbox dispatcher 的外部 IO 队列）；
VECTOR_PURGE dispatcher 仍在 q.document（02 §9.4）。
"""

from __future__ import annotations

# 队列名（与 01 §6 表逐条对应）
QUEUE_INGEST = "q.ingest"          # ingest.postprocess：高吞吐短任务
QUEUE_EPISODE = "q.episode"        # episode.merge / episode.associate：按 fingerprint 分片
QUEUE_DIAGNOSIS = "q.diagnosis"    # diagnosis.run / diagnosis.recompute：规则 CPU 型
QUEUE_DOCUMENT = "q.document"      # document.parse/chunk/index；VECTOR_PURGE dispatcher
QUEUE_GRAPH = "q.graph"            # graph.build / graph.purge：低并发长任务
QUEUE_METRIC = "q.metric"          # metric.collect / metric.aggregate：按数据源分片
QUEUE_OUTBOUND = "q.outbound"      # outbox dispatcher(NOTIFY)：外部 IO
QUEUE_REPORT = "q.report"          # report.aggregate（M3）：低并发，结果写 Redis
QUEUE_RISK = "q.risk"              # risk.forecast / risk.missed_scan（M4）
QUEUE_MAINTENANCE = "q.maintenance"  # beat 扫描类：*.recover / *_scan / *.purge / *.archive
QUEUE_TASK = "q.task"              # 默认队列：数据源同步、规则回放
QUEUE_TASK_LONG = "q.task.long"    # 探针部署、容器发布（断点任务，checkpoint 必填）

ALL_QUEUES: list[str] = [
    QUEUE_INGEST, QUEUE_EPISODE, QUEUE_DIAGNOSIS, QUEUE_DOCUMENT, QUEUE_GRAPH,
    QUEUE_METRIC, QUEUE_OUTBOUND, QUEUE_REPORT, QUEUE_RISK, QUEUE_MAINTENANCE,
    QUEUE_TASK, QUEUE_TASK_LONG,
]

# 任务路由表：任务名 → 队列（celery_app.py task_routes 使用；M0 先登记 job/outbox 扫描）
TASK_ROUTES: dict[str, dict[str, str]] = {
    "ingest.postprocess": {"queue": QUEUE_INGEST},
    "episode.merge": {"queue": QUEUE_EPISODE},
    "episode.associate": {"queue": QUEUE_EPISODE},
    "episode.recovery_confirm_scan": {"queue": QUEUE_MAINTENANCE},
    "episode.no_recovery_scan": {"queue": QUEUE_MAINTENANCE},
    "diagnosis.run": {"queue": QUEUE_DIAGNOSIS},
    "diagnosis.execute": {"queue": QUEUE_DIAGNOSIS},   # M1-DG-03：worker 任务（claim→编排→终态）
    "diagnosis.recompute": {"queue": QUEUE_DIAGNOSIS},
    "document.parse": {"queue": QUEUE_DOCUMENT},
    "document.chunk": {"queue": QUEUE_DOCUMENT},
    "document.index": {"queue": QUEUE_DOCUMENT},
    "document.process": {"queue": QUEUE_DOCUMENT},          # M2-KN-02：入库管道
    "document.vector_purge": {"queue": QUEUE_DOCUMENT},     # M2-KN-04：VECTOR_PURGE dispatcher
    "graph.build": {"queue": QUEUE_GRAPH},
    "graph.purge": {"queue": QUEUE_GRAPH},
    "metric.collect": {"queue": QUEUE_METRIC},
    "metric.aggregate": {"queue": QUEUE_METRIC},
    "report.aggregate": {"queue": QUEUE_REPORT},
    "risk.forecast": {"queue": QUEUE_RISK},
    "risk.missed_scan": {"queue": QUEUE_RISK},
    "outbox.dispatch": {"queue": QUEUE_OUTBOUND},
    "job.lease_recover": {"queue": QUEUE_MAINTENANCE},
    "job.pending_rescan": {"queue": QUEUE_MAINTENANCE},
    "job.retry_due": {"queue": QUEUE_MAINTENANCE},
    "job.execute": {"queue": QUEUE_TASK},
    "outbox.dispatch_scan": {"queue": QUEUE_MAINTENANCE},
    "outbox.sent_timeout": {"queue": QUEUE_MAINTENANCE},
    "probe.heartbeat_scan": {"queue": QUEUE_MAINTENANCE},
    "probe.offline_scan": {"queue": QUEUE_MAINTENANCE},
    "delivery.rescan": {"queue": QUEUE_MAINTENANCE},
    "partition.maintainer": {"queue": QUEUE_MAINTENANCE},
    "agent.archive": {"queue": QUEUE_MAINTENANCE},
    "alert.archive": {"queue": QUEUE_MAINTENANCE},
    "alert.receive_log_purge": {"queue": QUEUE_MAINTENANCE},
    "document.index_consistency": {"queue": QUEUE_MAINTENANCE},
    "datasource.sync": {"queue": QUEUE_TASK},
    "rule.replay": {"queue": QUEUE_TASK},
    "probe.deploy": {"queue": QUEUE_TASK_LONG},
    "release.container": {"queue": QUEUE_TASK_LONG},
}
