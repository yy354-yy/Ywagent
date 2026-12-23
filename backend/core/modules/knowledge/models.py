"""knowledge 域 ORM 模型（映射 m2_0002_knowledge；06 §8）。

- knowledge_document / document_version（任务卡压缩状态机
  UPLOADED/PARSING/CHUNKING/INDEXING/PUBLISHED/FAILED/MANUAL_REVIEW/DEPRECATED
  + process_step）/ chunk / chunk_term / knowledge_set / knowledge_set_member。
- active_document_id 可空激活键：每文档至多一个活动版本（06 §8.1 R1）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Integer, JSON, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow

# document_version 状态机（任务卡压缩口径；04 §8）
DOCUMENT_VERSION_STATUSES: tuple[str, ...] = (
    "UPLOADED", "PARSING", "CHUNKING", "INDEXING",
    "PUBLISHED", "FAILED", "MANUAL_REVIEW", "DEPRECATED",
)


class KnowledgeBase(DeclarativeBase):
    pass


class KnowledgeDocument(KnowledgeBase):
    """knowledge_document（06 §8.1）。"""

    __tablename__ = "knowledge_document"

    doc_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    title: Mapped[str] = mapped_column(String(512))
    doc_type: Mapped[str] = mapped_column(String(16))    # PDF/WORD/EXCEL/HTML/MD/WIKI/CASE
    source: Mapped[str] = mapped_column(String(16))      # UPLOAD/WIKI_SYNC/CASE_REVIEW
    external_ref: Mapped[str | None] = mapped_column(String(160))  # 外部对象唯一键（M3-04）
    owner_org: Mapped[str | None] = mapped_column(String(128))
    current_version_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")  # ACTIVE/DISABLED
    environments_json: Mapped[dict | None] = mapped_column(JSON)
    content_json: Mapped[dict | None] = mapped_column(JSON)  # 案例入库字段
    deleted_at: Mapped[datetime | None] = mapped_column()
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class DocumentVersion(KnowledgeBase):
    """document_version（06 §8.2；压缩状态机 + process_step）。"""

    __tablename__ = "document_version"

    doc_version_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    document_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    minio_key: Mapped[str | None] = mapped_column(String(256))
    file_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="UPLOADED")
    process_step: Mapped[str | None] = mapped_column(String(8))  # PARSE/CHUNK/INDEX
    parse_meta_json: Mapped[dict | None] = mapped_column(JSON)
    active_document_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    index_vector_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    index_keyword_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    embedding_collection: Mapped[str | None] = mapped_column(String(64))
    error_summary: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column()
    deprecated_at: Mapped[datetime | None] = mapped_column()
    deprecate_reason: Mapped[str | None] = mapped_column(String(32))
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class Chunk(KnowledgeBase):
    """chunk（06 §8.3；seq/parent_chunk_id 任务卡列名）。"""

    __tablename__ = "chunk"

    chunk_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_version_id: Mapped[int] = mapped_column(BigInteger)
    seq: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    parent_chunk_id: Mapped[int | None] = mapped_column(BigInteger)
    section_path: Mapped[str | None] = mapped_column(String(256))
    page_no: Mapped[int | None] = mapped_column(Integer)
    lexemes: Mapped[str | None] = mapped_column(Text)
    vector_state: Mapped[str] = mapped_column(String(16), default="PENDING")
    token_count: Mapped[int | None] = mapped_column(Integer)
    index_version: Mapped[str | None] = mapped_column(String(32))
    embedding_collection: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ChunkTerm(KnowledgeBase):
    """chunk_term（06 §8.3a；PK(chunk_id, term)，精确匹配通道）。"""

    __tablename__ = "chunk_term"

    chunk_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    term: Mapped[str] = mapped_column(String(256), primary_key=True)
    term_kind: Mapped[str] = mapped_column(String(16), default="OTHER")


class KnowledgeCategory(KnowledgeBase):
    """知识库分类字典（M4-64）：分类只能从字典里选，不能随手输入新分类。"""

    __tablename__ = "knowledge_category"

    category_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class KnowledgeSet(KnowledgeBase):
    """knowledge_set（06 §8.4；name unique，检索策略收口 retriever_config_json）。

    M4-64：分类改为字典引用（category_id → knowledge_category）；`category`
    保留为分类名的冗余快照（列表/搜索少一次 join）。`grade` 列已废弃，
    不再读写（历史值保留，避免无意义的数据丢失）。
    """

    __tablename__ = "knowledge_set"

    ks_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(256), unique=True)
    category: Mapped[str | None] = mapped_column(String(64))
    category_id: Mapped[int | None] = mapped_column(BigInteger)
    grade: Mapped[str] = mapped_column(String(16), default="INTERNAL")
    retriever_config_json: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class KnowledgeSetMember(KnowledgeBase):
    """knowledge_set_member（06 §8.5；挂 document_version_id，移除=REMOVED）。"""

    __tablename__ = "knowledge_set_member"

    member_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ks_id: Mapped[int] = mapped_column(BigInteger)
    document_version_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")  # ACTIVE/REMOVED
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class KnowledgePipeline(KnowledgeBase):
    """knowledge_pipeline（m4_0033；知识流水线配置）。"""

    __tablename__ = "knowledge_pipeline"

    pipeline_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str | None] = mapped_column(String(512))
    model_route_key: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    policy_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class KnowledgePipelineRun(KnowledgeBase):
    """knowledge_pipeline_run（m4_0033；流水线运行记录 + 决策快照）。"""

    __tablename__ = "knowledge_pipeline_run"

    run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    pipeline_id: Mapped[int] = mapped_column(BigInteger)
    pipeline_revision: Mapped[int] = mapped_column(BigInteger, default=1)
    document_id: Mapped[int] = mapped_column(BigInteger)
    doc_version_id: Mapped[int] = mapped_column(BigInteger)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    parent_run_id: Mapped[int | None] = mapped_column(BigInteger)
    generation: Mapped[int] = mapped_column(BigInteger, default=1)
    trigger: Mapped[str] = mapped_column(String(16), default="UPLOAD")
    status: Mapped[str] = mapped_column(String(16), default="RUNNING")
    stage: Mapped[str] = mapped_column(String(16), default="UPLOAD")
    model_route_key: Mapped[str | None] = mapped_column(String(64))
    decision_json: Mapped[dict] = mapped_column(JSON, default=dict)
    chunk_config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_summary: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(default=utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column()
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class KnowledgeCleanStrategy(KnowledgeBase):
    """knowledge_clean_strategy（M4-39；可维护的文档清洗 / 语义分段策略）。

    steps_json 为**有序**步骤数组，逐条作用于解析后的章节文本：
    NORMALIZE / HTML_MD / EXCLUDE_LINES / REGEX_REPLACE / LLM_CLEAN / LLM_SPLIT。
    上传文档时按 strategy_id 解析并把 steps 快照写进 document_version.parse_meta_json，
    保证同一版本重跑（reprocess）结果可复现，策略后续修改不影响历史版本。
    """

    __tablename__ = "knowledge_clean_strategy"

    clean_strategy_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str | None] = mapped_column(String(512))
    steps_json: Mapped[list | None] = mapped_column(JSON, default=list)
    # LLM 步骤失败时的处理：FALLBACK=保留规则清洗结果继续入库；FAIL=整篇失败可重试
    llm_failure_policy: Mapped[str] = mapped_column(String(16), default="FALLBACK")
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")  # ACTIVE/DISABLED
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
