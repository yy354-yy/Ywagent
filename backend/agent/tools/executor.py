"""ToolExecutor 实装（M2-AG-04；02 §3.2 执行流水线）。

流水线：run_token → AuthContext（contracts.resolve_auth_context）→ required_permissions
校验（缺 → AUTH-1403 + 审计 tool_invocation DENIED 行）→ 输入校验（required 键，
COMMON-0422）→ 契约方法调用（经 shared/contracts，agent 禁 import core；实现侧由
composition 绑定 core Service，单测注入 fake 契约实现）→ 结果校验（dict + 非空，
TOOL-1422）→ 摘要（≤200）→ 写 tool_invocation。

不推送原始工具结果到 SSE（方案 §6.5）；tool.completed 只含摘要。
超时：anyto_thread + fail_after(spec.timeout_s) → TOOL-1504。
"""

from __future__ import annotations

import logging
import time
from typing import Any

import anyio

from backend.shared import contracts
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.retrieval_progress import observe_channel
from backend.shared.common.timeutil import utcnow

from ..models import ToolInvocation
from .registry import ToolRegistry, ToolSpec

logger = logging.getLogger(__name__)


def _write_invocation(
    sessionmaker: Any, run_id: int, spec: ToolSpec, args_digest: str,
    status: str, latency_ms: int | None, summary: str | None, error_code: str | None,
) -> int | None:
    """tool_invocation 审计行（只存摘要不存原始结果，06 §12.13）；返回主键。"""
    with sessionmaker() as session, session.begin():
        row = ToolInvocation(
            run_id=run_id,
            tool_name=spec.name,
            tool_version=spec.version,
            contract_method=spec.contract_method,
            required_permissions_json=list(spec.required_permissions),
            args_digest=args_digest,
            status=status,
            timeout_s=int(spec.timeout_s),
            latency_ms=latency_ms,
            summary_text=(summary or "")[:200] or None,
            error_code=error_code,
            started_at=utcnow(),
            created_by="agent",
        )
        session.add(row)
        session.flush()
        return getattr(row, "invocation_id", None)


