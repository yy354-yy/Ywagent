"""core 引擎 ↔ 模块 接口协议（方案约束二：引擎不反向依赖业务模块）。

模块只 import 本文件的 Protocol 类型；具体实现经 backend/bootstrap/composition.py
在启动时登记进 EngineRegistry（01 §5 步骤 9）。v1.4：只含 core 六引擎；
AgentRuntime / MemoryManager / ToolRegistry 属 agent 王国，接口在 backend/agent 内定义。
各 Protocol 的方法签名只列核心 1~3 个，完整接口见 02-公共引擎详细设计.md 对应章节。
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


class EngineContainer:
    """EngineRegistry 单例注册表（01 §5：服务定位经注册表 + FastAPI Depends provider）。"""

    def __init__(self) -> None:
        self._engines: dict[str, Any] = {}

    def register(self, name: str, engine: Any) -> None:
        if name in self._engines:
            raise ValueError(f"引擎重复注册: {name}")
        self._engines[name] = engine

    def get(self, name: str) -> Any:
        return self._engines[name]

    def names(self) -> list[str]:
        return sorted(self._engines)


# ---------------------------------------------------------------------------
# core 六引擎 Protocol（详细设计 02 §4~§9）
# ---------------------------------------------------------------------------

@runtime_checkable
class ModelGatewayProtocol(Protocol):
    """模型网关同步门面（02 §7.1）：供 core Service 与 Celery worker。

    agent 王国用异步门面 AsyncModelGateway，经 shared/contracts.ModelContract 获取。
    """

    def chat(self, route: str, messages: list[dict], **kwargs: Any) -> dict:
        """按路由表选择 provider 执行对话补全，记录用量（02 §7.2）。"""

    def embed(self, route: str, texts: list[str]) -> list[list[float]]:
        """批量向量化（02 §7.3）。"""

    def rerank(self, route: str, query: str, documents: list[str]) -> list[dict]:
        """重排序（02 §7.4）。"""


@runtime_checkable
class RuleEngineProtocol(Protocol):
    """规则引擎（02 §5）：编译期 DAG 校验与三值执行器、持续时间判定、缺席评估。"""

    def compile(self, rule_set_snapshot: dict) -> str:
        """规则集编译：Schema→语义→DAG 三级，产出编译产物标识（02 §5.2）。"""

    def draft_validate(self, rule_draft: dict) -> list[dict]:
        """草稿校验（双 Schema，违规 RULE-1001 可存草稿；02 §5.2/§5.3）。"""

    def publish_validate(self, rule_set_snapshot: dict) -> list[dict]:
        """发布校验（违规 RULE-1004 禁发布；02 §5.3）。"""

    def evaluate(self, compiled_id: str, fact_input: dict) -> dict:
        """三值求值（true/false/unknown），输出结论与候选（02 §5.4）。"""


@runtime_checkable
class TaskEngineProtocol(Protocol):
    """任务引擎（02 §9）：job 生命周期、租约+执行令牌、幂等键、outbox。"""

    def claim_job(self, queue: str, worker_id: str, lease_s: int) -> dict | None:
        """领取一个可执行 job（FOR UPDATE SKIP LOCKED），递增 execution_token（02 §9.2）。"""

    def heartbeat(self, job_id: str, execution_token: str) -> bool:
        """续租；失租返回 False，Worker 必须停止写入（02 §9.3）。"""

    def guarded_write(self, job_id: str, execution_token: str, writes: dict) -> bool:
        """业务写入同事务校验执行令牌，防旧 Worker 覆盖（02 §9.3）。"""


@runtime_checkable
class RetrievalEngineProtocol(Protocol):
    """检索引擎（02 §4）：精确+关键词+向量三通道、RRF、重排、权限前置。"""

    def retrieve(self, query: str, knowledge_set: dict, asset_scope: dict) -> dict:
        """混合检索管道入口：权限前置过滤后召回→融合→重排→父段恢复（02 §4.2）。"""


@runtime_checkable
class GraphEngineProtocol(Protocol):
    """图谱引擎（02 §8）：GraphAdapter(Neo4j)，带 build_id 写入/查询、有参模板。"""

    def query(self, build_id: str, template_id: str, params: dict) -> list[dict]:
        """有参模板查询，强制携带 build_id（版本指针约束，02 §8.3）。"""

    def write_build(self, build_id: str, dataset: dict) -> str:
        """写入一次构建批次数据，全部节点/边带 build_id（02 §8.2）。"""


@runtime_checkable
class EvidenceEngineProtocol(Protocol):
    """证据引擎（02 §6）：证据快照构建与存储、输入指纹、回放两模式。"""

    def build_snapshot(self, incident_ref: dict, window: dict) -> dict:
        """构建不可变证据快照并计算 input_fingerprint（方案 §5.2，02 §6.2）。"""

    def replay(self, snapshot_id: str, mode: str) -> dict:
        """回放两模式（复用评估 / 全量重算），返回三值结论（02 §6.4）。"""


# ---------------------------------------------------------------------------
# 组合根
# ---------------------------------------------------------------------------
# register_engines() 已移至 backend/bootstrap/composition.py（core 侧装配）：
# shared 只定义 Protocol 与注册表，禁止 import core 实现层。

