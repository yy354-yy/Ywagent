"""全局配置装配（backend/settings.py）。

OPS_* 环境变量 → Pydantic Settings；全部字段可选、带默认值，
保证本机无外部依赖也能启动（缺失的连接目标走 bootstrap degraded 降级，
只有 DB/Redis 在「配置了 DSN 且连接失败」时才按 01 §5 策略退出非零）。
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局设置（README §4.3：环境变量前缀 OPS_）。"""

    model_config = SettingsConfigDict(
        env_prefix="OPS_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "yw-agent"
    # --- 步骤 3/4：主库 / Redis（失败且已配置 → 退出非零） ---
    db_dsn: str | None = None            # OPS_DB_DSN
    db_echo: bool = False
    redis_url: str | None = None         # OPS_REDIS_URL
    sse_buffer_ttl_s: int = 3600         # OPS_SSE_BUFFER_TTL_S；SSE Stream 缓冲过期（默认 1h）
    # --- 步骤 5~8：MinIO / Neo4j / Milvus / 模型服务（失败 → degraded 继续） ---
    minio_endpoint: str | None = None    # OPS_MINIO_ENDPOINT
    minio_access_key: str | None = None
    minio_secret_key: str | None = None
    minio_bucket: str = "ops-artifacts"
    neo4j_uri: str | None = None         # OPS_NEO4J_URI
    neo4j_user: str = "neo4j"
    neo4j_password: str | None = None
    milvus_uri: str | None = None        # OPS_MILVUS_URI
    llm_base_url: str | None = None      # OPS_LLM_BASE_URL（模型地址可配：DB 或环境变量兜底）
    llm_api_key: str | None = None
    llm_model: str | None = None         # OPS_LLM_MODEL（env 兜底路由的模型名）
    llm_timeout_s: int = 60
    # Embedding 路由（知识库索引/向量检索；缺省回落 LLM 地址与密钥）
    embed_base_url: str | None = None    # OPS_EMBED_BASE_URL
    embed_api_key: str | None = None     # OPS_EMBED_API_KEY
    embed_model: str | None = None       # OPS_EMBED_MODEL
    embed_batch_size: int = 10           # OPS_EMBED_BATCH_SIZE：单次 /embeddings 的最大条数
    model_breaker_threshold: int = 5     # 连续失败 N 次 → 熔断（M0-MG-02）
    model_breaker_cooldown_s: int = 60   # 熔断 OPEN 冷却秒数，冷却后半开放行探测
    # 模型输出护栏（决策层改造）：route.max_tokens 未配置时的兜底输出上限，
    # 防止上游无界输出（审计 P1-11；chat/chat_stream 四通道统一生效）。
    llm_max_tokens_default: int = 2048   # OPS_LLM_MAX_TOKENS_DEFAULT
    # --- 安全（M0-ID-03/04/05）---
    # JWT 签名密钥（OPS_JWT_SECRET）。默认值仅供本地开发/测试，不可用于生产环境。
    jwt_secret: str = "dev-only-jwt-secret-NOT-FOR-PRODUCTION"
    jwt_algorithm: str = "HS256"
    access_token_expire_min: int = 15            # 访问令牌有效期（03 §12）
    # 凭据加密主密钥（OPS_MASTER_KEY）。默认值仅供本地开发/测试，不可用于生产环境；
    # 生产从环境受保护文件/现场密钥服务注入（03 §12），不与业务库同存。
    master_key: str = "dev-only-master-key-NOT-FOR-PRODUCTION"
    login_lock_threshold: int = 5                # 连续失败锁定阈值（03 §12）
    login_lock_minutes: int = 15                 # 锁定时长（03 §12）
    # --- 知识检索（M2-KN；02 §4）---
    retrieval_context_max_tokens: int = 4096   # OPS_RETRIEVAL_CONTEXT_MAX_TOKENS：上下文预算
    retrieval_vector_top_k: int = 30           # 向量通道召回量（检索策略缺省，方案 §7.2）
    retrieval_keyword_top_k: int = 30          # 关键词通道召回量
    retrieval_rrf_k: int = 60                  # RRF 融合常数 k
    # 相关性闸门：精确/关键词通道都没有命中时，向量最高余弦低于该值视为“库内没有相关内容”，
    # 直接返回空结果（不生成引用），避免无关问题被 top-k 硬凑出引用。
    retrieval_min_vector_score: float = 0.4    # OPS_RETRIEVAL_MIN_VECTOR_SCORE
    # --- 可观测性 ---
    log_level: str = "INFO"
    metrics_enabled: bool = True
    # --- 出站白名单（02 §11；M2-AG-06 TABLE 连接器与 HTTP 数据源共用）---
    # JSON: {"DATASOURCE": ["10.0.0.0/8", "192.168.0.0/16"]}；空表示私网一律拒绝。
    egress_private_allow: str = ""
    # 平台内部组件主机名（逗号分隔）；这些主机上的任何出站连接直接拒绝。
    egress_internal_hosts: str = ""
    # --- 生成边界（M2-AG-09；02 §1.7）---
    # 解释文本禁用短语（逗号分隔，子串匹配）；命中即回退结构化摘要。
    output_guard_banned_phrases: str = "根因准确率,置信度,已确认根因是,根因就是"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程级单例 Settings（bootstrap 步骤 1 load_config）。"""
    return Settings()