def _digest(args: dict[str, Any]) -> str:
    import hashlib
    import json

    return hashlib.sha256(json.dumps(args, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:64]


class ToolExecutor:
    """02 §3.2 执行流水线（权限→校验→契约调用→结果校验→审计）。"""

    def __init__(self, registry: ToolRegistry, sessionmaker: Any = None) -> None:
        self._registry = registry
        self._sm = sessionmaker

    def _session(self):
        if self._sm is not None:
            return self._sm
        from backend.shared.persistence import base as pbase

        return pbase._get_default_sessionmaker()

    async def execute(
        self, name: str, args: dict[str, Any], run_token: str, run_id: int | None = None,
        *, enabled: bool = True,
    ) -> dict[str, Any]:
        started = time.monotonic()
        try:
            spec, handler = self._registry.get(name)
        except KeyError as exc:
            raise ApiError("TOOL-1404", details={"tool": name}) from exc
        if handler is None:
            raise ApiError("COMMON-0503", details={"reason": "tool_handler_unbound", "tool": name})

        args_digest = _digest(args)
        try:
            ctx = contracts.resolve_auth_context(run_token)
        except ApiError:
            self._audit(run_id, spec, args_digest, "DENIED", None, None, "AUTH-1403")
            raise

        # 权限校验：缺 → AUTH-1403 + 审计 DENIED（任务卡 M2-AG-04 口径）
        missing = [p for p in spec.required_permissions if p not in ctx.permission_codes]
        if missing:
            self._audit(run_id, spec, args_digest, "DENIED", 0, None, "AUTH-1403")
            raise ApiError("AUTH-1403", details={"tool": name, "required": missing})
        if not enabled:
            self._audit(run_id, spec, args_digest, "DENIED", 0, None, "TOOL-1403")
            raise ApiError("TOOL-1403", details={"tool": name, "reason": "disabled_by_assistant"})

        try:
            contracts.contract_impl("authorized_assistant")(ctx.user_id, name)
        except ApiError:
            self._audit(run_id, spec, args_digest, "DENIED", 0, None, "AUTH-1403")
            raise

        # 输入校验（input_schema.required 键必须齐备）
        missing_keys = [k for k in spec.input_schema.get("required", []) if k not in args]
        if missing_keys:
            self._audit(run_id, spec, args_digest, "VALIDATION", None, None, "COMMON-0422")
            raise ApiError("COMMON-0422", details={"tool": name, "missing": missing_keys})

        def invoke():
            if spec.passes_run_id:
                return handler(args, run_token, run_id=run_id)
            if name != 'graph.query':
                return handler(args, run_token)
            with observe_channel('graph') as progress:
                response = handler(args, run_token)
                if isinstance(response, dict) and isinstance(response.get('paths'), list):
                    progress['count'] = len(response['paths'])
                return response

        try:
            with anyio.fail_after(spec.timeout_s):
                result = await anyio.to_thread.run_sync(invoke)
        except TimeoutError as exc:
            self._audit(run_id, spec, args_digest, "TIMEOUT", int((time.monotonic() - started) * 1000), None, "TOOL-1504")
            raise ApiError("TOOL-1504", details={"tool": name, "timeout_s": spec.timeout_s}) from exc
        except ApiError as exc:
            self._audit(run_id, spec, args_digest, "FAILED", int((time.monotonic() - started) * 1000), None, exc.code)
            raise

        # 结果校验（输出必须为 dict；TOOL-1422）
        if not isinstance(result, dict):
            self._audit(run_id, spec, args_digest, "VALIDATION", int((time.monotonic() - started) * 1000), None, "TOOL-1422")
            raise ApiError("TOOL-1422", details={"tool": name, "reason": "result_not_dict"})

        latency_ms = int((time.monotonic() - started) * 1000)
        summary = self._summary(spec, args, result)
        invocation_id = self._audit(
            run_id, spec, args_digest, "OK", latency_ms, summary, None)
        if spec.passes_run_id and run_id is not None and invocation_id is not None:
            # 产物 <-> tool_invocation 关联（失败仅告警，不改变工具成功语义）
            try:
                contracts.contract_impl("artifact").link_invocation(run_id, invocation_id)
            except Exception:  # noqa: BLE001
                logger.warning("link artifact invocation failed tool=%s run_id=%s",
                               name, run_id, exc_info=True)
        return {
            "status": "OK",
            "result": result,
            "summary": summary,
            "truncated": False,
            "duration_ms": latency_ms,
        }

    def _audit(
        self, run_id: int | None, spec: ToolSpec, args_digest: str,
        status: str, latency_ms: int | None, summary: str | None, error_code: str | None,
    ) -> int | None:
        if run_id is None:
            return None
        return _write_invocation(
            self._session(), run_id, spec, args_digest, status, latency_ms, summary, error_code)

    @staticmethod
    def _summary(spec: ToolSpec, args: dict[str, Any], result: dict[str, Any]) -> str:
        """tool.completed 授权摘要（≤200 字符，无原始结果）。"""
        template = spec.summary_template
        try:
            text = template.format(**{**args, "result": result})
        except (KeyError, IndexError):
            text = f"{spec.name} 完成"
        return text[:200]


# ---- 首期 4 只读工具登记（02 §3.3 子集；实现侧 composition 绑定，单测注入 fake） ----

def declare_default_tools(registry: ToolRegistry) -> None:
    """登记首期只读工具（M2-AG-04/05；02 §3.3）。

    已落地：incident.search/get、evidence.get、knowledge.search、
    metric.query、rule.list/get、graph.query、datasource.sql_template。
    """
    registry.declare(ToolSpec(
        name="incident.search", version="1",
        description="按资产/时间窗/状态查事件",
        input_schema={"type": "object", "required": ["q"]},
        output_schema={"type": "object"},
        required_permissions=("tool:incident:read",),
        contract_method="IncidentContract.search_incidents",
        mcp_server="incident_mcp", timeout_s=10.0,
        summary_template="事件查询命中 {result[total]} 条",
    ))
    registry.declare(ToolSpec(
        name="incident.get", version="1",
        description="事件详情（授权裁剪）",
        input_schema={"type": "object", "required": ["incident_id"]},
        output_schema={"type": "object"},
        required_permissions=("tool:incident:read",),
        contract_method="IncidentContract.get_incident",
        mcp_server="incident_mcp", timeout_s=10.0,
        summary_template="事件 {incident_id} 详情已取得",
    ))
    registry.declare(ToolSpec(
        name="evidence.get", version="1",
        description="指定分析版本的证据摘要与事实卡",
        input_schema={"type": "object", "required": ["incident_id"]},
        output_schema={"type": "object"},
        required_permissions=("tool:evidence:read",),
        contract_method="IncidentContract.get_evidence",
        mcp_server="incident_mcp", timeout_s=10.0,
        summary_template="证据已取得（分析版本 {result[analysis_version]}）",
    ))
    registry.declare(ToolSpec(
        name="knowledge.search", version="1",
        description="混合检索（按知识集授权）",
        input_schema={"type": "object", "required": ["query"]},
        output_schema={"type": "object"},
        required_permissions=("tool:knowledge:read",),
        contract_method="KnowledgeContract.retrieve",
        mcp_server="knowledge_mcp", timeout_s=10.0,
        summary_template="知识检索命中 {result[total]} 段",
    ))
    registry.declare(ToolSpec(
        name="metric.query", version="1",
        description="归一口径样本/聚合查询",
        input_schema={"type": "object", "required": ["req"]},
        output_schema={"type": "object"},
        required_permissions=("tool:metric:read",),
        contract_method="MetricContract.query_metric",
        mcp_server="metric_mcp", timeout_s=10.0,
        summary_template="指标查询返回 {result[total]} 点",
    ))
    registry.declare(ToolSpec(
        name="rule.list", version="1",
        description="已发布规则清单（只读）",
        input_schema={"type": "object", "required": []},
        output_schema={"type": "object"},
        required_permissions=("tool:rule:read",),
        contract_method="RuleContract.list_published",
        mcp_server=None, timeout_s=10.0,
        summary_template="已发布规则 {result[total]} 条",
    ))
    registry.declare(ToolSpec(
        name="rule.get", version="1",
        description="按规则编码取已发布规则（只读）",
        input_schema={"type": "object", "required": ["rule_code"]},
        output_schema={"type": "object"},
        required_permissions=("tool:rule:read",),
        contract_method="RuleContract.get_published",
        mcp_server=None, timeout_s=10.0,
        summary_template="规则 {rule_code} v{result[version]}",
    ))
    registry.declare(ToolSpec(
        name="graph.query", version="1",
        description="图谱预置有参模板查询（活动版本 + 授权裁剪）",
        input_schema={"type": "object", "required": ["template_id", "params"]},
        output_schema={"type": "object"},
        required_permissions=("tool:graph:query",),
        contract_method="TopologyContract.query_template",
        mcp_server="topology_mcp", timeout_s=10.0,
        summary_template="图谱模板 {template_id} 返回 {result[node_count]} 个节点",
    ))
    registry.declare(ToolSpec(
        name="datasource.sql_template", version="1",
        description="执行管理员预置的只读参数化 SQL 模板",
        input_schema={"type": "object", "required": ["template_code", "params"]},
        output_schema={"type": "object"},
        required_permissions=("tool:datasource:query",),
        contract_method="DataSourceContract.run_template",
        mcp_server="sql_mcp", timeout_s=65.0,
        summary_template="SQL 模板 {template_code} 返回 {result[row_count]} 行",
    ))
    registry.declare(ToolSpec(
        name="datasource.list_tables", version="1",
        description="列出数据源中可查询的表；未指定 datasource_id 时返回可用数据源清单",
        input_schema={
            "type": "object",
            "properties": {
                "datasource_id": {"type": "integer"},
                "schema": {"type": "string"},
            },
            "required": [],
        },
        output_schema={"type": "object"},
        required_permissions=("tool:datasource:query",),
        contract_method="DataSourceContract.list_tables",
        mcp_server="sql_mcp", timeout_s=30.0,
        summary_template="表清单返回 {result[table_count]} 张表",
    ))
    registry.declare(ToolSpec(
        name="datasource.list_columns", version="1",
        description="查看指定表的字段名与类型（写 SQL 前先调用）",
        input_schema={
            "type": "object",
            "properties": {
                "datasource_id": {"type": "integer"},
                "schema": {"type": "string"},
                "table": {"type": "string"},
            },
            "required": ["table"],
        },
        output_schema={"type": "object"},
        required_permissions=("tool:datasource:query",),
        contract_method="DataSourceContract.list_columns",
        mcp_server="sql_mcp", timeout_s=30.0,
        summary_template="表 {table} 字段已取得",
    ))
    registry.declare(ToolSpec(
        name="datasource.query", version="1",
        description="执行单条只读 SELECT（禁止写操作；未知表结构先调用 list_tables/list_columns）",
        input_schema={
            "type": "object",
            "properties": {
                "datasource_id": {"type": "integer"},
                "sql": {"type": "string"},
            },
            "required": ["sql"],
        },
        output_schema={"type": "object"},
        required_permissions=("tool:datasource:query",),
        contract_method="DataSourceContract.run_query",
        mcp_server="sql_mcp", timeout_s=65.0,
        summary_template="只读查询返回 {result[row_count]} 行",
    ))
    registry.declare(ToolSpec(
        name="artifact.python_generate", version="1",
        description=(
            "受控 Python 文件生成：在独立沙箱子进程执行 code，产物写到当前工作目录，"
            "自动收集 docx/pptx/xlsx/csv/pdf/png/jpg/md/txt 到私有产物库并返回下载链接；"
            "若脚本失败/超时/无产物，按返回的 stderr 修正 code 后重试（有最大轮次）"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "code": {"type": "string",
                         "description": "完整可执行 Python 代码；用当前工作目录相对路径写最终文件"},
                "title": {"type": "string", "description": "产物主题（可选）"},
                "filename": {"type": "string",
                             "description": "期望产物默认文件名/主题名（可选；服务端按真实扩展名安全清洗并去重）"},
                "timeout_s": {"type": "number",
                              "description": "执行秒数（默认120，最大300）"},
            },
            "required": ["code"],
        },
        output_schema={"type": "object"},
        required_permissions=("agent:chat",),
        contract_method="ArtifactContract.python_generate",
        mcp_server=None, timeout_s=315.0,
        summary_template="文件生成：{result[message]}",
        passes_run_id=True,
    ))


