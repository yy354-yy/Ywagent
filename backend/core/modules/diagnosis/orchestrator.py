"""诊断编排 worker（M1-DG-03/07）：diagnosis.execute 任务执行器。

流程（05 §1 主链路中段）：
  claim job → 装载 incident + rule_version → EvidenceSourcePort 取数
  → rule evaluate（三值/持续时间/拓扑缺席登记 missing）→ 判定表输出候选与影响
  → 证据快照落 evidence 表（>8KB 大对象入 MinIO bucket ops-artifacts）→
  结构化输出（07 §3 事实卡原料 + intents）→ run/job 终态。

终态口径（04 §5 三维分离）：
- SUCCEEDED = 步骤完成且结果落库（conclusion=INSUFFICIENT 亦算成功）；
- PARTIAL = 必需数据源查询失败，相关条件三值置 UNKNOWN 后给出降级结论；
  partial_reusable 按原因码持久性分类（adapter.PERSISTENT_REASONS）；
- FAILED = 引擎异常 / job 终止：同事务把 run 置 FAILED 并清 active_key（DG-07）。

DG-07 实现选型（写明）：选「worker fail 路径同事务」——execute_job 捕获异常时，
在同一事务内先 TaskEngine.fail(...) 再 mark_failed_for_job(session, job_id)，
一次 commit 同时落 job 与 run 终态，实现简单且严格同事务。失租回收（lease_recover，
平台域）对 RUNNING run 的覆盖：job 失租转 PENDING 会由 pending_rescan 重投、
新 worker 继续把同一 run 推到终态（run 仍 RUNNING 不会成为孤儿）；job 转
UNKNOWN/FAILED 的人工对账出口由 mark_failed_for_job 提供（对账事务内调用）。
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import datetime
from typing import Any

from sqlalchemy import select, text

from backend.core.engines.rule.evaluator import Evaluator
from backend.core.engines.rule.verdict import (
    conclusion_from_rule,
    decide,
    rule_verdict_to_evidence_level,
)
from backend.core.engines.task.engine import TaskEngine
from backend.core.modules.diagnosis.adapter import DiagnosisEvidenceAdapter
from backend.core.modules.diagnosis.fingerprint import evidence_snapshot_hash
from backend.core.modules.diagnosis.models import (
    EC_COMPLETE,
    EC_PARTIAL,
    ST_FAILED,
    ST_PARTIAL,
    ST_SUCCEEDED,
    AnalysisRun,
    Evidence,
)
from backend.core.modules.rule_mgmt.service import RuleService
from backend.shared.common.timeutil import utcnow

logger = logging.getLogger(__name__)

BLOB_INLINE_LIMIT = 8 * 1024  # 8KB：超限大对象进 MinIO（任务卡 DG-03）


class _CollectingPort:
    """包装 EvidenceSourcePort：透传取数并把成功结果缓存为证据快照（供落库/回放）。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.snapshot: dict[str, dict] = {}

    def get_metric_series(self, **kw: Any) -> dict | None:
        got = self._inner.get_metric_series(**kw)
        if got is not None:
            self.snapshot[f"metric:{kw['metric_name']}"] = {
                "metric": kw["metric_name"], "unit": got.get("unit"),
                "points": [
                    {"ts": p["ts"].isoformat() if hasattr(p["ts"], "isoformat") else str(p["ts"]),
                     "value": p["value"], "quality": p.get("quality")}
                    for p in got.get("points", [])
                ],
            }
        return got

    def get_episode(self, **kw: Any) -> dict | None:
        got = self._inner.get_episode(**kw)
        if got is not None:
            self.snapshot[f"alert:{kw['alert_type']}"] = {
                "alert_type": kw["alert_type"], "count": got.get("count"),
            }
        return got

    def get_topology_path(self, **kw: Any) -> list[dict] | None:
        got = self._inner.get_topology_path(**kw)
        if got is not None:
            self.snapshot[f"topology:{kw['relationship']}:{kw['direction']}"] = {
                "relationship": kw["relationship"], "direction": kw["direction"],
                "edges": got,
            }
        return got


def load_snapshot(session: Any, ev_rows: list) -> dict:
    """evidence 行（含 blob_key 大对象）→ 回放快照（historical 模式装载层，02 §6.4）。"""
    snapshot: dict[str, dict] = {}
    for ev in ev_rows:
        content = ev.content_json or {}
        if ev.kind == "METRIC":
            points = content.get("points")
            if points is None and ev.blob_key:
                raw = _store_get(ev.blob_key)
                points = json.loads(raw).get("points", []) if raw else None
            if points is None:
                continue  # 指标历史被清理 → 快照缺失（回放输出缺失+不可重现标注）
            snapshot[f"metric:{content.get('metric')}"] = {
                "metric": content.get("metric"), "unit": content.get("unit"),
                "points": points,
            }
        elif ev.kind == "ALERT":
            snapshot[f"alert:{content.get('alert_type')}"] = {
                "alert_type": content.get("alert_type"), "count": content.get("count"),
            }
        elif ev.kind == "TOPOLOGY":
            if content.get("missing") or content.get("edges") is None:
                continue  # 缺席明示行不参与回放（缺席在回放侧仍按缺席呈现）
            snapshot[f"topology:{content.get('relationship')}:{content.get('direction')}"] = {
                "relationship": content.get("relationship"),
                "direction": content.get("direction"),
                "edges": content.get("edges") or [],
            }
    return snapshot


