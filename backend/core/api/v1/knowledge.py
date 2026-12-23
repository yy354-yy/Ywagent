"""知识域 REST 端点（M2-KN-02/03/04；07 §2）——Router 只做参数校验与 Service 调用。

- POST   /api/v1/knowledge/documents            multipart 上传（原件入 MinIO + 建版本 UPLOADED → q.document）
- GET    /api/v1/knowledge/documents            列表 + 状态
- POST   /api/v1/knowledge/documents/{id}/reprocess   失败/等待配置重试；已发布版本则重建索引
- POST   /api/v1/knowledge/vector-index/upgrade      旧集合升级 BM25 schema 并重建该集合版本
- GET    /api/v1/knowledge/vector-index/status       集合结构与 BM25 就绪状态诊断
- POST   /api/v1/knowledge/documents/{id}/deprecate   下架（版本 DEPRECATED + outbox VECTOR_PURGE）
- POST   /api/v1/knowledge/search               三通道检索（knowledge:read）
权限码：knowledge:manage / knowledge:read（shared/security/permissions.py 已登记）。
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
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
    keyword_weight: float | None = Field(default=None, ge=0, le=1)


class DeprecateIn(BaseModel):
    """下架请求体。"""

    reason: str = Field(default="DELISTED", max_length=32)


class CaseIngestIn(BaseModel):
    """已复核案例入库（可选知识集）。"""

    knowledge_set_ids: list[int] = Field(default_factory=list)


# ---- 知识集 CRUD（06 §8.4；前端表单交互） ------------------------------------
class KnowledgeSetIn(BaseModel):
    """新建知识库：名称 + 分类（字典引用）+ 检索策略（策略键见 GET /sets/policy-fields）。"""

    name: str = Field(min_length=1, max_length=256)
    category_id: int | None = Field(default=None, ge=1)
    retriever_config: dict | None = None


class KnowledgeSetPatch(BaseModel):
    """更新知识库（仅提交字段生效；expected_revision 做 CAS）。"""

    name: str | None = Field(default=None, max_length=256)
    category_id: int | None = Field(default=None, ge=1)
    retriever_config: dict | None = None
    status: str | None = Field(default=None, max_length=16)
    expected_revision: int | None = Field(default=None, ge=1)


class KnowledgeCategoryIn(BaseModel):
    """新建知识库分类（字典项）。"""

    name: str = Field(min_length=1, max_length=64)
    sort_order: int = Field(default=0, ge=0, le=9999)


class KnowledgeCategoryPatch(BaseModel):
    """更新分类：改名/排序/启停（仅提交字段生效）。"""

    name: str | None = Field(default=None, max_length=64)
    sort_order: int | None = Field(default=None, ge=0, le=9999)
    status: str | None = Field(default=None, max_length=16)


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


def _parse_config(raw: str, field: str) -> dict | None:
    from backend.shared.common.errors import ApiError

    if not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise ApiError("COMMON-0422", details={"field": field, "reason": "invalid_json"}) from exc
    if not isinstance(value, dict):
        raise ApiError("COMMON-0422", details={"field": field, "reason": "must be object"})
    return value


_PIPELINE_CREATE_FIELDS = {
    "name", "description", "model_route_key", "enabled", "status",
    "is_default", "policy", "policy_json", "clean_config",
}
_PIPELINE_UPDATE_FIELDS = _PIPELINE_CREATE_FIELDS | {"expected_revision"}
_PIPELINE_BODY_ALIASES = {
    "modelRouteKey": "model_route_key",
    "isDefault": "is_default",
    "expectedRevision": "expected_revision",
    "policyJson": "policy_json",
    "cleanConfig": "clean_config",
}


def _normalize_pipeline_body(data: dict) -> dict:
    """请求兼容 camelCase 顶层字段（前端已提交的接口形态）。"""
    out: dict = {}
    for key, value in data.items():
        mapped = _PIPELINE_BODY_ALIASES.get(key, key)
        if mapped in out:
            raise ApiError("COMMON-0422", details={
                "field": mapped, "reason": "duplicate_field"})
        out[mapped] = value
    return out


def _parse_form_positive_int(raw: str, field: str) -> int | None:
    text = (raw or "").strip()
    if not text:
        return None
    if not text.isdigit() or int(text) < 1:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "must_be_positive_integer"})
    return int(text)


def _parse_query_positive_int(raw: str | None, field: str) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if not text.isdigit() or int(text) < 1:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "must_be_positive_integer"})
    return int(text)


def _parse_path_positive_int(raw: str, field: str) -> int:
    text = str(raw).strip()
    if not text.isdigit() or int(text) < 1:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "must_be_positive_integer"})
    return int(text)


def _parse_query_bool(raw: str | None, field: str) -> bool | None:
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    if text in ("true", "1"):
        return True
    if text in ("false", "0"):
        return False
    raise ApiError("COMMON-0422", details={
        "field": field, "reason": "must_be_bool"})


def _validate_expected_revision(value: object, field: str = "expected_revision") -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "must_be_positive_integer"})
    return int(value)


async def _read_json_object(
    request: Request, *, required: bool = True,
) -> dict:
    raw = await request.body()
    if not raw or not raw.strip():
        if required:
            raise ApiError("COMMON-0422", details={
                "field": "body", "reason": "required"})
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ApiError("COMMON-0422", details={
            "field": "body", "reason": "invalid_json"}) from None
    if not isinstance(data, dict):
        raise ApiError("COMMON-0422", details={
            "field": "body", "reason": "must_be_object"})
    return data


def _validate_pipeline_payload(
    data: dict, *, fields: set[str], require_name: bool = False,
) -> dict:
    unknown = sorted(set(data) - fields)
    if unknown:
        raise ApiError("COMMON-0422", details={
            "field": unknown[0], "reason": "unknown_field"})
    if require_name and "name" not in data:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "required"})
    if "name" in data:
        if not isinstance(data["name"], str):
            raise ApiError("COMMON-0422", details={
                "field": "name", "reason": "must_be_string"})
        if not data["name"].strip():
            raise ApiError("COMMON-0422", details={
                "field": "name", "reason": "required"})
        if len(data["name"].strip()) > 128:
            raise ApiError("COMMON-0422", details={
                "field": "name", "reason": "too_long", "max": 128})
    if "description" in data:
        if data["description"] is not None and not isinstance(data["description"], str):
            raise ApiError("COMMON-0422", details={
                "field": "description", "reason": "must_be_string_or_null"})
        if isinstance(data["description"], str) and len(data["description"].strip()) > 512:
            raise ApiError("COMMON-0422", details={
                "field": "description", "reason": "too_long", "max": 512})
    if "model_route_key" in data:
        if data["model_route_key"] is not None and not isinstance(data["model_route_key"], str):
            raise ApiError("COMMON-0422", details={
                "field": "model_route_key", "reason": "must_be_string_or_null"})
        if isinstance(data["model_route_key"], str) and len(data["model_route_key"].strip()) > 64:
            raise ApiError("COMMON-0422", details={
                "field": "model_route_key", "reason": "too_long", "max": 64})
    if "enabled" in data and not isinstance(data["enabled"], bool):
        raise ApiError("COMMON-0422", details={
            "field": "enabled", "reason": "must_be_bool"})
    if "is_default" in data and not isinstance(data["is_default"], bool):
        raise ApiError("COMMON-0422", details={
            "field": "is_default", "reason": "must_be_bool"})
    if "status" in data and data["status"] is not None and not isinstance(data["status"], str):
        raise ApiError("COMMON-0422", details={
            "field": "status", "reason": "must_be_string"})
    for key in ("policy", "policy_json", "clean_config"):
        if key in data and data[key] is not None and not isinstance(data[key], dict):
            raise ApiError("COMMON-0422", details={
                "field": key, "reason": "must_be_object"})
    if ("policy" in data and "policy_json" in data
            and data["policy"] is not None and data["policy_json"] is not None
            and data["policy"] != data["policy_json"]):
        raise ApiError("COMMON-0422", details={
            "field": "policy", "reason": "conflict_with_policy_json"})
    return data


@router.post("/documents/preview")
def preview_upload(file: UploadFile = File(...), chunk_config: str = Form(default=""),
                   clean_config: str = Form(default=""),
                   user: AuthContext = Depends(require_permission("knowledge:manage"))) -> dict:
    from backend.shared.persistence.base import current_session

    chunk = _parse_config(chunk_config, "chunk_config")
    clean = _parse_config(clean_config, "clean_config")

    @transactional()
    def _run() -> dict:
        return _svc().preview_upload(current_session(), file.filename or "upload.md",
                                     file.file.read(), chunk, clean)
    return {"data": _run()}


@router.post("/documents")
def upload_document(
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    owner_org: str | None = Form(default=None),
    knowledge_set_ids: str = Form(default=""),   # 逗号分隔
    chunk_config: str = Form(default=""),       # JSON 字符串；空 = 默认父子分段
    clean_config: str = Form(default=""),       # JSON；空 = 默认标准清洗
    pipeline_id: str = Form(default=""),        # 可选知识流水线 id；空 = 人工上传
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """multipart 上传：文件入 MinIO 原件桶 + 建 UPLOADED 版本 → q.document 管道。"""
    data = file.file.read()
    if not data:
        from backend.shared.common.errors import ApiError

        raise ApiError("COMMON-0422", details={"field": "file", "reason": "empty file"})
    ks_ids = _parse_ks_ids(knowledge_set_ids)
    parsed_config = _parse_config(chunk_config, "chunk_config")
    parsed_clean = _parse_config(clean_config, "clean_config")
    parsed_pipeline_id = _parse_form_positive_int(pipeline_id, "pipeline_id")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().upload_document(
            current_session(), filename=file.filename or "upload.md", data=data,
            # owner_org 由服务端按认证用户组织推导，忽略客户端 owner_org 表单值；
            # 保留 Form 参数仅为兼容旧前端请求。
            title=title, knowledge_set_ids=ks_ids,
            created_by=user.username or "api", chunk_config=parsed_config,
            clean_config=parsed_clean, pipeline_id=parsed_pipeline_id,
            user_id=user.user_id,
        )

    return {"data": _run()}


# ---- 知识流水线（m4_0033） ---------------------------------------------------
@router.get("/pipelines/options")
def pipeline_options(
    user: AuthContext = Depends(require_permission("knowledge:manage", "knowledge:read")),
) -> dict:
    """流水线编辑器选项：可用 CHAT 路由、默认/回退配置、策略边界与枚举。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().pipeline_options(current_session())

    return {"data": _run()}


