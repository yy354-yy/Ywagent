"""处置执行入口（M1-WO-02 → M4-55）：规则动作落地。

工单下线后，诊断第 7 步不再默认建单，而是按规则 `actions` 逐条执行：

- `notify`         → 写 outbox(purpose=NOTIFY)，由 Webhook 适配器投递；
- `analysis_task`  → 生成/复用一次诊断任务（已在本次诊断内则跳过，避免递归）；
- `attach_evidence`→ 证据已在诊断链路落库，直接返回已固化；
- `create_ticket`  → 历史动作，`OPS_TICKET_DOMAIN_ENABLED=false` 时跳过并留痕。

本模块只做意图适配；跨模块调用只经各自 Service。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from backend.settings import get_settings


class DispositionService:
    """处置域 Service（orchestrator / Router 只经本类）。"""

    def execute_intent(self, session: Any, intent: dict) -> dict:
        """逐条执行规则动作；返回 {status, ...}，域错误不抛（诊断主链路继续）。"""
        kind = str(intent.get("type") or "")
        if kind == "create_ticket":
            if not get_settings().ticket_domain_enabled:
                return {"status": "SKIPPED", "reason": "TICKET_DOMAIN_DISABLED"}
            # 工单代码已随 M4-55 删除；开关为 True 时给出可执行的回滚提示
            return {"status": "SKIPPED", "reason": "TICKET_DOMAIN_REMOVED",
                    "hint": "恢复工单需还原 backend/core/modules/ticket 与 API 路由，"
                            "并 alembic downgrade m4_0019_notify_channel"}
        if kind == "notify":
            return self._execute_notify(session, intent)
        if kind == "analysis_task":
            return self._execute_analysis(session, intent)
        if kind == "attach_evidence":
            # 诊断链路已把证据写入 evidence 表；此处只确认，不重复落库
            return {"status": "SKIPPED", "reason": "EVIDENCE_ALREADY_PERSISTED"}
        return {"status": "SKIPPED", "reason": f"UNSUPPORTED_ACTION:{kind}"}

    # ---- notify ---------------------------------------------------------
    def _execute_notify(self, session: Any, intent: dict) -> dict:
        from backend.core.modules.notification.service import NotificationService

        incident_id = intent.get("incident_id")
        if incident_id is None:
            return {"status": "SKIPPED", "reason": "MISSING_INCIDENT"}
        row = session.execute(
            text(
                "SELECT incident_id, public_id, biz_no, title, status, first_alert_at "
                "FROM public.incident WHERE incident_id = :iid"
            ),
            {"iid": int(incident_id)},
        ).mappings().first()
        if row is None:
            return {"status": "SKIPPED", "reason": "INCIDENT_NOT_FOUND"}
        svc = NotificationService()
        channels = svc.resolve_channels(session, intent.get("channels") or None)
        if not channels:
            return {"status": "SKIPPED", "reason": "NO_ENABLED_CHANNEL"}
        queued = svc.enqueue_incident(
            session,
            incident={**dict(row), "first_alert_at": str(row["first_alert_at"] or "")},
            rule_code=str(intent.get("rule_code") or "unknown"),
            conclusion=intent.get("conclusion"),
            note=intent.get("note"),
            channels=channels,
            evidence_revision=intent.get("evidence_revision"),
            actor=str(intent.get("actor") or "system"),
        )
        return {"status": "ENQUEUED", "channels": queued}

    # ---- analysis_task --------------------------------------------------
    def _execute_analysis(self, session: Any, intent: dict) -> dict:
        if intent.get("run_id"):
            # 本次诊断就是分析任务本身，再提交会递归；复用当前 run 即可
            return {"status": "SKIPPED", "reason": "ALREADY_IN_ANALYSIS",
                    "run_id": intent.get("run_id")}
        incident_id = intent.get("incident_id")
        rule_version_id = intent.get("rule_version_id")
        if incident_id is None or rule_version_id is None:
            return {"status": "SKIPPED", "reason": "MISSING_TARGET"}
        from backend.core.modules.diagnosis.service import DiagnosisService

        result = DiagnosisService().submit_diagnosis(
            session,
            incident_id=int(incident_id),
            rule_version_id=int(rule_version_id),
            window=intent.get("window") or {},
            trigger="RULE",
        )
        return {"status": "SUBMITTED", **{k: result.get(k) for k in
                                          ("run_id", "public_id", "reused", "status")
                                          if k in result}}


def execute_intent(intent: dict, session: Any) -> dict:
    """任务卡签名：execute_intent(intent, session)——同 DispositionService。"""
    return DispositionService().execute_intent(session, intent)
