"""MetricContract 的 core 实现（M2-AG-01 / 02 §3.3 工具清单）。

- 只接收 run_token；函数权限 metric:read（工具侧另有 tool:metric:read）。
- 数据范围（AC-02）：存在显式 ASSET 授权时，asset_id 必须在授权集合内。
- 只读：复用 MetricService.query（归一口径、missing_policy、点数上限 MET-1005）。
- 输出 DTO 对齐 07 §2.6：{"data":[{metric_code, series:[{t,v,quality}], unit, aggregation}],
  "truncated": bool, "total": 点数}。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.metric.service import MetricService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional


def _as_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


class MetricContractAdapter:
    """MetricContract Protocol 的进程内实现（工具 metric.query）。"""

    def query_metric(self, req: dict[str, Any], run_token: str) -> dict[str, Any]:
        ctx = AuthorizationService().resolve_auth_context(run_token)
        if "metric:read" not in ctx.permission_codes:
            raise ApiError("AUTH-1403", details={"required": ["metric:read"]})
        req = req or {}
        names = req.get("metrics") or req.get("metric") or req.get("metric_name")
        if isinstance(names, str):
            names = [n.strip() for n in names.split(",") if n.strip()]
        names = [str(n) for n in (names or [])]
        if not names:
            raise ApiError("COMMON-0422", details={"field": "req.metrics"})
        asset_id = int(req.get("asset_id") or 0)
        if asset_id <= 0:
            raise ApiError("COMMON-0422", details={"field": "req.asset_id"})
        window = req.get("window") or {}
        start = req.get("start") or (window.get("from") if isinstance(window, dict) else None)
        end = req.get("end") or (window.get("to") if isinstance(window, dict) else None)
        if not start or not end:
            raise ApiError("COMMON-0422", details={"field": "req.window"})
        max_points = int(req.get("max_points") or 2000)

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            self._assert_asset(session, ctx.user_id, asset_id)
            svc = MetricService()
            data: list[dict] = []
            total = 0
            truncated = False
            for name in names:
                md = svc.resolve_definition(session, name)
                result = svc.query(
                    session, metric_id=int(md.metric_id), asset_id=asset_id,
                    start=_as_dt(start), end=_as_dt(end), max_points=max_points,
                )
                series = [
                    {"t": p["ts"].isoformat() if isinstance(p["ts"], datetime) else str(p["ts"]),
                     "v": p["value"], "quality": p["quality"]}
                    for p in result["points"]
                ]
                total += len(series)
                truncated = truncated or len(series) >= max_points
                data.append({
                    "metric_code": md.name,
                    "display_name": md.display_name,
                    "series": series,
                    "unit": result["unit"],
                    "aggregation": result["aggregation"],
                })
            return {"data": data, "truncated": truncated, "total": total}

        return _run()

    @staticmethod
    def _assert_asset(session: Any, user_id: int, asset_id: int) -> None:
        scope = AuthorizationService.explicit_resource_scope(session, user_id, "ASSET")
        if scope is None:
            return
        if int(asset_id) not in scope:
            raise ApiError("AUTH-1403", details={"reason": "asset_scope", "asset_id": asset_id})
