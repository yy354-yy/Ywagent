"""report 域 Service（M3-09；03 §18 六项报表口径）。

设计口径（与 03 §18 一致）：
- 口径表驱动：report_metric 一行一项口径，formula_json 声明时间基准/分组/分母，
  Service 按 code 分派处理器；新增口径只需登记 + 增加处理器，不改页面。
- 只读聚合：全部为 SQL 聚合查询，不写业务表；结果按「资产范围 + perm_version」
  缓存在 Redis（见 report/cache.py），Redis 不可用时实时计算。
- 时间窗：左闭右开 [start, end)，最长 366 天；非法窗口 COMMON-0422。
- 口径不存在 COMMON-0404；口径停用 COMMON-0409；未实现口径 COMMON-0501。

六项口径：
1. root_cause_distribution 根因分布：已复核事件按最终原因分组，未复核单列，复合原因标记；
2. rule_hit_frequency      规则命中频次：按事件×规则版本去重，另计执行量；
3. review_accuracy         已复核判准率：复核正确命中/已复核命中，附覆盖率与样本数；
4. missed_detection        漏判：已复核且有人工结论的样本中未识别数，按场景/版本拆分；
5. mttr                    平均恢复时长：恢复时刻−首次告警时刻，均值/P95/未恢复单列；
6. notification_dedup_rate 通知降噪率：受抑制次数/抑制前可通知次数。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from backend.core.modules.report import cache as report_cache
from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import iso_utc, utcnow

MAX_WINDOW_DAYS = 366
CACHE_TTL_S = 30

# 视为「未命中」的结论码（漏判口径：未识别）
NO_HIT_CONCLUSIONS: tuple[str, ...] = ("", "INSUFFICIENT", "NORMAL")
RUN_STATUSES: tuple[str, ...] = ("SUCCEEDED", "PARTIAL")

REPORT_CODES: tuple[str, ...] = (
    "root_cause_distribution",
    "rule_hit_frequency",
    "review_accuracy",
    "missed_detection",
    "mttr",
    "notification_dedup_rate",
)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _scope_sql(alias: str, business: str | None, environment: str | None) -> tuple[str, dict[str, Any]]:
    """拼资产范围过滤（business/environment 均可选）。"""
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if business:
        clauses.append(f"{alias}.business = :business")
        params["business"] = business
    if environment:
        clauses.append(f"{alias}.environment = :environment")
        params["environment"] = environment
    return "".join(f" AND {c}" for c in clauses), params


def _composite(code: str) -> bool:
    return any(ch in code for ch in ("+", "/", ";", "&"))


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[idx], 3)


class ReportService:
    """报表域 Service（Router / worker 只经本类）。"""

    # ── 口径登记 ───────────────────────────────────────────────────────────
    def list_metrics(self, session: Any) -> list[dict]:
        rows = session.execute(text(
            "SELECT metric_id, public_id, code, name, description, unit, "
            "formula_json, status, revision FROM public.report_metric "
            "ORDER BY metric_id"
        )).mappings().all()
        return [self._metric_view(r) for r in rows]

    def get_metric(self, session: Any, code: str) -> dict:
        row = session.execute(text(
            "SELECT metric_id, public_id, code, name, description, unit, "
            "formula_json, status, revision FROM public.report_metric "
            "WHERE code = :code"
        ), {"code": code}).mappings().first()
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "report_metric", "code": code})
        return self._metric_view(row)

    @staticmethod
    def _metric_view(row: Any) -> dict:
        return {
            "metric_id": int(row["metric_id"]),
            "public_id": row["public_id"],
            "code": row["code"],
            "name": row["name"],
            "description": row["description"],
            "unit": row["unit"],
            "formula": row["formula_json"] or {},
            "status": row["status"],
            "revision": int(row["revision"]),
        }

    # ── 计算入口 ───────────────────────────────────────────────────────────
    def compute(
        self,
        session: Any,
        code: str,
        *,
        start: datetime,
        end: datetime,
        business: str | None = None,
        environment: str | None = None,
        perm_version: int = 0,
        use_cache: bool = True,
    ) -> dict:
        """计算一项报表口径；结果按资产范围 + perm_version 缓存。"""
        start, end = _as_utc(start), _as_utc(end)
        self._validate_window(start, end)

        metric = self.get_metric(session, code)
        if metric["status"] != "ACTIVE":
            raise ApiError("COMMON-0409", details={
                "resource": "report_metric", "code": code, "status": metric["status"]})
        handler = self._handlers().get(code)
        if handler is None:
            raise ApiError("COMMON-0501", details={"code": code, "reason": "metric_not_implemented"})

        start_s, end_s = iso_utc(start), iso_utc(end)
        key = report_cache.make_key(
            code, scope=report_cache.scope_hash(business=business, environment=environment),
            perm_version=perm_version, start=start_s, end=end_s,
        )
        if use_cache:
            cached = report_cache.get_json(key)
            if cached is not None:
                cached["cached"] = True
                return cached

        payload = handler(session, start, end, business, environment)
        result = {
            "code": code,
            "name": metric["name"],
            "description": metric["description"],
            "unit": metric["unit"],
            "revision": metric["revision"],
            "formula": metric["formula"],
            "window": {
                "start": start_s, "end": end_s,
                "business": business, "environment": environment,
            },
            "generated_at": iso_utc(utcnow()),
            "cached": False,
            **payload,
        }
        if use_cache:
            report_cache.set_json(key, result, ttl_s=CACHE_TTL_S)
        return result

    def compute_all(
        self,
        session: Any,
        *,
        start: datetime,
        end: datetime,
        business: str | None = None,
        environment: str | None = None,
        perm_version: int = 0,
        use_cache: bool = True,
    ) -> list[dict]:
        """一次计算全部启用口径（报表总览；单项失败不阻断其它项）。"""
        items: list[dict] = []
        for metric in self.list_metrics(session):
            if metric["status"] != "ACTIVE":
                continue
            try:
                items.append(self.compute(
                    session, metric["code"], start=start, end=end,
                    business=business, environment=environment,
                    perm_version=perm_version, use_cache=use_cache,
                ))
            except ApiError as exc:
                items.append({
                    "code": metric["code"], "name": metric["name"],
                    "unit": metric["unit"], "value": None, "samples": 0,
                    "denominator": None, "rows": [], "notes": ["error"],
                    "error": {"code": exc.code, "details": exc.details},
                })
        return items

    @staticmethod
    def _validate_window(start: datetime, end: datetime) -> None:
        if end <= start:
            raise ApiError("COMMON-0422", details={"field": "end", "reason": "end_not_after_start"})
        if end - start > timedelta(days=MAX_WINDOW_DAYS):
            raise ApiError("COMMON-0422", details={
                "field": "window", "reason": "window_too_large", "max_days": MAX_WINDOW_DAYS})

    def _handlers(self) -> dict[str, Callable[..., dict]]:
        return {
            "root_cause_distribution": self._root_cause_distribution,
            "rule_hit_frequency": self._rule_hit_frequency,
            "review_accuracy": self._review_accuracy,
            "missed_detection": self._missed_detection,
            "mttr": self._mttr,
            "notification_dedup_rate": self._notification_dedup_rate,
        }

    # ── 1. 根因分布 ────────────────────────────────────────────────────────
    def _root_cause_distribution(self, session: Any, start: datetime, end: datetime,
                                 business: str | None, environment: str | None) -> dict:
        scope, params = _scope_sql("i", business, environment)
        rows = session.execute(text(
            "SELECT i.review_status AS review_status, "
            "       COALESCE(rr.cause_code, '') AS cause_code, "
            "       count(*) AS cnt "
            "FROM public.incident i "
            "LEFT JOIN LATERAL ("
            "  SELECT r.cause_code FROM public.review_record r "
            "  WHERE r.incident_id = i.incident_id "
            "  ORDER BY r.review_id DESC LIMIT 1"
            ") rr ON TRUE "
            "WHERE i.created_at >= :start AND i.created_at < :end" + scope +
            " GROUP BY i.review_status, COALESCE(rr.cause_code, '') "
            " ORDER BY cnt DESC, cause_code"
        ), {"start": start, "end": end, **params}).mappings().all()

        buckets: dict[str, int] = {}
        reviewed = 0
        unreviewed = 0
        total = 0
        for row in rows:
            count = int(row["cnt"])
            total += count
            if row["review_status"] == "REVIEWED":
                reviewed += count
                code = row["cause_code"] or "UNSPECIFIED"
                buckets[code] = buckets.get(code, 0) + count
            else:
                unreviewed += count

        groups = [
            {"cause_code": code, "count": count, "composite": _composite(code)}
            for code, count in sorted(buckets.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        notes: list[str] = []
        if unreviewed:
            notes.append("unreviewed_incidents")
        if reviewed == 0:
            notes.append("no_samples")
        return {
            "value": reviewed,
            "samples": reviewed,
            "denominator": total,
            "rows": groups,
            "unreviewed": unreviewed,
            "composite_count": sum(g["count"] for g in groups if g["composite"]),
            "notes": notes,
        }

    # ── 2. 规则命中频次 ────────────────────────────────────────────────────
    def _rule_hit_frequency(self, session: Any, start: datetime, end: datetime,
                            business: str | None, environment: str | None) -> dict:
        scope, params = _scope_sql("i", business, environment)
        rows = session.execute(text(
            "SELECT ar.rule_version_id AS rule_version_id, rv.code AS rule_code, "
            "       count(DISTINCT ar.incident_id) AS hits, count(*) AS runs "
            "FROM public.analysis_run ar "
            "JOIN public.incident i ON i.incident_id = ar.incident_id "
            "LEFT JOIN public.rule_version rv ON rv.rule_version_id = ar.rule_version_id "
            "WHERE ar.created_at >= :start AND ar.created_at < :end "
            "  AND ar.status IN ('SUCCEEDED', 'PARTIAL')" + scope +
            " GROUP BY ar.rule_version_id, rv.code "
            " ORDER BY hits DESC, ar.rule_version_id"
        ), {"start": start, "end": end, **params}).mappings().all()

        groups = [{
            "rule_version_id": int(r["rule_version_id"]),
            "rule_code": r["rule_code"],
            "hits": int(r["hits"]),
            "runs": int(r["runs"]),
        } for r in rows]
        notes = [] if groups else ["no_samples"]
        return {
            "value": sum(g["hits"] for g in groups),
            "samples": len(groups),
            "denominator": sum(g["runs"] for g in groups),
            "rows": groups,
            "notes": notes,
        }

    # ── 复核样本基表（判准率/漏判共用）──────────────────────────────────────
    def _reviewed_samples(self, session: Any, start: datetime, end: datetime,
                          business: str | None, environment: str | None) -> list[dict]:
        scope, params = _scope_sql("i", business, environment)
        rows = session.execute(text(
            "SELECT i.incident_id AS incident_id, i.business AS business, "
            "       rr.cause_code AS review_cause, "
            "       run.rule_version_id AS rule_version_id, rv.code AS rule_code, "
            "       run.conclusion_code AS conclusion_code "
            "FROM public.incident i "
            "JOIN LATERAL ("
            "  SELECT r.cause_code FROM public.review_record r "
            "  WHERE r.incident_id = i.incident_id "
            "  ORDER BY r.review_id DESC LIMIT 1"
            ") rr ON TRUE "
            "LEFT JOIN LATERAL ("
            "  SELECT ar.rule_version_id, ar.result_json->>'conclusion_code' AS conclusion_code "
            "  FROM public.analysis_run ar "
            "  WHERE ar.incident_id = i.incident_id "
            "    AND ar.status IN ('SUCCEEDED', 'PARTIAL') "
            "  ORDER BY ar.version DESC, ar.run_id DESC LIMIT 1"
            ") run ON TRUE "
            "LEFT JOIN public.rule_version rv ON rv.rule_version_id = run.rule_version_id "
            "WHERE i.created_at >= :start AND i.created_at < :end "
            "  AND i.review_status = 'REVIEWED'" + scope
        ), {"start": start, "end": end, **params}).mappings().all()
        return [dict(r) for r in rows]

    # ── 3. 已复核判准率 ────────────────────────────────────────────────────
    def _review_accuracy(self, session: Any, start: datetime, end: datetime,
                         business: str | None, environment: str | None) -> dict:
        samples = self._reviewed_samples(session, start, end, business, environment)
        reviewed = len(samples)
        hits = [s for s in samples
                if (s["conclusion_code"] or "") not in NO_HIT_CONCLUSIONS]
        correct = [s for s in hits if (s["review_cause"] or "") == s["conclusion_code"]]

        by_rule: dict[tuple[int | None, str | None], dict[str, int]] = {}
        for s in hits:
            key = (s["rule_version_id"], s["rule_code"])
            bucket = by_rule.setdefault(key, {"hits": 0, "correct": 0})
            bucket["hits"] += 1
            if (s["review_cause"] or "") == s["conclusion_code"]:
                bucket["correct"] += 1
        groups = [{
            "rule_version_id": int(k[0]) if k[0] is not None else None,
            "rule_code": k[1],
            "correct": v["correct"],
            "hits": v["hits"],
            "accuracy": round(v["correct"] / v["hits"], 4) if v["hits"] else None,
        } for k, v in sorted(by_rule.items(), key=lambda kv: -kv[1]["hits"])]

        notes: list[str] = []
        if not hits:
            notes.append("no_samples")
        if reviewed and not hits:
            notes.append("no_conclusion")
        return {
            "value": round(len(correct) / len(hits), 4) if hits else None,
            "samples": len(hits),
            "denominator": len(hits),
            "reviewed": reviewed,
            "correct": len(correct),
            "coverage": round(len(hits) / reviewed, 4) if reviewed else 0.0,
            "rows": groups,
            "notes": notes,
        }

    # ── 4. 漏判 ────────────────────────────────────────────────────────────
    def _missed_detection(self, session: Any, start: datetime, end: datetime,
                          business: str | None, environment: str | None) -> dict:
        samples = self._reviewed_samples(session, start, end, business, environment)
        buckets: dict[tuple[str | None, int | None, str | None], dict[str, int]] = {}
        missed_total = 0
        for s in samples:
            key = (s["business"], s["rule_version_id"], s["rule_code"])
            bucket = buckets.setdefault(key, {"missed": 0, "samples": 0})
            bucket["samples"] += 1
            conclusion = s["conclusion_code"] or ""
            if conclusion in NO_HIT_CONCLUSIONS or (s["review_cause"] or "") != conclusion:
                bucket["missed"] += 1
                missed_total += 1
        groups = [{
            "business": k[0],
            "rule_version_id": int(k[1]) if k[1] is not None else None,
            "rule_code": k[2],
            "missed": v["missed"],
            "samples": v["samples"],
            "miss_rate": round(v["missed"] / v["samples"], 4) if v["samples"] else None,
        } for k, v in sorted(buckets.items(), key=lambda kv: -kv[1]["missed"])]
        notes = [] if samples else ["no_samples"]
        return {
            "value": missed_total,
            "samples": len(samples),
            "denominator": len(samples),
            "rows": groups,
            "notes": notes,
        }

    # ── 5. 平均恢复时长 ────────────────────────────────────────────────────
    def _mttr(self, session: Any, start: datetime, end: datetime,
              business: str | None, environment: str | None) -> dict:
        scope, params = _scope_sql("i", business, environment)
        rows = session.execute(text(
            "SELECT i.first_alert_at AS first_alert_at, i.recovered_at AS recovered_at "
            "FROM public.incident i "
            "WHERE i.first_alert_at >= :start AND i.first_alert_at < :end" + scope
        ), {"start": start, "end": end, **params}).mappings().all()

        durations: list[float] = []
        unresolved = 0
        for row in rows:
            if row["recovered_at"] is None or row["first_alert_at"] is None:
                unresolved += 1
                continue
            delta = (row["recovered_at"] - row["first_alert_at"]).total_seconds()
            if delta < 0:
                unresolved += 1
                continue
            durations.append(float(delta))

        avg = round(sum(durations) / len(durations), 3) if durations else None
        notes = [] if durations else ["no_samples"]
        if unresolved:
            notes.append("unresolved_incidents")
        return {
            "value": avg,
            "samples": len(durations),
            "denominator": len(rows),
            "avg_seconds": avg,
            "p95_seconds": _p95(durations),
            "unresolved": unresolved,
            "rows": [
                {"bucket": "recovered", "count": len(durations)},
                {"bucket": "unresolved", "count": unresolved},
            ],
            "notes": notes,
        }

    # ── 6. 通知降噪率 ──────────────────────────────────────────────────────
    def _notification_dedup_rate(self, session: Any, start: datetime, end: datetime,
                                 business: str | None, environment: str | None) -> dict:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if business:
            clauses.append("a.business = :business")
            params["business"] = business
        if environment:
            clauses.append("ae.environment = :environment")
            params["environment"] = environment
        scope = "".join(f" AND {c}" for c in clauses)
        row = session.execute(text(
            "SELECT count(*) AS episodes, "
            "       COALESCE(sum(ae.trigger_count), 0) AS triggers "
            "FROM public.alert_episode ae "
            "LEFT JOIN public.asset a ON a.asset_id = ae.asset_id "
            "WHERE ae.first_triggered_at >= :start AND ae.first_triggered_at < :end" + scope
        ), {"start": start, "end": end, **params}).mappings().first()

        episodes = int(row["episodes"] or 0)
        triggers = int(row["triggers"] or 0)
        suppressed = max(0, triggers - episodes)
        rate = round(suppressed / triggers, 4) if triggers else None
        notes = [] if triggers else ["no_samples"]
        return {
            "value": rate,
            "samples": episodes,
            "denominator": triggers,
            "suppressed": suppressed,
            "rows": [{
                "episodes": episodes,
                "triggers": triggers,
                "suppressed": suppressed,
            }],
            "notes": notes,
        }