# ── MinIO 大对象（内网直连，不经 EgressGuard——见 infrastructure/minio/client 说明）──
def _store() -> Any:
    from backend.core.infrastructure.minio.client import ArtifactStore

    return ArtifactStore()


def _store_get(key: str) -> bytes | None:
    try:
        return _store().get_bytes(key)
    except Exception:
        logger.warning("diagnosis: blob read failed key=%s", key, exc_info=True)
        return None


def _persist_evidence(session: Any, run: Any, body: dict, snapshot: dict,
                      missing: list[dict]) -> list[str]:
    """证据快照落 evidence 表；>8KB 序列（如长指标网格）入 MinIO。返回证据码列表。"""
    codes: list[str] = []
    blob_seq = 0

    def _next_code() -> str:
        return f"E{len(codes) + 1:02d}"

    for key, entry in snapshot.items():
        blob_key = None
        if key.startswith("topology:"):
            # 拓扑证据：边清单内联（规则声明 ≤3 跳，规模有限）
            kind = "TOPOLOGY"
            edges = entry.get("edges") or []
            content = {
                "relationship": entry.get("relationship"),
                "direction": entry.get("direction"),
                "edge_count": len(edges),
                "edges": edges,
            }
        else:
            kind = "METRIC" if key.startswith("metric:") else "ALERT"
            payload = json.dumps({"points": entry.get("points", [])},
                                 ensure_ascii=False, default=str).encode("utf-8")
            content = {k: v for k, v in entry.items() if k != "points"}
            if kind == "METRIC" and len(payload) > BLOB_INLINE_LIMIT:
                from backend.core.infrastructure.minio.client import blob_key_for

                blob_seq += 1
                store = _store()
                blob_key = blob_key_for(run.public_id, f"blob{blob_seq:02d}")
                store.put_bytes(blob_key, payload)
                content["points_count"] = len(entry.get("points", []))
                content["points"] = entry["points"][:2] + entry["points"][-2:]  # 首尾样本内联
                content["truncated"] = True
            else:
                content["points"] = entry.get("points", [])
            if kind == "METRIC":
                pts = [p for p in entry.get("points", []) if p.get("value") is not None]
                if pts:
                    last = pts[-1]
                    content["last_value"] = last.get("value")
                    content["last_ts"] = last.get("ts")
        code = _next_code()
        codes.append(code)
        row = Evidence(
            run_id=run.run_id, evidence_code=code, kind=kind, blob_key=blob_key,
            content_json=content,
            required_flag=True,  # METRIC/ALERT/TOPOLOGY 均为必需证据源
            supporting_flag=False,
        )
        row.created_by = row.updated_by = "system"
        session.add(row)

    # 拓扑缺席 → missing 登记（TOPOLOGY 证据行：缺席明示）
    for m in missing:
        if m.get("source") == "topology_path":
            code = _next_code()
            codes.append(code)
            row = Evidence(run_id=run.run_id, evidence_code=code, kind="TOPOLOGY",
                           content_json={"missing": m}, required_flag=True)
            row.created_by = row.updated_by = "system"
            session.add(row)

    # 规则版本引用（不可变）
    code = _next_code()
    codes.append(code)
    row = Evidence(run_id=run.run_id, evidence_code=code, kind="RULE",
                   content_json={"rule_version_id": run.rule_version_id},
                   supporting_flag=True)
    row.created_by = row.updated_by = "system"
    session.add(row)
    return codes


def _claim_specific(session: Any, job_id: int, worker: str, lease_s: int = 120) -> Any:
    """按 job_id 原子领取（同 TaskEngine.claim 口径：SKIP LOCKED + token+attempts）。"""
    from backend.core.engines.task.models import JobAttempt

    row = session.execute(
        text(
            """
            UPDATE job SET
                status = 'RUNNING',
                lease_owner = :worker,
                lease_until = now() + make_interval(secs => :lease_s),
                heartbeat_at = now(),
                started_at = coalesce(started_at, now()),
                execution_token = coalesce(execution_token, 0) + 1,
                attempts = attempts + 1,
                revision = revision + 1,
                updated_at = now(),
                updated_by = :worker
            WHERE job_id = :jid
              AND type = 'diagnosis.execute'
              AND status IN ('PENDING', 'RETRYING')
              AND (lease_until IS NULL OR lease_until < now())
              AND (next_retry_at IS NULL OR next_retry_at <= now())
              AND attempts < max_attempts
            RETURNING job_id, execution_token, attempts
            """
        ),
        {"worker": worker, "lease_s": lease_s, "jid": job_id},
    ).first()
    if row is None:
        return None
    session.add(JobAttempt(job_id=job_id, attempt_no=row.attempts,
                           worker_id=worker, execution_token=row.execution_token))
    session.flush()
    return row


