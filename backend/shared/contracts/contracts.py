"""王国间调用契约（shared/contracts；01 §2.1、02 §3.3）。

规则：
- agent 禁止 import core 内部实现；王国间调用一律走本文件 Protocol。
- 进程内实现，拆服务时换 HTTP/MCP client，契约签名不变。
- 身份只传 run_token，由 core authorization 解析为 AuthContext 并计算 auth_scope；
  agent 不得自行拼 scope。
- 业务逻辑唯一实现在 core Service；本层禁止逻辑双写。

真实绑定在 bootstrap/composition.py 完成。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from backend.shared.common.errors import ApiError

# ---- 内置只读工具清单（唯一来源；M2-AG-04） -----------------------------------
# agent/tools/executor.py::declare_default_tools 按此清单注册并做一致性断言；
# core/modules/assistant 懒播种「内置工具集」时引用此清单（core 禁止 import agent）。
DEFAULT_TOOL_NAMES: tuple[str, ...] = (
    "incident.search",        # 按资产/时间窗/状态查事件
    "incident.get",           # 事件详情（授权裁剪）
    "evidence.get",           # 证据摘要与事实卡
    "knowledge.search",       # 知识混合检索（按知识集授权）
    "metric.query",           # 指标样本/聚合查询
    "rule.list",              # 已发布规则清单
    "rule.get",               # 按编码取已发布规则
    "graph.query",            # 图谱预置模板查询（活动版本）
    "datasource.sql_template",  # 只读参数化 SQL 模板（兼容保留）
    "datasource.list_tables",   # 自主查询：列出可查表
    "datasource.list_columns",  # 自主查询：查看字段
    "datasource.query",         # 自主查询：单条只读 SELECT
    "artifact.python_generate",  # 受控 Python 文件生成（Item68；独立沙箱子进程）
)


@dataclass
class AuthContext:
    """run_token 解析结果（M2-AG-01；与 shared/security/deps.AuthContext 同构）。

    agent 王国使用示范（02 §1.6 ContextBuilder）：

        from backend.shared.contracts import contracts

        ctx = contracts.resolve_auth_context(run_token)   # 组合根绑定的 core 实现
        tool.allowed = ctx.permission_codes >= {"incident:read"}
        run.perm_version = ctx.perm_version               # 受限事件投递比对用
    """

    user_id: int = 0
    roles: tuple[str, ...] = ()
    permission_codes: frozenset[str] = field(default_factory=frozenset)
    perm_version: int = 0


# ---- resolve_auth_context 注册点（组合根 bind_security 绑定 core 实现） --------
_authorization_impl: Any = None


def bind_authorization(fn: Any) -> None:
    """注入 run_token → AuthContext 实现（core.authorization；仅组合根/测试调用）。"""
    global _authorization_impl
    _authorization_impl = fn


def resolve_auth_context(run_token: str) -> AuthContext:
    """契约方法：进程内由 core.authorization 实现，拆服务时换 HTTP，签名不变。

    未绑定（组合根未装配）→ AUTH-1403 拒绝，绝不放行（deny-only）。
    """
    if _authorization_impl is None:
        raise ApiError("AUTH-1403", details={"reason": "authorization_contract_unbound"})
    return _authorization_impl(run_token)


@runtime_checkable
class AuthorizationContract(Protocol):
    """身份解析契约（M2-AG-01）：agent 只传 run_token，core 解析 AuthContext。"""

    def resolve_auth_context(self, run_token: str) -> AuthContext: ...


@runtime_checkable
class IncidentContract(Protocol):
    """事件/证据只读面（工具 incident.* / evidence.get）。"""

    def search_incidents(self, q: dict[str, Any], run_token: str) -> dict[str, Any]: ...

    def get_incident(self, incident_id: str, run_token: str) -> dict[str, Any]: ...

    def get_evidence(self, incident_id: str, analysis_version: int | None, run_token: str) -> dict[str, Any]: ...


@runtime_checkable
class MetricContract(Protocol):
    """指标查询（工具 metric.query）。"""

    def query_metric(self, req: dict[str, Any], run_token: str) -> dict[str, Any]: ...


@runtime_checkable
class TopologyContract(Protocol):
    """图谱有参模板查询，强制 PUBLISHED 版本指针（工具 graph.query）。"""

    def query_template(self, template_id: str, params: dict[str, Any], run_token: str) -> dict[str, Any]: ...


@runtime_checkable
class DataSourceContract(Protocol):
    """数据源只读查询（工具 datasource.*）；出网经 EgressGuard。

    - run_template：管理员预置的参数化模板（兼容保留）；
    - list_tables/list_columns/run_query：智能体自主查询（全局开关默认开启，
      由「智能体配置」全局策略控制；旧数据源 free_query.enabled 运行期忽略，
      旧 blocked_tables 与全局取并集、行数/超时取较小值）。
    """

    def run_template(self, template_code: str, params: dict[str, Any], run_token: str) -> dict[str, Any]: ...

    def list_tables(self, datasource_id: int | None, schema: str | None, run_token: str) -> dict[str, Any]: ...

    def list_columns(self, datasource_id: int | None, schema: str | None, table: str, run_token: str) -> dict[str, Any]: ...

    def run_query(self, datasource_id: int | None, sql_text: str, run_token: str) -> dict[str, Any]: ...


@runtime_checkable
class KnowledgeContract(Protocol):
    """混合检索管道入口（工具 knowledge.search）。"""

    def retrieve(self, query: str, knowledge_set_ids: list[str], run_token: str) -> dict[str, Any]: ...


@runtime_checkable
class RuleContract(Protocol):
    """已发布规则只读面（工具 rule.*）。"""

    def list_published(self, run_token: str) -> list[dict[str, Any]]: ...

    def get_published(self, rule_code: str, run_token: str) -> dict[str, Any]: ...


@runtime_checkable
class ArtifactContract(Protocol):
    """受控文件生成产物面（工具 artifact.python_generate）。

    实现侧由 core agent_artifact 提供：独立子进程执行 Python → 产物入 MinIO/DB；
    run_id 为 agent_run 主键（由 ToolExecutor 传入，用于关联调用/消息）。
    """

    def python_generate(
        self, args: dict[str, Any], run_token: str, run_id: int | None = None,
    ) -> dict[str, Any]: ...

    def convert_docx_to_pdf(
        self, args: dict[str, Any], run_token: str, run_id: int | None = None,
    ) -> dict[str, Any]: ...

    def link_invocation(self, run_id: int | None, invocation_id: int | None) -> None: ...

    def bind_message(self, run_id: int | None, message_public_id: str) -> None: ...


@runtime_checkable
class ConversationContract(Protocol):
    """会话消息持久化（AgentRuntime 写回 core conversation 模块）。

    append_user_message 幂等：同 (conversation_id, client_message_id) 重复调用
    返回原消息（duplicate=True），message 表 unique(session_id, client_message_id) 承载。
    """

    def append_message(self, conversation_id: str, role: str, content: dict[str, Any], run_id: str) -> str: ...

    def append_user_message(
        self, conversation_id: str, client_message_id: str, content: str, run_id: str,
    ) -> dict[str, Any]: ...

    def finalize_message(self, message_id: str, content: dict[str, Any], status: str) -> None: ...

    def list_messages(self, conversation_id: str, limit: int = 50) -> list[dict[str, Any]]: ...

    def effective_policy(self, conversation_id: str) -> dict[str, Any]: ...

    def list_preferences(self, user_id: int) -> list[dict[str, Any]]: ...

    def get_preference(self, user_id: int, key: str) -> dict[str, Any] | None: ...

    def set_preference(
        self, user_id: int, key: str, value: dict[str, Any], *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]: ...

    def delete_preference(
        self, user_id: int, key: str, *, expected_revision: int | None = None,
    ) -> dict[str, Any]: ...


@runtime_checkable
class ModelContract(Protocol):
    """模型网关异步入口；agent 只拿 async 面，sync 门面留给 core Worker。"""

    def async_gateway(self) -> Any: ...


@runtime_checkable
class RetrievalPortContract(Protocol):
    """检索管道入口（M2-AC 检索真实绑定）：组合根绑定 core RetrievalPort
    （search(req, run_token) → {"citations", "summary", "degraded", ...} dict）。
    req.knowledge_set_ids 来自活动 assistant_config（数据范围，AC-02）。"""

    def search(self, req: dict[str, Any], run_token: str) -> dict[str, Any]: ...


# ---- 通用契约实现注册点（组合根 bind；测试注入 fake） -------------------------
# 域名 → 实现对象。工具 handler、检索、会话、模型均经此处解析，agent 不感知 core。
_contract_impls: dict[str, Any] = {}


def bind_contract_impl(domain: str, impl: Any) -> None:
    """登记一个契约域实现（"incident"/"metric"/"knowledge"/"retrieval"/"conversation"/"model"）。"""
    _contract_impls[domain] = impl


def contract_impl(domain: str) -> Any:
    """取契约域实现；未绑定 → COMMON-0503（依赖未装配，绝不放行）。"""
    impl = _contract_impls.get(domain)
    if impl is None:
        raise ApiError("COMMON-0503", details={"reason": "contract_unbound", "contract": domain})
    return impl


def bind_retrieval(fn_or_impl: Any) -> None:
    """绑定检索契约实现（并行检索工卡落地后由组合根替换为 core 实现）。"""
    bind_contract_impl("retrieval", fn_or_impl)


def bind_conversation(impl: Any) -> None:
    """绑定会话消息持久化实现（core conversation 模块；03 §15）。"""
    bind_contract_impl("conversation", impl)


def bind_model(impl: Any) -> None:
    """绑定模型契约实现（core ModelGateway / AsyncModelGateway；chat_stream 增量）。"""
    bind_contract_impl("model", impl)


def resolve_model_gateway() -> Any:
    """取模型网关：优先 async_gateway() 面（ModelContract），否则原样返回（测试 fake）。"""
    impl = contract_impl("model")
    async_gateway = getattr(impl, "async_gateway", None)
    return async_gateway() if callable(async_gateway) else impl


# ---- assistant 活动配置注册点（M2-AC-01；组合根 bind，core 实现读活动指针） ------
_assistant_config_impl: Any = None


def bind_assistant_config(fn: Any) -> None:
    """注入活动 assistant_config 装载实现（core.assistant；仅组合根/测试调用）。"""
    global _assistant_config_impl
    _assistant_config_impl = fn


def resolve_assistant_config() -> dict[str, Any] | None:
    """契约方法：run 启动时读活动 assistant 发布快照。

    未绑定或无活动发布 → None（调用方走内置默认：空路由映射 + 空知识集范围）。
    返回形状：{capability_routes, knowledge_set_ids, tool_enabled,
    prompt_template_ref, release_record_id, release_version}。
    """
    return _assistant_config_impl() if _assistant_config_impl is not None else None
