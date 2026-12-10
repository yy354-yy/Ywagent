"""三值执行器（RU-02，02 §5.2/§5.4；方案 §4.4 冻结语义）。

- 三值 TRUE/FALSE/UNKNOWN：数据缺失 / 查询失败 / 时间跨度不足 / 样本间隔超限
  → UNKNOWN，绝不当 FALSE；
- ALL / ANY / NOT 真值表（含 UNKNOWN）；
- 持续时间判断：覆盖率 ≥ duration_s × min_coverage_ratio 且相邻间隔 ≤
  max_sample_gap_s → TRUE；明确低于阈值样本 → FALSE；跨度不足 / 间隔超限 /
  查询失败 → UNKNOWN；
- topology 取数经 EvidenceSourcePort；maintenance_window/exclusions 处理；
- 禁止 eval：条件树来自 validator.compile（数据结构化），本模块零 exec/eval。
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from backend.core.engines.rule.ports import EvidenceSourcePort, missing_evidence_entry


class Verdict(str, Enum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"


_NOT_MAP = {
    Verdict.TRUE: Verdict.FALSE,
    Verdict.FALSE: Verdict.TRUE,
    Verdict.UNKNOWN: Verdict.UNKNOWN,
}


def eval_all(children: list[Verdict]) -> Verdict:
    if not children:
        raise RuleCompileError("eval_all: 空条件组被拒绝")
    if Verdict.FALSE in children:
        return Verdict.FALSE
    if all(v is Verdict.TRUE for v in children):
        return Verdict.TRUE
    return Verdict.UNKNOWN  # 含 UNKNOWN 且无 FALSE


def eval_any(children: list[Verdict]) -> Verdict:
    if not children:
        raise RuleCompileError("eval_any: 空条件组被拒绝")
    if Verdict.TRUE in children:
        return Verdict.TRUE
    if all(v is Verdict.FALSE for v in children):
        return Verdict.FALSE
    return Verdict.UNKNOWN


def eval_not(v: Verdict) -> Verdict:
    return _NOT_MAP[v]


# 兼容别名：编译器与求值器共用同一异常类型（02 §5.2 冻结命名）
from backend.core.engines.rule.validator import RuleCompileError  # noqa: E402


# ── 持续时间判断（方案 §4.4 修正表；五态）────────────────────────────────
class DurationJudge:
    @staticmethod
    def judge(
        points: list[dict],
        threshold: float,
        duration_s: int,
        min_coverage_ratio: float,
        max_sample_gap_s: int,
    ) -> Verdict:
        """points: [{ts, value}]（按 ts 升序）；返回三值。

        - 无样本 → UNKNOWN（数据缺失不当 FALSE）；
        - 明确低于阈值样本 → FALSE；
        - 覆盖率 < duration_s × min_coverage_ratio → UNKNOWN（跨度不足）；
        - 相邻样本间隔 > max_sample_gap_s → UNKNOWN；
        - 全部满足且覆盖率达标 → TRUE。
        """
        if duration_s <= 0:
            # 无持续窗口：有样本即按单点比较
            if not points:
                return Verdict.UNKNOWN
            return Verdict.TRUE if all(p["value"] >= threshold for p in points) else Verdict.FALSE
        if not points:
            return Verdict.UNKNOWN
        # 明确低于阈值（含 UNKNOWN 质量样本除外——质量缺失同样不当 FALSE）
        if any(p["value"] is not None and p["value"] < threshold for p in points):
            return Verdict.FALSE
        if any(p["value"] is None for p in points):
            return Verdict.UNKNOWN
        ordered = sorted(points, key=lambda p: p["ts"])
        span = (ordered[-1]["ts"] - ordered[0]["ts"]).total_seconds()
        required = duration_s * min_coverage_ratio
        if span < required:
            return Verdict.UNKNOWN  # 样本时间跨度不足覆盖要求
        for a, b in zip(ordered, ordered[1:]):
            if (b["ts"] - a["ts"]).total_seconds() > max_sample_gap_s:
                return Verdict.UNKNOWN  # 相邻样本间隔超限
        return Verdict.TRUE


class Evaluator:
    """规则求值器（evaluate 入口 + 条件树递归）。"""

    def evaluate(
        self,
        rule_version_dict: dict,
        evidence_port: EvidenceSourcePort,
        window: dict,
    ) -> dict:
        """执行入口：rule body（已发布 dict）+ 证据端口 + 时间窗 {start, end, asset_id}。

        返回 {verdict, condition_details, missing_evidence, suppressed}。
        """
        body = rule_version_dict["body"]
        missing: list[dict] = []
        details: list[dict] = []
        tree = _CompiledTree(body["conditions"])
        verdict = self._eval_node(tree.root, evidence_port, window, missing, details)

        suppressed = False
        if "maintenance_window" in (body.get("exclusions") or []):
            # 维护窗口：诊断照常、抑制处置（M1 简版：由端口外上下文标注 now 处于维护窗）
            if window.get("in_maintenance_window"):
                suppressed = True
        if "asset_disabled" in (body.get("exclusions") or []) and window.get("asset_disabled"):
            suppressed = True
        return {
            "verdict": verdict.value,
            "condition_details": details,
            "missing_evidence": missing,
            "suppressed": suppressed,
        }

    # ── 表达式树递归（数据结构化，禁止 eval）────────────────────────────
    def _eval_node(self, node: dict, port: EvidenceSourcePort, window: dict,
                   missing: list[dict], details: list[dict]) -> Verdict:
        op = node["op"]
        if op == "ALL":
            return eval_all([self._eval_node(c, port, window, missing, details)
                             for c in node["children"]])
        if op == "ANY":
            return eval_any([self._eval_node(c, port, window, missing, details)
                             for c in node["children"]])
        if op == "NOT":
            return eval_not(self._eval_node(node["child"], port, window, missing, details))
        return self._eval_leaf(node, port, window, missing, details)

    def _eval_leaf(self, node: dict, port: EvidenceSourcePort, window: dict,
                   missing: list[dict], details: list[dict]) -> Verdict:
        cond = node["cond"]
        asset_id = window.get("asset_id")
        start: datetime = window["start"]
        end: datetime = window["end"]
        path = node["path"]

        if node["op"] == "METRIC":
            series = port.get_metric_series(
                metric_name=cond["metric"], asset_id=asset_id or 0, start=start, end=end)
            if series is None:
                missing.append(missing_evidence_entry("metric", "query_failed",
                                                      metric=cond["metric"]))
                details.append({"path": path, "verdict": "UNKNOWN",
                                "reason": "metric_query_failed"})
                return Verdict.UNKNOWN
            points = [
                {"ts": p["ts"] if isinstance(p["ts"], datetime) else datetime.fromisoformat(p["ts"]),
                 "value": p["value"]}
                for p in series.get("points", [])
                if start <= (p["ts"] if isinstance(p["ts"], datetime)
                             else datetime.fromisoformat(p["ts"])) <= end
            ]
            v = DurationJudge.judge(
                points, float(cond["value"]),
                int(cond.get("duration_s") or 0),
                float(cond.get("min_coverage_ratio") or 0.0),
                int(cond.get("max_sample_gap_s") or 10**9),
            )
            if v is Verdict.UNKNOWN and (not points or any(p["value"] is None for p in points)):
                missing.append(missing_evidence_entry("metric", "no_samples",
                                                      metric=cond["metric"]))
            details.append({"path": path, "verdict": v.value, "metric": cond["metric"]})
            return v

        if node["op"] == "ALERT":
            ep = port.get_episode(
                alert_type=cond["alert_type"], asset_id=asset_id, start=start, end=end,
                severity_min=cond.get("severity_min"),
            )
            if ep is None:
                missing.append(missing_evidence_entry("alert_episode", "query_failed",
                                                      alert_type=cond["alert_type"]))
                details.append({"path": path, "verdict": "UNKNOWN",
                                "reason": "episode_query_failed"})
                return Verdict.UNKNOWN
            count = int(ep.get("count") or 0)
            need = int(cond.get("min_count") or 1)
            v = Verdict.TRUE if count >= need else Verdict.FALSE
            details.append({"path": path, "verdict": v.value,
                            "count": count, "min_count": need})
            return v

        if node["op"] == "ASSET_ATTR":
            attr = port.get_asset_attr(asset_id=asset_id or 0, attr=cond["asset_attr"]) \
                if hasattr(port, "get_asset_attr") else None
            if attr is None:
                missing.append(missing_evidence_entry("asset_attr", "missing",
                                                      attr=cond["asset_attr"]))
                details.append({"path": path, "verdict": "UNKNOWN", "reason": "attr_missing"})
                return Verdict.UNKNOWN
            op = cond["operator"]
            if op == "exists":
                v = Verdict.TRUE
            elif op == "eq":
                v = Verdict.TRUE if attr == cond["value"] else Verdict.FALSE
            elif op == "neq":
                v = Verdict.TRUE if attr != cond["value"] else Verdict.FALSE
            elif op == "in":
                v = Verdict.TRUE if attr in cond["value"] else Verdict.FALSE
            else:  # not_in
                v = Verdict.TRUE if attr not in cond["value"] else Verdict.FALSE
            details.append({"path": path, "verdict": v.value})
            return v

        raise ValueError(f"未知条件节点: {node['op']}")  # pragma: no cover

    # 拓扑证据（body.topology 声明时取路径；缺席 → missing_evidence，不影响条件树）
    def topology_evidence(self, body: dict, port: EvidenceSourcePort, window: dict) -> dict:
        topo = body.get("topology")
        if topo is None:
            return {"path": None, "missing": None}
        got = port.get_topology_path(
            asset_id=window.get("asset_id") or 0,
            relationship=topo["relationship"],
            direction=topo["direction"],
            max_depth=int(topo.get("max_depth") or 1),
        )
        if got is None:
            return {"path": None, "missing": missing_evidence_entry(
                "topology_path", "unavailable",
                relationship=topo["relationship"], direction=topo["direction"])}
        return {"path": got, "missing": None}


class _CompiledTree:
    """validator.compile 输出的轻量包装（ engines 内自包含，避免跨层 import 依赖翻转）。"""

    def __init__(self, conditions: dict) -> None:
        from backend.core.engines.rule.validator import RuleValidator

        self.root = RuleValidator().compile(conditions)


