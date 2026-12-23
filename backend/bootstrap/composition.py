"""组合根（01 §5；王国装配顺序 shared → core → agent）。

core 六引擎在步骤 9 登记进 EngineContainer；agent 王国组件在步骤 13 装配，
只拿到 shared/contracts 的实现，不拿 core 内部对象。
这是唯一允许同时 import core 与 agent 实现的位置。
"""

from __future__ import annotations

from backend.shared.interfaces import EngineContainer


def bind_security() -> None:
    """M0-ID-03/04：向 shared/security 注入 core 授权实现（组合根唯一绑定位置）。

    - 权威权限解析器：AuthorizationService.resolve_snapshot（含会话吊销校验）。
    - 越权拒绝审计器：AuditRecorder.record_standalone（REQUIRES_NEW 独立提交）。
    shared 层保持不感知 core（分层契约），全部经本函数注入。
    """
    from backend.core.modules.authorization.service import AuthorizationService
    from backend.core.modules.identity.openapi_service import ApiKeyService, EmbedTokenService
    from backend.shared.contracts import contracts as contracts_mod
    from backend.shared.security.deps import (
        set_api_key_resolver,
        set_authorization_resolver,
        set_denied_auditor,
        set_embed_token_resolver,
    )

    service = AuthorizationService()
    set_authorization_resolver(service.resolve_snapshot)
    set_denied_auditor(_denied_auditor_impl)
    # M4-03：开放 API 密钥 / 内嵌令牌 → AuthContext（X-Api-Key / Bearer emb_）
    set_api_key_resolver(ApiKeyService().resolve)
    set_embed_token_resolver(EmbedTokenService().resolve)
    # M2-AG-01：run_token → AuthContext 契约实现注册（agent 王国经契约调用）
    contracts_mod.bind_authorization(service.resolve_auth_context)


def _denied_auditor_impl(ctx, code: str, path: str) -> None:
    """越权拒绝审计（03 §19 拒绝类，REQUIRES_NEW 独立事务）。"""
    from backend.core.modules.audit.recorder import record_standalone

    record_standalone(
        event_code="authz_denied",
        subject_type="USER",
        subject_id=str(ctx.user_id) if ctx is not None else None,
        object_type="permission",
        object_id=code,
        result="DENIED",
        detail={"path": path},
    )


def register_engines(container: EngineContainer) -> EngineContainer:
    """步骤 9 build_engines：按依赖拓扑构造 core 六引擎并登记。"""
    bind_security()
    from backend.core.engines.evidence.engine import EvidenceEngineStub
    from backend.core.engines.graph.engine import GraphEngine
    from backend.core.engines.model_gateway.engine import AsyncModelGateway
    from backend.core.engines.retrieval.engine import RetrievalEngine
    from backend.core.engines.rule.engine import RuleEngine
    from backend.core.engines.task.engine import TaskEngine

    # M4-55：NOTIFY purpose → Webhook 适配器（规则动作 notify）
    from backend.core.modules.notification.http_port import register_notify_outbox_port

    register_notify_outbox_port()

    # M2-AC 检索真实绑定 + assistant 活动配置装配 + 知识工具契约（组合根唯一绑定位置）
    _bind_agent_contracts()

    container.register("model_gateway", AsyncModelGateway())
    container.register("task", TaskEngine())
    container.register("retrieval", RetrievalEngine())
    container.register("rules", RuleEngine())
    container.register("evidence", EvidenceEngineStub())
    container.register("graph", GraphEngine())
    return container