def execute_job(session: Any, job_id: int, *, worker_id: str | None = None) -> str:
    """diagnosis.execute 任务体（@transactional 内调用；claim→编排→终态）。

    返回终态：SUCCEEDED / PARTIAL / FAILED / SKIPPED（未领取到该 job）。
    """
    engine = TaskEngine(session)
    worker = worker_id or f"diagnosis.execute@{socket.gethostname()}"
    claimed = _claim_specific(session, job_id, worker)
    if claimed is None:
        return "SKIPPED"
    run = session.execute(
        select(AnalysisRun).where(AnalysisRun.job_id == job_id)
    ).scalar_one_or_none()
    if run is None:
        engine.fail(job_id, claimed.execution_token, "analysis_run missing", retryable=False)
        session.commit()
        return ST_FAILED

    try:
        outcome = engine.guarded_write(session, job_id, claimed.execution_token,
                                       lambda s: _run_diagnosis(s, run))
        session.commit()
        return outcome
    except Exception as exc:  # noqa: BLE001 — DG-07：同事务 job FAILED + run FAILED
        summary = f"{type(exc).__name__}: {exc}"[:500]
        logger.error("diagnosis.execute failed job=%s: %s", job_id, summary)
        # guarded_write/事务异常已回滚（claim 一并回滚）→ 重新领取恢复 RUNNING+token，
        # 再在同一事务内 fail(job) + run FAILED，一次 commit 同事务落两个终态（DG-07）。
        session.rollback()
        engine = TaskEngine(session)
        reclaimed = _claim_specific(session, job_id, worker)
        if reclaimed is None:
            session.commit()
            return ST_FAILED
        engine.fail(job_id, reclaimed.execution_token, summary, retryable=False)
        mark_failed_for_job(session, job_id, summary)
        session.commit()
        return ST_FAILED


def mark_failed_for_job(session: Any, job_id: int, error_summary: str) -> bool:
    """DG-07：job 终止 → 同事务把 RUNNING run 置 FAILED + active_key 置 NULL。"""
    result = session.execute(
        text(
            "UPDATE public.analysis_run SET status = 'FAILED', active_key = NULL, "
            "error_summary = :err, finished_at = now(), updated_at = now() "
            "WHERE job_id = :jid AND status = 'RUNNING'"
        ),
        {"err": error_summary, "jid": job_id},
    )
    return result.rowcount > 0


