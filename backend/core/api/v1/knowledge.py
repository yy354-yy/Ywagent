"""知识域 REST 端点（M2-KN-02/03/04；07 §2）——Router 只做参数校验与 Service 调用。

- POST   /api/v1/knowledge/documents            multipart 上传（原件入 MinIO + 建版本 UPLOADED → q.document）
- GET    /api/v1/knowledge/documents            列表 + 状态
- POST   /api/v1/knowledge/documents/{id}/reprocess   失败/等待配置重试（重新入队）
- POST   /api/v1/knowledge/documents/{id}/deprecate   下架（版本 DEPRECATED + outbox VECTOR_PURGE）
- POST   /api/v1/knowledge/search               三通道检索（knowledge:read）
权限码：knowledge:manage / knowledge:read（shared/security/permissions.py 已登记）。
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel, Field

from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security.deps import AuthContext, require_permission

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

_SVC_PROXY = None


def _svc():
    global _SVC_PROXY
    if _SVC_PROXY is None:
        from backend.core.modules.knowledge.service import KnowledgeService

        _SVC_PROXY = KnowledgeService()
    return _SVC_PROXY


class SearchIn(BaseModel):
    """检索请求体（07 §2）。"""

    knowledge_set_ids: list[int] = Field(min_length=1)
    query: str = Field(min_length=1, max_length=2048)
    top_k: int = Field(default=8, ge=1, le=50)


class DeprecateIn(BaseModel):
    """下架请求体。"""

    reason: str = Field(default="DELISTED", max_length=32)


class WikiSourceIn(BaseModel):
    """Wiki 同步源新建（M3-04）。"""

    name: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=1, max_length=512)
    space_key: str = Field(min_length=1, max_length=128)
    knowledge_set_ids: list[int] = Field(default_factory=list)
    credential_ref: int | None = None


class WikiSourcePatch(BaseModel):
    """Wiki 同步源更新（仅提交的字段生效；expected_revision 做 CAS）。"""

    name: str | None = Field(default=None, max_length=128)
    base_url: str | None = Field(default=None, max_length=512)
    space_key: str | None = Field(default=None, max_length=128)
    knowledge_set_ids: list[int] | None = None
    credential_ref: int | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class WikiStatusIn(BaseModel):
    """Wiki 源启停。"""

    status: str = Field(max_length=16)
    expected_revision: int | None = Field(default=None, ge=1)


class CaseIngestIn(BaseModel):
    """已复核案例入库（可选知识集）。"""

    knowledge_set_ids: list[int] = Field(default_factory=list)


# ---- 知识集 CRUD（06 §8.4；前端表单交互） ------------------------------------
class KnowledgeSetIn(BaseModel):
    """新建知识库：名称 + 分类/分级 + 检索策略（策略键见 GET /sets/policy-fields）。"""

    name: str = Field(min_length=1, max_length=256)
    category: str | None = Field(default=None, max_length=64)
    grade: str = Field(default="INTERNAL", max_length=16)
    retriever_config: dict | None = None


class KnowledgeSetPatch(BaseModel):
    """更新知识库（仅提交字段生效；expected_revision 做 CAS）。"""

    name: str | None = Field(default=None, max_length=256)
    category: str | None = Field(default=None, max_length=64)
    grade: str | None = Field(default=None, max_length=16)
    retriever_config: dict | None = None
    status: str | None = Field(default=None, max_length=16)
    expected_revision: int | None = Field(default=None, ge=1)


class KnowledgeSetMemberIn(BaseModel):
    """挂载文档版本到知识集。"""

    document_version_id: int = Field(ge=1)


class ChunkConfigBody(BaseModel):
    """分段配置（模式/分隔符/块大小/重叠）。范围校验由 pipeline.normalize 统一做。"""

    mode: str = Field(default="PARENT_CHILD")
    separator_preset: str = Field(default="PARAGRAPH")
    separator: str | None = None
    chunk_size: int = Field(default=128, ge=0)
    overlap: int = Field(default=0, ge=0)
    parent_size: int = Field(default=512, ge=0)


# ---- 知识加工策略（M4-39）：清洗 / 语义分段策略库 -----------------------------
class CleanStrategyIn(BaseModel):
    """新建清洗策略：名称 + 有序步骤 + LLM 失败策略。"""

    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    steps: list[dict] = Field(default_factory=list)
    llm_failure_policy: str = Field(default="FALLBACK", max_length=16)


class CleanStrategyPatch(BaseModel):
    """更新清洗策略（仅提交字段生效；expected_revision 做 CAS）。"""

    name: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    steps: list[dict] | None = None
    llm_failure_policy: str | None = Field(default=None, max_length=16)
    status: str | None = Field(default=None, max_length=16)
    expected_revision: int | None = Field(default=None, ge=1)


class CleanPreviewIn(BaseModel):
    """策略试运行：样本文本 + 草稿步骤或已保存的 strategy_id。"""

    text: str = Field(min_length=1, max_length=50000)
    steps: list[dict] | None = None
    strategy_id: int | None = Field(default=None, ge=1)
    llm_failure_policy: str | None = Field(default=None, max_length=16)


class DocumentCleanConfigBody(BaseModel):
    """版本级清洗配置（内置枚举或策略库引用）。"""

    strategy: str = Field(default="STANDARD", max_length=16)
    strategy_id: int | None = Field(default=None, ge=1)
    custom_rules: list[dict] | None = None
    exclude_patterns: list[str] | None = None


def _operator(user: AuthContext) -> str:
    return user.username or "api"


def _parse_ks_ids(raw: str) -> list[int]:
    """解析 upload 表单的 knowledge_set_ids：兼容 "1,2" 与 JSON 数组 "[1,2]"。

    表单字段本身是字符串（multipart），前端历史上两种写法都出现过；
    统一在此宽容解析，避免把 "[1,2]" 当成空列表导致成员未挂载。
    """
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            out: list[int] = []
            for item in parsed:
                try:
                    out.append(int(str(item).strip()))
                except (TypeError, ValueError):
                    continue
            return out
    return [int(x) for x in text.split(",") if x.strip().isdigit()]


@router.post("/documents")
def upload_document(
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    owner_org: str | None = Form(default=None),
    knowledge_set_ids: str = Form(default=""),   # 逗号分隔
    chunk_config: str = Form(default=""),       # JSON 字符串；空 = 默认父子分段
    clean_config: str = Form(default=""),       # JSON；空 = 默认标准清洗
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """multipart 上传：文件入 MinIO 原件桶 + 建 UPLOADED 版本 → q.document 管道。"""
    data = file.file.read()
    if not data:
        from backend.shared.common.errors import ApiError

        raise ApiError("COMMON-0422", details={"field": "file", "reason": "empty file"})
    ks_ids = _parse_ks_ids(knowledge_set_ids)
    parsed_config: dict | None = None
    if chunk_config.strip():
        from backend.shared.common.errors import ApiError

        try:
            parsed_config = json.loads(chunk_config)
        except json.JSONDecodeError as exc:
            raise ApiError("COMMON-0422", details={
                "field": "chunk_config", "reason": "invalid_json"}) from exc
        if not isinstance(parsed_config, dict):
            raise ApiError("COMMON-0422", details={
                "field": "chunk_config", "reason": "must be object"})
    parsed_clean: dict | None = None
    if clean_config.strip():
        from backend.shared.common.errors import ApiError

        try:
            parsed_clean = json.loads(clean_config)
        except json.JSONDecodeError as exc:
            raise ApiError("COMMON-0422", details={
                "field": "clean_config", "reason": "invalid_json"}) from exc
        if not isinstance(parsed_clean, dict):
            raise ApiError("COMMON-0422", details={
                "field": "clean_config", "reason": "must be object"})

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().upload_document(
            current_session(), filename=file.filename or "upload.md", data=data,
            title=title, owner_org=owner_org, knowledge_set_ids=ks_ids,
            created_by=user.username or "api", chunk_config=parsed_config,
            clean_config=parsed_clean,
        )

    return {"data": _run()}


@router.get("/chunk-options")
def get_chunk_options(
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """分段向导选项 + 清洗策略选项：模式说明、分隔符预设、默认值与取值约束。"""
    from backend.core.modules.knowledge.pipeline import clean_options

    data = _svc().chunk_options()
    data["clean"] = clean_options()
    return {"data": data}


@router.get("/clean-strategies")
def list_clean_strategies(
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """知识加工策略列表（含步骤摘要，供上传向导下拉）。"""

    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc().list_clean_strategies(current_session())

    return {"data": _run()}


@router.get("/clean-strategies/options")
def clean_strategy_options(
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """策略编辑器选项：步骤类型、可用对话模型路由、LLM 失败策略。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().clean_strategy_options(current_session())

    return {"data": _run()}


