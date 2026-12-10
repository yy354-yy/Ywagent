"""图关系接收入口（M4-55）：上游系统推送设备/数据关联关系。

`POST /api/v1/ingest/graph`，body 与 `POST /topology/import-yaml` 的解析结果同构：

    {"assets": [{"external_key": "...", "name": "...", ...}],
     "relations": [{"from": "...", "to": "...", "type": "DEPENDS_ON"}],
     "publish": true}

鉴权复用告警源的 Bearer 令牌（`alert_source.source_token`），避免给上游系统
开用户账号；构建/校验/发布沿用 TopologyService.import_spec（批次隔离，可回滚）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field

from backend.core.modules.alert.service import AlertService
from backend.core.modules.topology.service import TopologyService

router = APIRouter(prefix="/ingest", tags=["topology-ingest"])


class GraphIn(BaseModel):
    assets: list[dict[str, Any]] = Field(default_factory=list)
    relations: list[dict[str, Any]] = Field(default_factory=list)
    publish: bool = True


def _source(request: Request) -> Any:
    auth = request.headers.get("Authorization") or ""
    token = auth[len("Bearer "):].strip() if auth.startswith("Bearer ") else ""
    return AlertService().authenticate_source(token)


@router.post("/graph")
def ingest_graph(
    body: GraphIn,
    request: Request,
    x_request_id: str | None = Header(default=None, alias="X-Request-Id"),
) -> dict:
    """上游推送图关系 → 构建 → 校验 →（默认）发布激活。"""
    source = _source(request)
    result = TopologyService().import_spec(
        {"assets": body.assets, "relations": body.relations},
        publish=body.publish,
        operator=f"ingest:{source.code}",
    )
    return {"data": result}