def _run_diagnosis(session: Any, run: Any) -> str:
    """guarded_write fn：完整编排；返回 run 终态（SUCCEEDED/PARTIAL）。"""
    rv_dict = RuleService().get_version(session, run.rule_version_id)
    body = rv_dict["body"]
    # 幂等重执行（job 失租 PENDING 重投场景）：清掉上次未完成的证据行再重建
    from sqlalchemy import delete

    session.execute(delete(Evidence).where(Evidence.run_id == run.run_id))
    window = dict(run.metric_window_json or {})
    window["start"] = datetime.fromisoformat(window["start"])
    window["end"] = datetime.fromisoformat(window["end"])

    adapter = DiagnosisEvidenceAdapter(session)
    port = _CollectingPort(adapter)
    evaluator = Evaluator()
    result = evaluator.evaluate({"body": body}, port, window)
    topo = evaluator.topology_evidence(body, port, window)
    missing = list(result["missing_evidence"])
    if topo.get("missing"):
        missing.append(topo["missing"])

    verdict = result["verdict"]
    unavailable = adapter.unavailable_sources
    # 证据等级（02 §5.3 确定性表）：required 全就绪 + 支持项齐 → HIGH
    required_ready = not unavailable
    supporting_ready = not missing
    level = rule_verdict_to_evidence_level(
        verdict, required_ready=required_ready, supporting_ready=supporting_ready)
    decision = decide(verdict, level, suppressed=result["suppressed"])
    conclusion_out = conclusion_from_rule(
        (body.get("conclusion") or {}).get("code") or rv_dict["code"], decision)

    # ── 证据落库（含大对象 MinIO）────────────────────────────────────
    codes = _persist_evidence(session, run, body, port.snapshot, missing)

    # ── 候选与影响（判定表输出）──────────────────────────────────────
    true_paths = [d["path"] for d in result["condition_details"] if d.get("verdict") == "TRUE"]
    candidates = [{
        "asset_id": window.get("asset_id"),
        "cause_code": (body.get("conclusion") or {}).get("code") or rv_dict["code"],
        "rule_code": rv_dict["code"],
        "conclusion": decision.conclusion,
        "supporting": codes[:len(true_paths)] if true_paths else [],
        "missing": missing,
        "note": decision.note,
    }] if decision.conclusion in ("SUSPECTED", "MANUAL_REQUIRED") else []
    impact = {
        "observed": [c["cause_code"] for c in candidates if c["conclusion"] == "SUSPECTED"],
        "potential": [c["cause_code"] for c in candidates
                      if c["conclusion"] in ("SUSPECTED", "MANUAL_REQUIRED")],
        "confirmed_no": [],
        "unknown": [m.get("source") for m in missing],
    }

    # ── 规则动作执行（M4-55）：notify / analysis_task / attach_evidence ──
    # create_ticket 仅历史兼容：开关关闭时由 DispositionService 跳过并留痕。
    intents: list[dict] = []
    if decision.create_ticket_intent:
        ev_rev = session.execute(
            text("SELECT evidence_revision FROM public.incident WHERE incident_id = :iid"),
            {"iid": run.incident_id},
        ).scalar()
        for act in body.get("actions", []) or []:
            if not isinstance(act, dict):
                continue
            kind = str(act.get("type") or "")
            if kind not in ("create_ticket", "notify", "analysis_task", "attach_evidence"):
                continue
            intent = {
                "type": kind,
                "conclusion_code": conclusion_out.get("conclusion_code"),
                "rule_code": rv_dict["code"],
                "rule_version_id": run.rule_version_id,
                "incident_id": run.incident_id,
                "evidence_revision": int(ev_rev) if ev_rev is not None else None,
                "run_id": run.run_id,
                "asset_id": window.get("asset_id"),
                "conclusion": conclusion_out.get("conclusion"),
                "note": conclusion_out.get("note"),
            }
            if kind == "notify":
                intent["channels"] = act.get("channels")
            if kind == "analysis_task":
                intent["window"] = {k: str(v) for k, v in window.items()}
            if kind == "create_ticket":
                intent["policy"] = act.get("policy")
            # 诊断事务内执行（候选落库后）：域错误登记进 intent，不阻断诊断终态
            try:
                from backend.core.modules.disposition.service import DispositionService

                intent["result"] = DispositionService().execute_intent(session, intent)
            except Exception as exc:  # noqa: BLE001 — 动作失败留痕，诊断继续
                logger.warning("disposition.execute_intent failed run=%s action=%s: %s",
                               run.run_id, kind, exc)
                intent["dispatch_error"] = f"{type(exc).__name__}: {exc}"[:200]
            intents.append(intent)

    status = ST_PARTIAL if unavailable else ST_SUCCEEDED
    reusable = None
    if status == ST_PARTIAL:
        reusable = adapter.partial_reusable

    # 证据快照 Hash（worker 侧完整快照，回放/审计用）
    snap_hash = evidence_snapshot_hash(port.snapshot)

    run.status = status
    run.partial_reusable = reusable
    run.unavailable_sources_json = unavailable or None
    run.evidence_completeness = EC_PARTIAL if missing else EC_COMPLETE
    run.status_verdict = decision.conclusion
    run.conditions_json = result["condition_details"]
    run.candidates_json = candidates
    run.impact_json = impact
    run.missing_evidence_json = missing
    run.result_json = {
        "verdict": verdict,
        "evidence_level": level,
        "conclusion": conclusion_out["conclusion"],
        "conclusion_code": conclusion_out.get("conclusion_code"),
        "review_required": conclusion_out["review_required"],
        "note": conclusion_out["note"],
        "intents": intents,
        "evidence_snapshot_hash": snap_hash,
        "evidence_codes": codes,
        "suppressed": result["suppressed"],
    }
    run.finished_at = utcnow()
    run.updated_at = utcnow()
    if status == ST_PARTIAL and reusable is False:
        run.active_key = None  # 不可复用 PARTIAL 释放指纹（06 §1.1 R1）
    if status == ST_SUCCEEDED:
        _mark_superseded(session, run)
    session.flush()
    return status


def _mark_superseded(session: Any, run: Any) -> None:
    """成功后回填旧版本 superseded_by_run_id（不改旧 status，05 §2）。"""
    session.execute(
        text(
            "UPDATE public.analysis_run SET superseded_by_run_id = :new_id, updated_at = now() "
            "WHERE incident_id = :iid AND run_id <> :new_id AND version < :ver "
            "AND status IN ('SUCCEEDED', 'PARTIAL') AND superseded_by_run_id IS NULL"
        ),
        {"new_id": run.run_id, "iid": run.incident_id, "ver": run.version},
    )
