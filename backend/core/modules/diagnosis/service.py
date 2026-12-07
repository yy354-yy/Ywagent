"""诊断域 Service（M1-DG-02/05/06；方案 §5.2、07 §3 事实卡 DTO）。

- submit_diagnosis：指纹 → 复用三分支（04 §5）→ 新建经 TaskEngine.submit；
- 查询：run 列表（含复用链）/详情/证据/事实卡（后端直接渲染）；
- replay_historical：historical 模式，仅用已存证据快照重跑 evaluator（02 §6.4）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text

from backend.core.engines.task.engine import TaskEngine
from backend.core.modules.diagnosis.fingerprint import (
    compute_fingerprint,
    evidence_snapshot_hash,
)
from backend.core.modules.diagnosis.models import (
    EXECUTOR_VERSION,
    ST_PARTIAL,
    ST_RUNNING,
    AnalysisRun,
    Evidence,
)
from backend.core.modules.rule_mgmt.service import RuleService
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow


def _parse_window(window: dict) -> dict:
    """校验并规范化时间窗 {start, end, asset_id?}；start < end 否则 DG-1005。"""
    try:
        start = window["start"]
        end = window["end"]
        if isinstance(start, str):
            start = datetime.fromisoformat(start)
        if isinstance(end, str):
            end = datetime.fromisoformat(end)
    except (KeyError, ValueError) as exc:
        raise ApiError("DG-1005", details={"window": str(window)[:200]}) from exc
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    if start >= end:
        raise ApiError("DG-1005", details={"start": start.isoformat(), "end": end.isoformat()})
    out = {"start": start, "end": end}
    if window.get("asset_id") is not None:
        out["asset_id"] = int(window["asset_id"])
    return out


def _window_to_json(window: dict) -> dict:
    return {
        "start": window["start"].isoformat(),
        "end": window["end"].isoformat(),
        **({"asset_id": window["asset_id"]} if "asset_id" in window else {}),
    }


def incident_episode_snapshot(session: Any, incident_id: int) -> dict:
    """提交期证据快照（轻量）：事件关联发作清单（id/status/last_triggered_at）。

    七要素中的 evidence_snapshot_hash 由此计算；worker 侧完整指标点快照另行落
    evidence 表供回放（提交期不取指标，避免大查询驻留事务）。
    """
    rows = session.execute(
        text(
            "SELECT ae.episode_id, ae.status, ae.last_triggered_at "
            "FROM public.incident_alert ia "
            "JOIN public.alert_episode ae ON ae.episode_id = ia.alert_episode_id "
            "WHERE ia.incident_id = :iid ORDER BY ae.episode_id"
        ),
        {"iid": incident_id},
    ).fetchall()
    return {"episodes": [
        {"episode_id": int(r[0]), "status": r[1],
         "last_triggered_at": r[2].isoformat() if r[2] is not None else None}
        for r in rows
    ]}


class DiagnosisService:
    """诊断域 Service（Router / worker 只经本类；无状态，session 按调用传入）。"""

    # ── DG-02：提交诊断（指纹 → 复用三分支）────────────────────────────
    def submit_diagnosis(
        self,
        session: Any,
        *,
        incident_id: int,
        rule_version_id: int,
        window: dict,
        trigger: str = "MANUAL",
    ) -> dict:
        """算指纹 → 命中 RUNNING 返回原 run；命中 SUCCEEDED/可复用 PARTIAL 返回复用；
        仅 FAILED/无记录新建 run（经 TaskEngine.submit 提交 q.diagnosis 任务）。
        """
        win = _parse_window(window)
        incident = session.execute(
            text("SELECT incident_id, public_id, evidence_revision, biz_no "
                 "FROM public.incident WHERE incident_id = :iid"),
            {"iid": incident_id},
        ).mappings().first()
        if incident is None:
            raise ApiError("DG-1002", details={"incident_id": incident_id})
        rv = RuleService().get_version(session, rule_version_id)

        snapshot = incident_episode_snapshot(session, incident_id)
        fp = compute_fingerprint(
            incident_id=incident_id,
            incident_revision=int(incident["evidence_revision"]),  # v1.4 口径
            rule_version_id=rule_version_id,
            rule_set_version=int(rv["version"]),                      # M1 无独立 release
            evidence_snapshot_hash=evidence_snapshot_hash(snapshot),
            metric_window=_window_to_json(win),
            executor_version=EXECUTOR_VERSION,
        )

        # 三分支（06 §5.3 / 04 §5）：按 active_key 精确匹配
        hit = self._find_active_run(session, fp)
        if hit is not None:
            return self._reused_result(hit)

        # 无命中 → 新建（version = max+1；RUNNING；active_key 占用指纹）
        version = int(session.execute(
            text("SELECT coalesce(max(version), 0) FROM public.analysis_run "
                 "WHERE incident_id = :iid"),
            {"iid": incident_id},
        ).scalar() or 0) + 1

        payload = {
            "incident_id": incident_id,
            "rule_version_id": rule_version_id,
            "window": _window_to_json(win),
            "version": version,
            "trigger": trigger,
        }
        job_id = TaskEngine(session).submit(
            "diagnosis.execute",
            business_key=f"diagnosis:{incident['biz_no']}:v{version}",
            payload=payload,
            idempotency_key=f"diagnosis:{fp}:v{version}",
            queue="q.diagnosis",
            session=session,
        )
        run = AnalysisRun(
            public_id=new_public_id(),
            incident_id=incident_id,
            rule_version_id=rule_version_id,
            version=version,
            trigger=trigger,
            status=ST_RUNNING,
            input_fingerprint=fp,
            active_key=fp,
            job_id=job_id,
            metric_window_json=_window_to_json(win),
            executor_version=EXECUTOR_VERSION,
            started_at=utcnow(),
        )
        run.created_by = run.updated_by = "system"
        try:
            # SAVEPOINT 隔离并发提交撞 UX(active_key)（06 §5.3：回滚插入后重查按表返回）
            with session.begin_nested():
                session.add(run)
                session.flush()
        except Exception as exc:
            hit = self._find_active_run(session, fp)
            if hit is None:
                raise ApiError("DG-1006", details={"fingerprint": fp}) from exc
            return self._reused_result(hit)
        return {
            "run_id": run.run_id, "public_id": run.public_id, "version": version,
            "status": run.status, "job_id": job_id,
            "reused": False, "branch": "NEW", "input_fingerprint": fp,
        }

    @staticmethod
    def count_rule_runs(session: Any, rule_version_id: int) -> int:
        """规则版本被诊断分析引用的次数（规则删除守卫用）。"""
        from backend.core.modules.diagnosis.models import AnalysisRun

        return int(session.execute(
            select(func.count()).select_from(AnalysisRun).where(
                AnalysisRun.rule_version_id == int(rule_version_id))
        ).scalar_one() or 0)

    @staticmethod
    def _find_active_run(session: Any, fp: str) -> Any:
        return session.execute(
            select(AnalysisRun).where(AnalysisRun.active_key == fp)
        ).scalar_one_or_none()

    @staticmethod
    def _reused_result(run: Any) -> dict:
        branch = run.status
        if run.status == ST_PARTIAL:
            branch = "PARTIAL_REUSABLE"
        return {
            "run_id": run.run_id, "public_id": run.public_id,
            "version": run.version, "status": run.status, "job_id": run.job_id,
            "reused": True, "branch": branch,
            "reused_of_run_id": run.run_id,   # 复用语义出口（任务卡 DG-02）
            "input_fingerprint": run.input_fingerprint,
        }

    # ── 查询（DG-06 Service 侧）───────────────────────────────────────
    def get_run(self, session: Any, run_id: int) -> dict:
        run = session.get(AnalysisRun, run_id)
        if run is None:
            raise ApiError("DG-1001", details={"run_id": run_id})
        return self._run_dict(run)

    def list_incident_runs(self, session: Any, incident_id: int) -> list[dict]:
        """事件分析列表（含复用链 reused_of / superseded_by）。"""
        if session.execute(
            text("SELECT 1 FROM public.incident WHERE incident_id = :iid"), {"iid": incident_id}
        ).first() is None:
            raise ApiError("DG-1002", details={"incident_id": incident_id})
        rows = session.execute(
            select(AnalysisRun)
            .where(AnalysisRun.incident_id == incident_id)
            .order_by(AnalysisRun.version.desc())
        ).scalars().all()
        return [self._run_dict(r) for r in rows]

    @staticmethod
    def _run_dict(run: Any) -> dict:
        return {
            "run_id": run.run_id, "public_id": run.public_id,
            "incident_id": run.incident_id, "rule_version_id": run.rule_version_id,
            "version": run.version, "trigger": run.trigger,
            "status": run.status, "partial_reusable": run.partial_reusable,
            "unavailable_sources": run.unavailable_sources_json or [],
            "evidence_completeness": run.evidence_completeness,
            "status_verdict": run.status_verdict,
            "input_fingerprint": run.input_fingerprint,
            "active_key": run.active_key,
            "reused_of_run_id": run.reused_of_run_id,
            "superseded_by_run_id": run.superseded_by_run_id,
            "job_id": run.job_id,
            "metric_window": run.metric_window_json,
            "executor_version": run.executor_version,
            "conditions": run.conditions_json or [],
            "candidates": run.candidates_json or [],
            "impact": run.impact_json or {},
            "missing_evidence": run.missing_evidence_json or [],
            "result": run.result_json or {},
            "error_summary": run.error_summary,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "created_at": run.created_at.isoformat() if run.created_at else None,
        }

    def list_evidence(self, session: Any, run_id: int) -> list[dict]:
        self.get_run(session, run_id)  # 404 兜底
        rows = session.execute(
            select(Evidence).where(Evidence.run_id == run_id).order_by(Evidence.evidence_code)
        ).scalars().all()
        return [{
            "evidence_id": e.evidence_id, "run_id": e.run_id,
            "evidence_code": e.evidence_code, "kind": e.kind,
            "blob_key": e.blob_key,
            "content": e.content_json or {},
            "required_flag": bool(e.required_flag),
            "supporting_flag": bool(e.supporting_flag),
        } for e in rows]

    # ── DG-06：事实卡 DTO（07 §3，后端直接渲染，不经模型重组）─────────
    def build_fact_card(self, session: Any, run_id: int) -> dict:
        run = session.get(AnalysisRun, run_id)
        if run is None:
            raise ApiError("DG-1001", details={"run_id": run_id})
        inc = session.execute(
            text("SELECT public_id, biz_no, status, title, first_alert_at "
                 "FROM public.incident WHERE incident_id = :iid"),
            {"iid": run.incident_id},
        ).mappings().first()
        result = run.result_json or {}

        metrics = []
        for ev in session.execute(
            select(Evidence).where(Evidence.run_id == run_id, Evidence.kind == "METRIC")
        ).scalars().all():
            content = ev.content_json or {}
            metrics.append({
                "metric_code": content.get("metric"),
                "value": content.get("last_value"),
                "unit": content.get("unit"),
                "at": content.get("last_ts"),
            })

        # 事实卡工单区（M1-WO-02 落地后）：事件下内置工单摘要
        tickets = session.execute(
            text(
                "SELECT w.public_id, w.biz_no, w.status, w.purpose, t.target_code "
                "FROM public.work_order w "
                "JOIN public.ticket_target t ON t.target_id = w.ticket_target_id "
                "WHERE w.incident_id = :iid ORDER BY w.work_order_id"
            ),
            {"iid": run.incident_id},
        ).mappings().all()

        return {
            "fact_card": {
                "incident": {
                    "id": inc["public_id"] if inc else None,
                    "biz_no": inc["biz_no"] if inc else None,
                    "title": inc["title"] if inc else None,
                    "status": inc["status"] if inc else None,
                    "occurred_at": inc["first_alert_at"].isoformat()
                    if inc and inc["first_alert_at"] else None,
                    "window_asset_id": (run.metric_window_json or {}).get("asset_id"),
                },
                "root_cause_status": {
                    "conclusion": run.status_verdict,
                    "evidence_completeness": run.evidence_completeness,
                    "review_required": bool(result.get("review_required")),
                },
                "analysis": {
                    "run_id": run.run_id, "public_id": run.public_id,
                    "version": run.version, "status": run.status,
                    "rule_version_id": run.rule_version_id,
                    "executor_version": run.executor_version,
                },
                "candidates": run.candidates_json or [],
                "impact": run.impact_json
                or {"observed": [], "potential": [], "confirmed_no": [], "unknown": []},
                "metrics": metrics,
                # 07 §3：tickets 用业务编号 no；保留 biz_no/public_id 供既有读取方。
                "tickets": [
                    {
                        "no": r["biz_no"], "status": r["status"], "biz_no": r["biz_no"],
                        "public_id": r["public_id"], "purpose": r["purpose"],
                        "target_code": r["target_code"],
                    }
                    for r in tickets
                ],
                "intents": result.get("intents", []),
                "meta": {
                    "rule_version_id": run.rule_version_id,
                    "analysis_version": run.version,
                    "job_id": run.job_id,
                },
            }
        }

    # ── DG-05：回放 historical 模式（仅用已存证据，不取数）────────────
    def replay_historical(self, session: Any, run_id: int,
                          new_window: dict | None = None) -> dict:
        run = session.get(AnalysisRun, run_id)
        if run is None:
            raise ApiError("DG-1001", details={"run_id": run_id})
        rv = RuleService().get_version(session, run.rule_version_id)
        ev_rows = session.execute(
            select(Evidence).where(Evidence.run_id == run_id)
        ).scalars().all()
        if not ev_rows:
            raise ApiError("DG-1004", details={"run_id": run_id,
                                               "reason": "no_saved_evidence"})

        # 已存证据 → 快照端口（指标点在 blob_key 或 content_json 内联）
        snapshot = self._load_snapshot(session, ev_rows)
        window = _parse_window(new_window) if new_window else _parse_window(run.metric_window_json or {})
        port = self._snapshot_port(snapshot)
        result = self._evaluate_with_port({"body": rv["body"]}, port, window)
        topo = self._topology_with_port(rv["body"], port, window)

        # 与原结论差异（per-path 对照 conditions_json）
        original_details = {d["path"]: d.get("verdict") for d in (run.conditions_json or [])}
        replay_details = {d["path"]: d.get("verdict") for d in result["condition_details"]}
        paths = sorted(set(original_details) | set(replay_details))
        diff = [{
            "path": p,
            "original": original_details.get(p),
            "replay": replay_details.get(p),
            "changed": original_details.get(p) != replay_details.get(p),
        } for p in paths]
        return {
            "run_id": run_id,
            "mode": "historical",
            "original_verdict": (run.result_json or {}).get("verdict"),
            "original_status_verdict": run.status_verdict,
            "replay_verdict": result["verdict"],
            "replay_status_verdict": self._verdict_from_replay(result),
            "verdict_changed": original_details != replay_details,
            "detail_diff": diff,
            "missing_in_replay": [
                {"source": m["source"], "reason": m["reason"]}
                for m in result["missing_evidence"]
            ],
            # 拓扑证据同样只读已存快照（无该声明 → path/missing 均为 None）
            "topology": {"path": topo.get("path"), "missing": topo.get("missing")},
            "note": "指标历史被清理/快照缺失 → UNKNOWN + 缺失标注（02 §6.4 用例 5）",
        }

    # 以下两个钩子拆给 orchestrator 复用（避免 modules 内部循环依赖写死实现）
    @staticmethod
    def _load_snapshot(session: Any, ev_rows: list) -> dict:
        from backend.core.modules.diagnosis.orchestrator import load_snapshot

        return load_snapshot(session, ev_rows)

    @staticmethod
    def _snapshot_port(snapshot: dict):
        from backend.core.modules.diagnosis.adapter import SnapshotEvidencePort

        return SnapshotEvidencePort(snapshot)

    @staticmethod
    def _evaluate_with_port(body: dict, port: Any, window: dict) -> dict:
        from backend.core.engines.rule.evaluator import Evaluator

        return Evaluator().evaluate(body, port, window)

    @staticmethod
    def _topology_with_port(body: dict, port: Any, window: dict) -> dict:
        from backend.core.engines.rule.evaluator import Evaluator

        return Evaluator().topology_evidence(body, port, window)

    @staticmethod
    def _verdict_from_replay(result: dict) -> str:
        """回放侧结论映射（判定表：回放场景无 unavailable_source 概念）。"""
        from backend.core.engines.rule.verdict import decide, rule_verdict_to_evidence_level

        missing = result["missing_evidence"]
        level = rule_verdict_to_evidence_level(
            result["verdict"], required_ready=not missing, supporting_ready=not missing)
        decision = decide(result["verdict"], level, suppressed=result["suppressed"])
        return decision.conclusion
