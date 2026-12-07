"""business/ticket：内置工单主单状态机 + outbox 投递适配器（M1-WO-03/04）。

- 状态机（04 §9 v1.4）：数据驱动 TRANSITIONS + 守卫量化；CAS expected_revision，
  冲突 COMMON-1409；表外迁移 / 守卫不满足 → WO-1004。
- 操作键（06 §7.4）：CREATE:{incident_biz_no}:{target_code}:{purpose}、
  APPEND:{...}:analysis_v{N}、CLOSE:{...}:rev{R}；同键重复 enqueue/dispatch
  是空操作（outbox UX(operation_key) + work_order_update UX(operation_key)）。
- TicketOutboxPort：purpose=TICKET 适配器；BUILTIN 通道 deliver 即回写主单状态
  （CREATE→PENDING_ASSIGN/PROCESSING、CLOSE→CLOSED）并同步返回 CONFIRMED；
  HTTP 通道转 HttpTicketAdapter（M4-06，经 EgressGuard 外呼并回写外部单号）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import select, text

from backend.core.engines.task.outbox import (
    DeliveryOutcome,
    OutboxEngine,
)
from backend.core.modules.audit.service import AuditRecorder
from backend.core.modules.ticket.models import (
    CHANNEL_BUILTIN,
    CHANNEL_HTTP,
    P_APPEND,
    P_CLOSE,
    P_CREATE,
    ST_CANCELED,
    ST_CLOSED,
    ST_CREATED,
    ST_PENDING_ASSIGN,
    ST_PROCESSING,
    ST_RESOLVED,
    TicketTarget,
    WorkOrder,
    WorkOrderUpdate,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence import next_biz_no
from backend.shared.persistence.base import transactional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 数据驱动状态机（04 §9 迁移表；表外迁移一律 WO-1004）
# ---------------------------------------------------------------------------

# 守卫函数注册表：guard 名 → (session, work_order_id) -> bool
GUARDS: dict[str, Any] = {}

# 迁移表：from → {to: 守卫名}
TRANSITIONS: dict[str, dict[str, str]] = {
    ST_CREATED: {
        ST_PENDING_ASSIGN: "G_REGISTERED",        # 登记完成（dispatch 确认回写）
        ST_PROCESSING: "G_AUTO_DISPATCH",         # 自动派单策略直达
        ST_CANCELED: "G_CANCELABLE",
    },
    ST_PENDING_ASSIGN: {
        ST_PROCESSING: "G_ALWAYS",
        ST_CANCELED: "G_CANCELABLE",
    },
    ST_PROCESSING: {
        ST_RESOLVED: "G_NO_PENDING_RECONCILIATION",
        ST_CANCELED: "G_CANCELABLE",
    },
    ST_RESOLVED: {
        ST_CLOSED: "G_NO_PENDING_RECONCILIATION",
        ST_CANCELED: "G_CANCELABLE",
    },
    ST_CLOSED: {
        ST_PROCESSING: "G_REOPEN",                # 复开（新发作关联，04 §9）
    },
    ST_CANCELED: {},                              # 终态
}


def _guard(fn: Any) -> Any:
    GUARDS[fn.__name__] = fn
    return fn


@_guard
def G_ALWAYS(session: Any, work_order_id: int) -> bool:
    return True


@_guard
def G_REGISTERED(session: Any, work_order_id: int) -> bool:
    """登记完成：主单与 CREATE 流水均已落库（BUILTIN 由 dispatch 确认触发）。"""
    row = session.execute(
        text("SELECT 1 FROM public.work_order_update "
             "WHERE work_order_id = :oid AND operation = 'CREATE' LIMIT 1"),
        {"oid": work_order_id},
    ).first()
    return row is not None


@_guard
def G_AUTO_DISPATCH(session: Any, work_order_id: int) -> bool:
    """自动派单策略直达：ticket_target.params_json.auto_dispatch 为真。"""
    row = session.execute(
        text(
            "SELECT t.params_json FROM public.work_order w "
            "JOIN public.ticket_target t ON t.target_id = w.ticket_target_id "
            "WHERE w.work_order_id = :oid"
        ),
        {"oid": work_order_id},
    ).first()
    return bool(row and (row[0] or {}).get("auto_dispatch"))


@_guard
def G_NO_PENDING_RECONCILIATION(session: Any, work_order_id: int) -> bool:
    """对账守卫：本单存在 NEED_RECONCILIATION 的 outbox 时禁止推进（04 §9）。"""
    row = session.execute(
        text("SELECT 1 FROM outbox WHERE operation_key LIKE :prefix "
             "AND status = 'NEED_RECONCILIATION' LIMIT 1"),
        {"prefix": _key_prefix(session, work_order_id) + "%"},
    ).first()
    return row is None


@_guard
def G_CANCELABLE(session: Any, work_order_id: int) -> bool:
    """任意→CANCELED 守卫：无外部受理（external_no 为空且非外呼中）。"""
    row = session.execute(
        text("SELECT external_no FROM public.work_order WHERE work_order_id = :oid"),
        {"oid": work_order_id},
    ).first()
    return row is not None and not row[0]


@_guard
def G_REOPEN(session: Any, work_order_id: int) -> bool:
    """CLOSED → PROCESSING 复开：事件回到活跃（04 §9：新发作关联）。"""
    row = session.execute(
        text("SELECT i.status FROM public.work_order w "
             "JOIN public.incident i ON i.incident_id = w.incident_id "
             "WHERE w.work_order_id = :oid"),
        {"oid": work_order_id},
    ).first()
    return bool(row and row[0] in ("ACTIVE", "RECOVERING"))


def resolve_ticket_target(session: Any, intent: dict) -> dict | None:
    """policy → ticket_target 映射（policy 即 target_code；缺省 BUILTIN）。

    raw SQL 读 dict，避免跨模块 ORM import；未启用/不存在 → None（WO-1002）；
    HTTP 外部通道 M4 前按未实现拒绝（WO-1005）。
    """
    target_code = (intent or {}).get("policy") or (intent or {}).get("target_code") \
        or "BUILTIN"
    row = session.execute(
        text(
            "SELECT target_id, target_code, name, channel, params_json "
            "FROM public.ticket_target WHERE target_code = :code AND enabled = true"
        ),
        {"code": target_code},
    ).mappings().first()
    if row is None:
        return None
    target = dict(row)
    return target


def _key_prefix(session: Any, work_order_id: int) -> str:
    """本单操作键公共前缀 CREATE:{incident_biz_no}:{target_code}:{purpose}。"""
    row = session.execute(
        text(
            "SELECT i.biz_no, t.target_code, w.purpose FROM public.work_order w "
            "JOIN public.incident i ON i.incident_id = w.incident_id "
            "JOIN public.ticket_target t ON t.target_id = w.ticket_target_id "
            "WHERE w.work_order_id = :oid"
        ),
        {"oid": work_order_id},
    ).first()
    if row is None:
        raise ApiError("WO-1001", details={"work_order_id": work_order_id})
    return f"CREATE:{row[0]}:{row[1]}:{row[2]}"


def _validate_target_params(channel: str, params: dict | None) -> dict:
    """目标参数校验（M4-06）：映射结构、幂等头长度、HTTP endpoint 出站白名单。"""
    from backend.core.modules.ticket.models import CHANNEL_HTTP

    data = dict(params or {})
    for key in ("severity_mapping", "queue_mapping", "duty_group_mapping"):
        if data.get(key) is not None and not isinstance(data[key], dict):
            raise ApiError("COMMON-0422", details={"field": key})
    if len(str(data.get("idempotency_header") or "")) > 64:
        raise ApiError("COMMON-0422", details={"field": "idempotency_header"})
    if channel == CHANNEL_HTTP:
        endpoint = str(data.get("endpoint") or "").strip()
        if not endpoint:
            raise ApiError("COMMON-0422", details={"field": "endpoint"})
        from backend.shared.security.egress import EgressDenied, guard_from_settings

        try:
            guard_from_settings().check_url(endpoint, purpose="ticket")
        except EgressDenied as exc:
            raise ApiError("DS-1002", details={"reason": str(exc)}) from exc
    return data


class WorkOrderService:
    """工单域 Service（Router / disposition / outbox 只经本类）。"""

    # ------------------------------------------------------- 状态机（WO-04）
    def apply_transition(
        self, session: Any, work_order_id: int, to_status: str, *,
        expected_revision: int | None = None, actor: str = "system",
    ) -> WorkOrder:
        """数据驱动状态迁移 + CAS 乐观锁（冲突 COMMON-1409；非法迁移 WO-1004）。"""
        order = session.execute(
            select(WorkOrder).where(WorkOrder.work_order_id == work_order_id).with_for_update()
        ).scalar_one_or_none()
        if order is None:
            raise ApiError("WO-1001", details={"work_order_id": work_order_id})
        from_status = order.status
        if expected_revision is not None and order.revision != expected_revision:
            raise ApiError("COMMON-1409", details={
                "resource": "work_order", "id": work_order_id,
                "expected_revision": expected_revision})
        guard_name = TRANSITIONS.get(from_status, {}).get(to_status)
        if guard_name is None:
            raise ApiError("WO-1004", details={"work_order_id": work_order_id,
                                               "from": from_status, "to": to_status,
                                               "reason": "transition_not_allowed"})
        guard = GUARDS.get(guard_name)
        if guard is None or not guard(session, work_order_id):
            raise ApiError("WO-1004", details={"work_order_id": work_order_id,
                                               "from": from_status, "to": to_status,
                                               "reason": f"guard_failed:{guard_name}"})
        order.status = to_status
        order.updated_at = utcnow()
        order.updated_by = actor
        if to_status == ST_CLOSED:
            order.closed_at = utcnow()
        order.revision = (order.revision or 1) + 1
        AuditRecorder.record(
            session, event_code="work_order_transition",
            object_type="work_order", object_id=str(work_order_id),
            detail={"from": from_status, "to": to_status, "actor": actor},
            created_by=actor,
        )
        # 关闭同步走 outbox CLOSE 键（BUILTIN dispatch 回写终态确认；06 §7.4）
        if to_status == ST_CLOSED:
            self._enqueue_close(session, order, actor=actor)
        session.flush()
        return order

    def _enqueue_close(self, session: Any, order: WorkOrder, *, actor: str) -> None:
        prefix = _key_prefix(session, order.work_order_id)
        key = f"CLOSE:{prefix[len('CREATE:'):]}:rev{order.revision}"
        payload = {"work_order_id": order.work_order_id, "biz_no": order.biz_no,
                   "channel": self._channel(session, order)}
        OutboxEngine(session).enqueue(
            "TICKET", key, order.biz_no, payload, session=session)
        session.add(WorkOrderUpdate(
            work_order_id=order.work_order_id, operation=P_CLOSE,
            operation_key=key, payload_json=payload, created_by=actor))

    @staticmethod
    def _channel(session: Any, order: WorkOrder) -> str:
        row = session.execute(
            text("SELECT channel FROM public.ticket_target WHERE target_id = :tid"),
            {"tid": order.ticket_target_id},
        ).first()
        return (row[0] if row else CHANNEL_BUILTIN)

    # ------------------------------------------------------- 追加证据（WO-03）
    def append_evidence(
        self, session: Any, work_order_id: int, *, analysis_version: int,
        payload: dict | None, actor: str = "system",
    ) -> dict:
        """追加证据：APPEND:{...}:analysis_v{N} 一次；同键重试是空操作。"""
        order = session.execute(
            select(WorkOrder).where(WorkOrder.work_order_id == work_order_id)
        ).scalar_one_or_none()
        if order is None:
            raise ApiError("WO-1001", details={"work_order_id": work_order_id})
        if order.status in (ST_CLOSED, ST_CANCELED):
            raise ApiError("WO-1004", details={"work_order_id": work_order_id,
                                               "status": order.status,
                                               "reason": "append_closed"})
        prefix = _key_prefix(session, work_order_id)
        key = f"APPEND:{prefix[len('CREATE:'):]}:analysis_v{analysis_version}"
        payload = {**(payload or {}), "work_order_id": work_order_id,
                   "channel": self._channel(session, order)}
        enqueued = OutboxEngine(session).enqueue(
            "TICKET", key, order.biz_no, payload, session=session)
        existing = session.execute(
            select(WorkOrderUpdate).where(WorkOrderUpdate.operation_key == key)
        ).scalar_one_or_none()
        if existing is not None:
            return {"appended": False, "operation_key": key,
                    "work_order_id": work_order_id}
        session.add(WorkOrderUpdate(
            work_order_id=work_order_id, operation=P_APPEND, operation_key=key,
            analysis_version=analysis_version, payload_json=payload, created_by=actor))
        session.flush()
        return {"appended": True, "operation_key": key, "outbox_id": enqueued,
                "work_order_id": work_order_id}

    # ------------------------------------------------------- 工单目标（M4-06）
    def list_targets(self, session: Any) -> list[dict]:
        rows = session.execute(
            text("SELECT target_id, target_code, name, channel, params_json, "
                 "enabled, revision, created_at FROM public.ticket_target "
                 "ORDER BY target_id")
        ).mappings().all()
        return [self._target_view(dict(r)) for r in rows]

    def get_target(self, session: Any, target_id: int) -> dict:
        return self._target_view(self._target_or_404(session, target_id))

    def create_target(
        self, session: Any, *, target_code: str, name: str, channel: str,
        params: dict | None = None, operator: str = "api",
    ) -> dict:
        from backend.core.modules.ticket.models import CHANNEL_HTTP

        code = (target_code or "").strip()
        if not code or not (name or "").strip():
            raise ApiError("COMMON-0422", details={"fields": ["target_code", "name"]})
        channel = (channel or CHANNEL_BUILTIN).upper()
        if channel not in (CHANNEL_BUILTIN, CHANNEL_HTTP):
            raise ApiError("COMMON-0422", details={"field": "channel"})
        params = _validate_target_params(channel, params)
        exists = session.execute(
            text("SELECT 1 FROM public.ticket_target WHERE target_code = :c"), {"c": code}
        ).first()
        if exists is not None:
            raise ApiError("COMMON-0409", details={"field": "target_code", "value": code})
        row = session.execute(
            text("INSERT INTO public.ticket_target (target_code, name, channel, "
                 "params_json, enabled, created_by, updated_by) "
                 "VALUES (:c, :n, :ch, CAST(:p AS json), true, :by, :by) "
                 "RETURNING target_id, target_code, name, channel, params_json, "
                 "enabled, revision, created_at"),
            {"c": code, "n": name.strip(), "ch": channel,
             "p": json.dumps(params, ensure_ascii=False), "by": operator},
        ).mappings().one()
        AuditRecorder.record(
            session, event_code="ticket_target_created",
            subject_type="TICKET_TARGET", subject_id=str(row["target_id"]),
            object_type="ticket_target", object_id=str(row["target_id"]),
            detail={"target_code": code, "channel": channel}, created_by=operator,
        )
        return self._target_view(dict(row))

    def update_target(
        self, session: Any, target_id: int, *, expected_revision: int,
        patch: dict, operator: str = "api",
    ) -> dict:
        current = self._target_or_404(session, target_id)
        if int(current["revision"]) != int(expected_revision):
            raise ApiError("COMMON-1409", details={
                "resource": "ticket_target", "id": target_id,
                "expected_revision": expected_revision,
                "current_revision": int(current["revision"])})
        name = patch.get("name", current["name"])
        enabled = patch.get("enabled", current["enabled"])
        params = current["params_json"] or {}
        if "params" in patch and patch["params"] is not None:
            params = {**params, **dict(patch["params"])}
        params = _validate_target_params(current["channel"], params)
        updated = session.execute(
            text("UPDATE public.ticket_target SET name = :n, enabled = :e, "
                 "params_json = CAST(:p AS json), revision = revision + 1, "
                 "updated_at = now(), updated_by = :by "
                 "WHERE target_id = :id AND revision = :rev "
                 "RETURNING target_id, target_code, name, channel, params_json, "
                 "enabled, revision, created_at"),
            {"n": str(name), "e": bool(enabled),
             "p": json.dumps(params, ensure_ascii=False), "by": operator,
             "id": target_id, "rev": int(expected_revision)},
        ).mappings().first()
        if updated is None:
            raise ApiError("COMMON-1409", details={
                "resource": "ticket_target", "id": target_id})
        AuditRecorder.record(
            session, event_code="ticket_target_updated",
            subject_type="TICKET_TARGET", subject_id=str(target_id),
            object_type="ticket_target", object_id=str(target_id),
            detail={"target_code": current["target_code"],
                    "enabled": bool(enabled)}, created_by=operator,
        )
        return self._target_view(dict(updated))

    @staticmethod
    def _target_or_404(session: Any, target_id: int) -> dict:
        row = session.execute(
            text("SELECT target_id, target_code, name, channel, params_json, "
                 "enabled, revision, created_at FROM public.ticket_target "
                 "WHERE target_id = :id"), {"id": target_id},
        ).mappings().first()
        if row is None:
            raise ApiError("WO-1002", details={"target_id": target_id})
        return dict(row)

    @staticmethod
    def _target_view(row: dict) -> dict:
        return {
            "target_id": int(row["target_id"]), "target_code": row["target_code"],
            "name": row["name"], "channel": row["channel"],
            "params": dict(row.get("params_json") or {}),
            "enabled": bool(row["enabled"]), "revision": int(row["revision"]),
            "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        }

    # ------------------------------------------------------- 查询（WO-04）
    def list_orders(self, session: Any, *, status: str | None = None,
                    incident_id: int | None = None,
                    page: int = 1, page_size: int = 20) -> dict:
        cond = ["1=1"]
        params: dict[str, Any] = {}
        if status:
            cond.append("w.status = :status")
            params["status"] = status
        if incident_id is not None:
            cond.append("w.incident_id = :iid")
            params["iid"] = incident_id
        where = " AND ".join(cond)
        total = session.execute(
            text(f"SELECT count(*) FROM public.work_order w WHERE {where}"), params
        ).scalar()
        rows = session.execute(
            text(
                f"SELECT w.work_order_id, w.public_id, w.biz_no, w.incident_id, "
                f"w.ticket_target_id, t.target_code, w.purpose, w.status, w.severity, "
                f"w.title, w.analysis_version, w.revision, w.created_at "
                f"FROM public.work_order w "
                f"JOIN public.ticket_target t ON t.target_id = w.ticket_target_id "
                f"WHERE {where} ORDER BY w.work_order_id DESC LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": page_size, "off": (page - 1) * page_size},
        ).mappings().all()
        return {"total": int(total or 0), "page": page, "page_size": page_size,
                "items": [dict(r) for r in rows]}

    def resolve_order_ref(self, session: Any, ref: str) -> int:
        """数字 ID / public_id / biz_no 均可。"""
        if ref.isdigit():
            return int(ref)
        row = session.execute(
            text("SELECT work_order_id FROM public.work_order "
                 "WHERE public_id = :ref OR biz_no = :ref"), {"ref": ref},
        ).first()
        if row is None:
            raise ApiError("WO-1001", details={"ref": ref})
        return int(row[0])

    def get_order(self, session: Any, work_order_id: int) -> dict:
        order = session.execute(
            select(WorkOrder).where(WorkOrder.work_order_id == work_order_id)
        ).scalar_one_or_none()
        if order is None:
            raise ApiError("WO-1001", details={"work_order_id": work_order_id})
        target = session.execute(
            select(TicketTarget).where(TicketTarget.target_id == order.ticket_target_id)
        ).scalar_one_or_none()
        updates = session.execute(
            select(WorkOrderUpdate)
            .where(WorkOrderUpdate.work_order_id == work_order_id)
            .order_by(WorkOrderUpdate.update_id)
        ).scalars().all()
        return {
            "work_order_id": order.work_order_id, "public_id": order.public_id,
            "biz_no": order.biz_no, "incident_id": order.incident_id,
            "ticket_target_id": order.ticket_target_id,
            "target_code": target.target_code if target else None,
            "channel": target.channel if target else None,
            "purpose": order.purpose, "status": order.status,
            "severity": order.severity, "title": order.title,
            "analysis_run_id": order.analysis_run_id,
            "analysis_version": order.analysis_version,
            "payload": order.payload_json or {},
            "external_no": order.external_no,
            "external_status": order.external_status,
            "revision": order.revision,
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "closed_at": order.closed_at.isoformat() if order.closed_at else None,
            "updates": [{
                "update_id": u.update_id, "operation": u.operation,
                "operation_key": u.operation_key,
                "analysis_version": u.analysis_version,
                "payload": u.payload_json or {},
                "created_at": u.created_at.isoformat() if u.created_at else None,
            } for u in updates],
        }

    def list_incident_orders(self, session: Any, incident_id: int) -> list[dict]:
        """事实卡/复核联动：事件下工单摘要列表。"""
        rows = session.execute(
            text(
                "SELECT w.work_order_id, w.public_id, w.biz_no, w.status, w.purpose, "
                "t.target_code FROM public.work_order w "
                "JOIN public.ticket_target t ON t.target_id = w.ticket_target_id "
                "WHERE w.incident_id = :iid ORDER BY w.work_order_id"
            ),
            {"iid": incident_id},
        ).mappings().all()
        return [dict(r) for r in rows]


    # ------------------------------------------------- 处置意图执行（WO-02）
    def execute_intent(self, session: Any, intent: dict) -> dict:
        """诊断编排后调用（同事务）：create_ticket 意图 → 主单 CREATE / 追加 APPEND。

        - policy → ticket_target 映射（policy 即 target_code；缺省 BUILTIN）；
        - SAVEPOINT 隔离检查主单唯一键 UX(incident_id, ticket_target_id, purpose)：
          首建 → work_order(CREATE) + update(CREATE) + outbox(CREATE 键)；
          撞键 → 回滚 SAVEPOINT，复用既有主单转追加 APPEND（analysis_v{N}）；
        - outbox enqueue 经 OutboxPort 幂等（同键重复写是空操作）。
        """
        if not isinstance(intent, dict) or intent.get("type") != "create_ticket":
            raise ApiError("WO-1005", details={"intent": str(intent)[:200]})
        run_id = intent.get("run_id")
        if run_id is None:
            raise ApiError("WO-1005", details={"reason": "missing_run_id"})

        run = session.execute(
            text("SELECT run_id, incident_id, version FROM public.analysis_run "
                 "WHERE run_id = :rid"), {"rid": run_id},
        ).mappings().first()
        if run is None:
            raise ApiError("WO-1005", details={"reason": "run_not_found", "run_id": run_id})
        incident = session.execute(
            text("SELECT incident_id, biz_no, first_alert_at, recovered_at "
                 "FROM public.incident WHERE incident_id = :iid"),
            {"iid": run["incident_id"]},
        ).mappings().first()
        if incident is None:
            raise ApiError("WO-1005", details={"reason": "incident_not_found",
                                               "incident_id": run["incident_id"]})

        target = resolve_ticket_target(session, intent)
        if target is None:
            raise ApiError("WO-1002", details={"policy": intent.get("policy")})
        params = target["params_json"] or {}
        analysis_version = int(run["version"])
        payload = {
            "asset_id": intent.get("asset_id") or params.get("asset_id"),
            "conclusion_code": intent.get("conclusion_code"),
            "timeline": intent.get("timeline", []),
            "suggested_steps": params.get("suggested_steps", []),
            "review_entry": {
                "incident_id": int(incident["incident_id"]),
                "run_id": int(run["run_id"]),
            },
            "analysis_version": analysis_version,
            "auto_dispatch": bool(params.get("auto_dispatch")),
        }
        create_key = f"CREATE:{incident['biz_no']}:{target['target_code']}:CREATE"

        existing = session.execute(
            select(WorkOrder).where(
                WorkOrder.incident_id == int(incident["incident_id"]),
                WorkOrder.ticket_target_id == target["target_id"],
                WorkOrder.purpose == P_CREATE,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return self._append_main(session, existing, target, payload, analysis_version)

        # SAVEPOINT 隔离并发首建：撞主单唯一键 → 回滚 SAVEPOINT 复用既有主单转追加
        try:
            with session.begin_nested():
                order = WorkOrder(
                    public_id=new_public_id(),
                    biz_no=next_biz_no(session, "TCK"),
                    incident_id=int(incident["incident_id"]),
                    ticket_target_id=target["target_id"],
                    purpose=P_CREATE,
                    status=ST_CREATED,
                    severity=intent.get("severity") or params.get("severity") or "MEDIUM",
                    title=f"{intent.get('conclusion_code') or target['name']} 处置工单",
                    analysis_run_id=int(run["run_id"]),
                    analysis_version=analysis_version,
                    payload_json=payload,
                    first_alert_at=incident["first_alert_at"],
                    recovered_at=incident["recovered_at"],
                    created_by="disposition.execute_intent",
                )
                session.add(order)
                session.flush()
                session.add(WorkOrderUpdate(
                    work_order_id=order.work_order_id, operation=P_CREATE,
                    operation_key=create_key, analysis_version=analysis_version,
                    payload_json=payload, created_by="disposition.execute_intent"))
                outbox_id = OutboxEngine(session).enqueue(
                    "TICKET", create_key, order.biz_no,
                    {**payload, "work_order_id": order.work_order_id},
                    session=session)
                session.flush()
        except Exception as exc:  # noqa: BLE001 — 唯一键冲突转追加（06 §7.4）
            logger.info("disposition: main order conflict → append (%s)",
                        type(exc).__name__)
            existing = session.execute(
                select(WorkOrder).where(
                    WorkOrder.incident_id == int(incident["incident_id"]),
                    WorkOrder.ticket_target_id == target["target_id"],
                    WorkOrder.purpose == P_CREATE,
                ).with_for_update()
            ).scalar_one_or_none()
            if existing is None:
                raise
            return self._append_main(session, existing, target, payload,
                                     analysis_version)

        return {
            "created": True, "work_order_id": order.work_order_id,
            "public_id": order.public_id, "biz_no": order.biz_no,
            "operation_key": create_key, "outbox_id": outbox_id,
            "target_code": target["target_code"], "channel": target["channel"],
        }

    def _append_main(self, session: Any, order: WorkOrder, target: dict,
                     payload: dict, analysis_version: int) -> dict:
        """复用既有主单：APPEND:{...}:analysis_v{N} 同键幂等（第 N 版只追加一次）。"""
        result = self.append_evidence(
            session, order.work_order_id, analysis_version=analysis_version,
            payload=payload, actor="disposition.execute_intent")
        return {
            "created": False, "work_order_id": order.work_order_id,
            "public_id": order.public_id, "biz_no": order.biz_no,
            "appended": result["appended"], "operation_key": result["operation_key"],
            "target_code": target["target_code"], "channel": target["channel"],
        }


# ---------------------------------------------------------------------------
# TicketOutboxPort（WO-03）：purpose=TICKET 适配器
# ---------------------------------------------------------------------------

class TicketOutboxPort:
    """TICKET 投递适配器：BUILTIN 直接确认并回写主单状态；HTTP 转 HttpTicketAdapter。"""

    def __init__(self, http_adapter: Any = None) -> None:
        from backend.core.modules.ticket.http_adapter import HttpTicketAdapter

        self._http_adapter = http_adapter or HttpTicketAdapter()

    def deliver(self, purpose: str, destination: str | None, operation_key: str,
                payload: dict | None) -> DeliveryOutcome:
        body = payload or {}
        channel = body.get("channel", CHANNEL_BUILTIN)
        work_order_id = body.get("work_order_id")
        if channel == CHANNEL_HTTP and work_order_id is not None:
            return self._http_adapter.deliver(operation_key, body)
        if channel != CHANNEL_BUILTIN or work_order_id is None:
            return DeliveryOutcome(status="UNKNOWN",
                                   error="ticket channel or work_order_id missing")
        if operation_key.startswith("CREATE:"):
            return self._confirm_create(int(work_order_id), body)
        if operation_key.startswith("CLOSE:"):
            return self._confirm_close(int(work_order_id))
        # APPEND：内置通道无外呼，确认即可（流水已落库）
        return DeliveryOutcome(status="CONFIRMED", external_ref=f"builtin:{operation_key}")

    def _confirm_create(self, work_order_id: int, body: dict) -> DeliveryOutcome:
        @transactional()
        def _run() -> None:
            from backend.shared.persistence.base import current_session

            svc = WorkOrderService()
            target = (ST_PROCESSING if body.get("auto_dispatch") else ST_PENDING_ASSIGN)
            try:
                svc.apply_transition(current_session(), work_order_id, target,
                                     actor="outbox.ticket")
            except ApiError as exc:  # noqa: PERF203 — 幂等重投：已登记则视为确认
                if exc.code != "WO-1004":
                    raise

        _run()
        return DeliveryOutcome(status="CONFIRMED",
                               external_ref=f"builtin:CREATE:{work_order_id}")

    def _confirm_close(self, work_order_id: int) -> DeliveryOutcome:
        @transactional()
        def _run() -> None:
            from backend.shared.persistence.base import current_session

            session = current_session()
            try:
                WorkOrderService().apply_transition(
                    session, work_order_id, ST_CLOSED, actor="outbox.ticket")
            except ApiError as exc:  # noqa: PERF203 — 已关闭重投幂等
                if exc.code != "WO-1004":
                    raise

        _run()
        return DeliveryOutcome(status="CONFIRMED",
                               external_ref=f"builtin:CLOSE:{work_order_id}")


def register_ticket_outbox_port() -> None:
    """组合根/测试装配点：purpose=TICKET → TicketOutboxPort。"""
    from backend.core.engines.task import outbox as outbox_mod

    outbox_mod.register_port("TICKET", TicketOutboxPort())
