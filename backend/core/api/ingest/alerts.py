"""告警接收入口（M1-AL-02；07 §2.4 POST /api/v1/ingest/alerts）。

Router 只做参数校验与 Service 调用（AGENTS.md 原则 6）；鉴权/背压/去重/
事务留痕全部在 core/modules/alert/service.py。错误码：ALERT-1001/1002/1029
（07 §8，已登记 contracts/schemas/errors.yaml，无新增码）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field

from backend.core.modules.alert.service import AlertService, new_request_id
from backend.shared.common.logging import request_id_var

router = APIRouter(prefix="/ingest", tags=["alert-ingest"])


class AlertItemIn(BaseModel):
    """单条投递（07 §2.4 请求体；raw 报文取整条 item 落 alert_delivery.raw_payload_json）。"""

    # 可选：缺失时由 Service 逐条判 REJECTED（07 §2.4 逐条回执，不整批失败）
    delivery_key: str | None = Field(default=None, max_length=256)
    alert_type: str | None = Field(default=None, max_length=64)
    occurred_at: str | None = Field(default=None, max_length=64)
    source_timezone: str | None = Field(default=None, max_length=64)
    environment: str | None = Field(default=None, max_length=64)
    asset_ref: dict[str, Any] | str | None = None
    is_recovery: bool = False
    late_flag: bool = False
    backfill_flag: bool = False
    labels: dict[str, Any] | None = None
    group_fields: dict[str, Any] | None = None


class IngestAlertsIn(BaseModel):
    """批量接收请求体：items 为准（07 §2.4 deliveries 为兼容别名）。"""

    items: list[AlertItemIn] | None = None
    deliveries: list[AlertItemIn] | None = None  # 07 §2.4 字段名兼容
    batch_no: str | None = Field(default=None, max_length=64)


def _source_auth(request: Request) -> Any:
    """采集身份依赖：Bearer → alert_source 比对（ALERT-1001 401）。"""
    auth = request.headers.get("Authorization") or ""
    token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
    return AlertService().authenticate_source(token)


@router.post("/alerts")
def ingest_alerts(
    body: IngestAlertsIn,
    request: Request,
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
) -> dict:
    """告警批量接收：鉴权 → 背压 → 逐条去重 → 原始记录+待办同事务写入，提交后返回。"""
    items = body.items if body.items is not None else (body.deliveries or [])
    rid = (x_request_id or request_id_var.get() or "").strip() or new_request_id()
    token_var = request_id_var.set(rid)
    try:
        source = _source_auth(request)
        result = AlertService().receive_batch(
            source, [i.model_dump(exclude_none=False) for i in items],
            request_id=rid, batch_no=body.batch_no,
        )
    finally:
        request_id_var.reset(token_var)
    # 提交后唤醒归并（q.episode）：主记录已落 delivery_processing(PENDING)，
    # 队列消息只是唤醒信号；投递失败由 beat delivery.rescan 兜底补投。
    if isinstance(result, dict) and int(result.get("accepted") or 0) > 0:
        from backend.core.workers.tasks.alerts import _wake_episode_merge

        _wake_episode_merge()
    return {"data": result}
