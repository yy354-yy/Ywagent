"""metric.collect / metric.aggregate（M1-MT-03；BEAT_REGISTRY/TASK_ROUTES 已登记）。

- metric.collect(datasource_id)：数据源周期采集骨架。只实现 HTTP 数据源
  （经 EgressGuard.client 拉取 + 行数上限 500 + 超时 10s）；TABLE 数据源
  TODO M1-DS-02。降频登记：连续超时/失败 ≥3 次 → 周期×2 上限 5min
  （metric_collect_state 口径收进 datasource.sync_cursor_json.throttle，
  成功复位）——被监控库高负载降频（方案 §9 必测 10）。
- metric.aggregate：样本 → 1H 聚合桶（MetricStore.aggregate，幂等覆盖）。

BEAT 登记口径：metric.collect 周期动态（BEAT_REGISTRY schedule_s=0），
由调度侧按 datasource.sync_cursor_json.throttle.period_s 取值；
本任务为可直调骨架（测试直调函数即可），投递仍走 TaskEngine/q.metric。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow

logger = logging.getLogger(__name__)

COLLECT_ROW_LIMIT = 500
COLLECT_TIMEOUT_S = 10.0


def _collect_http(datasource: Any, session: Any) -> int:
    """HTTP 采集：拉 JSON → 行映射 → ingest_samples（幂等）。返回写入行数。"""
    import json

    from backend.core.modules.metric.service import MetricService
    from backend.shared.security.egress import EgressGuard

    params = datasource.params_json or {}
    url = str(params.get("url", ""))
    metric_id = params.get("metric_id")
    if not url or not metric_id:
        raise ApiError("MT-1002", details={"reason": "datasource_params_missing",
                                           "datasource_id": datasource.datasource_id})
    with EgressGuard().client(purpose=datasource.egress_purpose,
                              timeout_s=COLLECT_TIMEOUT_S) as client:
        resp = client.get(url)
    if not (200 <= resp.status_code < 300):
        raise RuntimeError(f"non-2xx: {resp.status_code}")
    payload = json.loads(resp.text)
    data = payload
    row_path = params.get("row_path")
    if row_path:
        for part in str(row_path).split("."):
            data = data.get(part) if isinstance(data, dict) else data
            if data is None:
                break
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        data = data["items"]
    if not isinstance(data, list):
        raise ApiError("MT-1002", details={"reason": "payload_not_row_list"})
    rows = data[:COLLECT_ROW_LIMIT]  # 行数上限
    batch = []
    source_batch = f"metric.collect:{datasource.datasource_id}:{utcnow().strftime('%Y%m%dT%H%M%S')}"
    for r in rows:
        if not isinstance(r, dict):
            continue
        ts = r.get("ts") or r.get("timestamp")
        value = r.get("value")
        asset_id = params.get("asset_id") or r.get("asset_id")
        if ts is None or value is None or asset_id is None:
            continue
        batch.append({
            "metric_id": int(metric_id),
            "asset_id": int(asset_id),
            "ts": _parse_ts(ts),
            "value": float(value),
            "source_batch": source_batch,
            "quality": "THROTTLED" if (datasource.sync_cursor_json or {}).get("throttle") else "OK",
        })
    if not batch:
        return 0
    MetricService().ingest_samples(session, batch)
    return len(batch)


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


@celery_app.task(base=ContextTask, name="metric.collect")
def metric_collect(datasource_id: int | None = None) -> dict:
    """数据源周期采集（HTTP 通道）；返回 {collected, throttled}。"""
    from backend.core.modules.datasource.models import Datasource
    from backend.core.modules.metric.service import MetricService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict:
        from backend.core.workers.beat_lock import beat_single_active
        from backend.shared.persistence.base import current_session

        session = current_session()
        svc = MetricService()
        stmt = select(Datasource).where(Datasource.status == "ACTIVE")
        if datasource_id is not None:
            stmt = stmt.where(Datasource.datasource_id == int(datasource_id))
        collected, throttled, skipped = 0, 0, 0
        for ds in session.execute(stmt).scalars().all():
            if ds.type != "HTTP":
                logger.info("metric.collect skip TABLE datasource=%s（TODO M1-DS-02）",
                            ds.datasource_id)
                continue
            # 每数据源单活（06 §13.10）：按数据源维度加锁，不与其他分片互相跳过。
            lock_period = int(
                ((ds.sync_cursor_json or {}).get("throttle") or {}).get("period_s")
                or MetricService.BASE_PERIOD_S
            )
            with beat_single_active(f"metric.collect:{ds.datasource_id}", lock_period) as acquired:
                if not acquired:
                    skipped += 1
                    continue
                try:
                    n = _collect_http(ds, session)
                    svc.note_collect_success(ds)  # 降频复位
                    collected += n
                except Exception as exc:  # noqa: BLE001 — 失败进降频登记，不中断其余数据源
                    fail_period = svc.note_collect_failure(ds, exc)
                    if fail_period > MetricService.BASE_PERIOD_S:
                        throttled += 1
        return {"collected": collected, "throttled": throttled, "skipped": skipped}

    return _run()


@celery_app.task(base=ContextTask, name="metric.aggregate")
def metric_aggregate(window_minutes: int = 120) -> int:
    """近期样本 → 1H 聚合桶（对有样本的定义 × 资产执行；幂等覆盖）。返回桶数。"""
    from backend.core.modules.metric.service import MetricService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:
        from backend.shared.persistence.base import current_session

        session = current_session()
        now = utcnow()
        start = now - timedelta(minutes=window_minutes)
        pairs = session.execute(text(
            "SELECT DISTINCT metric_id, asset_id FROM public.metric_sample "
            "WHERE ts >= :s"
        ), {"s": start}).all()
        svc = MetricService()
        buckets = 0
        for metric_id, asset_id in pairs:
            try:
                result = svc.aggregate_1h(
                    session, metric_id=int(metric_id), asset_id=int(asset_id),
                    start=start, end=now,
                )
                buckets += int(result.get("buckets", 0))
            except ApiError:
                logger.exception("metric.aggregate failed metric=%s asset=%s",
                                 metric_id, asset_id)
        return buckets

    return _run()
