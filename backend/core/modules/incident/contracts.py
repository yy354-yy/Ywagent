"""IncidentContract 的 core 实现（M2-AG-01 / 02 §3.3 工具清单）。

agent 只经 shared/contracts 调用；本文件是组合根绑定进 `contract_impl("incident")`
的真实现。职责边界：
- 身份：只接收 run_token，经 AuthorizationService 权威解析 AuthContext（deny-only）；
  契约方法自行校验函数权限（incident:read / diagnosis:read / ticket:read）。
- 数据范围（AC-02 数据维度）：用户存在显式 ASSET resource_grant 时，按事件关联
  发作的 asset_id 裁剪；无显式授权（或通配授权）时不额外裁剪，由函数权限把关。
- 只读：不写业务表、不触发状态机；证据与事实卡复用 DiagnosisService 的既有读面。
- 业务逻辑唯一实现在 core Service；本文件只做鉴权 + 查询编排 + DTO 投影。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text

from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.diagnosis.service import DiagnosisService
from backend.core.modules.incident.service import IncidentService
from backend.core.modules.ticket.service import WorkOrderService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import current_session, transactional


class IncidentContractAdapter:
    """IncidentContract Protocol 的进程内实现（工具 incident.* / evidence.get / ticket.search）。"""

    # ---- 鉴权与数据范围 ---------------------------------------------------
    @staticmethod
    def _ctx(run_token: str, *permission_codes: str) -> Any:
        ctx = AuthorizationService().resolve_auth_context(run_token)
        missing = [c for c in permission_codes if c not in ctx.permission_codes]
        if missing:
            raise ApiError("AUTH-1403", details={"required": missing})
        return ctx

    @staticmethod
    def _asset_scope(session: Any, user_id: int) -> list[int] | None:
        """显式 ASSET 授权集合；无显式授权/通配 → None（不额外裁剪）。"""
        return AuthorizationService.explicit_resource_scope(session, user_id, "ASSET")

    @staticmethod
    def _incident_asset_ids(session: Any, incident_id: Any) -> list[int]:
        ref = str(incident_id or "").strip()
        # 防御：非纯数字/非 INC 编号的引用（如 "{}"）直接视为无资产，不进 SQL
        if not (ref.isdigit() or ref.startswith("INC-")):
            return []
        return list(session.execute(
            text(
                "SELECT DISTINCT ae.asset_id FROM public.incident_alert ia "
                "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
                "WHERE ia.incident_id = :iid AND ae.asset_id IS NOT NULL"
            ),
            {"iid": incident_id},
        ).scalars().all())

    def _incident_asset_keys(self, session: Any, incident_id: Any,
                             asset_ids: list[int] | None = None) -> list[str]:
        """事件资产的图谱键：优先 asset 表 external_key；
        资产未登记时回溯发作上保留的原始 asset_external_key。"""
        ref = str(incident_id or "").strip()
        if not (ref.isdigit() or ref.startswith("INC-")):
            # 防御：非法引用不进 SQL；记录入参 repr 定位上游调用方
            import logging as _log
            _log.getLogger(__name__).warning(
                "_incident_asset_keys got invalid incident_id=%r", incident_id)
            return []
        if asset_ids is None:
            asset_ids = self._incident_asset_ids(session, incident_id)
        keys: list[str] = []
        if asset_ids:
            rows = session.execute(text(
                "SELECT DISTINCT a.external_key FROM public.asset a "
                "WHERE a.asset_id = ANY(:ids)"),
                {"ids": asset_ids},
            ).scalars().all()
            keys = [str(r) for r in rows]
        if not keys:
            rows = session.execute(text(
                "SELECT DISTINCT ae.asset_external_key FROM public.incident_alert ia "
                "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
                "WHERE ia.incident_id = :iid AND ae.asset_external_key IS NOT NULL"),
                {"iid": incident_id},
            ).scalars().all()
            keys = [str(r) for r in rows]
        return keys

    @classmethod
    def _assert_in_scope(cls, session: Any, user_id: int, incident_id: int) -> None:
        scope = cls._asset_scope(session, user_id)
        if scope is None:
            return
        assets = set(cls._incident_asset_ids(session, incident_id))
        if assets and not assets.intersection(scope):
            raise ApiError("AUTH-1403", details={"reason": "asset_scope",
                                                 "incident_id": incident_id})

    @staticmethod
    def _resolve(session: Any, ref: Any) -> int:
        return IncidentService().resolve_incident_ref(session, str(ref))

    # ---- IncidentContract -------------------------------------------------
    def search_incidents(self, q: dict[str, Any], run_token: str) -> dict[str, Any]:
        ctx = self._ctx(run_token, "incident:read")
        if isinstance(q, str):
            # LLM 参数容错：裸字符串按检索文本处理
            q = {"text": q}
        q = q or {}

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            return self._search(session, ctx.user_id, q)

        return _run()

    def _search(self, session: Any, user_id: int, q: dict[str, Any]) -> dict:
        cond = ["1=1"]
        params: dict[str, Any] = {}
        if q.get("status"):
            cond.append("i.status = :status")
            params["status"] = str(q["status"])
        if q.get("text"):
            cond.append("i.title ILIKE :kw")
            params["kw"] = f"%{q['text']}%"
        if q.get("asset_id"):
            cond.append(
                "EXISTS (SELECT 1 FROM public.incident_alert ia "
                "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
                "WHERE ia.incident_id = i.incident_id AND ae.asset_id = :asset_id)"
            )
            params["asset_id"] = int(q["asset_id"])
        window = q.get("window") or {}
        start = q.get("start") or (window.get("from") if isinstance(window, dict) else None)
        end = q.get("end") or (window.get("to") if isinstance(window, dict) else None)
        if start:
            cond.append("i.first_alert_at >= :start")
            params["start"] = _as_dt(start)
        if end:
            cond.append("i.first_alert_at <= :end")
            params["end"] = _as_dt(end)
        scope = self._asset_scope(session, user_id)
        if scope is not None:
            if not scope:
                return {"total": 0, "incidents": []}
            cond.append(
                "EXISTS (SELECT 1 FROM public.incident_alert ia2 "
                "JOIN public.alert_episode ae2 ON ae2.episode_id = ia2.alert_episode_id "
                "WHERE ia2.incident_id = i.incident_id AND ae2.asset_id IN ("
                + ",".join(str(int(a)) for a in scope) + "))"
            )
        where = " AND ".join(cond)
        limit = max(1, min(int(q.get("limit") or 20), 50))
        total = session.execute(
            text(f"SELECT count(*) FROM public.incident i WHERE {where}"), params
        ).scalar_one()
        rows = session.execute(
            text(
                f"SELECT i.incident_id, i.public_id, i.biz_no, i.title, i.status, "
                f"i.review_status, i.environment, i.business, i.first_alert_at "
                f"FROM public.incident i WHERE {where} "
                f"ORDER BY i.first_alert_at DESC NULLS LAST, i.incident_id DESC LIMIT :lim"
            ),
            {**params, "lim": limit},
        ).mappings().all()
        items = []
        for row in rows:
            items.append({
                "incident_id": row["public_id"],
                "biz_no": row["biz_no"],
                "title": row["title"],
                "status": row["status"],
                "review_status": row["review_status"],
                "environment": row["environment"],
                "business": row["business"],
                "first_alert_at": _iso(row["first_alert_at"]),
                "asset_ids": self._incident_asset_ids(session, int(row["incident_id"])),
                "summary": f"{row['biz_no']} {row['status']} {row['title']}"[:200],
            })
        return {"total": int(total or 0), "incidents": items}

    def get_incident(self, incident_id: str, run_token: str) -> dict[str, Any]:
        ctx = self._ctx(run_token, "incident:read")

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            iid = self._resolve(session, incident_id)
            self._assert_in_scope(session, ctx.user_id, iid)
            detail = IncidentService().get_incident(session, iid)
            analyses = session.execute(
                text(
                    "SELECT public_id, version, status, status_verdict, evidence_completeness "
                    "FROM public.analysis_run WHERE incident_id = :iid "
                    "ORDER BY version DESC LIMIT 5"
                ),
                {"iid": iid},
            ).mappings().all()
            detail["analyses"] = [dict(a) for a in analyses]
            detail["tickets"] = WorkOrderService().list_incident_orders(session, iid)
            detail["asset_ids"] = self._incident_asset_ids(session, iid)
            # 供智能体图谱取证：事件资产的 external_key（与图谱节点 external_key 对齐）
            detail["asset_keys"] = self._incident_asset_keys(session, iid, detail["asset_ids"])
            return {"incident": detail}

        return _run()

    def get_evidence(
        self, incident_id: str, analysis_version: int | None, run_token: str,
    ) -> dict[str, Any]:
        ctx = self._ctx(run_token, "diagnosis:read")

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            iid = self._resolve(session, incident_id)
            self._assert_in_scope(session, ctx.user_id, iid)
            cond = "incident_id = :iid"
            params: dict[str, Any] = {"iid": iid}
            if analysis_version is not None:
                cond += " AND version = :ver"
                params["ver"] = int(analysis_version)
            run = session.execute(
                text(
                    "SELECT run_id, public_id, version, status, status_verdict, "
                    "evidence_completeness FROM public.analysis_run WHERE "
                    + cond + " ORDER BY version DESC LIMIT 1"
                ),
                params,
            ).mappings().first()
            if run is None:
                raise ApiError("COMMON-0404", details={
                    "resource": "analysis_run", "incident_id": incident_id,
                    "version": analysis_version,
                })
            svc = DiagnosisService()
            return {
                "incident_id": incident_id,
                "analysis_version": int(run["version"]),
                "analysis_public_id": run["public_id"],
                "status": run["status"],
                "conclusion": run["status_verdict"],
                "evidence_completeness": run["evidence_completeness"],
                "evidence": svc.list_evidence(session, int(run["run_id"])),
                "fact_card": svc.build_fact_card(session, int(run["run_id"])),
            }

        return _run()

    def search_tickets(self, q: dict[str, Any], run_token: str) -> dict[str, Any]:
        ctx = self._ctx(run_token, "ticket:read")
        if isinstance(q, str):
            # LLM 参数容错：裸字符串按检索文本处理
            q = {"text": q}
        q = q or {}

        @transactional()
        def _run() -> dict:
            session = current_session()
            assert session is not None
            iid = None
            if q.get("incident_id"):
                iid = self._resolve(session, q["incident_id"])
                self._assert_in_scope(session, ctx.user_id, iid)
            data = WorkOrderService().list_orders(
                session, status=q.get("status"), incident_id=iid,
                page=int(q.get("page") or 1),
                page_size=max(1, min(int(q.get("page_size") or 20), 50)),
            )
            return {
                "total": data["total"],
                "tickets": [
                    {**item, "created_at": _iso(item.get("created_at"))}
                    for item in data["items"]
                ],
            }

        return _run()


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _as_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))
