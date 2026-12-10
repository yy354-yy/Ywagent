"""Outbox 外部可靠投递（02 §9.4、04 §2）：enqueue → dispatch → 对账。

- enqueue：业务事务内写 outbox 行（operation_key 唯一幂等，同键重复写是空操作），
  提交后按 purpose 投递唤醒消息（NOTIFY → q.outbound；VECTOR_PURGE → q.document）。
- dispatch：CAS 领取 PENDING→DISPATCHING（写租约）→ 调 purpose 对应 OutboxPort →
  CONFIRMED（同步确认）/ SENT（异步受理）/ PENDING（明确未受理，退避重试）/
  FAILED（预算耗尽或确定性失败）/ NEED_RECONCILIATION（结果不明）。
- 外呼适配器经 OutboxPort 接口注入（NOTIFY = Webhook；VECTOR_PURGE = 向量清理）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import text

from backend.core.engines.task.engine import TaskEngine
from backend.core.engines.task.models import Outbox
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id

OUTBOX_PENDING = "PENDING"
OUTBOX_SENT = "SENT"
OUTBOX_CONFIRMED = "CONFIRMED"
OUTBOX_FAILED = "FAILED"
OUTBOX_NEED_RECONCILIATION = "NEED_RECONCILIATION"
PURPOSE_QUEUES = {
    "NOTIFY": "q.outbound",
    "VECTOR_PURGE": "q.document",
}

DEFAULT_SENT_TIMEOUT_S = 300


class OutboxError(ApiError):
    """outbox 操作错误（OUTBOX-1409 非待核对状态等）。"""


@dataclass
class DeliveryOutcome:
    """单次外呼结果。"""

    status: str                      # CONFIRMED / SENT / RETRYABLE / UNKNOWN
    external_ref: str | None = None
    error: str | None = None


class OutboxPort(Protocol):
    """外呼适配器接口（M1 内置工单接入；外部工单 M4 经 EgressGuard 实现）。"""

    def deliver(self, purpose: str, destination: str | None, operation_key: str,
                payload: dict | None) -> DeliveryOutcome: ...


class BuiltinAckPort:
    """内置目的端适配器：不外呼，直接同步确认（03 ticket 模块 M1 接入）。"""

    def deliver(self, purpose, destination, operation_key, payload):  # noqa: ANN001, ANN201
        return DeliveryOutcome(status="CONFIRMED", external_ref=f"builtin:{operation_key}")


_ports: dict[str, OutboxPort] = {}


def register_port(purpose: str, port: OutboxPort) -> None:
    """登记 purpose → 适配器（组合根/测试装配点）。"""
    _ports[purpose] = port


def get_port(purpose: str) -> OutboxPort:
    port = _ports.get(purpose)
    if port is None:
        # 默认内置确认适配器（M0：未登记 purpose 一律 BUILTIN 语义，M1 替换）
        port = BuiltinAckPort()
        _ports[purpose] = port
    return port


def _wake_dispatch(outbox_id: int, purpose: str) -> None:
    """提交后投递唤醒信号（best-effort，丢失由 outbox.dispatch_scan 兜底）。"""
    try:
        from backend.core.workers.celery_app import celery_app

        celery_app.send_task(
            "outbox.dispatch", args=[outbox_id], queue=PURPOSE_QUEUES.get(purpose, "q.outbound")
        )
    except Exception:  # noqa: BLE001
        pass


class OutboxEngine:
    """outbox 落库-投递-对账（TaskEngine.submit 同模式：事务内写行，提交后投递）。"""

    def __init__(self, session: Any, task_engine: TaskEngine | None = None) -> None:
        self.session = session
        self.task_engine = task_engine

    # ---- 落库 -----------------------------------------------------------

    def enqueue(
        self,
        purpose: str,
        operation_key: str,
        destination: str | None,
        payload: dict | None,
        *,
        max_attempts: int = 8,
        session: Any = None,
    ) -> int | None:
        """事务内写 outbox（operation_key 幂等；同键重复写返回 None 空操作）。

        传入 session → 加入调用方事务并登记 after_commit 唤醒钩子；
        不传 → 自开事务，提交后立即唤醒。
        """
        existing = self.session.execute(
            text("SELECT outbox_id, status FROM outbox WHERE operation_key = :k"),
            {"k": operation_key},
        ).first()
        if existing is not None:
            return None  # 同键第二次写入是空操作（06 §7.4）

        row = Outbox(
            public_id=new_public_id(),
            purpose=purpose,
            operation_key=operation_key,
            destination=destination,
            payload_json=payload,
            status=OUTBOX_PENDING,
            max_attempts=max_attempts,
            next_attempt_at=None,  # NULL 立即可领；重试时才写退避时间
        )
        target = session if session is not None else self.session
        target.add(row)
        target.flush()
        outbox_id = row.outbox_id

        if session is not None:
            hooks = session.info.setdefault("after_commit", [])
            hooks.append(lambda oid=outbox_id: _wake_dispatch(oid, purpose))
            return outbox_id
        target.commit()
        _wake_dispatch(outbox_id, purpose)
        return outbox_id

    # ---- 投递 ------------------------------------------------------------

    def dispatch(self, outbox_id: int, worker_id: str = "outbox-dispatcher",
                 lease_s: int = 60) -> str:
        """单次投递：CAS 领取 → 适配器 → 终态/重试/对账。可重复调用（幂等键兜底）。"""
        claimed = self.session.execute(
            text(
                """
                UPDATE outbox SET
                    status = 'DISPATCHING',
                    lease_owner = :w,
                    lease_until = now() + make_interval(secs => :lease_s),
                    attempts = attempts + 1,
                    revision = revision + 1,
                    updated_at = now()
                WHERE outbox_id = :oid
                  AND status = 'PENDING'
                  AND (next_attempt_at IS NULL OR next_attempt_at <= now())
                """
            ),
            {"w": worker_id, "lease_s": lease_s, "oid": outbox_id},
        )
        self.session.commit()
        if claimed.rowcount == 0:
            return "NOT_CLAIMED"

        row = self.session.execute(
            text("SELECT * FROM outbox WHERE outbox_id = :oid"), {"oid": outbox_id}
        ).mappings().first()
        d = dict(row)
        port = get_port(d["purpose"])
        try:
            outcome = port.deliver(d["purpose"], d["destination"], d["operation_key"], d["payload_json"])
        except Exception as exc:  # noqa: BLE001 — 外呼异常按结果不明处理
            outcome = DeliveryOutcome(status="UNKNOWN", error=f"{type(exc).__name__}: {exc}")

        return self._settle(outbox_id, d, outcome)

    def _settle(self, outbox_id: int, row: dict, outcome: DeliveryOutcome) -> str:
        budget_left = row["attempts"] < row["max_attempts"]
        if outcome.status == "CONFIRMED":
            self.session.execute(
                text(
                    "UPDATE outbox SET status='CONFIRMED', confirmed_at=now(), "
                    "external_ref=:ref, lease_owner=NULL, lease_until=NULL, "
                    "last_error=NULL, revision=revision+1, updated_at=now() "
                    "WHERE outbox_id=:oid AND status='DISPATCHING'"
                ),
                {"ref": outcome.external_ref, "oid": outbox_id},
            )
            self.session.commit()
            return OUTBOX_CONFIRMED
        if outcome.status == "SENT":
            self.session.execute(
                text(
                    "UPDATE outbox SET status='SENT', sent_at=now(), "
                    "sent_timeout_at=now()+make_interval(secs=>:st), external_ref=:ref, "
                    "lease_owner=NULL, lease_until=NULL, revision=revision+1, updated_at=now() "
                    "WHERE outbox_id=:oid AND status='DISPATCHING'"
                ),
                {"st": DEFAULT_SENT_TIMEOUT_S, "ref": outcome.external_ref, "oid": outbox_id},
            )
            self.session.commit()
            return OUTBOX_SENT
        if outcome.status == "FAILED":
            # 确定性失败（4xx/出站拒绝/目标缺失）：重试无意义，直接终态
            self.session.execute(
                text(
                    "UPDATE outbox SET status='FAILED', lease_owner=NULL, lease_until=NULL, "
                    "last_error=:e, revision=revision+1, updated_at=now() "
                    "WHERE outbox_id=:oid AND status='DISPATCHING'"
                ),
                {"e": (outcome.error or "failed")[:500], "oid": outbox_id},
            )
            self.session.commit()
            return OUTBOX_FAILED
        if outcome.status == "RETRYABLE" and budget_left:
            backoff = min(30 * (2 ** max(row["attempts"] - 1, 0)), 1800)
            self.session.execute(
                text(
                    "UPDATE outbox SET status='PENDING', next_attempt_at=now()+make_interval(secs=>:s), "
                    "lease_owner=NULL, lease_until=NULL, last_error=:e, "
                    "revision=revision+1, updated_at=now() "
                    "WHERE outbox_id=:oid AND status='DISPATCHING'"
                ),
                {"s": backoff, "e": outcome.error or "retryable", "oid": outbox_id},
            )
            self.session.commit()
            return OUTBOX_PENDING
        if outcome.status in ("RETRYABLE", "UNKNOWN"):
            if outcome.status == "RETRYABLE" and not budget_left:
                self.session.execute(
                    text(
                        "UPDATE outbox SET status='FAILED', lease_owner=NULL, lease_until=NULL, "
                        "last_error=:e, revision=revision+1, updated_at=now() "
                        "WHERE outbox_id=:oid AND status='DISPATCHING'"
                    ),
                    {"e": outcome.error or "budget_exhausted", "oid": outbox_id},
                )
                self.session.commit()
                return OUTBOX_FAILED
        # 结果不明（超时/异常/失租）→ NEED_RECONCILIATION（只人工终结）
        self.session.execute(
            text(
                "UPDATE outbox SET status='NEED_RECONCILIATION', lease_owner=NULL, "
                "lease_until=NULL, last_error=:e, revision=revision+1, updated_at=now() "
                "WHERE outbox_id=:oid AND status='DISPATCHING'"
            ),
            {"e": outcome.error or "unknown_outcome", "oid": outbox_id},
        )
        self.session.commit()
        return OUTBOX_NEED_RECONCILIATION

    # ---- 对账 ------------------------------------------------------------

    def reconcile(self, outbox_id: int, expected_revision: int, outcome: str,
                  basis: str, external_ref: str | None = None,
                  operator: str = "operator") -> str:
        """人工对账（04 §2）：CONFIRMED / RETRY（回 PENDING 同键重投）/ ABANDONED。"""
        if outcome == "RETRY":
            final_sql = text(
                "UPDATE outbox SET status='PENDING', next_attempt_at=now(), attempts=0, "
                "reconcile_suggestion_json=NULL, revision=revision+1, updated_at=now(), "
                "updated_by=:op WHERE outbox_id=:oid AND revision=:rev "
                "AND status='NEED_RECONCILIATION'"
            )
        elif outcome in ("CONFIRMED", "ABANDONED"):
            final_sql = text(
                "UPDATE outbox SET status=:st, confirmed_at = CASE WHEN :st='CONFIRMED' "
                "THEN now() ELSE confirmed_at END, external_ref=coalesce(:ref, external_ref), "
                "revision=revision+1, updated_at=now(), updated_by=:op "
                "WHERE outbox_id=:oid AND revision=:rev AND status='NEED_RECONCILIATION'"
            )
        else:
            raise OutboxError("OUTBOX-1409", details={"outcome": outcome})
        args = {"op": operator, "oid": outbox_id, "rev": expected_revision,
                "st": outcome, "ref": external_ref}
        if outcome == "RETRY":
            args.pop("st", None)
            args.pop("ref", None)
        result = self.session.execute(final_sql, args)
        self.session.commit()
        if result.rowcount == 0:
            raise OutboxError("OUTBOX-1409", details={"outbox_id": outbox_id})
        return "PENDING" if outcome == "RETRY" else outcome