@router.post("/clean-strategies/preview")
def preview_clean_strategy(
    body: CleanPreviewIn,
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """策略试运行（不入库）：返回每步字符变化、分段结果与警告。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().preview_clean(
            current_session(), text=body.text, steps=body.steps,
            strategy_id=body.strategy_id,
            llm_failure_policy=body.llm_failure_policy,
        )

    return {"data": _run()}


@router.post("/clean-strategies")
def create_clean_strategy(
    body: CleanStrategyIn,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """新建清洗策略。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().create_clean_strategy(
            current_session(), name=body.name, description=body.description,
            steps=body.steps, llm_failure_policy=body.llm_failure_policy,
            created_by=user.username or "api",
        )

    return {"data": _run()}


@router.get("/clean-strategies/{strategy_id}")
def get_clean_strategy(
    strategy_id: int,
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """策略详情。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().get_clean_strategy(current_session(), strategy_id)

    return {"data": _run()}


@router.patch("/clean-strategies/{strategy_id}")
def update_clean_strategy(
    strategy_id: int,
    body: CleanStrategyPatch,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """更新策略（字段级 + revision CAS）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        patch = body.model_dump(exclude_unset=True)
        expected = patch.pop("expected_revision", None)
        return _svc().update_clean_strategy(
            current_session(), strategy_id, patch=patch,
            expected_revision=expected, updated_by=user.username or "api")

    return {"data": _run()}


@router.delete("/clean-strategies/{strategy_id}")
def delete_clean_strategy(
    strategy_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """删除策略（已上传版本使用步骤快照，不受影响）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().delete_clean_strategy(
            current_session(), strategy_id, updated_by=user.username or "api")

    return {"data": _run()}


@router.get("/documents/{doc_version_id}/clean-config")
def get_document_clean_config(
    doc_version_id: int,
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """读取版本清洗配置（内置枚举或策略快照摘要）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().get_clean_config(current_session(), doc_version_id)

    return {"data": _run()}


@router.put("/documents/{doc_version_id}/clean-config")
def update_document_clean_config(
    doc_version_id: int,
    body: DocumentCleanConfigBody,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """修改清洗配置并重新入库（清空旧 chunk/term，重新入队）；仅未发布状态可改。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().update_clean_config(
            current_session(), doc_version_id, body.model_dump(exclude_unset=True),
            created_by=user.username or "api",
        )

    return {"data": _run()}


# ---- jieba 用户词典管理（热加载；运维自助加词不用改代码） ----

@router.get("/userdict")
def list_userdict(
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """列出用户词典条目。"""
    from backend.core.infrastructure.search import read_userdict

    return {"data": {"items": read_userdict()}}


@router.put("/userdict")
def replace_userdict(
    body: dict,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """全量替换用户词典（body.items = [{word, freq?, tag?}]）。"""
    from backend.core.infrastructure.search import write_userdict

    items = body.get("items") or []
    count = write_userdict(items)
    return {"data": {"count": count}}


@router.post("/userdict/words")
def add_userdict_word(
    body: dict,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """追加一个词条（body = {word, freq?, tag?}；已存在则更新词频）。"""
    from backend.core.infrastructure.search import read_userdict, write_userdict

    word = str(body.get("word") or "").strip()
    if not word:
        raise ApiError("COMMON-0422", details={"field": "word", "reason": "required"})
    entries = read_userdict()
    entries = [e for e in entries if e["word"] != word]
    entries.append({"word": word, "freq": str(body.get("freq") or "1000"),
                    "tag": body.get("tag") or "n"})
    write_userdict(entries)
    return {"data": {"word": word, "total": len(entries)}}


@router.delete("/userdict/words/{word}")
def delete_userdict_word(
    word: str,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """删除一个词条。"""
    from backend.core.infrastructure.search import read_userdict, write_userdict

    entries = [e for e in read_userdict() if e["word"] != word]
    write_userdict(entries)
    return {"data": {"deleted": word, "total": len(entries)}}


@router.get("/documents/{doc_version_id}/chunks")
def list_document_chunks(
    doc_version_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    keyword: str | None = Query(default=None, max_length=128),
    grouped: bool = Query(default=False),
    user: AuthContext = Depends(require_permission("knowledge:read")),  # noqa: B008
) -> dict:
    """分段明细（父段/子段 + 正文），供页面查看与人工修改。

    grouped=true：按父段分页的树形结构（父段下挂子段）。
    """

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().list_chunks(
            current_session(), doc_version_id,
            page=page, page_size=page_size, keyword=keyword, grouped=grouped)

    return {"data": _run()}


class ChunkUpdateBody(BaseModel):
    """人工修改分段正文。"""

    content: str = Field(min_length=1, max_length=8000)


@router.patch("/chunks/{chunk_id}")
def update_chunk(
    chunk_id: int,
    body: ChunkUpdateBody,
    user: AuthContext = Depends(require_permission("knowledge:manage")),  # noqa: B008
) -> dict:
    """修改分段正文 → 重新分词/向量化并立即生效（写审计）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().update_chunk(
            current_session(), chunk_id, body.content,
            operator=user.username or "api")

    return {"data": _run()}


@router.get("/documents/{doc_version_id}/chunk-config")
def get_document_chunk_config(
    doc_version_id: int,
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """读取版本分段配置 + 已落库父/子段数量。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().get_chunk_config(current_session(), doc_version_id)

    return {"data": _run()}


@router.put("/documents/{doc_version_id}/chunk-config")
def update_document_chunk_config(
    doc_version_id: int,
    body: ChunkConfigBody,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """修改分段配置并重切（清空旧 chunk/term，重新入队）；仅未发布状态可改。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().update_chunk_config(
            current_session(), doc_version_id, body.model_dump(),
            created_by=user.username or "api",
        )

    return {"data": _run()}


@router.get("/documents")
def list_documents(
    status: str | None = Query(default=None, max_length=24),
    knowledge_set_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """文档列表 + 管道状态（可按知识库过滤，返回所属知识库 id 列表）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().list_documents(
            current_session(), status=status, page=page, page_size=page_size,
            knowledge_set_id=knowledge_set_id)

    data = _run()
    return {"data": data["items"], "page": data["page"],
            "page_size": data["page_size"], "total": data["total"]}


@router.post("/documents/{doc_id}/reprocess")
def reprocess_document(
    doc_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """失败/等待配置（KN-1001 停 INDEXING）重试：重新入队从 process_step 续跑。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().reprocess(current_session(), doc_id,
                                     created_by=user.username or "api")

    return {"data": _run()}


@router.post("/documents/{doc_id}/deprecate")
def deprecate_document(
    doc_id: int,
    body: DeprecateIn | None = None,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """下架：事务内版本 DEPRECATED + outbox(VECTOR_PURGE)；成员表不动。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().deprecate_document(
            current_session(), doc_id,
            reason=body.reason if body else "DELISTED",
            created_by=user.username or "api")

    return {"data": _run()}


@router.post("/documents/{doc_id}/republish")
def republish_document(
    doc_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """重新上架：DEPRECATED 版本重置后重新入队（复用原件与分段）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().republish_document(
            current_session(), doc_id, created_by=user.username or "api")

    return {"data": _run()}


@router.post("/search")
def search_knowledge(
    body: SearchIn,
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """三通道检索（权限裁剪前置：仅成员集内活动版本；授权在 auth 层）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().search(
            current_session(), user.user_id, body.knowledge_set_ids, body.query, body.top_k)

    return {"data": _run()}


@router.get("/attachments/{attachment_id}")
def download_attachment(
    attachment_id: int,
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> Response:
    @transactional()
    def _run() -> bytes:
        from backend.shared.persistence.base import current_session

        return _svc().read_attachment(current_session(), user.user_id, attachment_id)

    return Response(
        _run(), media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="attachment-{attachment_id}"',
                 "Cache-Control": "private, no-store"},
    )


# ---- M3-04 知识库页面 / Wiki 增量同步 / 案例入库 -------------------------------
@router.get("/sets")
def list_knowledge_sets(
    status: str | None = Query(default="ACTIVE", max_length=16),
    include_disabled: bool = Query(default=False),
    keyword: str | None = Query(default=None, max_length=128),
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """知识集列表（附成员数/文档数与引用数；默认只返回 ACTIVE）。"""

    @transactional()
    def _run() -> list:
        from backend.shared.persistence.base import current_session

        return _svc().list_knowledge_sets(
            current_session(), status=status, include_disabled=include_disabled,
            keyword=keyword)

    return {"data": _run()}


@router.get("/sets/policy-fields")
def knowledge_set_policy_fields(
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """检索策略字段目录（类型/默认值/范围），前端据此渲染表单。"""
    return {"data": _svc().retriever_policy_fields()}


@router.post("/sets")
def create_knowledge_set(
    body: KnowledgeSetIn,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """新建知识集：名称唯一，检索策略白名单校验。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().create_knowledge_set(
            current_session(), name=body.name,
            retriever_config=body.retriever_config, created_by=_operator(user),
            owner_user_id=getattr(user, "user_id", None),
            category=body.category, grade=body.grade)

    return {"data": _run()}


@router.get("/sets/{ks_id}")
def get_knowledge_set(
    ks_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """知识集详情（含 ACTIVE 成员文档列表）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().get_knowledge_set(current_session(), ks_id)

    return {"data": _run()}


@router.patch("/sets/{ks_id}")
def update_knowledge_set(
    ks_id: int,
    body: KnowledgeSetPatch,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """更新名称/检索策略/状态；传 expected_revision 时 409 COMMON-1409。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        values = body.model_dump(exclude_unset=True)
        expected = values.pop("expected_revision", None)
        return _svc().update_knowledge_set(
            current_session(), ks_id, values,
            expected_revision=expected, updated_by=_operator(user))

    return {"data": _run()}


@router.delete("/sets/{ks_id}")
def delete_knowledge_set(
    ks_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """删除知识集：有 ACTIVE 成员或仍被助手/Wiki 源引用时 409。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().delete_knowledge_set(
            current_session(), ks_id, deleted_by=_operator(user))

    return {"data": _run()}


@router.get("/sets/{ks_id}/members")
def list_knowledge_set_members(
    ks_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """知识集成员（ACTIVE；带文档与版本状态）。"""

    @transactional()
    def _run() -> list:
        from backend.shared.persistence.base import current_session

        return _svc().list_set_members(current_session(), ks_id)

    return {"data": _run()}


@router.post("/sets/{ks_id}/members")
def add_knowledge_set_member(
    ks_id: int,
    body: KnowledgeSetMemberIn,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """挂载文档版本到知识集（REMOVED 复活 / ACTIVE 幂等）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().add_set_member(
            current_session(), ks_id, body.document_version_id,
            created_by=_operator(user))

    return {"data": _run()}


@router.delete("/sets/{ks_id}/members/{document_version_id}")
def remove_knowledge_set_member(
    ks_id: int,
    document_version_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """从知识集移除（只置成员 REMOVED，不动文档/向量）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().remove_set_member(
            current_session(), ks_id, document_version_id,
            removed_by=_operator(user))

    return {"data": _run()}


@router.get("/wiki-sources")
def list_wiki_sources(
    status: str | None = Query(default=None, max_length=16),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().list_wiki_sources(
            current_session(), status=status, page=page, page_size=page_size)

    data = _run()
    return {"data": data["items"], "page": data["page"],
            "page_size": data["page_size"], "total": data["total"]}


@router.post("/wiki-sources")
def create_wiki_source(
    body: WikiSourceIn,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """新建 Wiki 源：保存前 EgressGuard 出站校验；名称唯一。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().create_wiki_source(
            current_session(), name=body.name, base_url=body.base_url,
            space_key=body.space_key, knowledge_set_ids=body.knowledge_set_ids,
            credential_ref=body.credential_ref, created_by=_operator(user))

    return {"data": _run()}


@router.put("/wiki-sources/{source_id}")
def update_wiki_source(
    source_id: int,
    body: WikiSourcePatch,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """更新源；传 expected_revision 时做乐观锁（冲突 409 COMMON-1409）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        values = body.model_dump(exclude_unset=True)
        expected = values.pop("expected_revision", None)
        return _svc().update_wiki_source(
            current_session(), source_id, values,
            expected_revision=expected, updated_by=_operator(user))

    return {"data": _run()}


@router.post("/wiki-sources/{source_id}/status")
def set_wiki_source_status(
    source_id: int,
    body: WikiStatusIn,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().set_wiki_source_status(
            current_session(), source_id, body.status,
            expected_revision=body.expected_revision, actor=_operator(user))

    return {"data": _run()}


@router.post("/wiki-sources/{source_id}/sync")
def sync_wiki_source(
    source_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """按水位增量同步：只取严格新于水位的页面，重复内容不升版本。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().sync_wiki(
            current_session(), source_id, actor=_operator(user))

    return {"data": _run()}


@router.post("/cases/{review_id}/ingest")
def ingest_review_case(
    review_id: int,
    body: CaseIngestIn | None = None,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """已复核案例入库（doc_type=CASE，source=CASE_REVIEW，external_ref=review:{id}）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().ingest_review_case(
            current_session(), review_id,
            knowledge_set_ids=(body.knowledge_set_ids if body else []),
            created_by=_operator(user))

    return {"data": _run()}
