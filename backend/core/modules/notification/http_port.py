"""NOTIFY outbox 适配器（M4-55）：把事件通知 POST 到管理员配置的 Webhook。

- 复用 EgressGuard（purpose=NOTIFY）：内网目标需在 `OPS_EGRESS_PRIVATE_ALLOW`
  里登记 `"NOTIFY": ["192.168.0.0/16", ...]`，否则按 fail-closed 拒绝。
- 2xx → CONFIRMED；408/425/429/5xx → RETRYABLE（退避重试）；
  其余 4xx → FAILED（配置错误，重试无意义）。
"""

from __future__ import annotations

from typing import Any

from backend.core.engines.task.outbox import DeliveryOutcome, register_port
from backend.shared.security.egress import EgressDenied, guard_from_settings

_NOTIFY_TIMEOUT_S = 10.0
_RETRYABLE_STATUS = {408, 425, 429}


class HttpNotifyPort:
    """Webhook 投递适配器（同步 httpx，outbox dispatcher 内调用）。"""

    def deliver(
        self, purpose: str, destination: str | None, operation_key: str,
        payload: dict | None,
    ) -> DeliveryOutcome:
        if not destination:
            return DeliveryOutcome(status="FAILED", error="missing_destination")
        headers = {"Content-Type": "application/json", "X-Yw-Operation-Key": operation_key}
        try:
            with guard_from_settings().client(purpose="NOTIFY",
                                              timeout_s=_NOTIFY_TIMEOUT_S) as client:
                resp = client.post(destination, json=payload or {}, headers=headers)
        except EgressDenied as exc:
            return DeliveryOutcome(status="FAILED", error=f"egress_denied:{exc.reason}")
        except Exception as exc:  # noqa: BLE001 — 网络异常按可重试处理
            return DeliveryOutcome(status="RETRYABLE", error=f"{type(exc).__name__}: {exc}")

        if 200 <= resp.status_code < 300:
            return DeliveryOutcome(status="CONFIRMED",
                                   external_ref=f"http:{resp.status_code}")
        if resp.status_code in _RETRYABLE_STATUS or resp.status_code >= 500:
            return DeliveryOutcome(status="RETRYABLE",
                                   error=f"http_{resp.status_code}")
        return DeliveryOutcome(status="FAILED", error=f"http_{resp.status_code}")


def register_notify_outbox_port() -> None:
    register_port("NOTIFY", HttpNotifyPort())


def deliver_payload(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """存前试发（管理页"测试渠道"用）：直接投递一次并返回结果，不写 outbox。"""
    outcome = HttpNotifyPort().deliver("NOTIFY", url, "notify-test", payload)
    return {"status": outcome.status, "external_ref": outcome.external_ref,
            "error": outcome.error}


__all__ = ["HttpNotifyPort", "register_notify_outbox_port", "deliver_payload"]
