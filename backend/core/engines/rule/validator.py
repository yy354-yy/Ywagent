"""规则校验链（RU-01，02 §5.1 RuleSchemaValidator/SemanticValidator/RuleCompiler）。

双 Schema（07 §7）：
- 草稿保存走 draft Schema（contracts/schemas/diagnostic-rule.draft.schema.json）：
  违规返回 validation_issues 列表（RULE-1001 警告项）而非失败——仅请求体无法解析时抛错；
- 发布走严格 Schema（diagnostic-rule.schema.json）+ 语义校验：
  Schema 违规 → RULE-1004；语义违规 → RULE-1002；DAG 循环 → RULE-1003。

禁止 eval（方案 §4.4）：表达式全部数据结构化，本模块递归遍历条件树，
任何分支都不存在代码求值路径；空条件组 compile 期抛 RuleCompileError（双防线，
Schema minItems=1 + 代码显式防御）。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from backend.shared.common.errors import ApiError

_CONTRACTS = Path(__file__).resolve().parents[4] / "contracts" / "schemas"

SEVERITY_ORDER = {"info": 0, "warning": 1, "high": 2, "critical": 3}

# 注册表（02 §5.5；发布语义校验白名单）
OPERATORS = {"gte", "gt", "lte", "lt", "eq", "neq", "between"}           # metric 条件
ASSET_OPERATORS = {"eq", "neq", "in", "not_in", "exists"}                # asset_attr 条件
RELATIONSHIPS = {"DEPENDS_ON", "CALLS", "DEPLOYED_ON"}
TOPOLOGY_DIRECTIONS = {"reverse", "forward"}
# 规则动作（M4-55）：工单下线后，命中动作改为「通知 + 生成分析任务」。
# create_ticket 保留在解析白名单里（历史规则可继续保存/发布），执行时按
# OPS_TICKET_DOMAIN_ENABLED 跳过，避免老规则因动作非法而无法再发布。
ACTION_TYPES = {"notify", "analysis_task", "attach_evidence"}
LEGACY_ACTION_TYPES = {"create_ticket"}
EVIDENCE_IMPLEMENTED = {"anchor_alert", "symptom_alert", "active_dependency"}
SUPPORTING_IMPLEMENTED = {"db_rejected_connections", "connection_pool_wait", "log_fragment"}
EXCLUSIONS_IMPLEMENTED = {"maintenance_window", "asset_disabled"}


class RuleCompileError(ValueError):
    """规则编译失败（空条件组/结构非法；运行期兜底）。"""


@lru_cache(maxsize=2)
def _load_schema(name: str) -> dict:
    return json.loads((_CONTRACTS / name).read_text(encoding="utf-8"))


def draft_schema() -> dict:
    return _load_schema("diagnostic-rule.draft.schema.json")


def publish_schema() -> dict:
    return _load_schema("diagnostic-rule.schema.json")


# ---------------------------------------------------------------------------
# 前端可视化字段目录（M4-15）：由草稿/发布 Schema 与注册表派生，避免前端硬编码
# ---------------------------------------------------------------------------

_FIELD_LABELS: dict[str, str] = {
    "code": "规则编码",
    "version": "版本",
    "enabled": "启用",
    "environment": "环境",
    "business": "业务线",
    "event_type": "事件类型",
    "severity_min": "最低告警级别",
    "absence": "缺席分支",
    "expect_event_type": "期望事件类型",
    "window_s": "观察窗口（秒）",
    "grace_s": "宽限时间（秒）",
    "basis": "时间基准",
    "min_delay_s": "最小延迟（秒）",
    "max_delay_s": "最大延迟（秒）",
    "relationship": "关系类型",
    "direction": "遍历方向",
    "max_depth": "最大深度",
    "severity": "结论级别",
    "required": "必需证据",
    "supporting": "辅助证据",
    "policy": "动作策略",
    "metric": "指标",
    "operator": "操作符",
    "value": "阈值",
    "unit": "单位",
    "duration_s": "持续时长（秒）",
    "min_coverage_ratio": "最小覆盖率",
    "max_sample_gap_s": "最大采样间隔（秒）",
    "alert_type": "告警类型",
    "min_count": "最小次数",
    "asset_attr": "资产属性",
}


def _type_of(node: dict) -> str:
    if "enum" in node:
        return "enum"
    node_type = node.get("type")
    if isinstance(node_type, list):
        return "string"
    if node_type == "integer":
        return "integer"
    if node_type == "number":
        return "number"
    if node_type == "boolean":
        return "boolean"
    if node_type == "array":
        return "string_list"
    if node_type == "object":
        return "object"
    if "oneOf" in node:
        kinds = {sub.get("type") for sub in node["oneOf"] if isinstance(sub, dict)}
        if kinds == {"number", "array"}:
            return "number_or_range"
    return "any"


def _field_from(key: str, node: dict, *, required: bool,
                label: str | None = None) -> dict:
    item: dict[str, Any] = {
        "key": key,
        "label": label or _FIELD_LABELS.get(key, key),
        "type": _type_of(node),
        "required": required,
    }
    if "enum" in node:
        item["options"] = list(node["enum"])
    elif isinstance(node.get("items"), dict) and "enum" in node["items"]:
        item["options"] = list(node["items"]["enum"])
    for bound, target in (("minimum", "min"), ("maximum", "max"),
                          ("minItems", "min_items"), ("maxItems", "max_items")):
        if bound in node:
            item[target] = node[bound]
    if "pattern" in node:
        item["pattern"] = node["pattern"]
    return item


def _object_fields(spec: dict) -> list[dict]:
    required = set(spec.get("required") or [])
    return [_field_from(key, node, required=key in required)
            for key, node in (spec.get("properties") or {}).items()]


def _field_with_options(key: str, node: dict, options: list[str], *,
                        required: bool, label: str | None = None) -> dict:
    """草稿 Schema 放宽为 string 的注册表字段：目录侧补回枚举，避免前端自由输入。"""
    item = _field_from(key, node, required=required, label=label)
    item["type"] = "enum"
    item["options"] = options
    return item


def dsl_catalog() -> dict:
    """规则可视化字段目录（草稿 Schema + 注册表派生，单一口径）。

    - `sections`：规则主体的分组表单字段（点路径 key，前端按路径读写）；
    - `condition_kinds`：三类叶子条件及各自字段/必填；
    - `enums` / `implemented`：发布可选项与已实现子集；
    - `default_draft`：新建草稿的合法初始结构（前端直接深拷贝）。
    """
    schema = draft_schema()
    defs = schema.get("$defs", {})
    condition_specs = (defs.get("condition") or {}).get("oneOf") or []
    kind_by_key = {"metric": "指标阈值", "alert_type": "告警条件",
                   "asset_attr": "对象属性（暂无数据源，不可用）"}
    condition_kinds: list[dict] = []
    for spec in condition_specs:
        props = spec.get("properties") or {}
        kind = next((k for k in kind_by_key if k in props), None)
        if kind is None:
            continue
        condition_kinds.append({
            "kind": kind,
            "label": kind_by_key[kind],
            # M4-56：资产域下线后没有属性数据源，asset_attr 恒为 UNKNOWN，标记未实现
            "implemented": kind != "asset_attr",
            "fields": _object_fields(spec),
        })

    top_props = schema.get("properties") or {}
    top_required = set(schema.get("required") or [])
    scope = (top_props.get("scope") or {}).get("properties") or {}
    trigger = (top_props.get("trigger") or {}).get("properties") or {}
    time_spec = (top_props.get("time") or {}).get("properties") or {}
    topology = (top_props.get("topology") or {}).get("properties") or {}
    conclusion = (top_props.get("conclusion") or {}).get("properties") or {}
    evidence = (top_props.get("evidence") or {}).get("properties") or {}
    action_spec = ((top_props.get("actions") or {}).get("items") or {})

    sections = [
        {"section": "basic", "title": "基本信息", "fields": [
            _field_from("code", top_props.get("code") or {}, required="code" in top_required),
            _field_from("version", top_props.get("version") or {}, required=False),
            _field_from("enabled", top_props.get("enabled") or {}, required=False),
        ]},
        {"section": "scope", "title": "作用范围", "fields": [
            _field_from("environment", scope.get("environment") or {}, required=False),
            _field_from("business", scope.get("business") or {}, required=False),
        ]},
        {"section": "trigger", "title": "触发条件", "fields": [
            _field_from("event_type", trigger.get("event_type") or {}, required=True),
            _field_from("severity_min", trigger.get("severity_min") or {}, required=False),
        ]},
        {"section": "time", "title": "时间约束（可选）", "fields": [
            _field_from("basis", time_spec.get("basis") or {}, required=False),
            _field_from("min_delay_s", time_spec.get("min_delay_s") or {}, required=False),
            _field_from("max_delay_s", time_spec.get("max_delay_s") or {}, required=False),
        ]},
        {"section": "topology", "title": "拓扑范围（可选）", "fields": [
            _field_with_options("relationship", topology.get("relationship") or {},
                                sorted(RELATIONSHIPS), required=False),
            _field_with_options("direction", topology.get("direction") or {},
                                sorted(TOPOLOGY_DIRECTIONS), required=False),
            _field_from("max_depth", topology.get("max_depth") or {}, required=False),
        ]},
        {"section": "conclusion", "title": "诊断结论", "fields": [
            _field_from("code", conclusion.get("code") or {}, required=True,
                        label="结论编码"),
            _field_from("severity", conclusion.get("severity") or {}, required=True),
        ]},
        {"section": "evidence", "title": "证据要求", "fields": [
            _field_from("required", evidence.get("required") or {}, required=True),
            _field_from("supporting", evidence.get("supporting") or {}, required=False),
        ]},
        {"section": "exclusions", "title": "排除条件", "fields": [
            _field_with_options("exclusions", top_props.get("exclusions") or {},
                                sorted(EXCLUSIONS_IMPLEMENTED), required=False),
        ]},
        {"section": "actions", "title": "自动动作（可选）", "fields": [
            _field_with_options("type", action_spec.get("properties", {}).get("type") or {},
                                sorted(ACTION_TYPES), required=True, label="动作类型"),
            _field_from("policy", action_spec.get("properties", {}).get("policy") or {},
                        required=False),
        ]},
    ]

    return {
        "schema_version": "diagnostic-rule/draft-v1.4",
        "combinators": ["all", "any", "not"],
        "sections": sections,
        "condition_kinds": condition_kinds,
        "enums": {
            "severity": ["info", "warning", "high", "critical"],
            "metric_operator": sorted(OPERATORS),
            "asset_operator": sorted(ASSET_OPERATORS),
            "relationship": sorted(RELATIONSHIPS),
            "direction": sorted(TOPOLOGY_DIRECTIONS),
            "time_basis": ["occurred_at"],
            "action_type": sorted(ACTION_TYPES),
            "evidence_required": list((evidence.get("required") or {}).get("items", {})
                                      .get("enum") or []),
            "evidence_supporting": list((evidence.get("supporting") or {}).get("items", {})
                                        .get("enum") or []),
            "exclusions": sorted(EXCLUSIONS_IMPLEMENTED),
        },
        "implemented": {
            "evidence_required": sorted(EVIDENCE_IMPLEMENTED),
            "evidence_supporting": sorted(SUPPORTING_IMPLEMENTED),
            "exclusions": sorted(EXCLUSIONS_IMPLEMENTED),
            "action_type": sorted(ACTION_TYPES),
        },
        "limits": {"topology_max_depth": 3, "condition_min_items": 1},
        "default_draft": {
            "code": "RULE_NEW_001",
            "version": 1,
            "enabled": True,
            "scope": {"environment": "production"},
            "trigger": {"event_type": "db_connection_usage_high"},
            "conditions": {"all": [{
                "metric": "db.connection.usage", "operator": "gte", "value": 90,
                "duration_s": 300, "min_coverage_ratio": 0.8, "max_sample_gap_s": 90,
            }]},
            "conclusion": {"code": "db_connection_exhaustion", "severity": "high"},
            "evidence": {"required": ["anchor_alert", "symptom_alert"]},
        },
    }


def _issue(code: str, path: str, message: str, severity: str = "error") -> dict:
    return {"code": code, "severity": severity, "path": path, "message": message}


def _iter_conditions(node: Any, path: str = "conditions"):
    """深度优先遍历条件树，产出 (kind, condition, path)；不含中间组。"""
    if not isinstance(node, dict):
        return
    for key in ("all", "any"):
        if key in node:
            for i, child in enumerate(node[key]):
                yield from _iter_condition_child(child, f"{path}.{key}[{i}]")
    if "not" in node:
        yield from _iter_condition_child(node["not"], f"{path}.not")


def _iter_condition_child(child: Any, path: str):
    if "all" in child or "any" in child or "not" in child:
        yield from _iter_conditions(child, path)
    elif "metric" in child:
        yield ("metric", child, path)
    elif "alert_type" in child:
        yield ("alert_type", child, path)
    elif "asset_attr" in child:
        yield ("asset_attr", child, path)
    else:
        yield ("unknown", child, path)


class RuleValidator:
    """双 Schema + 语义 + 编译校验链（发布严格 / 草稿宽松）。"""

    # ── 草稿（宽松；违规记 issues 不阻断保存）────────────────────────────
    def draft_validate(self, body: dict) -> list[dict]:
        """draft Schema 校验 → validation_issues（RULE-1001 警告）。

        半成品可保存（07 §7 草稿保存契约）；仅结构上完全无法解析时由调用方
        处理为保存失败。
        """
        validator = Draft202012Validator(draft_schema())
        issues: list[dict] = []
        for err in validator.iter_errors(body):
            issues.append(_issue(
                "RULE-1001", "$." + ".".join(str(p) for p in err.absolute_path),
                err.message, severity="warning",
            ))
        # 未知顶层字段 → x_extensions 透传警告（draft Schema additionalProperties: true 放行）
        known = set(draft_schema()["properties"])
        for key in body:
            if key not in known and key != "x_extensions":
                issues.append(_issue(
                    "RULE-1001", f"$.{key}",
                    f"未知字段 {key} 透传保存至 x_extensions 扩展区（发布前需确认）",
                    severity="warning",
                ))
        return issues

    # ── 发布（严格 Schema + 语义 + 编译）────────────────────────────────
    def publish_validate(self, body: dict, deps: list[str] | None = None) -> list[dict]:
        """发布校验：违规返回 issues；同时执行编译（空组 → RuleCompileError 上抛）。"""
        issues: list[dict] = []
        validator = Draft202012Validator(publish_schema())
        schema_errors = sorted(validator.iter_errors(body), key=lambda e: list(e.absolute_path))
        for err in schema_errors:
            issues.append(_issue(
                "RULE-1004", "$." + ".".join(str(p) for p in err.absolute_path), err.message,
            ))
        if schema_errors:
            return issues  # 结构非法时语义校验无意义
        issues.extend(self.semantic_validate(body))
        self.compile(body)  # 空条件组等 → RuleCompileError（双防线代码侧）
        if deps:
            check_deps_dag(deps)
        return issues

    # ── 语义校验（07 §7 附加规则逐项）──────────────────────────────────
    def semantic_validate(self, body: dict) -> list[dict]:
        issues: list[dict] = []
        # 1. 操作符/关系类型注册表 + between 上下界（附加规则 2/5/7）
        for kind, cond, path in _iter_conditions(body.get("conditions", {})):
            if kind == "metric":
                op = cond.get("operator")
                if op not in OPERATORS:
                    issues.append(_issue("RULE-1002", f"$.{path}.operator",
                                         f"操作符 {op} 未登记（metric 注册表：{sorted(OPERATORS)}）"))
                if op == "between":
                    v = cond.get("value")
                    if not (isinstance(v, list) and len(v) == 2 and v[0] <= v[1]):
                        issues.append(_issue("RULE-1002", f"$.{path}.value",
                                             "between 需两个数且 lo ≤ hi"))
            elif kind == "asset_attr":
                op = cond.get("operator")
                if op not in ASSET_OPERATORS:
                    issues.append(_issue("RULE-1002", f"$.{path}.operator",
                                         f"操作符 {op} 未登记（asset_attr 注册表）"))
                if op == "exists" and "value" in cond:
                    issues.append(_issue("RULE-1002", f"$.{path}.value",
                                         "asset_attr exists 禁止携带 value"))
            elif kind == "unknown":
                issues.append(_issue("RULE-1002", f"$.{path}", "条件分支无法识别（非 metric/alert_type/asset_attr）"))

        topo = body.get("topology")
        if topo is not None:
            if topo.get("relationship") not in RELATIONSHIPS:
                issues.append(_issue("RULE-1002", "$.topology.relationship",
                                     f"关系类型未登记（{sorted(RELATIONSHIPS)}）"))
            if topo.get("direction") not in TOPOLOGY_DIRECTIONS:
                issues.append(_issue("RULE-1002", "$.topology.direction",
                                     f"方向未登记（{sorted(TOPOLOGY_DIRECTIONS)}）"))

        # 附加规则 4：trigger.severity_min ≤ conclusion.severity
        sev_min = (body.get("trigger") or {}).get("severity_min")
        sev_con = (body.get("conclusion") or {}).get("severity")
        if sev_min and sev_con and SEVERITY_ORDER[sev_min] > SEVERITY_ORDER[sev_con]:
            issues.append(_issue("RULE-1002", "$.trigger.severity_min",
                                 f"severity_min({sev_min}) > conclusion.severity({sev_con})"))

        # 附加规则 2：time.max_delay_s ≥ min_delay_s
        t = body.get("time") or {}
        if "min_delay_s" in t and "max_delay_s" in t and t["max_delay_s"] < t["min_delay_s"]:
            issues.append(_issue("RULE-1002", "$.time", "max_delay_s ≥ min_delay_s"))

        # 发布版证据/action 白名单（未实现字段禁发布 RULE-1004）
        ev = body.get("evidence") or {}
        for item in ev.get("required", []):
            if item not in EVIDENCE_IMPLEMENTED:
                issues.append(_issue("RULE-1004", "$.evidence.required",
                                     f"证据 {item} 未实现，禁止发布"))
        for item in ev.get("supporting", []):
            if item not in SUPPORTING_IMPLEMENTED:
                issues.append(_issue("RULE-1004", "$.evidence.supporting",
                                     f"支持证据 {item} 未实现，禁止发布"))
        for i, act in enumerate(body.get("actions", [])):
            if act.get("type") not in (ACTION_TYPES | LEGACY_ACTION_TYPES):
                issues.append(_issue("RULE-1004", f"$.actions[{i}].type",
                                     f"动作 {act.get('type')} 未实现，可用："
                                     "notify / analysis_task / attach_evidence"))
        for i, item in enumerate(body.get("exclusions", [])):
            if item not in EXCLUSIONS_IMPLEMENTED:
                issues.append(_issue("RULE-1004", f"$.exclusions[{i}]",
                                     f"排除项 {item} 未实现，禁止发布"))
        return issues

    # ── 编译（表达式树；禁止 eval，全数据结构化）────────────────────────
    def compile(self, body: dict) -> dict:
        """编译为内部表达式树；空条件组抛 RuleCompileError（运行期兜底）。

        入参兼容完整规则 body（取 conditions 键）或直接给条件组 dict。
        """
        node = body.get("conditions") if "conditions" in body else body
        if not isinstance(node, dict):
            raise RuleCompileError("conditions: 条件组缺失或非对象")
        return self._compile_group(node, "conditions")

    def _compile_group(self, node: dict, path: str) -> dict:
        keys = [k for k in ("all", "any", "not") if k in node]
        if len(keys) != 1:
            raise RuleCompileError(f"{path}: 条件组必须恰好一个组合键（all/any/not），实得 {keys}")
        key = keys[0]
        if key == "not":
            child = node["not"]
            sub = (self._compile_group(child, f"{path}.not")
                   if "all" in child or "any" in child or "not" in child
                   else self._compile_leaf(child, f"{path}.not"))
            return {"op": "NOT", "child": sub}
        children = node[key]
        if not children:  # 空条件组防御（Schema minItems=1 之外的代码侧第二防线）
            raise RuleCompileError(f"{path}: 空条件组被拒绝")
        compiled = []
        for i, child in enumerate(children):
            if "all" in child or "any" in child or "not" in child:
                compiled.append(self._compile_group(child, f"{path}.{key}[{i}]"))
            else:
                compiled.append(self._compile_leaf(child, f"{path}.{key}[{i}]"))
        return {"op": key.upper(), "children": compiled}

    def _compile_leaf(self, cond: dict, path: str) -> dict:
        if "metric" in cond:
            return {"op": "METRIC", "cond": cond, "path": path}
        if "alert_type" in cond:
            return {"op": "ALERT", "cond": cond, "path": path}
        if "asset_attr" in cond:
            return {"op": "ASSET_ATTR", "cond": cond, "path": path}
        raise RuleCompileError(f"{path}: 条件分支无法识别（非 metric/alert_type/asset_attr）")


def check_deps_dag(deps: list[str]) -> None:
    """单规则依赖列表自检（重复依赖视为异常引用）。"""
    if len(set(deps)) != len(deps):
        raise ApiError("RULE-1003", details={"deps": deps})


def check_deps_graph(edges: dict[str, list[str]]) -> None:
    """规则间依赖 DAG 检测（rule_version_id → depends_on 列表）；存在环 → RULE-1003。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in edges}
    path: list[str] = []

    def dfs(n: str) -> None:
        color[n] = GRAY
        path.append(n)
        for m in edges.get(n, []):
            if color.get(m, WHITE) == GRAY:
                cycle = path[path.index(m):] + [m]
                raise ApiError("RULE-1003", details={"cycle": cycle})
            if color.get(m, WHITE) == WHITE:
                dfs(m)
        path.pop()
        color[n] = BLACK

    for n in edges:
        if color[n] == WHITE:
            dfs(n)
