"""外部工单 HTTP 适配器（M4-06；03 §5、05 §15、06 §7.1）。

- 投递：CREATE/APPEND/CLOSE 统一 POST 到 ticket_target.params_json.endpoint，
  幂等键放 params_json.idempotency_header（默认 X-Idempotency-Key）；出站统一经
  EgressGuard（purpose="ticket"，私网需在 OPS_EGRESS_PRIVATE_ALLOW 显式放行）。
- 映射：severity/queue/duty_group 由 params_json 的 *_mapping 按工单严重度映射，
  缺省回落到 params_json 的 queue/duty_group 或工单原值。
- 回写：2xx（或 409 且带外部单号）→ 写 work_order.external_no/external_status/
  external_synced_at（原值，不做状态机）；结果不明（超时/传输异常）→ UNKNOWN，
  由 outbox 转 NEED_RECONCILIATION；5xx/429/408 → RETRYABLE 退避重试。
- 凭据：params_json.credential_ref → identity 密文表运行时解密，日志不落明文。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import text

from backend.core.engines.task.outbox import DeliveryOutcome
from backend.shared.common.errors import ApiError
from backend.shared.persistence import transactional
from backend.shared.persistence.base import current_session

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 10.0
DEFAULT_IDEMPOTENCY_HEADER = "X-Idempotency-Key"
EVT_EXTERNAL_SYNC = "ticket_external_sync"

ClientFactory = Callable[[float], Any]


class HttpTicketAdapter:
    """外部工单投递（client_factory 可注入，测试用假响应）。"""

    def __init__(self, client_factory: ClientFactory | None = None) -> None:
        self._client_factory = client_factory or self._default_client

    @staticmethod
    def _default_client(timeout_s: float):  # noqa: ANN201
        from backend.shared.security.egress import guard_from_settings

        return guard_from_settings().client("ticket", timeout_s)

    # ---- 入口 -----------------------------------------------------------
    def deliver(self, operation_key: str, payload: dict | None) -> DeliveryOutcome:
        body = payload or {}
        work_order_id = body.get("work_order_id")
        if work_order_id is None:
            return DeliveryOutcome(status="UNKNOWN",
                                   error="http_ticket_missing_work_order_id")
        operation = operation_key.split(":", 1)[0]
        context = self._load_context(int(work_order_id))
        if context is None:
            return DeliveryOutcome(status="UNKNOWN",
                                   error="http_ticket_work_order_not_found")
        if context["channel"] != "HTTP":
            return DeliveryOutcome(status="UNKNOWN",
                                   error="http_ticket_channel_mismatch")

        params = dict(context["params_json"] or {})
        endpoint = str(params.get("endpoint") or "").strip()
        if not endpoint:
            return DeliveryOutcome(status="UNKNOWN", error="http_ticket_endpoint_missing")
        if operation in ("APPEND", "CLOSE") and not context["external_no"]:
            return DeliveryOutcome(status="UNKNOWN",
                                   error="http_ticket_external_no_missing")

        request_body = self._build_body(operation, operation_key, context, params)
        headers = {"Content-Type": "application/json"}
        headers[str(params.get("idempotency_header") or
                    DEFAULT_IDEMPOTENCY_HEADER)] = operation_key
        try:
            headers.update(self._auth_headers(params))
        except ApiError as exc:
            return DeliveryOutcome(status="RETRYABLE",
                                   error=f"http_ticket_credential: {exc.code}")
        timeout_s = _clamp_timeout(params.get("timeout_s"))

        try:
            client = self._client_factory(timeout_s)
            response = client.post(endpoint, json=request_body, headers=headers)
        except ApiError as exc:
            return DeliveryOutcome(status="RETRYABLE",
                                   error=f"http_ticket_egress_denied: {exc.code}")
        except Exception as exc:  # noqa: BLE001 —— 发送后结果不明 → 对账
            logger.warning("http ticket deliver unknown: %s", type(exc).__name__)
            return DeliveryOutcome(status="UNKNOWN",
                                   error=f"http_ticket_transport: {type(exc).__name__}")

        status_code = int(getattr(response, "status_code", 0) or 0)
        data = _json_body(response)
        external_no = None
        for key in ("external_no", "external_id", "ticket_id", "id", "number"):
            if data.get(key) not in (None, ""):
                external_no = str(data[key])
                break
        external_status = data.get("external_status") or data.get("status")

        if 200 <= status_code < 300 or (status_code == 409 and external_no):
            self._apply_response(int(work_order_id), external_no, external_status, params)
            return DeliveryOutcome(status="CONFIRMED",
                                   external_ref=external_no or operation_key)
        if status_code in (408, 425, 429) or status_code >= 500:
            return DeliveryOutcome(status="RETRYABLE",
                                   error=f"http_ticket_status: {status_code}")
        if status_code == 409:
            return DeliveryOutcome(status="UNKNOWN",
                                   error="http_ticket_conflict_without_external_no")
        return DeliveryOutcome(status="RETRYABLE",
                               error=f"http_ticket_status: {status_code}")

    # ---- 请求构造 -------------------------------------------------------
    @staticmethod
    def _build_body(operation: str, operation_key: str, context: dict,
                    params: dict) -> dict:
        severity = context.get("severity") or "MEDIUM"
        severity_map = dict(params.get("severity_mapping") or {})
        queue_map = dict(params.get("queue_mapping") or {})
        duty_map = dict(params.get("duty_group_mapping") or {})
        return {
            "operation": operation,
            "idempotency_key": operation_key,
            "ticket": {
                "biz_no": context["biz_no"],
                "title": context["title"],
                "status": context["status"],
                "severity": str(severity_map.get(severity, severity)),
                "queue": str(queue_map.get(severity, params.get("queue") or "")),
                "duty_group": str(duty_map.get(severity, params.get("duty_group") or "")),
                "external_no": context["external_no"],
                "analysis_version": context["analysis_version"],
                "detail": context["payload_json"],
                "incident": {
                    "biz_no": context["incident_biz_no"],
                    "title": context["incident_title"],
                    "status": context["incident_status"],
                    "business": context["business"],
                    "environment": context["environment"],
                },
            },
        }

    @staticmethod
    def _auth_headers(params: dict) -> dict[str, str]:
        ref = str(params.get("credential_ref") or "").strip()
        if not ref:
            return {}
        from backend.core.modules.identity.service import IdentityService

        value = IdentityService().inject_credential(ref)
        header = str(params.get("auth_header") or "Authorization")
        scheme = str(params.get("auth_scheme") or "Bearer").strip()
        return {header: f"{scheme} {value}".strip()}

    # ---- 读上下文 / 回写 -------------------------------------------------
    @transactional()
    def _load_context(self, work_order_id: int) -> dict | None:
        session = current_session()
        assert session is not None
        row = session.execute(
            text(
                "SELECT w.work_order_id, w.biz_no, w.title, w.severity, w.status, "
                "w.analysis_version, w.payload_json, w.external_no, "
                "t.channel, t.params_json, "
                "i.biz_no AS incident_biz_no, i.title AS incident_title, "
                "i.status AS incident_status, i.business, i.environment "
                "FROM public.work_order w "
                "JOIN public.ticket_target t ON t.target_id = w.ticket_target_id "
                "JOIN public.incident i ON i.incident_id = w.incident_id "
                "WHERE w.work_order_id = :oid"
            ),
            {"oid": work_order_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def _apply_response(self, work_order_id: int, external_no: str | None,
                        external_status: str | None, params: dict) -> None:
        @transactional()
        def _run() -> None:
            from backend.core.modules.audit.service import record

            session = current_session()
            assert session is not None
            session.execute(
                text(
                    "UPDATE public.work_order SET external_no = coalesce(:no, external_no), "
                    "external_status = coalesce(:st, external_status), "
                    "external_synced_at = now(), revision = revision + 1, "
                    "updated_at = now(), updated_by = 'ticket.http_adapter' "
                    "WHERE work_order_id = :oid"
                ),
                {"no": external_no, "st": external_status, "oid": work_order_id},
            )
            record(
                session, event_code=EVT_EXTERNAL_SYNC, subject_type="WORK_ORDER",
                subject_id=str(work_order_id), object_type="work_order",
                object_id=str(work_order_id),
                detail={"external_no": external_no,
                        "external_status": external_status},
                created_by="ticket.http_adapter",
            )
            resolved_status = params.get("resolved_external_status")
            if (params.get("auto_resolve_on_external") and resolved_status
                    and external_status == resolved_status):
                from backend.core.modules.ticket.models import ST_RESOLVED
                from backend.core.modules.ticket.service import WorkOrderService

                try:
                    WorkOrderService().apply_transition(
                        session, work_order_id, ST_RESOLVED,
                        actor="ticket.http_adapter")
                except ApiError as exc:  # noqa: PERF203 —— 非 PROCESSING 等状态不强制
                    if exc.code != "WO-1004":
                        raise

        _run()


def _json_body(response: Any) -> dict:
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 —— 非 JSON 响应按空体处理
        return {}
    return body if isinstance(body, dict) else {}


def _clamp_timeout(value: Any) -> float:
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_S
    return min(max(timeout, 1.0), 60.0)
