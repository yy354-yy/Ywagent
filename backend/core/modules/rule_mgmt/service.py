"""规则域 Service（RU-03，03 §10：草稿/发布双通道、回放、YAML 导入）。

- 草稿保存：draft Schema 宽松校验，违规记 validation_issues（RULE-1001 警告）照常保存；
- 发布：严格 Schema + 语义校验（RULE-1004/RULE-1002）+ DAG 循环检测（RULE-1003）
  → DRAFT → PUBLISHED（不可变：PUBLISHED 后 body 禁改，04 §6）；
- DISABLED ⇄ PUBLISHED：CAS revision（COMMON-1409）；
- 回放：对指定时间窗证据重跑 evaluate（M1 简版：单规则单窗口）；
- import-yaml：YAML 导入草稿（M1 导入直达，评审页 M3）。

Router 只做参数校验与调用本类（AGENTS 原则 6）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import yaml as pyyaml
from sqlalchemy import delete, func, or_, select

from backend.core.engines.rule.validator import RuleValidator, check_deps_graph
from backend.core.engines.rule.verdict import decide, rule_verdict_to_evidence_level
from backend.core.modules.rule_mgmt.adapter import ServiceEvidenceAdapter
from backend.core.modules.rule_mgmt.models import RuleRuleDep, RuleSet, RuleVersion
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow

_validator = RuleValidator()


class RuleService:
    """规则域 Service（Router / worker 只经本类）。"""

    @staticmethod
    def dsl_schema() -> dict:
        """规则可视化字段目录（M4-15；由草稿 Schema 与注册表派生）。"""
        from backend.core.engines.rule.validator import dsl_catalog

        return dsl_catalog()

    # ── 公开只读访问器（跨模块经 Service 取版本体；M1-DG 诊断编排使用）──
    def get_version(self, session: Any, rule_version_id: int) -> dict:
        """读版本体（不可变 body）；不存在 → RULE 域 404 兜底 COMMON-0404。"""
        rv = self._get(session, rule_version_id)
        return {
            "rule_version_id": rv.rule_version_id, "code": rv.code,
            "version": rv.version, "status": rv.status,
            "body": rv.body_json, "revision": rv.revision,
        }

    def get_rule_set(self, session: Any, rule_set_id: int) -> dict | None:
        """规则集只读视图（M3-05 配置引用校验/发布快照；不存在返回 None）。"""
        row = session.get(RuleSet, int(rule_set_id))
        if row is None:
            return None
        return {
            "rule_set_id": int(row.rule_set_id), "name": row.name,
            "description": row.description, "revision": int(row.revision or 1),
        }

    def list_rule_sets(self, session: Any) -> list[dict]:
        """规则集列表（智能体配置页下拉选择用），带版本数。"""
        counts = dict(session.execute(
            select(RuleVersion.rule_set_id, func.count(RuleVersion.rule_version_id))
            .group_by(RuleVersion.rule_set_id)
        ).all())
        rows = session.execute(select(RuleSet).order_by(RuleSet.name)).scalars().all()
        return [{
            "rule_set_id": int(row.rule_set_id),
            "name": row.name,
            "description": row.description,
            "revision": int(row.revision or 1),
            "version_count": int(counts.get(row.rule_set_id, 0)),
        } for row in rows]

    # ── 草稿（RU-01/03）────────────────────────────────────────────────
    def save_draft(self, session: Any, body: dict, *, user: str,
                   rule_deps: list[str] | None = None) -> dict:
        """保存草稿：draft Schema 校验 → issues 返回（不阻断保存）。

        仅请求体无法解析（非 dict / 缺 code）时抛 COMMON-0422。
        rule_deps：规则间依赖（规则编码列表），登记进 rule_rule_deps（不进 body_json，
        发布严格 Schema 顶层 additionalProperties=false 不接受未知键）。
        """
        if not isinstance(body, dict) or not isinstance(body.get("code"), str):
            raise ApiError("COMMON-0422", details={"field": "body", "reason": "unparseable"})
        issues = _validator.draft_validate(body)
        code = body["code"]
        rule_set = session.execute(
            select(RuleSet).where(RuleSet.name == code)
        ).scalar_one_or_none()
        if rule_set is None:
            rule_set = RuleSet(name=code, created_by=user)
            session.add(rule_set)
            session.flush()
        next_version = int(session.execute(
            select(RuleVersion.version).where(RuleVersion.rule_set_id == rule_set.rule_set_id)
            .order_by(RuleVersion.version.desc()).limit(1)
        ).scalar_one_or_none() or 0) + 1
        rv = RuleVersion(
            rule_set_id=rule_set.rule_set_id, version=next_version, code=code,
            body_json=body, status="DRAFT", created_by=user,
        )
        session.add(rv)
        session.flush()
        self._sync_deps(session, rv, rule_deps or [])
        return {
            "rule_version_id": rv.rule_version_id, "version": next_version,
            "status": rv.status, "validation_issues": issues,
        }

    def _sync_deps(self, session: Any, rv: RuleVersion, deps: list[str]) -> None:
        """登记 rule_deps（规则编码列表）为依赖边。"""
        if not isinstance(deps, list):
            raise ApiError("COMMON-0422", details={"field": "rule_deps"})
        for dep_code in deps:
            target = session.execute(
                select(RuleVersion).where(RuleVersion.code == dep_code)
                .order_by(RuleVersion.version.desc()).limit(1)
            ).scalar_one_or_none()
            if target is None:
                raise ApiError("COMMON-0422", details={"field": "rule_deps",
                                                       "missing": dep_code})
            session.add(RuleRuleDep(
                rule_version_id=rv.rule_version_id,
                depends_on_rule_version_id=target.rule_version_id,
                created_by="rule_mgmt",
            ))

    # ── 发布（不可变状态迁移）──────────────────────────────────────────
    def publish(self, session: Any, rule_version_id: int, *, user: str,
                expected_revision: int) -> dict:
        rv = self._get(session, rule_version_id)
        if rv.status == "PUBLISHED":
            raise ApiError("COMMON-1409", details={"resource": "rule_version",
                                                   "id": rule_version_id,
                                                   "reason": "already_published"})
        if rv.status != "DRAFT":
            raise ApiError("COMMON-1409", details={"resource": "rule_version",
                                                   "id": rule_version_id,
                                                   "reason": f"status={rv.status}"})
        self._cas(rv, expected_revision)
        issues = _validator.publish_validate(rv.body_json, deps=None)
        if issues:
            raise ApiError("RULE-1004" if any(i["code"] == "RULE-1004" for i in issues)
                           else "RULE-1002", details={"validation_issues": issues})
        # DAG 检测：本版本 + 依赖边全集（新边 = 本版本登记的 rule_deps）
        edges: dict[str, list[str]] = {}
        for dep in session.execute(select(RuleRuleDep)).scalars():
            edges.setdefault(str(dep.rule_version_id), []).append(
                str(dep.depends_on_rule_version_id))
        edges[str(rv.rule_version_id)] = [
            str(d.depends_on_rule_version_id) for d in session.execute(
                select(RuleRuleDep).where(RuleRuleDep.rule_version_id == rv.rule_version_id)
            ).scalars()]
        check_deps_graph(edges)
        rv.status = "PUBLISHED"
        rv.published_at = utcnow()
        rv.published_by = user
        rv.revision += 1
        return {"rule_version_id": rv.rule_version_id, "status": rv.status,
                "version": rv.version, "published_at": rv.published_at.isoformat()}

    def disable(self, session: Any, rule_version_id: int, *, user: str,
                expected_revision: int, enable: bool = False) -> dict:
        """PUBLISHED ⇄ DISABLED（CAS）。"""
        rv = self._get(session, rule_version_id)
        target = "PUBLISHED" if enable else "DISABLED"
        if enable and rv.status != "DISABLED":
            raise ApiError("COMMON-1409", details={"resource": "rule_version",
                                                   "id": rule_version_id,
                                                   "reason": f"status={rv.status}"})
        if not enable and rv.status != "PUBLISHED":
            raise ApiError("COMMON-1409", details={"resource": "rule_version",
                                                   "id": rule_version_id,
                                                   "reason": f"status={rv.status}"})
        self._cas(rv, expected_revision)
        rv.status = target
        rv.revision += 1
        return {"rule_version_id": rv.rule_version_id, "status": rv.status}

    def delete_version(
        self, session: Any, rule_version_id: int, *, user: str = "api",
        expected_revision: int | None = None,
    ) -> dict:
        """删除规则版本（草稿 / 已停用）。

        守卫：
        - PUBLISHED 需先停用（COMMON-1409）；
        - 已被诊断分析引用时拒绝（COMMON-0409 referenced_by_analysis_run）；
        - CAS revision 可选。
        连带清理：规则依赖边（双向）、缺席状态；规则集最后一个版本删除时一并删除规则集。
        """
        from backend.core.modules.diagnosis.service import DiagnosisService
        from backend.core.modules.rule_mgmt.models import AbsenceState

        rv = self._get(session, rule_version_id)
        if expected_revision is not None:
            self._cas(rv, expected_revision)
        if rv.status == "PUBLISHED":
            raise ApiError("COMMON-1409", details={
                "resource": "rule_version", "id": rule_version_id,
                "reason": "published_must_disable"})
        refs = DiagnosisService.count_rule_runs(session, int(rule_version_id))
        if refs:
            raise ApiError("COMMON-0409", details={
                "resource": "rule_version", "id": rule_version_id,
                "reason": "referenced_by_analysis_run", "analysis_runs": refs})
        rule_set_id = int(rv.rule_set_id)
        code = rv.code
        session.execute(delete(RuleRuleDep).where(or_(
            RuleRuleDep.rule_version_id == int(rule_version_id),
            RuleRuleDep.depends_on_rule_version_id == int(rule_version_id),
        )))
        session.execute(delete(AbsenceState).where(
            AbsenceState.rule_version_id == int(rule_version_id)))
        session.delete(rv)
        session.flush()
        remaining = int(session.execute(
            select(func.count()).select_from(RuleVersion)
            .where(RuleVersion.rule_set_id == rule_set_id)
        ).scalar_one() or 0)
        if remaining == 0:
            rule_set = session.get(RuleSet, rule_set_id)
            if rule_set is not None:
                session.delete(rule_set)
                session.flush()
        try:
            from backend.core.modules.audit.service import record

            record(session, event_code="rule_version_deleted",
                   subject_type="RULE", subject_id=str(rule_version_id),
                   object_type="rule_version", object_id=str(rule_version_id),
                   detail={"code": code, "rule_set_id": rule_set_id,
                           "operator": user})
        except Exception:  # noqa: BLE001 — 审计失败不阻断删除（与规则域现状一致）
            pass
        return {"rule_version_id": rule_version_id, "deleted": True,
                "rule_set_deleted": remaining == 0}

    def list_versions(
        self, session: Any, *, code: str | None = None, status: str | None = None,
        page: int = 1, page_size: int = 20,
    ) -> dict:
        """规则版本列表（M3-02 构建页）：按 code/status 过滤，新版本在前。"""
        from sqlalchemy import func

        stmt = select(RuleVersion)
        count_stmt = select(func.count()).select_from(RuleVersion)
        if code:
            stmt = stmt.where(RuleVersion.code == str(code))
            count_stmt = count_stmt.where(RuleVersion.code == str(code))
        if status:
            stmt = stmt.where(RuleVersion.status == str(status))
            count_stmt = count_stmt.where(RuleVersion.status == str(status))
        total = session.execute(count_stmt).scalar_one()
        rows = session.execute(
            stmt.order_by(RuleVersion.rule_version_id.desc())
            .offset((page - 1) * page_size).limit(page_size)
        ).scalars().all()
        return {"items": rows, "page": page, "page_size": page_size, "total": int(total)}

    def update_body(self, session: Any, rule_version_id: int, body: dict, *,
                    user: str, expected_revision: int | None = None) -> dict:
        """仅 DRAFT 允许改 body；PUBLISHED 不可变（修 = 新 DRAFT，04 §6）。"""
        rv = self._get(session, rule_version_id)
        if rv.status != "DRAFT":
            raise ApiError("RULE-1004", details={
                "reason": "immutable_published_body", "rule_version_id": rule_version_id})
        if expected_revision is not None:
            self._cas(rv, expected_revision)
        rv.body_json = body
        rv.revision += 1
        return {"rule_version_id": rv.rule_version_id, "status": rv.status,
                "revision": rv.revision}

    # ── 回放（M1 简版：单规则单窗口）──────────────────────────────────
    def replay(self, session: Any, rule_version_id: int, *,
               start: datetime, end: datetime, asset_id: int | None) -> dict:
        rv = self._get(session, rule_version_id)
        body = rv.body_json
        port = ServiceEvidenceAdapter(session)
        window = {"start": start, "end": end, "asset_id": asset_id}
        evaluator = _EvaluatorShim()
        result = evaluator.evaluate({"body": body}, port, window)
        topo = evaluator.topology_evidence(body, port, window)
        if topo["missing"]:
            result["missing_evidence"].append(topo["missing"])
        level = rule_verdict_to_evidence_level(
            result["verdict"],
            required_ready=not any(m["reason"] in ("query_failed", "attr_missing")
                                   for m in result["missing_evidence"]),
            supporting_ready=not result["missing_evidence"],
        )
        decision = decide(result["verdict"], level, suppressed=result["suppressed"])
        baseline = "SUSPECTED" if result["verdict"] == "TRUE" else (
            "NORMAL" if result["verdict"] == "FALSE" else "SUSPECTED")
        return {
            "rule_version_id": rule_version_id, "code": rv.code, "version": rv.version,
            "window": {"start": start.isoformat(), "end": end.isoformat(),
                       "asset_id": asset_id},
            "verdict": result["verdict"], "condition_details": result["condition_details"],
            "missing_evidence": result["missing_evidence"],
            "conclusion": decision.conclusion,
            "create_ticket_intent": decision.create_ticket_intent,
            "notify_intent": decision.notify_intent,
            "analysis_intent": decision.analysis_intent,
            "differs_from_baseline": decision.conclusion != baseline,
        }

    # ── YAML 导入（RU-05；M1 直达草稿，评审 M3）───────────────────────
    def import_yaml(self, session: Any, text: str, *, user: str,
                    rule_deps: list[str] | None = None) -> dict:
        try:
            body = pyyaml.safe_load(text)
        except pyyaml.YAMLError as exc:
            raise ApiError("COMMON-0422", details={"reason": "yaml_parse_failed",
                                                   "error": str(exc)}) from exc
        draft = self.save_draft(session, body, user=user, rule_deps=rule_deps)
        return {**draft, "imported": True}

    # ── 缺席规则评估（M3-06；02 §5.6 四态、06 §13.10）─────────────────
    def evaluate_absence(
        self, session: Any, rule_version_id: int, *,
        asset_ids: list[int] | None = None, now: datetime | None = None,
        expected_period_s: int | None = None, port: Any = None,
        actor: str = "absence_rule_evaluator",
    ) -> dict:
        """对某个已发布缺席规则评估（每个资产一个缺席期）。

        - 资产集缺省取规则 scope（environment / business）∩ ACTIVE 资产；
        - ① 有样本 → FALSE；② 健康采集但窗口无样本 → TRUE 并开期；
        - ③ 查询失败/水位失联 → UNKNOWN 不触发（已开期保持不动）；
        - ④ 已开期后迟到样本 → 同一期 LATE_SAMPLE（不新开期、不重复触发）。
        """
        from backend.core.engines.rule.absence import (
            ABSENCE_DEFAULT_PERIOD_S,
            ST_ABSENT,
            ST_LATE_SAMPLE,
            AbsenceJudge,
            AbsenceVerdict,
        )

        rv = self._get(session, int(rule_version_id))
        absence = ((rv.body_json or {}).get("trigger") or {}).get("absence")
        if not absence:
            raise ApiError("RULE-1001", details={"reason": "not_absence_rule",
                                                 "rule_version_id": int(rule_version_id)})
        if rv.status != "PUBLISHED":
            raise ApiError("RULE-1001", details={"reason": "rule_not_published",
                                                 "status": rv.status})
        now = now or utcnow()
        targets = [int(a) for a in (asset_ids or [])] or self._absence_scope_assets(
            session, (rv.body_json or {}).get("scope") or {})
        judge = AbsenceJudge()
        adapter = port or ServiceEvidenceAdapter(session)
        period = int(expected_period_s or ABSENCE_DEFAULT_PERIOD_S)

        results: list[dict] = []
        for asset_id in targets:
            latest = self._latest_absence_state(session, rv.rule_version_id, asset_id)
            episode_open = bool(latest is not None and latest.state == ST_ABSENT
                                and latest.closed_at is None)
            verdict: AbsenceVerdict = judge.judge(
                adapter, asset_id=asset_id, absence=absence, now=now,
                expected_period_s=period, episode_open=episode_open)
            results.append(self._persist_absence_state(
                session, rv, asset_id, verdict, latest,
                episode_open=episode_open, actor=actor, now=now))

        triggered = [r for r in results if r["triggered"]]
        recomputed = [r for r in results if r["state"] == ST_LATE_SAMPLE]
        return {
            "rule_version_id": int(rv.rule_version_id), "code": rv.code,
            "expect_event_type": str(absence["expect_event_type"]),
            "window_s": int(absence["window_s"]), "grace_s": int(absence.get("grace_s") or 0),
            "evaluated": len(results), "triggered": len(triggered),
            "recomputed": len(recomputed), "results": results,
        }

    def evaluate_due_absences(self, session: Any, *, now: datetime | None = None,
                              actor: str = "absence_rule_evaluator") -> dict:
        """周期任务入口：扫描全部启用中的缺席规则并按评估周期节流后评估。

        评估周期 = `max(window_s, ABSENCE_MIN_PERIOD_S)`（与规则窗口配套）；节流依据
        该 (rule, asset) 最近一行的 updated_at，避免每次 tick 重复评估同一资产。
        """
        from backend.core.engines.rule.absence import ABSENCE_MIN_PERIOD_S

        now = now or utcnow()
        rows = session.execute(
            select(RuleVersion).where(RuleVersion.status == "PUBLISHED")
        ).scalars().all()
        runs: list[dict] = []
        skipped = 0
        for rv in rows:
            absence = ((rv.body_json or {}).get("trigger") or {}).get("absence")
            if not absence:
                continue
            period = max(int(absence["window_s"]), ABSENCE_MIN_PERIOD_S)
            assets = self._absence_scope_assets(
                session, (rv.body_json or {}).get("scope") or {})
            due = [
                asset_id for asset_id in assets
                if self._absence_due(session, rv.rule_version_id, asset_id, now, period)
            ]
            skipped += len(assets) - len(due)
            if not due:
                continue
            runs.append(self.evaluate_absence(
                session, rv.rule_version_id, asset_ids=due, now=now, actor=actor))
        return {
            "evaluated_rules": len(runs), "skipped_assets": skipped,
            "triggered": sum(run["triggered"] for run in runs),
            "recomputed": sum(run["recomputed"] for run in runs),
            "runs": runs,
        }

    def list_absence_states(self, session: Any, *, rule_version_id: int | None = None,
                            state: str | None = None, limit: int = 100) -> list[dict]:
        """缺席判定状态列表（新期在前）。"""
        from backend.core.modules.rule_mgmt.models import AbsenceState

        stmt = select(AbsenceState).order_by(
            AbsenceState.updated_at.desc(), AbsenceState.absence_id.desc())
        if rule_version_id is not None:
            stmt = stmt.where(AbsenceState.rule_version_id == int(rule_version_id))
        if state:
            stmt = stmt.where(AbsenceState.state == str(state))
        rows = session.execute(stmt.limit(max(1, min(int(limit), 500)))).scalars().all()
        return [self._absence_view(row) for row in rows]

    @staticmethod
    def _absence_view(row: Any) -> dict:
        return {
            "absence_id": int(row.absence_id), "public_id": row.public_id,
            "rule_version_id": int(row.rule_version_id), "asset_id": int(row.asset_id),
            "absence_episode_seq": int(row.absence_episode_seq),
            "state": row.state,
            "last_sample_at": (row.last_sample_at.isoformat()
                               if row.last_sample_at else None),
            "window_start": row.window_start.isoformat() if row.window_start else None,
            "window_end": row.window_end.isoformat() if row.window_end else None,
            "opened_at": row.opened_at.isoformat() if row.opened_at else None,
            "closed_at": row.closed_at.isoformat() if row.closed_at else None,
            "idempotency_key": (
                f"rule_version:{int(row.rule_version_id)}:asset:{int(row.asset_id)}:"
                f"absence:{int(row.absence_episode_seq)}"),
            "detail": dict(row.detail_json or {}),
        }

    @staticmethod
    def _absence_scope_assets(session: Any, scope: dict) -> list[int]:
        """M4-56：资产表已删除；环境按事件反查对象，业务维度不再支持（返回全部对象）。"""
        from sqlalchemy import text

        environment = scope.get("environment")
        business = scope.get("business")
        if not environment and not business:
            return []
        if environment:
            rows = session.execute(text(
                "SELECT DISTINCT asset_id FROM public.alert_episode "
                " WHERE environment = :env AND asset_id IS NOT NULL"
            ), {"env": str(environment)}).scalars().all()
            if rows:
                return [int(r) for r in rows]
        rows = session.execute(text(
            "SELECT DISTINCT asset_id FROM public.metric_sample WHERE asset_id IS NOT NULL"
        )).scalars().all()
        return [int(r) for r in rows]

    @staticmethod
    def _latest_absence_state(session: Any, rule_version_id: int,
                              asset_id: int) -> Any:
        from backend.core.modules.rule_mgmt.models import AbsenceState

        return session.execute(
            select(AbsenceState).where(
                AbsenceState.rule_version_id == int(rule_version_id),
                AbsenceState.asset_id == int(asset_id),
            ).order_by(AbsenceState.absence_episode_seq.desc()).limit(1)
        ).scalars().first()

    def _absence_due(self, session: Any, rule_version_id: int, asset_id: int,
                     now: datetime, period_s: int) -> bool:
        from datetime import timedelta

        latest = self._latest_absence_state(session, rule_version_id, asset_id)
        if latest is None or latest.updated_at is None:
            return True
        return (now - latest.updated_at) >= timedelta(seconds=period_s)

    def _persist_absence_state(
        self, session: Any, rv: Any, asset_id: int, verdict: Any, latest: Any, *,
        episode_open: bool, actor: str, now: datetime,
    ) -> dict:
        """把四态判定落 absence_state（幂等：同一缺席期不新开行）。"""
        from backend.core.engines.rule.absence import (
            ST_ABSENT,
            ST_LATE_SAMPLE,
            ST_SAMPLES_PRESENT,
            ST_UNKNOWN,
        )
        from backend.core.modules.rule_mgmt.models import AbsenceState
        from backend.shared.common.ids import new_public_id

        state = verdict.state
        triggered = False
        recomputed = state == ST_LATE_SAMPLE

        if state == ST_UNKNOWN and episode_open:
            # ③ 已开期遇到查询失败：保持原期不动，绝不关闭或改写为缺席
            return {**self._absence_view(latest), "state": ST_UNKNOWN,
                    "stored_state": latest.state,
                    "triggered": False, "recomputed": False,
                    "reason": verdict.reason}

        if latest is None:
            row = AbsenceState(
                public_id=new_public_id(), rule_version_id=int(rv.rule_version_id),
                asset_id=int(asset_id), absence_episode_seq=1,
                state=state, last_sample_at=verdict.last_sample_at,
                window_start=verdict.window_start, window_end=verdict.window_end,
                opened_at=now if state == ST_ABSENT else None,
                closed_at=None, detail_json={"reason": verdict.reason},
                created_by=actor, updated_by=actor,
            )
            session.add(row)
            session.flush()
            triggered = state == ST_ABSENT
        elif state == ST_LATE_SAMPLE:
            # ④ 迟到补数：同一缺席期历史重算，关闭该期，不新开期
            latest.state = ST_LATE_SAMPLE
            latest.last_sample_at = verdict.last_sample_at
            latest.window_start = verdict.window_start
            latest.window_end = verdict.window_end
            latest.closed_at = now
            latest.detail_json = {"reason": verdict.reason}
            latest.updated_at = now
            latest.updated_by = actor
            session.flush()
            row = latest
            recomputed = True
        elif state == ST_ABSENT and not episode_open:
            # ② 新缺席期：seq 递增，幂等键随之变化
            seq = int(session.execute(
                select(AbsenceState.absence_episode_seq).where(
                    AbsenceState.rule_version_id == int(rv.rule_version_id),
                    AbsenceState.asset_id == int(asset_id),
                ).order_by(AbsenceState.absence_episode_seq.desc()).limit(1)
            ).scalar_one_or_none() or 0) + 1
            row = AbsenceState(
                public_id=new_public_id(), rule_version_id=int(rv.rule_version_id),
                asset_id=int(asset_id), absence_episode_seq=seq,
                state=ST_ABSENT, last_sample_at=verdict.last_sample_at,
                window_start=verdict.window_start, window_end=verdict.window_end,
                opened_at=now, closed_at=None,
                detail_json={"reason": verdict.reason},
                created_by=actor, updated_by=actor,
            )
            session.add(row)
            session.flush()
            triggered = True
        else:
            # 同一期重复评估（含已开期再次判 ABSENT / 正常有样本 / 首次 UNKNOWN）
            latest.state = state
            latest.last_sample_at = verdict.last_sample_at
            latest.window_start = verdict.window_start
            latest.window_end = verdict.window_end
            latest.detail_json = {"reason": verdict.reason}
            latest.updated_at = now
            latest.updated_by = actor
            if state == ST_SAMPLES_PRESENT and latest.closed_at is None:
                latest.closed_at = now
            session.flush()
            row = latest

        view = self._absence_view(row)
        return {**view, "triggered": triggered, "recomputed": recomputed,
                "reason": verdict.reason}

    # ── 内部 ───────────────────────────────────────────────────────────
    @staticmethod
    def _get(session: Any, rule_version_id: int) -> RuleVersion:
        rv = session.get(RuleVersion, int(rule_version_id))
        if rv is None:
            raise ApiError("COMMON-0404", details={"rule_version_id": rule_version_id})
        return rv

    @staticmethod
    def _cas(rv: RuleVersion, expected_revision: int) -> None:
        if int(expected_revision) != int(rv.revision):
            raise ApiError("COMMON-1409", details={"resource": "rule_version",
                                                   "id": rv.rule_version_id,
                                                   "expected_revision": expected_revision,
                                                   "actual_revision": rv.revision})


class _EvaluatorShim:
    """engines.rule.Evaluator 门面（本模块内转发，避免顶层循环依赖命名遮蔽）。"""

    def evaluate(self, rule_version_dict: dict, port: Any, window: dict) -> dict:
        from backend.core.engines.rule.evaluator import Evaluator

        return Evaluator().evaluate(rule_version_dict, port, window)

    def topology_evidence(self, body: dict, port: Any, window: dict) -> dict:
        from backend.core.engines.rule.evaluator import Evaluator

        return Evaluator().topology_evidence(body, port, window)