@router.get("/pipelines")
def list_pipelines(
    user: AuthContext = Depends(require_permission("knowledge:manage", "knowledge:read")),
) -> dict:
    @transactional()
    def _run() -> list[dict]:
        from backend.shared.persistence.base import current_session

        return _svc().list_pipelines(current_session())

    return {"data": _run()}


@router.post("/pipelines")
async def create_pipeline(
    request: Request,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """新建知识流水线（严格校验：未知字段/类型错误/非对象 → COMMON-0422）。"""
    body = await _read_json_object(request, required=True)
    payload = _validate_pipeline_payload(
        _normalize_pipeline_body(body), fields=_PIPELINE_CREATE_FIELDS,
        require_name=True)

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().create_pipeline(
            current_session(), created_by=user.username or "api", **payload)

    return {"data": _run()}


@router.get("/pipelines/runs")
def list_pipeline_runs(
    pipeline_id: str | None = Query(default=None),
    document_id: str | None = Query(default=None),
    doc_version_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    stage: str | None = Query(default=None),
    page: str | None = Query(default=None),
    page_size: str | None = Query(default=None),
    user: AuthContext = Depends(require_permission("knowledge:manage", "knowledge:read")),
) -> dict:
    """流水线运行记录（按文档/版本/流水线/状态/阶段过滤，分页）。"""
    parsed_pipeline_id = _parse_query_positive_int(pipeline_id, "pipeline_id")
    parsed_document_id = _parse_query_positive_int(document_id, "document_id")
    parsed_doc_version_id = _parse_query_positive_int(doc_version_id, "doc_version_id")
    parsed_page = _parse_query_positive_int(page, "page") or 1
    parsed_page_size = _parse_query_positive_int(page_size, "page_size") or 20
    if parsed_page_size > 200:
        raise ApiError("COMMON-0422", details={
            "field": "page_size", "reason": "above_max", "max": 200})
    from backend.core.modules.knowledge.service import (
        PIPELINE_RUN_STAGES,
        PIPELINE_RUN_STATUSES,
    )

    parsed_status = None
    if status is not None and str(status).strip():
        parsed_status = str(status).strip().upper()
        if parsed_status not in PIPELINE_RUN_STATUSES:
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": list(PIPELINE_RUN_STATUSES)})
    parsed_stage = None
    if stage is not None and str(stage).strip():
        parsed_stage = str(stage).strip().upper()
        if parsed_stage not in PIPELINE_RUN_STAGES:
            raise ApiError("COMMON-0422", details={
                "field": "stage", "allowed": list(PIPELINE_RUN_STAGES)})

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().list_pipeline_runs(
            current_session(), pipeline_id=parsed_pipeline_id,
            document_id=parsed_document_id, doc_version_id=parsed_doc_version_id,
            status=parsed_status, stage=parsed_stage,
            page=parsed_page, page_size=parsed_page_size,
            reader_id=user.user_id,
            reader_username=user.username or "api",
        )

    data = _run()
    return {"data": data["items"], "page": data["page"],
            "page_size": data["page_size"], "total": data["total"]}


@router.get("/pipelines/runs/{run_id}")
def get_pipeline_run(
    run_id: str,
    user: AuthContext = Depends(require_permission("knowledge:manage", "knowledge:read")),
) -> dict:
    parsed_run_id = _parse_path_positive_int(run_id, "run_id")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().get_pipeline_run(
            current_session(), parsed_run_id,
            reader_id=user.user_id,
            reader_username=user.username or "api",
        )

    return {"data": _run()}


@router.post("/pipelines/runs/{run_id}/retry")
def retry_pipeline_run(
    run_id: str,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    parsed_run_id = _parse_path_positive_int(run_id, "run_id")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        # 对象级可见性：不可见运行按不存在处理（404），不泄露存在性
        _svc().get_pipeline_run(
            session, parsed_run_id, reader_id=user.user_id,
            reader_username=user.username or "api")
        return _svc().retry_pipeline_run(
            session, parsed_run_id, created_by=user.username or "api")

    return {"data": _run()}


@router.post("/pipelines/runs/{run_id}/replan")
def replan_pipeline_run(
    run_id: str,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    parsed_run_id = _parse_path_positive_int(run_id, "run_id")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        session = current_session()
        _svc().get_pipeline_run(
            session, parsed_run_id, reader_id=user.user_id,
            reader_username=user.username or "api")
        return _svc().replan_pipeline_run(
            session, parsed_run_id, created_by=user.username or "api")

    return {"data": _run()}


@router.get("/pipelines/{pipeline_id}")
def get_pipeline(
    pipeline_id: str,
    user: AuthContext = Depends(require_permission("knowledge:manage", "knowledge:read")),
) -> dict:
    parsed_pipeline_id = _parse_path_positive_int(pipeline_id, "pipeline_id")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().get_pipeline(current_session(), parsed_pipeline_id)

    return {"data": _run()}


@router.put("/pipelines/{pipeline_id}")
async def update_pipeline(
    pipeline_id: str,
    request: Request,
    expected_revision: str | None = Query(default=None),
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """更新知识流水线（部分字段生效；expected_revision CAS 冲突 → COMMON-1409）。"""
    parsed_pipeline_id = _parse_path_positive_int(pipeline_id, "pipeline_id")
    body = await _read_json_object(request, required=True)
    payload = _validate_pipeline_payload(
        _normalize_pipeline_body(body), fields=_PIPELINE_UPDATE_FIELDS)
    body_revision = _validate_expected_revision(payload.pop("expected_revision", None))
    query_revision = _validate_expected_revision(
        _parse_query_positive_int(expected_revision, "expected_revision"))
    if (body_revision is not None and query_revision is not None
            and body_revision != query_revision):
        raise ApiError("COMMON-0422", details={
            "field": "expected_revision",
            "reason": "conflict_between_query_and_body"})
    revision = body_revision if body_revision is not None else query_revision
    if revision is None:
        raise ApiError("COMMON-0422", details={
            "field": "expected_revision", "reason": "required"})
    if not payload:
        raise ApiError("COMMON-0422", details={
            "field": "pipeline", "reason": "empty"})

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().update_pipeline(
            current_session(), parsed_pipeline_id, patch=payload,
            expected_revision=revision, updated_by=user.username or "api")

    return {"data": _run()}


@router.delete("/pipelines/{pipeline_id}")
def delete_pipeline(
    pipeline_id: str,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """删除非默认且未被任何运行引用的知识流水线（无物理外键，服务层保护）。"""
    parsed_pipeline_id = _parse_path_positive_int(pipeline_id, "pipeline_id")

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().delete_pipeline(
            current_session(), parsed_pipeline_id,
            deleted_by=user.username or "api")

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

        _svc().require_document_access(current_session(), user.user_id, doc_version_id)
        return _svc().get_clean_config(current_session(), doc_version_id)

    return {"data": _run()}


@router.get("/documents/{doc_version_id}/clean-result")
def get_document_clean_result(
    doc_version_id: int,
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """清洗结果回看：章节文本快照（旧文档回落为父段拼接）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        _svc().require_document_access(current_session(), user.user_id, doc_version_id)
        return _svc().get_clean_result(current_session(), doc_version_id)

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

        _svc().require_document_access(current_session(), user.user_id, doc_version_id)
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

        _svc().require_document_access(current_session(), user.user_id, doc_version_id)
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
    user: AuthContext = Depends(require_permission("knowledge:manage", "knowledge:read")),
) -> dict:
    """文档列表 + 管道状态（可按知识库过滤，返回所属知识库 id 列表）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().list_documents(
            current_session(), status=status, page=page, page_size=page_size,
            knowledge_set_id=knowledge_set_id,
            reader_id=None if "knowledge:manage" in user.permission_codes else user.user_id)

    data = _run()
    return {"data": data["items"], "page": data["page"],
            "page_size": data["page_size"], "total": data["total"]}


@router.post("/documents/{doc_id}/reprocess")
async def reprocess_document(
    doc_id: int,
    request: Request,
    replan: str | None = Query(default=None),
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """失败/等待配置（KN-1001 停 INDEXING）重试：重新入队从 process_step 续跑。

    流水线文档默认复用 parse_meta_json 中的决策快照；可用查询参数
    `replan=true` 或 JSON 体 {"replan": true} 强制清空分段并重新 LLM 规划。
    """
    body = await _read_json_object(request, required=False)
    unknown = sorted(set(body) - {"replan"})
    if unknown:
        raise ApiError("COMMON-0422", details={
            "field": unknown[0], "reason": "unknown_field"})
    body_replan = body.get("replan")
    if "replan" in body and not isinstance(body_replan, bool):
        raise ApiError("COMMON-0422", details={
            "field": "replan", "reason": "must_be_bool"})
    query_replan = _parse_query_bool(replan, "replan")
    if (body_replan is not None and query_replan is not None
            and body_replan != query_replan):
        raise ApiError("COMMON-0422", details={
            "field": "replan", "reason": "conflict_between_query_and_body"})
    do_replan = bool(body_replan if body_replan is not None
                     else (query_replan if query_replan is not None else False))

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().reprocess(current_session(), doc_id,
                                created_by=user.username or "api",
                                replan=do_replan)

    return {"data": _run()}


@router.get("/vector-index/status")
def vector_index_status(
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """向量集合诊断：是否存在、BM25 是否就绪、Milvus 行数与库里 DONE 分段是否漂移。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().vector_index_status(current_session())

    return {"data": _run()}


@router.post("/vector-index/upgrade")
def upgrade_vector_index(
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """旧集合升级：删集合重建 BM25 schema，并把该集合内版本全部重新入队。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().upgrade_vector_index(
            current_session(), created_by=user.username or "api")

    return {"data": _run()}


# ---- Milvus 集合快照（重切/批量重建前安全网；Milvus 3.0 Snapshots） ----

@router.get("/vector-index/snapshots")
def list_vector_snapshots(
    collection: str = Query(default=None, max_length=128),
    user: AuthContext = Depends(require_permission("knowledge:read")),
) -> dict:
    """列出集合快照；不带 collection 参数时列出全部。"""
    from backend.core.infrastructure.milvus import MilvusVectorStore

    if collection:
        return {"data": {"items": MilvusVectorStore(collection).snapshot_list()}}
    # 全量列举：需要 MilvusClient 无集合参数的 list_snapshots
    from backend.core.infrastructure.milvus.store import MilvusVectorStore as _M

    client = _M("dummy")._client()
    out = client.list_snapshots()
    items = out.get("snapshots") if isinstance(out, dict) else (out or [])
    return {"data": {"items": items}}


@router.post("/vector-index/snapshots")
def create_vector_snapshot(
    body: dict,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """创建集合快照（body = {collection, name?, description?}；name 缺省自动生成）。"""
    import time as _time

    from backend.core.infrastructure.milvus import MilvusVectorStore

    collection = str(body.get("collection") or "").strip()
    if not collection:
        raise ApiError("COMMON-0422", details={"field": "collection", "reason": "required"})
    name = str(body.get("name") or "").strip() or (
        f"snap_{collection}_{int(_time.time())}")
    desc = str(body.get("description") or "")
    MilvusVectorStore(collection).snapshot_create(name, desc)
    return {"data": {"snapshot": name, "collection": collection}}


@router.post("/vector-index/snapshots/restore")
def restore_vector_snapshot(
    body: dict,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """快照恢复到目标集合（异步作业；body = {snapshot, source_collection, target_collection}）。"""
    from backend.core.infrastructure.milvus import MilvusVectorStore

    snapshot = str(body.get("snapshot") or "").strip()
    source = str(body.get("source_collection") or "").strip()
    target = str(body.get("target_collection") or "").strip()
    if not (snapshot and source and target):
        raise ApiError("COMMON-0422", details={
            "reason": "required", "missing": [
                k for k, v in (("snapshot", snapshot), ("source_collection", source),
                               ("target_collection", target)) if not v]})
    info = MilvusVectorStore(source).snapshot_restore(snapshot, target)
    return {"data": info}


@router.delete("/vector-index/snapshots/{name}")
def drop_vector_snapshot(
    name: str,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """删除快照。"""
    from backend.core.infrastructure.milvus import MilvusVectorStore

    MilvusVectorStore("dummy").snapshot_drop(name)
    return {"data": {"dropped": name}}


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
            current_session(), user.user_id, body.knowledge_set_ids, body.query, body.top_k, body.keyword_weight)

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


# ---- M3-04 知识库页面 / 案例入库 -----------------------------------------------
@router.get("/categories")
def list_knowledge_categories(
    include_disabled: bool = Query(default=False),
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """知识库分类字典（M4-64）：新建/编辑知识库时从这里选，不允许随手输入。"""

    @transactional()
    def _run() -> list:
        from backend.shared.persistence.base import current_session

        return _svc().list_categories(
            current_session(), include_disabled=include_disabled)

    return {"data": _run()}


@router.post("/categories")
def create_knowledge_category(
    body: KnowledgeCategoryIn,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """新建分类：名称唯一（重复 409 COMMON-0409）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().create_category(
            current_session(), name=body.name, sort_order=body.sort_order,
            created_by=_operator(user))

    return {"data": _run()}


@router.patch("/categories/{category_id}")
def update_knowledge_category(
    category_id: int,
    body: KnowledgeCategoryPatch,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """改名/排序/启停；改名会同步刷新知识库上的分类名快照。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        values = body.model_dump(exclude_unset=True)
        return _svc().update_category(
            current_session(), category_id, values, updated_by=_operator(user))

    return {"data": _run()}


@router.delete("/categories/{category_id}")
def delete_knowledge_category(
    category_id: int,
    user: AuthContext = Depends(require_permission("knowledge:manage")),
) -> dict:
    """删除分类：仍被知识库引用时 409 COMMON-0409（先改分类再删）。"""

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return _svc().delete_category(
            current_session(), category_id, deleted_by=_operator(user))

    return {"data": _run()}


@router.get("/sets")
def list_knowledge_sets(
    status: str | None = Query(default="ACTIVE", max_length=16),
    include_disabled: bool = Query(default=False),
    keyword: str | None = Query(default=None, max_length=128),
    user: AuthContext = Depends(require_permission("knowledge:manage", "knowledge:read")),
) -> dict:
    """知识集列表（附成员数/文档数与引用数；默认只返回 ACTIVE）。"""

    @transactional()
    def _run() -> list:
        from backend.shared.persistence.base import current_session

        return _svc().list_knowledge_sets(
            current_session(), status=status, include_disabled=include_disabled,
            keyword=keyword, reader_id=None if "knowledge:manage" in user.permission_codes else user.user_id)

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
            category_id=body.category_id)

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
    """删除知识集：有 ACTIVE 成员或仍被智能体引用时 409。"""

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
