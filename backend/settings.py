"""全局配置装配（backend/settings.py）。

OPS_* 环境变量 → Pydantic Settings；全部字段可选、带默认值，
保证本机无外部依赖也能启动（缺失的连接目标走 bootstrap degraded 降级，
只有 DB/Redis 在「配置了 DSN 且连接失败」时才按 01 §5 策略退出非零）。
"""

from __future__ import annotations

import logging
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# 仅供本地开发/测试的默认密钥；非 dev 环境启动时会被拒绝（P0-2）。
DEV_JWT_SECRET = "dev-only-jwt-secret-NOT-FOR-PRODUCTION"
DEV_MASTER_KEY = "dev-only-master-key-NOT-FOR-PRODUCTION"
_DEV_ENVS = frozenset({"dev", "development", "local", "test"})


class Settings(BaseSettings):
    """全局设置（README §4.3：环境变量前缀 OPS_）。"""

    model_config = SettingsConfigDict(
        env_prefix="OPS_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "yw-agent"
    # --- 步骤 3/4：主库 / Redis（失败且已配置 → 退出非零） ---
    db_dsn: str | None = None            # OPS_DB_DSN
    db_echo: bool = False
    # 连接级超时（PG 系：Kingbase/PostgreSQL；0 = 不限制）。
    # 现场教训：无 lock_timeout 时，`SELECT ... FOR UPDATE` 一旦等锁就干等，
    # 表现为「任务一直执行中」且日志无输出。
    db_statement_timeout_ms: int = 300000   # OPS_DB_STATEMENT_TIMEOUT_MS（5 分钟）
    db_lock_timeout_ms: int = 5000          # OPS_DB_LOCK_TIMEOUT_MS（5 秒）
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
    # --- 运行环境与密钥策略（P0-2）---
    # OPS_ENV：dev/development/local/test 视为本地开发模式；其余（prod/staging 等）为非 dev，
    # 检测到开发默认 OPS_JWT_SECRET / OPS_MASTER_KEY 时配置校验直接失败（拒绝启动）。
    env: str = "dev"
    # --- 安全（M0-ID-03/04/05）---
    # JWT 签名密钥（OPS_JWT_SECRET）。默认值仅供本地开发/测试，不可用于生产环境。
    jwt_secret: str = DEV_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_min: int = 15            # 访问令牌有效期（03 §12）
    access_token_renew_threshold_min: int = 5    # OPS_ACCESS_TOKEN_RENEW_THRESHOLD_MIN；剩余低于该值时滑动续期
    # 凭据加密主密钥（OPS_MASTER_KEY）。默认值仅供本地开发/测试，不可用于生产环境；
    # 生产从环境受保护文件/现场密钥服务注入（03 §12），不与业务库同存。
    master_key: str = DEV_MASTER_KEY
    login_lock_threshold: int = 5                # 连续失败锁定阈值（03 §12）
    login_lock_minutes: int = 15                 # 锁定时长（03 §12）
    # --- 知识检索（M2-KN；02 §4）---
    retrieval_context_max_tokens: int = 4096   # OPS_RETRIEVAL_CONTEXT_MAX_TOKENS：上下文预算
    retrieval_vector_top_k: int = 30           # 向量通道召回量（检索策略缺省，方案 §7.2）
    retrieval_keyword_top_k: int = 30          # 关键词通道召回量
    retrieval_rrf_k: int = 60                  # RRF 融合常数 k
    # BM25 全文检索（Milvus ≥2.5 原生 Function；3.0.7 实测可用）
    # 关闭后关键词通道直接走 chunk_term 近似（旧集合/回滚开关）。
    retrieval_bm25_enabled: bool = True        # OPS_RETRIEVAL_BM25_ENABLED
    # 稀疏倒排检索时丢弃得分最低的该比例词项，降低长尾噪声（Milvus 参数）
    retrieval_bm25_drop_ratio_search: float = 0.2  # OPS_RETRIEVAL_BM25_DROP_RATIO_SEARCH
    # 相关性闸门：精确/关键词通道都没有命中时，向量最高余弦低于该值视为“库内没有相关内容”，
    # 直接返回空结果（不生成引用），避免无关问题被 top-k 硬凑出引用。
    retrieval_min_vector_score: float = 0.4    # OPS_RETRIEVAL_MIN_VECTOR_SCORE
    # 通用精确检索（M4-60）：把查询原文当作短语在分段正文里做子串匹配，
    # 不限于错误码/IP/版本号；关闭后退回“只认登记精确项”的旧行为。
    retrieval_exact_phrase_enabled: bool = True      # OPS_RETRIEVAL_EXACT_PHRASE_ENABLED
    retrieval_exact_phrase_max_chars: int = 64       # 单条短语最大长度（超出只用空格切片）
    retrieval_exact_phrase_top_k: int = 10           # 短语通道召回量（过多会挤占融合权重）
    # 重排（M4-61）：RRF 融合后用 RERANK 路由对候选精排。默认开启；路由未配置/服务异常
    # 时自动降级为 RRF 顺序（degraded=rerank:*），不影响检索可用性。
    retrieval_rerank_enabled: bool = True            # OPS_RETRIEVAL_RERANK_ENABLED
    retrieval_rerank_top_n: int = 8                  # OPS_RETRIEVAL_RERANK_TOP_N：重排后保留条数
    retrieval_rerank_candidates: int = 20            # OPS_RETRIEVAL_RERANK_CANDIDATES：送排候选上限（控制耗时）
    # --- 可观测性 ---
    log_level: str = "INFO"
    metrics_enabled: bool = True
    # --- 出站白名单（02 §11；M2-AG-06 TABLE 连接器与 HTTP 数据源共用）---
    # JSON: {"DATASOURCE": ["10.0.0.0/8", "192.168.0.0/16"]}；空表示私网一律拒绝。
    egress_private_allow: str = ""
    # 平台内部组件主机名（逗号分隔）；这些主机上的任何出站连接直接拒绝。
    egress_internal_hosts: str = ""
    # --- M4-55 工单域开关 ---
    # 平台定位为「接收上游信息 → 归并 → 根因分析」，不承担下发工单。
    # False（默认）：不自动建单、不投递 TICKET、智能体不提供工单工具；
    # True：恢复旧行为（兼容历史部署与回滚）。
    ticket_domain_enabled: bool = False
    # --- 生成边界（M2-AG-09；02 §1.7）---
    # 解释文本禁用短语（逗号分隔，子串匹配）；命中即回退结构化摘要。
    output_guard_banned_phrases: str = "根因准确率,置信度,已确认根因是,根因就是"

    @model_validator(mode="after")
    def _validate_secret_policy(self) -> "Settings":
        """密钥策略（P0-2）：本地 dev 允许默认密钥并显式告警；非 dev 禁止 dev 默认密钥。"""
        env_name = (self.env or "dev").strip().lower()
        jwt_secret = (self.jwt_secret or "").strip()
        master_key = (self.master_key or "").strip()
        if env_name in _DEV_ENVS:
            if master_key == DEV_MASTER_KEY:
                logger.warning(
                    "OPS_MASTER_KEY 仍为开发默认值：仅限本地开发/测试；"
                    "非 dev 环境将拒绝启动，现存密文需重加密后再轮换"
                )
            return self
        if not jwt_secret or jwt_secret == DEV_JWT_SECRET:
            raise ValueError(
                f"非 dev 环境（OPS_ENV={self.env}）禁止使用开发默认 OPS_JWT_SECRET，"
                "请配置随机密钥"
            )
        if not master_key or master_key == DEV_MASTER_KEY:
            raise ValueError(
                f"非 dev 环境（OPS_ENV={self.env}）禁止使用开发默认 OPS_MASTER_KEY，"
                "请配置受保护主密钥"
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程级单例 Settings（bootstrap 步骤 1 load_config）。"""
    return Settings()
