"""metric.collect / metric.aggregate（M1-MT-03；BEAT_REGISTRY/TASK_ROUTES 已登记）。

- metric.collect(datasource_id)：数据源周期采集骨架。HTTP 数据源拉指标样本
  （EgressGuard + 行数上限 500 + 超时 10s）；TABLE 数据源支持两种用途：
  ① params_json.alert_pull —— 只读 SQL 拉告警/报错行，复用 /ingest/alerts
  同一套去重与归并（M1-DS-02 / M4-55）；② 未配置 alert_pull 时跳过。
  降频登记：连续超时/失败 ≥3 次 → 周期×2 上限 5min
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


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in ("1", "true", "yes", "y", "t", "是")


def _map_alert_row(row: dict[str, Any], mapping: dict[str, str]) -> dict[str, Any] | None:
    """按字段映射把一行 SQL 结果转成 ingest/alerts 的 item 形状。"""

    def val(key: str) -> Any:
        col = mapping.get(key)
        return row.get(col) if col else None

    delivery_key = val("delivery_key")
    if delivery_key is None or str(delivery_key).strip() == "":
        import hashlib
        import json as _json

        delivery_key = hashlib.sha1(
            _json.dumps(row, ensure_ascii=False, default=str, sort_keys=True).encode("utf-8")
        ).hexdigest()
    asset_key = val("asset_key")
    message = val("message")
    item: dict[str, Any] = {
        "delivery_key": str(delivery_key)[:256],
        "alert_type": str(val("alert_type")) if val("alert_type") is not None else None,
        "occurred_at": str(val("occurred_at")) if val("occurred_at") is not None else None,
        "environment": str(val("environment")) if val("environment") is not None else None,
        "asset_ref": {"external_key": str(asset_key)} if asset_key is not None else None,
        "is_recovery": _as_bool(val("is_recovery")),
    }
    if message is not None:
        item["labels"] = {"message": str(message)[:2000]}
    return item


def _collect_table_alerts(datasource: Any, session: Any) -> int:
    """TABLE 数据源定时拉取告警（M1-DS-02）：只读 SQL → 字段映射 → 归并入口。

    复用 AlertService.receive_batch：去重、背压、原始报文落库、恢复信号
    与上游 HTTP 推送完全同一套逻辑。
    """
    from backend.core.modules.alert.models import AlertSource
    from backend.core.modules.alert.service import AlertService
    from backend.core.modules.datasource.service import DataSourceService

    cfg = (datasource.params_json or {}).get("alert_pull")
    if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
        return 0
    source_code = str(cfg.get("source_code") or "").strip()
    source = session.execute(
        select(AlertSource).where(AlertSource.code == source_code,
                                  AlertSource.status == "ACTIVE")
    ).scalar_one_or_none()
    if source is None:
        raise ApiError("MT-1002", details={"reason": "alert_source_not_found",
                                           "source_code": source_code})
    result = DataSourceService.run_ingest_sql(
        session, datasource.datasource_id, str(cfg.get("sql") or ""),
        actor="worker:metric.collect",
        max_rows=int(cfg.get("batch_limit") or 200),
    )
    items = [
        item for item in (
            _map_alert_row(row, cfg.get("mapping") or {}) for row in result["rows"]
        ) if item
    ]
    if not items:
        return 0
    out = AlertService().receive_batch(
        source, items,
        request_id=f"metric.collect:{datasource.datasource_id}",
        batch_no=f"pull:{datasource.datasource_id}:{utcnow().strftime('%Y%m%dT%H%M%S')}",
    )
    accepted = int((out or {}).get("accepted") or 0)
    if accepted > 0:
        from backend.core.workers.tasks.alerts import _wake_episode_merge

        _wake_episode_merge()
    return accepted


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
            if ds.type not in ("HTTP", "TABLE"):
                logger.info("metric.collect skip type=%s datasource=%s",
                            ds.type, ds.datasource_id)
                continue
            if ds.type == "TABLE" and not (
                isinstance((ds.params_json or {}).get("alert_pull"), dict)
                and (ds.params_json or {}).get("alert_pull", {}).get("enabled") is True
            ):
                logger.info("metric.collect skip TABLE datasource=%s（未配置 alert_pull）",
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
                    n = (_collect_http(ds, session) if ds.type == "HTTP"
                         else _collect_table_alerts(ds, session))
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
