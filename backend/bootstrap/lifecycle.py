"""启动装配生命周期（01 §5 启动装配，Composition Root 骨架）。

装配顺序（01 §5，步骤 1~8 本次落实，9~15 留接口）：
    1  load_config            # settings.py（Pydantic Settings）
    2  setup_logging_tracing  # common/logging.py
    3  init_db_engine         # SQLAlchemy Engine + SELECT 1 —— 失败(且已配置) → FatalBootstrapError 退出非零
    4  init_redis             # 连接池 + PING               —— 失败(且已配置) → FatalBootstrapError 退出非零
    5  init_storage           # MinIO client + bucket 自检  —— 失败 → degraded 继续
    6  init_graph_driver      # Neo4j driver                —— 失败 → degraded 继续
    7  init_vector_store      # Milvus 集合自检             —— 失败 → degraded 继续
    8  init_model_registry    # 模型服务探测（LLM base_url） —— 失败 → degraded 继续
    9~15 build_engines / register_rule_operators / register_task_contracts /
        build_services / build_agent / mount_api / warmups
        —— 见 backend/bootstrap/composition.py（register_engines、build_agent）

连接串缺失（本机无外部依赖）时：3/4 同样按 degraded 处理而非退出，保证可本地启动；
生产环境配置了 DSN 却连不上，才按 01 §5 失败策略退出非零。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from backend.shared.common.logging import setup_logging
from backend.settings import Settings, get_settings

logger = logging.getLogger(__name__)


class FatalBootstrapError(RuntimeError):
    """步骤 3（主库）/4（Redis）初始化失败 → 进程退出非零（01 §5 失败策略）。"""


@dataclass
class ComponentState:
    """单个依赖组件的装配结果。"""

    name: str
    status: str = "ok"          # ok | degraded | disabled
    detail: str = ""
    client: Any = None          # 建立的 client/engine（degraded 时为 None）


@dataclass
class BootstrapResult:
    """装配结果（app.state.bootstrap），供 /healthz 与 /metrics 呈现。"""

    components: dict[str, ComponentState] = field(default_factory=dict)

    @property
    def degraded(self) -> list[str]:
        return sorted(n for n, c in self.components.items() if c.status != "ok")

    def mark(self, state: ComponentState) -> None:
        self.components[state.name] = state
        if state.status == "ok":
            logger.info("component %s ready", state.name)
        else:
            logger.warning("component %s %s: %s", state.name, state.status, state.detail)


# ---------------------------------------------------------------------------
# 步骤 3：主库
# ---------------------------------------------------------------------------

def init_db_engine(settings: Settings, result: BootstrapResult) -> None:
    """SQLAlchemy Engine（同步）+ SELECT 1；方言探测（kingbase/dameng）。"""
    if not settings.db_dsn:
        result.mark(ComponentState("db", "degraded", "未配置 OPS_DB_DSN（本机降级模式）"))
        return
    try:
        from sqlalchemy import create_engine, text

        from backend.shared.persistence.base import db_connect_args

        if settings.db_dsn.startswith("kingbase"):
            # 金仓方言注册（01 §2.1 / 06 附录 A.1）
            import backend.shared.persistence.dialects.kingbase.dialect  # noqa: F401

        engine = create_engine(
            settings.db_dsn, echo=settings.db_echo, pool_pre_ping=True,
            connect_args=db_connect_args(settings.db_dsn))
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        result.mark(ComponentState("db", "ok", client=engine))
    except Exception as exc:  # noqa: BLE001 —— 01 §5：主库失败 → 退出非零
        raise FatalBootstrapError(f"主库初始化失败: {exc}") from exc


# ---------------------------------------------------------------------------
# 步骤 4：Redis
# ---------------------------------------------------------------------------

def init_redis(settings: Settings, result: BootstrapResult) -> None:
    """Redis 连接池 + PING。"""
    if not settings.redis_url:
        result.mark(ComponentState("redis", "degraded", "未配置 OPS_REDIS_URL（本机降级模式）"))
        return
    try:
        import redis as redis_lib

        client = redis_lib.Redis.from_url(
            settings.redis_url, socket_connect_timeout=2, socket_timeout=2
        )
        client.ping()
        result.mark(ComponentState("redis", "ok", client=client))
    except Exception as exc:  # noqa: BLE001 —— 01 §5：Redis 失败 → 退出非零
        raise FatalBootstrapError(f"Redis 初始化失败: {exc}") from exc


# ---------------------------------------------------------------------------
# 步骤 5：MinIO
# ---------------------------------------------------------------------------

def init_storage(settings: Settings, result: BootstrapResult) -> None:
    """MinIO client + bucket 自检；失败 → degraded（运行期按引擎语义降级）。"""
    if not settings.minio_endpoint:
        result.mark(ComponentState("minio", "degraded", "未配置 OPS_MINIO_ENDPOINT"))
        return
    try:
        # MinIO 健康探测：官方 S3 API /minio/health/live（HTTP 200 即存活），
        # 零额外依赖；bucket 级自检由 storage 引擎负责（TODO M1）。
        import httpx

        base = settings.minio_endpoint.rstrip("/")
        resp = httpx.get(f"{base}/minio/health/live", timeout=5, follow_redirects=False)
        if resp.status_code == 200:
            result.mark(ComponentState("minio", "ok", client=base))
        else:
            result.mark(ComponentState("minio", "degraded", f"health={resp.status_code}"))
    except NotImplementedError as exc:
        result.mark(ComponentState("minio", "degraded", str(exc)))
    except Exception as exc:  # noqa: BLE001 —— 步骤 5~8 失败降级（01 §5）
        result.mark(ComponentState("minio", "degraded", str(exc)[:120]))


# ---------------------------------------------------------------------------
# 步骤 6：Neo4j
# ---------------------------------------------------------------------------

def init_graph_driver(settings: Settings, result: BootstrapResult) -> None:
    """Neo4j driver（懒连接）+ connectivity 探测。"""
    if not settings.neo4j_uri:
        result.mark(ComponentState("neo4j", "degraded", "未配置 OPS_NEO4J_URI"))
        return
    try:
        # Neo4j 可达性探测：bolt 端口 TCP 连通（零额外依赖）；bolt 会话在 graph 引擎落地时接入（TODO M1）。
        import socket as _socket
        from urllib.parse import urlparse

        u = urlparse(settings.neo4j_uri)
        host, port = u.hostname or "", u.port or 7687
        if not host:
            raise ValueError(f"neo4j uri 无主机: {settings.neo4j_uri}")
        with _socket.create_connection((host, port), timeout=5):
            result.mark(ComponentState("neo4j", "ok", client=settings.neo4j_uri))
    except NotImplementedError as exc:
        result.mark(ComponentState("neo4j", "degraded", str(exc)))
    except Exception as exc:  # noqa: BLE001
        result.mark(ComponentState("neo4j", "degraded", str(exc)[:120]))


# ---------------------------------------------------------------------------
# 步骤 7：Milvus
# ---------------------------------------------------------------------------

def init_vector_store(settings: Settings, result: BootstrapResult) -> None:
    """Milvus 健康探测：建连 + 列集合（只读，不建表不写数据）。

    pymilvus 3.x 推荐 MilvusClient；连不上/超时按 01 §5 降级，不阻断启动。
    """
    if not settings.milvus_uri:
        result.mark(ComponentState("milvus", "degraded", "未配置 OPS_MILVUS_URI"))
        return
    client: Any = None
    try:
        from pymilvus import MilvusClient

        client = MilvusClient(uri=settings.milvus_uri)
        collections = list(client.list_collections())
        result.mark(ComponentState(
            "milvus", "ok",
            detail=f"collections={len(collections)}",
            client={"uri": settings.milvus_uri, "collections": collections},
        ))
    except Exception as exc:  # noqa: BLE001 —— 步骤 5~8 失败降级（01 §5）
        result.mark(ComponentState("milvus", "degraded", str(exc)[:120]))
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001 —— 关闭失败不影响探测结论
                pass


# ---------------------------------------------------------------------------
# 步骤 8：模型服务
# ---------------------------------------------------------------------------

def _probe_llm_models(
    base_url: str, api_key: str | None, timeout_s: int,
) -> tuple[bool, str]:
    """LLM 可达性探测：GET {base_url}/models（OpenAI 兼容）。

    只读请求，不发送业务数据；2xx/3xx 视为可达，4xx/5xx 记录状态码。
    返回 (ok, detail)。
    """
    import httpx

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    timeout = float(min(max(timeout_s, 1), 10))
    with httpx.Client(timeout=timeout) as client:
        resp = client.get(f"{base_url.rstrip('/')}/models", headers=headers)
    if resp.status_code >= 400:
        return False, f"HTTP {resp.status_code}"
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001 —— 非 JSON 端点仍视为可达
        return True, "reachable"
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, list):
        return True, f"models={len(data)}"
    return True, "reachable"


def _db_chat_endpoint() -> tuple[str, str | None] | None:
    """库中已启用的平台默认 CHAT 路由（provider/config/route 全 enabled）。

    模型接入表单化（M4-19）后，供应商与模型可能只存在于数据库；启动探测
    在环境变量未配置时应回落到该路由，避免 `/healthz` 与实际可用性不一致。
    """
    try:
        from sqlalchemy import select

        from backend.core.engines.model_gateway.engine import decrypt_secret
        from backend.core.engines.model_gateway.models import (
            ModelConfig,
            ModelProvider,
            ModelRoute,
        )
        from backend.shared.persistence.base import current_session, transactional

        @transactional()
        def _query() -> tuple[str, str | None] | None:
            session = current_session()
            row = session.execute(
                select(ModelProvider.base_url, ModelProvider.api_key_cipher)
                .join(ModelConfig, ModelConfig.provider_id == ModelProvider.provider_id)
                .join(ModelRoute, ModelRoute.config_id == ModelConfig.config_id)
                .where(
                    ModelProvider.enabled.is_(True),
                    ModelConfig.enabled.is_(True),
                    ModelRoute.enabled.is_(True),
                    ModelConfig.capability == "CHAT",
                    ModelRoute.route_key.is_(None),
                )
                .order_by(ModelRoute.priority.desc())
                .limit(1)
            ).first()
            if row is None:
                return None
            api_key = decrypt_secret(bytes(row[1])) if row[1] else None
            return str(row[0]), api_key

        return _query()
    except Exception:  # noqa: BLE001 —— 未迁移/库不可达时视为未配置，不阻断启动
        return None


def init_model_registry(settings: Settings, result: BootstrapResult,
                        timeout_s: float | None = None) -> None:
    """LLM 服务探测 + 说明路由装配入口。

    路由表（model_provider/config/route）由 ModelGateway 在首次调用时按库装载，
    这里只做启动期可达性探测（环境变量优先，未配置时回落库内默认 CHAT 路由）；
    无法达时降级继续（01 §5）。
    """
    base_url = settings.llm_base_url
    api_key = settings.llm_api_key
    source = "OPS_LLM_BASE_URL"
    if not base_url:
        db_endpoint = _db_chat_endpoint()
        if db_endpoint is not None:
            base_url, api_key = db_endpoint
            source = "model_route"
    if not base_url:
        result.mark(ComponentState(
            "llm", "degraded",
            "未配置 OPS_LLM_BASE_URL，且库内无已启用的默认 CHAT 路由"))
        return
    try:
        ok, detail = _probe_llm_models(
            base_url, api_key, timeout_s or settings.llm_timeout_s)
        if ok:
            result.mark(ComponentState(
                "llm", "ok", detail=f"{detail}（source={source}）",
                client={"base_url": base_url},
            ))
        else:
            result.mark(ComponentState(
                "llm", "degraded", f"模型服务不可达：{detail}（source={source}）"))
    except Exception as exc:  # noqa: BLE001 —— 步骤 8 失败降级（01 §5）
        result.mark(ComponentState("llm", "degraded", str(exc)[:120]))


# 运行期自愈：页面上补建默认 CHAT 路由后，/healthz 不必等重启。
_LLM_REFRESH_INTERVAL_S = 30.0
_last_llm_refresh: float = 0.0


def refresh_llm_component(result: BootstrapResult, settings: Settings) -> bool:
    """运行期校正 llm 组件状态（≤1 次/30 秒）。

    三条路径：
    1. degraded + 库内已有启用默认 CHAT 路由 → 重探（页面补建路由后自愈）；
    2. ok + 库内已无启用路由 → 直接降级（不再维护陈旧「ok」）；
    3. ok + 库内端点与上次探测的 base_url 不同 → 重探。
    探测超时上限 5s，避免拖慢 /healthz。返回状态是否发生变化。
    """
    global _last_llm_refresh

    comp = result.components.get("llm")
    if comp is None or settings.llm_base_url:
        return False
    now = time.monotonic()
    if now - _last_llm_refresh < _LLM_REFRESH_INTERVAL_S:
        return False
    try:
        endpoint = _db_chat_endpoint()
    except Exception:  # noqa: BLE001 —— 探测失败保持原状态
        return False
    _last_llm_refresh = now

    if endpoint is None:
        if comp.status == "ok":
            comp.status = "degraded"
            comp.detail = "库内已无启用的默认 CHAT 路由（模型或路由被停用/删除）"
            return True
        return False

    if comp.status == "ok":
        current = (comp.client or {}).get("base_url") if isinstance(
            comp.client, dict) else None
        if current == endpoint[0]:
            return False

    before = (comp.status, comp.detail)
    init_model_registry(settings, result, timeout_s=min(settings.llm_timeout_s, 5.0))
    after = result.components.get("llm")
    return after is not None and (after.status, after.detail) != before


# ---------------------------------------------------------------------------
# 组合入口
# ---------------------------------------------------------------------------

def run_bootstrap(settings: Settings | None = None) -> BootstrapResult:
    """步骤 1~8 顺序装配；3/4 失败抛 FatalBootstrapError（进程退出非零）。"""
    settings = settings or get_settings()
    result = BootstrapResult()

    # 1 load_config
    # 2 setup_logging_tracing
    setup_logging(settings.log_level)
    # 3 init_db_engine —— FatalBootstrapError 直接向上抛，由进程入口 sys.exit(1)
    init_db_engine(settings, result)
    # 4 init_redis
    init_redis(settings, result)
    # 5~8 degraded 继续
    init_storage(settings, result)
    init_graph_driver(settings, result)
    init_vector_store(settings, result)
    init_model_registry(settings, result)
    return result