def _bind_agent_contracts() -> None:
    """M2-AC：检索真实现 / 知识工具 / assistant 活动配置 / 模型网关 契约绑定。

    - contracts.bind_retrieval：core RetrievalPort（KnowledgeSearchService 管道，
      数据范围 = assistant_config.knowledge_set_ids ∩ 用户 KNOWLEDGE_SET 授权）。
    - contracts.bind_contract_impl("knowledge")：工具 knowledge.search 契约实现。
    - contracts.bind_assistant_config：run 启动时读活动发布快照（无则内置默认）。
    - contracts.bind_model：AsyncModelGateway（agent chat_stream 异步面）。
    """
    from backend.core.engines.model_gateway.engine import AsyncModelGateway
    from backend.core.infrastructure.neo4j.adapter import set_connection_provider
    from backend.core.modules.assistant.service import (
        KnowledgeToolPort,
        RetrievalPort,
        assistant_config_contract_impl,
        authorized_assistant,
    )
    from backend.core.modules.conversation.service import ConversationService
    from backend.core.modules.datasource.contracts import DataSourceContractAdapter
    from backend.core.modules.incident.contracts import IncidentContractAdapter
    from backend.core.modules.metric.contracts import MetricContractAdapter
    from backend.core.modules.rule_mgmt.contracts import RuleContractAdapter
    from backend.core.modules.topology.connection import GraphConnectionService
    from backend.core.modules.topology.contracts import TopologyContractAdapter
    from backend.shared import contracts as contracts_mod

    contracts_mod.bind_retrieval(RetrievalPort())
    contracts_mod.bind_contract_impl("knowledge", KnowledgeToolPort())
    # M2-AG-01：真实领域只读契约（事件/证据/工单、指标、已发布规则）
    contracts_mod.bind_contract_impl("incident", IncidentContractAdapter())
    contracts_mod.bind_contract_impl("metric", MetricContractAdapter())
    contracts_mod.bind_contract_impl("rule", RuleContractAdapter())
    # M2-AG-05/09：图谱有参模板查询（活动 build_id + auth_scope）
    contracts_mod.bind_contract_impl("topology", TopologyContractAdapter())
    # M2-AG-06：只读 SQL 模板执行（参数化 + 行数/超时/脱敏）
    contracts_mod.bind_contract_impl("datasource", DataSourceContractAdapter())
    # Item68：受控 Python 文件生成产物（独立沙箱子进程 + MinIO 私有桶 + DB 关联）
    from backend.core.modules.agent_artifact.contracts import ArtifactContractAdapter

    contracts_mod.bind_contract_impl("artifact", ArtifactContractAdapter())
    contracts_mod.bind_assistant_config(assistant_config_contract_impl)
    contracts_mod.bind_contract_impl("authorized_assistant", authorized_assistant)
    conversations = ConversationService()
    contracts_mod.bind_conversation(conversations)
    contracts_mod.bind_contract_impl("conversation_open", conversations.open_for_message)
    contracts_mod.bind_model(AsyncModelGateway())
    # M4-14：GraphAdapter 运行期读取默认 Neo4j 连接（未配置回落环境变量）
    set_connection_provider(GraphConnectionService().runtime_connection)


def build_agent(container: EngineContainer) -> EngineContainer:
    """步骤 13 build_agent：ToolRegistry、MemoryManager、AgentRuntime（M2 实装）。

    真实实现在此把 shared/contracts 的 core 绑定交给 agent 组件，并在
    ToolRegistry.unbound() 非空时拒绝启动。
    """
    from backend.agent.api.state import set_runtime
    from backend.agent.memory.manager import MemoryManager
    from backend.agent.runtime.runtime import AgentRuntime
    from backend.agent.sse.bus import SseBus
    from backend.agent.tools.executor import ToolExecutor, bind_default_tools, declare_default_tools
    from backend.agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    unbound = registry.unbound()
    if unbound:
        raise RuntimeError(f"工具未绑定契约实现，禁止上线: {unbound}")
    executor = ToolExecutor(registry)
    memory = MemoryManager()
    runtime = AgentRuntime(bus=SseBus(), executor=executor, memory=memory)

    container.register("agent.tools", registry)
    container.register("agent.memory", memory)
    container.register("agent.runtime", runtime)
    set_runtime(runtime)
    return container