def default_tool_names() -> list[str]:
    """内置工具名清单（与 shared/contracts.DEFAULT_TOOL_NAMES 一致性断言）。"""
    registry = ToolRegistry()
    declare_default_tools(registry)
    names = [spec.name for spec in registry.specs()]
    from backend.shared.contracts.contracts import DEFAULT_TOOL_NAMES

    if set(names) != set(DEFAULT_TOOL_NAMES):
        raise RuntimeError(
            f"内置工具清单与 shared/contracts.DEFAULT_TOOL_NAMES 不一致: "
            f"executor={sorted(names)} shared={sorted(DEFAULT_TOOL_NAMES)}")
    return names


def _knowledge_scope_fallback() -> list[int]:
    """知识检索范围兜底：模型不知道知识集 ID，缺省用活动助手配置的知识集。"""
    try:
        cfg = contracts.resolve_assistant_config() or {}
        return [int(k) for k in (cfg.get("knowledge_set_ids") or [])
                if str(k).strip().lstrip("-").isdigit()]
    except Exception:  # noqa: BLE001 —— 兜底失败按空范围（检索侧明确 0 命中）
        return []


def bind_default_tools(registry: ToolRegistry) -> None:
    """绑定契约 handler：首期全部进程内调用 shared/contracts 域实现。"""
    registry.bind("incident.search", lambda args, run_token: contracts.contract_impl("incident").search_incidents(args.get("q") or {}, run_token))
    registry.bind("incident.get", lambda args, run_token: contracts.contract_impl("incident").get_incident(str(args["incident_id"]), run_token))
    registry.bind("evidence.get", lambda args, run_token: contracts.contract_impl("incident").get_evidence(
        str(args["incident_id"]), args.get("analysis_version"), run_token))
    registry.bind("knowledge.search", lambda args, run_token: contracts.contract_impl("knowledge").retrieve(
        str(args["query"]),
        list(args.get("knowledge_set_ids") or []) or _knowledge_scope_fallback(),
        run_token))
    registry.bind("metric.query", lambda args, run_token: contracts.contract_impl("metric").query_metric(args.get("req") or {}, run_token))
    registry.bind("rule.list", lambda args, run_token: _rule_list(args, run_token))
    registry.bind("rule.get", lambda args, run_token: contracts.contract_impl("rule").get_published(str(args["rule_code"]), run_token))
    registry.bind("graph.query", lambda args, run_token: contracts.contract_impl("topology").query_template(
        str(args["template_id"]), args.get("params") or {}, run_token))
    registry.bind("datasource.sql_template", lambda args, run_token: contracts.contract_impl("datasource").run_template(
        str(args["template_code"]), args.get("params") or {}, run_token))
    registry.bind("datasource.list_tables", lambda args, run_token: contracts.contract_impl("datasource").list_tables(
        _optional_id(args.get("datasource_id")),
        str(args["schema"]) if args.get("schema") else None, run_token))
    registry.bind("datasource.list_columns", lambda args, run_token: contracts.contract_impl("datasource").list_columns(
        _optional_id(args.get("datasource_id")), str(args.get("schema") or "") or None,
        str(args.get("table") or ""), run_token))
    registry.bind("datasource.query", lambda args, run_token: contracts.contract_impl("datasource").run_query(
        _optional_id(args.get("datasource_id")), str(args.get("sql") or ""), run_token))
    registry.bind("artifact.python_generate", lambda args, run_token, run_id=None:
                  contracts.contract_impl("artifact").python_generate(
                      args, run_token, run_id))


def _optional_id(value: Any) -> int | None:
    """模型可能把库名/表名误填进 datasource_id：非纯数字一律视为未指定（走唯一源解析）。"""
    if value in (None, ""):
        return None
    text = str(value).strip()
    return int(text) if text.isdigit() else None


def _rule_list(args: dict[str, Any], run_token: str) -> dict[str, Any]:
    """list_published 返回 list；统一为 dict 结果（ToolExecutor 结果校验要求）。"""
    rules = contracts.contract_impl("rule").list_published(run_token)
    return {"rules": rules, "total": len(rules)}


__all__ = [
    "ToolExecutor",
    "bind_default_tools",
    "declare_default_tools",
    "new_public_id",
]
