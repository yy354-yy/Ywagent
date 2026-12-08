"""business/knowledge：知识文档上传/重试/列表/三类失效（M2-KN-02/03/04）。

- 管道：upload 建 knowledge_document + document_version(UPLOADED) 并经
  TaskEngine.submit("document.process") 入 q.document（事务内写 job，提交后投递）；
  失败/等待配置经 reprocess 重新入队（从 process_step 续跑）。
- 三类失效分离（v1.3 用例 1 语义，02 §4.3 / 04 §8 / 03 §6.3.1）：
  1) deprecate_document：版本 DEPRECATED + chunk PURGE_PENDING + outbox(VECTOR_PURGE)
     —— 向量删除异步，提交即不可检索；
  2) remove_from_set：只改 knowledge_set_member → REMOVED（文档/向量/状态机不动）；
  3) revoke_grant：走 authorization 模块既有实现（本模块不动授权）。
  检索实时按成员表过滤（授权在 auth 层）。
- MinIO 为平台内网存储（ArtifactStore，不经 EgressGuard，见 infrastructure/minio）。
"""

from __future__ import annotations

import hashlib
import html as html_lib
import logging
import re
import time
from typing import Any

from sqlalchemy import delete, func, select, text

from backend.core.modules.audit.service import record  # 跨模块唯一合法路径（importlinter 已登记）
from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.knowledge.pipeline import (
    ERR_DOC_NOT_FOUND,
    ERR_DOC_STATE,
    CLEAN_STRATEGY_STRATEGY,
    CLEAN_SEPARATOR_PRESETS,
    LLM_FAILURE_FALLBACK,
    LLM_FAILURE_POLICIES,
    chunk_options,
    clean_step_options,
    clean_steps_summary,
    doc_type_for,
    normalize_chunk_config,
    normalize_clean_config,
    normalize_clean_steps,
    preview_clean_text,
    upload_payload_hash,
)
from backend.core.modules.knowledge.search import KnowledgeSearchService
from backend.core.modules.knowledge.models import KnowledgeSet  # 供跨模块唯一合法路径引用（契约检查：assistant 只允许 import knowledge.service）
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

logger = logging.getLogger(__name__)

QUEUE_DOCUMENT = "q.document"

# ---- Wiki 增量同步（M3-04）----------------------------------------------------
WIKI_PURPOSE = "WIKI"           # EgressGuard purpose 允许列表键（02 §11）
WIKI_PAGE_LIMIT = 50            # 单次请求页数（Confluence limit 上限 100）
WIKI_MAX_PAGES = 10             # 单次同步最多翻 10 页（500 页），其余留待下次水位续拉
WIKI_TIMEOUT_S = 30.0
WIKI_DENY_MSG = "目标不可达或不被允许"   # 02 §11 规则 6：对外统一文案

WIKI_ALLOWED_STATUSES = ("ACTIVE", "DISABLED")
_TAG_RE = re.compile(r"<[^>]+>")
_BLANK_LINE_RE = re.compile(r"\n{3,}")

# ---- 知识集检索策略（06 §8.4 retrieval_policy_json）---------------------------
# 字段白名单与默认值：前端表单、后端校验、检索引擎三处同源（改这里即生效）。
RETRIEVER_POLICY_FIELDS: dict[str, dict[str, Any]] = {
    "vector_top_k": {"type": "int", "default": 8, "min": 1, "max": 100},
    "keyword_top_k": {"type": "int", "default": 8, "min": 1, "max": 100},
    "rrf_k": {"type": "int", "default": 60, "min": 1, "max": 100},
    "rerank_enabled": {"type": "bool", "default": False},
    "rerank_top_n": {"type": "int", "default": 8, "min": 0, "max": 100},
    "min_score": {"type": "float", "default": 0.0, "min": 0.0, "max": 1.0},
    "parent_expand": {"type": "bool", "default": True},
    "budget_tokens": {"type": "int", "default": 4000, "min": 256, "max": 32000},
    "exact_enabled": {"type": "bool", "default": True},
    "ef": {"type": "int", "default": 64, "min": 16, "max": 512},
}
KS_STATUSES = ("ACTIVE", "DISABLED")


class KnowledgeService:
    """知识域应用服务（Router 只做参数校验与本服务调用）。"""

    @staticmethod
    def index_snapshot(session: Any, after_id: int, limit: int = 200) -> list:
        return session.execute(text(
            "SELECT v.doc_version_id, v.revision, v.embedding_collection, count(c.chunk_id) AS expected "
            "FROM document_version v LEFT JOIN chunk c ON c.document_version_id = v.doc_version_id "
            "AND c.vector_state = 'DONE' WHERE v.doc_version_id > :after_id "
            "AND v.status = 'PUBLISHED' AND v.active_document_id IS NOT NULL "
            "AND v.embedding_collection IS NOT NULL "
            "GROUP BY v.doc_version_id, v.revision, v.embedding_collection "
            "ORDER BY v.doc_version_id LIMIT :limit"
        ), {"after_id": after_id, "limit": limit}).all()

    @staticmethod
    def queue_index_rebuild(session: Any, version_id: int, revision: int, collection: str) -> bool:
        from backend.core.engines.task.engine import TaskEngine

        updated = session.execute(text(
            "UPDATE document_version SET status = 'INDEX_STALE', process_step = 'INDEX', "
            "index_vector_ok = FALSE, revision = revision + 1, updated_at = now(), "
            "updated_by = 'document.index_consistency' "
            "WHERE doc_version_id = :id AND revision = :revision AND status = 'PUBLISHED' "
            "AND active_document_id IS NOT NULL"
        ), {"id": version_id, "revision": revision})
        if updated.rowcount != 1:
            return False
        TaskEngine(session).submit(
            "document.process", business_key=f"knowledge:{version_id}",
            payload={"doc_version_id": version_id, "rebuild_collection": collection},
            idempotency_key=f"document.process:{version_id}",
            queue=QUEUE_DOCUMENT, session=session,
        )
        record(session, event_code="knowledge_index_stale", subject_type="SYSTEM",
               subject_id="document.index_consistency", object_type="document_version",
               object_id=str(version_id), result="SUCCESS", detail={"collection": collection})
        return True

    def search(self, session: Any, user_id: int, knowledge_set_ids: list[int],
               query: str, top_k: int) -> dict:
        allowed = AuthorizationService.granted_resource_ids(
            session, user_id, "KNOWLEDGE_SET", knowledge_set_ids)
        return KnowledgeSearchService().search(session, allowed, query, top_k=top_k)

    def read_attachment(self, session: Any, user_id: int, attachment_id: int) -> bytes:
        """按活动文档版本和当前知识集授权读取原件。"""
        from backend.core.infrastructure.minio import read_original
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgeDocument,
            KnowledgeSetMember,
        )

        version = session.scalar(
            select(DocumentVersion)
            .join(KnowledgeDocument, KnowledgeDocument.doc_id == DocumentVersion.document_id)
            .where(DocumentVersion.doc_version_id == attachment_id,
                   DocumentVersion.status == "PUBLISHED",
                   DocumentVersion.active_document_id.is_not(None),
                   KnowledgeDocument.status == "ACTIVE")
        )
        if version is None or not version.minio_key:
            raise ApiError(ERR_DOC_NOT_FOUND)

        memberships = session.scalars(select(KnowledgeSetMember.ks_id).where(
            KnowledgeSetMember.document_version_id == attachment_id,
            KnowledgeSetMember.status == "ACTIVE",
        )).all()
        if not AuthorizationService.granted_resource_ids(
            session, user_id, "KNOWLEDGE_SET", memberships
        ):
            raise ApiError("AUTH-1403")

        try:
            return read_original(version.minio_key)
        except Exception as exc:
            logger.warning("Unable to read knowledge attachment %s", attachment_id, exc_info=True)
            raise ApiError("COMMON-0503") from exc

    # ---- 上传（M2-KN-02）----------------------------------------------------
    def upload_document(
        self, session: Any, *, filename: str, data: bytes,
        title: str | None = None, owner_org: str | None = None,
        knowledge_set_ids: list[int] | None = None, created_by: str = "api",
        chunk_config: dict[str, Any] | None = None,
        clean_config: dict[str, Any] | None = None,
    ) -> dict:
        """文件入 MinIO 原件桶 → 建 knowledge_document + document_version(UPLOADED)
        →（事务内）TaskEngine.submit document.process。返回文档/版本标识。

        chunk_config：分段配置（模式/分隔符/块大小/重叠），落
        document_version.parse_meta_json；缺省沿用父子分段 M1 口径。
        clean_config：清洗策略（strategy + custom_rules + exclude_patterns）。"""
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgeDocument,
            KnowledgeSetMember,
        )

        doc_type = doc_type_for(filename)
        title = title or filename.rsplit(".", 1)[0]
        chunk_cfg = normalize_chunk_config(chunk_config)
        clean_cfg = self.resolve_clean_config(session, clean_config)
        doc = KnowledgeDocument(
            public_id=new_public_id(), title=title, doc_type=doc_type,
            source="UPLOAD", owner_org=owner_org, created_by=created_by,
            updated_by=created_by,
        )
        session.add(doc)
        session.flush()
        version = DocumentVersion(
            public_id=new_public_id(), document_id=doc.doc_id, version=1,
            minio_key=f"knowledge/{doc.public_id}/v1", file_hash=upload_payload_hash(data),
            status="UPLOADED",
            parse_meta_json={"chunk_config": chunk_cfg, "clean_config": clean_cfg},
            created_by=created_by, updated_by=created_by,
        )
        session.add(version)
        session.flush()
        for ks_id in knowledge_set_ids or []:
            session.add(KnowledgeSetMember(
                ks_id=ks_id, document_version_id=version.doc_version_id,
                created_by=created_by, updated_by=created_by,
            ))
        # 原件入 MinIO（内网对象存储写；失败抛 KN-1004 语义由调用方回滚）
        _put_original(version.minio_key, data, content_type=_content_type(doc_type))
        doc.current_version_id = None  # 未发布前无活动版本（⇒ 文档 DISABLED 口径）
        # 任务入队（事务内写 job，提交后投递；02 §9.1）
        TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload={"doc_version_id": version.doc_version_id},
            idempotency_key=f"document.process:{version.doc_version_id}",
            queue=QUEUE_DOCUMENT,
            session=session,
        )
        return {
            "doc_id": doc.doc_id, "doc_public_id": doc.public_id,
            "doc_version_id": version.doc_version_id,
            "version_public_id": version.public_id, "status": version.status,
            "chunk_config": chunk_cfg,
        }

    # ---- 重试（从 process_step 续跑；04 §8 FAILED/MANUAL_REVIEW → PROCESSING）--
    def reprocess(self, session: Any, doc_id: int, *, created_by: str = "api") -> dict:
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import DocumentVersion

        version = session.execute(
            select(DocumentVersion).where(DocumentVersion.document_id == doc_id)
            .order_by(DocumentVersion.version.desc()).limit(1)
        ).scalar_one_or_none()
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_id": doc_id})
        if version.status not in ("FAILED", "MANUAL_REVIEW", "INDEXING"):
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": doc_id, "status": version.status})
        payload = {"doc_version_id": version.doc_version_id}
        if version.embedding_collection:
            payload["rebuild_collection"] = version.embedding_collection
        TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=f"document.process:{version.doc_version_id}",
            queue=QUEUE_DOCUMENT,
            session=session,
            requeue=True,
        )
        return {"doc_version_id": version.doc_version_id, "from_step": version.process_step}

    # ---- 知识加工策略（M4-39）：可维护的清洗 / 语义分段步骤 ------------------
    def resolve_clean_config(self, session: Any, raw: Any) -> dict[str, Any]:
        """归一化清洗配置；引用策略库时把步骤快照进版本元数据（可复现）。"""
        from backend.core.modules.knowledge.models import KnowledgeCleanStrategy

        cfg = normalize_clean_config(raw)
        if cfg["strategy"] != CLEAN_STRATEGY_STRATEGY:
            return cfg
        if cfg.get("steps"):
            return cfg
        strategy_id = cfg.get("strategy_id")
        if not strategy_id:
            raise ApiError("COMMON-0422", details={
                "field": "clean_config.strategy_id", "reason": "required"})
        row = session.get(KnowledgeCleanStrategy, int(strategy_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "clean_strategy", "clean_strategy_id": strategy_id})
        if row.status != "ACTIVE":
            raise ApiError("COMMON-0422", details={
                "field": "clean_config.strategy_id", "reason": "disabled"})
        return normalize_clean_config({
            "strategy": CLEAN_STRATEGY_STRATEGY,
            "strategy_id": int(row.clean_strategy_id),
            "strategy_name": row.name,
            "steps": row.steps_json or [],
            "llm_failure_policy": row.llm_failure_policy or LLM_FAILURE_FALLBACK,
        })

    @staticmethod
    def _clean_strategy_view(row: Any) -> dict[str, Any]:
        steps = normalize_clean_steps(row.steps_json or [])
        return {
            "clean_strategy_id": int(row.clean_strategy_id),
            "public_id": row.public_id,
            "name": row.name,
            "description": row.description,
            "steps": steps,
            "step_summary": clean_steps_summary(steps),
            "llm_failure_policy": row.llm_failure_policy or LLM_FAILURE_FALLBACK,
            "status": row.status,
            "revision": int(row.revision or 1),
            "created_at": row.created_at,
            "created_by": row.created_by,
            "updated_at": row.updated_at,
            "updated_by": row.updated_by,
        }

    @staticmethod
    def _get_clean_strategy(session: Any, strategy_id: int) -> Any:
        from backend.core.modules.knowledge.models import KnowledgeCleanStrategy

        row = session.get(KnowledgeCleanStrategy, int(strategy_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "clean_strategy", "clean_strategy_id": strategy_id})
        return row

    def list_clean_strategies(self, session: Any) -> list[dict[str, Any]]:
        from backend.core.modules.knowledge.models import KnowledgeCleanStrategy

        rows = session.execute(
            select(KnowledgeCleanStrategy).order_by(
                KnowledgeCleanStrategy.status,
                KnowledgeCleanStrategy.clean_strategy_id.desc())
        ).scalars().all()
        return [self._clean_strategy_view(r) for r in rows]

    def get_clean_strategy(self, session: Any, strategy_id: int) -> dict[str, Any]:
        return self._clean_strategy_view(self._get_clean_strategy(session, strategy_id))

    def create_clean_strategy(
        self, session: Any, *, name: str, description: str | None = None,
        steps: Any = None, llm_failure_policy: str = LLM_FAILURE_FALLBACK,
        status: str = "ACTIVE", created_by: str = "api",
    ) -> dict[str, Any]:
        from backend.core.modules.knowledge.models import KnowledgeCleanStrategy

        clean_name = _require_strategy_name(name)
        self._assert_strategy_name_unique(session, clean_name)
        normalized_steps = normalize_clean_steps(steps)
        if not normalized_steps:
            raise ApiError("COMMON-0422", details={
                "field": "steps", "reason": "empty"})
        policy = str(llm_failure_policy or LLM_FAILURE_FALLBACK).upper()
        if policy not in LLM_FAILURE_POLICIES:
            raise ApiError("COMMON-0422", details={
                "field": "llm_failure_policy", "allowed": list(LLM_FAILURE_POLICIES)})
        row = KnowledgeCleanStrategy(
            public_id=new_public_id(), name=clean_name,
            description=(description or None), steps_json=normalized_steps,
            llm_failure_policy=policy, status=_normalize_strategy_status(status),
            created_by=created_by, updated_by=created_by,
        )
        session.add(row)
        session.flush()
        record(
            session, event_code="knowledge_clean_strategy_created",
            subject_type="KNOWLEDGE", subject_id=str(row.clean_strategy_id),
            object_type="clean_strategy", object_id=str(row.clean_strategy_id),
            detail={"name": row.name, "steps": len(normalized_steps)},
            created_by=created_by,
        )
        return self._clean_strategy_view(row)

    def update_clean_strategy(
        self, session: Any, strategy_id: int, *, patch: dict[str, Any],
        expected_revision: int | None = None, updated_by: str = "api",
    ) -> dict[str, Any]:
        row = self._get_clean_strategy(session, strategy_id)
        if expected_revision is not None and int(row.revision or 1) != int(expected_revision):
            raise ApiError("COMMON-1409", details={
                "resource": "clean_strategy", "clean_strategy_id": strategy_id,
                "expected_revision": expected_revision,
                "current_revision": int(row.revision or 1)})
        if patch.get("name") is not None:
            clean_name = _require_strategy_name(patch["name"])
            self._assert_strategy_name_unique(session, clean_name, exclude_id=strategy_id)
            row.name = clean_name
        if "description" in patch:
            row.description = (str(patch.get("description") or "").strip() or None)
        if patch.get("steps") is not None:
            normalized_steps = normalize_clean_steps(patch["steps"])
            if not normalized_steps:
                raise ApiError("COMMON-0422", details={
                    "field": "steps", "reason": "empty"})
            row.steps_json = normalized_steps
        if patch.get("llm_failure_policy") is not None:
            policy = str(patch["llm_failure_policy"]).upper()
            if policy not in LLM_FAILURE_POLICIES:
                raise ApiError("COMMON-0422", details={
                    "field": "llm_failure_policy",
                    "allowed": list(LLM_FAILURE_POLICIES)})
            row.llm_failure_policy = policy
        if patch.get("status") is not None:
            row.status = _normalize_strategy_status(patch["status"])
        row.revision = int(row.revision or 1) + 1
        row.updated_at = utcnow()
        row.updated_by = updated_by
        session.flush()
        record(
            session, event_code="knowledge_clean_strategy_updated",
            subject_type="KNOWLEDGE", subject_id=str(row.clean_strategy_id),
            object_type="clean_strategy", object_id=str(row.clean_strategy_id),
            detail={"name": row.name, "revision": int(row.revision)},
            created_by=updated_by,
        )
        return self._clean_strategy_view(row)

    def delete_clean_strategy(
        self, session: Any, strategy_id: int, *, updated_by: str = "api",
    ) -> dict[str, Any]:
        """物理删除策略；已上传版本保存的是步骤快照，不受影响。"""
        row = self._get_clean_strategy(session, strategy_id)
        name = row.name
        session.delete(row)
        session.flush()
        record(
            session, event_code="knowledge_clean_strategy_deleted",
            subject_type="KNOWLEDGE", subject_id=str(strategy_id),
            object_type="clean_strategy", object_id=str(strategy_id),
            detail={"name": name}, created_by=updated_by,
        )
        return {"clean_strategy_id": int(strategy_id), "deleted": True}

    def preview_clean(
        self, session: Any, *, text: str, steps: Any = None,
        strategy_id: int | None = None, llm_failure_policy: str | None = None,
    ) -> dict[str, Any]:
        """策略试运行：未传 steps 时按 strategy_id 载入（草稿可只传 steps）。"""
        policy = llm_failure_policy or LLM_FAILURE_FALLBACK
        if steps is None and strategy_id is not None:
            row = self._get_clean_strategy(session, strategy_id)
            steps = row.steps_json or []
            policy = llm_failure_policy or row.llm_failure_policy or LLM_FAILURE_FALLBACK
        if not normalize_clean_steps(steps or []):
            raise ApiError("COMMON-0422", details={
                "field": "steps", "reason": "empty"})
        return preview_clean_text(text, steps, llm_failure_policy=policy)

    def clean_strategy_options(self, session: Any) -> dict[str, Any]:
        """策略编辑器选项：步骤类型 + 可用对话/OCR 模型路由 + LLM 失败策略。"""
        from backend.core.modules.model.service import ModelQuotaService

        def _routes(capability: str) -> list[dict[str, Any]]:
            routes: list[dict[str, Any]] = []
            try:
                for row in ModelQuotaService().list_routes(
                        session, capability=capability):
                    if not row.get("enabled"):
                        continue
                    routes.append({
                        "route_key": row.get("route_key"),
                        "label": ("平台默认" if not row.get("route_key")
                                  else str(row.get("route_key"))),
                        "model_name": row.get("model_name"),
                        "provider": row.get("provider"),
                    })
            except Exception as exc:  # noqa: BLE001 — 模型未配置不阻断策略编辑
                logger.warning("%s route options degraded: %s", capability, exc)
            deduped: dict[str, dict[str, Any]] = {}
            for item in routes:
                key = str(item["route_key"] or "")
                deduped.setdefault(key, item)
            options = list(deduped.values())
            if not options:
                options = [{"route_key": None, "label": "平台默认",
                            "model_name": None, "provider": None}]
            return options

        return {
            "step_types": clean_step_options(),
            "separator_presets": [dict(p) for p in CLEAN_SEPARATOR_PRESETS],
            "model_routes": _routes("CHAT"),
            "ocr_routes": _routes("OCR"),
            "llm_failure_policies": [
                {"value": LLM_FAILURE_FALLBACK, "label": "回退继续（推荐）",
                 "desc": "大模型失败时保留规则清洗结果，文档继续入库"},
                {"value": "FAIL", "label": "整篇失败",
                 "desc": "大模型失败时文档标记失败，修正后可重试"},
            ],
        }

    @staticmethod
    def _assert_strategy_name_unique(
        session: Any, name: str, *, exclude_id: int | None = None,
    ) -> None:
        from backend.core.modules.knowledge.models import KnowledgeCleanStrategy

        stmt = select(KnowledgeCleanStrategy.clean_strategy_id).where(
            KnowledgeCleanStrategy.name == name)
        if exclude_id is not None:
            stmt = stmt.where(KnowledgeCleanStrategy.clean_strategy_id != int(exclude_id))
        if session.execute(stmt).first() is not None:
            raise ApiError("COMMON-1409", details={
                "resource": "clean_strategy", "reason": "name_exists", "name": name})

    # ---- 分段配置（M3-04 增强：上传前向导 / 失败后调整重切） ------------------
    def get_chunk_config(self, session: Any, doc_version_id: int) -> dict:
        """返回版本的分段配置与已落库父/子段数量。"""
        from backend.core.modules.knowledge.models import Chunk, DocumentVersion

        version = session.get(DocumentVersion, int(doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        meta = version.parse_meta_json if isinstance(version.parse_meta_json, dict) else {}
        cfg = normalize_chunk_config(meta.get("chunk_config"))
        counts = session.execute(
            select(
                func.count(Chunk.chunk_id),
                func.count(Chunk.chunk_id).filter(Chunk.parent_chunk_id.is_(None)),
                func.count(Chunk.chunk_id).filter(Chunk.parent_chunk_id.is_not(None)),
            ).where(Chunk.document_version_id == int(doc_version_id))
        ).one()
        return {
            "doc_version_id": int(doc_version_id),
            "status": version.status,
            "chunk_config": cfg,
            "chunk_total": int(counts[0] or 0),
            "parent_chunks": int(counts[1] or 0),
            "child_chunks": int(counts[2] or 0),
        }

    def list_chunks(
        self, session: Any, doc_version_id: int, *, page: int = 1,
        page_size: int = 50, keyword: str | None = None,
        grouped: bool = False,
    ) -> dict:
        """版本的分段明细。

        - grouped=False（兼容旧行为）：父段/子段按 seq 升序平铺分页；
        - grouped=True：按父段分页的树形结构——每个父段下挂对应子段
          （`groups[].children`），关键字命中子段时父段一并带出（子段列表
          仅显示命中项，父段正文命中则显示全部子段）；通用分段（无父段）
          每组即单段。
        """
        from backend.core.modules.knowledge.models import Chunk, DocumentVersion

        version = session.get(DocumentVersion, int(doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        kw = (keyword or "").strip()
        base_cond = [Chunk.document_version_id == int(doc_version_id)]

        if not grouped:
            cond = list(base_cond)
            if kw:
                cond.append(Chunk.content.ilike(f"%{kw}%"))
            total = session.execute(
                select(func.count(Chunk.chunk_id)).where(*cond)
            ).scalar_one()
            rows = session.execute(
                select(Chunk).where(*cond).order_by(Chunk.seq)
                .limit(page_size).offset((page - 1) * page_size)
            ).scalars().all()
            return {
                "doc_version_id": int(doc_version_id),
                "version_status": version.status,
                "page": int(page), "page_size": int(page_size), "total": int(total),
                "items": [self._chunk_view(c) for c in rows],
            }

        # ---- grouped：父段分页 + 子段挂树 ----
        parents = session.execute(
            select(Chunk)
            .where(*base_cond, Chunk.parent_chunk_id.is_(None))
            .order_by(Chunk.seq)
        ).scalars().all()
        matched_child_parent_ids: set[int] = set()
        if kw:
            matched_child_parent_ids = set(session.execute(
                select(Chunk.parent_chunk_id)
                .where(*base_cond, Chunk.parent_chunk_id.is_not(None),
                       Chunk.content.ilike(f"%{kw}%"))
                .distinct()
            ).scalars().all())
        selected = [
            p for p in parents
            if (not kw or kw in (p.content or "") or p.chunk_id in matched_child_parent_ids)
        ]
        total = len(selected)
        page_parents = selected[(page - 1) * page_size: page * page_size]
        parent_ids = [p.chunk_id for p in page_parents]

        children_by_parent: dict[int, list[Any]] = {pid: [] for pid in parent_ids}
        if parent_ids:
            child_rows = session.execute(
                select(Chunk)
                .where(*base_cond, Chunk.parent_chunk_id.in_(parent_ids))
                .order_by(Chunk.seq)
            ).scalars().all()
            for c in child_rows:
                pid = int(c.parent_chunk_id)
                children_by_parent[pid].append(c)

        groups = []
        for p in page_parents:
            pid = int(p.chunk_id)
            kids = children_by_parent.get(pid) or []
            if kw and kw not in (p.content or ""):
                # 父段因子段命中而入选（父段正文未命中）→ 只展示命中的子段；
                # 父段正文命中 → 子段全量展示
                kids = [c for c in kids if kw in (c.content or "")]
            groups.append({
                **self._chunk_view(p),
                "child_total": len(kids),
                "children": [self._chunk_view(c) for c in kids],
            })
        return {
            "doc_version_id": int(doc_version_id),
            "version_status": version.status,
            "page": int(page), "page_size": int(page_size), "total": int(total),
            "groups": groups,
        }

    def update_chunk(
        self, session: Any, chunk_id: int, content: str,
        *, operator: str = "api",
    ) -> dict:
        """人工修改单个分段：更新正文/词项 → 重新向量化并 upsert Milvus。

        已发布版本也允许改（改完立即生效，不需要重新上传），保持版本状态不变；
        修改会写审计 `knowledge_chunk_updated`，便于追溯。
        """
        from backend.core.modules.knowledge.models import (
            Chunk,
            ChunkTerm,
            DocumentVersion,
        )
        from backend.core.modules.knowledge.pipeline import (
            chunk_terms,
            estimate_token_count,
        )

        chunk = session.get(Chunk, int(chunk_id))
        if chunk is None:
            raise ApiError("COMMON-0404", details={
                "resource": "chunk", "chunk_id": chunk_id})
        version = session.get(DocumentVersion, int(chunk.document_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={
                "doc_version_id": chunk.document_version_id})
        editable = ("PUBLISHED", "INDEXING", "INDEX_STALE", "FAILED", "MANUAL_REVIEW")
        if version.status not in editable:
            raise ApiError(ERR_DOC_STATE, details={
                "doc_version_id": version.doc_version_id, "status": version.status,
                "reason": "chunk_not_editable",
                "editable_statuses": list(editable),
                "hint": "已下架/废弃的版本请重新上传后再修改分段",
            })
        text_body = (content or "").strip()
        if not text_body:
            raise ApiError("COMMON-0422", details={
                "field": "content", "reason": "empty"})
        if len(text_body) > 8000:
            raise ApiError("COMMON-0422", details={
                "field": "content", "reason": "too_long", "max_length": 8000})

        chunk.content = text_body
        chunk.token_count = estimate_token_count(text_body)
        chunk.lexemes = " ".join(t for t, _ in chunk_terms(text_body))
        chunk.vector_state = "PENDING"
        chunk.updated_at = utcnow()
        chunk.updated_by = operator
        session.execute(delete(ChunkTerm).where(ChunkTerm.chunk_id == int(chunk_id)))
        for term, kind in chunk_terms(text_body):
            session.add(ChunkTerm(chunk_id=int(chunk_id), term=term, term_kind=kind))
        session.flush()

        # 重新向量化：沿用该版本既有集合；没有则按当前 EMBEDDING 路由新建
        from backend.core.engines.model_gateway.engine import ModelGateway
        from backend.core.infrastructure.milvus import MilvusVectorStore, VectorRecord

        collection = version.embedding_collection
        if not collection:
            from backend.core.modules.knowledge.pipeline import resolve_embed_route

            _embed, collection = resolve_embed_route()
        vector = ModelGateway().embed([text_body])[0]
        MilvusVectorStore(collection).upsert([VectorRecord(
            chunk_id=int(chunk_id),
            doc_id=int(version.document_id),
            version_id=int(version.doc_version_id),
            chunk_seq=int(chunk.seq),
            vector=vector,
        )])
        chunk.vector_state = "DONE"
        chunk.embedding_collection = collection
        chunk.index_version = "v1"
        version.embedding_collection = collection
        version.updated_at = utcnow()
        version.updated_by = operator
        session.flush()

        record(
            session, event_code="knowledge_chunk_updated",
            subject_type="KNOWLEDGE", subject_id=str(version.doc_version_id),
            object_type="chunk", object_id=str(chunk_id),
            detail={"doc_version_id": int(version.doc_version_id),
                    "seq": int(chunk.seq), "chars": len(text_body),
                    "collection": collection},
            created_by=operator,
        )
        return self._chunk_view(chunk)

    @staticmethod
    def _chunk_view(chunk: Any) -> dict:
        return {
            "chunk_id": int(chunk.chunk_id),
            "doc_version_id": int(chunk.document_version_id),
            "seq": int(chunk.seq),
            "parent_chunk_id": int(chunk.parent_chunk_id) if chunk.parent_chunk_id else None,
            "kind": "CHILD" if chunk.parent_chunk_id else "PARENT",
            "section_path": chunk.section_path,
            "content": chunk.content,
            "chars": len(chunk.content or ""),
            "token_count": chunk.token_count,
            "vector_state": chunk.vector_state,
            "updated_at": (chunk.updated_at.isoformat()
                           if hasattr(chunk.updated_at, "isoformat") else chunk.updated_at),
        }

    def update_chunk_config(
        self, session: Any, doc_version_id: int, config: dict[str, Any],
        *, created_by: str = "api",
    ) -> dict:
        """改分段配置并重新入队（清空旧 chunk/term；仅未发布状态可改）。"""
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import (
            Chunk,
            ChunkTerm,
            DocumentVersion,
        )

        version = session.get(DocumentVersion, int(doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        editable = ("FAILED", "MANUAL_REVIEW", "INDEX_STALE")
        if version.status not in editable:
            raise ApiError(ERR_DOC_STATE, details={
                "doc_version_id": int(doc_version_id), "status": version.status,
                "reason": "chunk_config_not_editable",
                "editable_statuses": list(editable),
                "hint": "已发布文档请上传新版本后再调整分段",
            })
        cfg = normalize_chunk_config(config)
        meta = dict(version.parse_meta_json or {})
        meta["chunk_config"] = cfg
        version.parse_meta_json = meta

        chunk_ids = select(Chunk.chunk_id).where(
            Chunk.document_version_id == int(doc_version_id))
        session.execute(delete(ChunkTerm).where(ChunkTerm.chunk_id.in_(chunk_ids)))
        session.execute(delete(Chunk).where(
            Chunk.document_version_id == int(doc_version_id)))
        version.status = "INDEX_STALE"
        version.process_step = None
        version.error_summary = None
        version.revision = int(version.revision or 1) + 1
        version.updated_by = created_by

        payload: dict[str, Any] = {"doc_version_id": int(doc_version_id)}
        if version.embedding_collection:
            payload["rebuild_collection"] = version.embedding_collection
        TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=(
                f"document.process:{version.doc_version_id}:chunk:{version.revision}"),
            queue=QUEUE_DOCUMENT,
            session=session,
        )
        record(
            session, event_code="knowledge_chunk_config_updated",
            subject_type="KNOWLEDGE", subject_id=str(doc_version_id),
            object_type="document_version", object_id=str(doc_version_id),
            detail={"chunk_config": cfg}, created_by=created_by,
        )
        return {
            "doc_version_id": int(doc_version_id), "status": version.status,
            "chunk_config": cfg,
        }

    @staticmethod
    def chunk_options() -> dict:
        """分段模式/分隔符预设/默认值与约束（前端向导单一来源）。"""
        return chunk_options()

    # ---- 清洗配置（M4-39：已失败/可重切版本改策略后重跑） --------------------
    def get_clean_config(self, session: Any, doc_version_id: int) -> dict:
        from backend.core.modules.knowledge.models import DocumentVersion

        version = session.get(DocumentVersion, int(doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        meta = version.parse_meta_json if isinstance(version.parse_meta_json, dict) else {}
        cfg = normalize_clean_config(meta.get("clean_config"))
        return {
            "doc_version_id": int(doc_version_id),
            "status": version.status,
            "clean_config": cfg,
            "step_summary": (clean_steps_summary(cfg.get("steps"))
                             if cfg["strategy"] == CLEAN_STRATEGY_STRATEGY else ""),
        }

    def update_clean_config(
        self, session: Any, doc_version_id: int, clean_config: Any,
        *, created_by: str = "api",
    ) -> dict:
        """改清洗策略并重新入队（清空旧 chunk/term；仅未发布状态可改）。"""
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import (
            Chunk,
            ChunkTerm,
            DocumentVersion,
        )

        version = session.get(DocumentVersion, int(doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        editable = ("FAILED", "MANUAL_REVIEW", "INDEX_STALE")
        if version.status not in editable:
            raise ApiError(ERR_DOC_STATE, details={
                "doc_version_id": int(doc_version_id), "status": version.status,
                "reason": "clean_config_not_editable",
                "editable_statuses": list(editable),
                "hint": "已发布文档请上传新版本后再调整清洗策略",
            })
        cfg = self.resolve_clean_config(session, clean_config)
        meta = dict(version.parse_meta_json or {})
        meta["clean_config"] = cfg
        version.parse_meta_json = meta

        chunk_ids = select(Chunk.chunk_id).where(
            Chunk.document_version_id == int(doc_version_id))
        session.execute(delete(ChunkTerm).where(ChunkTerm.chunk_id.in_(chunk_ids)))
        session.execute(delete(Chunk).where(
            Chunk.document_version_id == int(doc_version_id)))
        version.status = "INDEX_STALE"
        version.process_step = None
        version.error_summary = None
        version.revision = int(version.revision or 1) + 1
        version.updated_by = created_by

        payload: dict[str, Any] = {"doc_version_id": int(doc_version_id)}
        if version.embedding_collection:
            payload["rebuild_collection"] = version.embedding_collection
        TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=(
                f"document.process:{version.doc_version_id}:clean:{version.revision}"),
            queue=QUEUE_DOCUMENT,
            session=session,
        )
        record(
            session, event_code="knowledge_clean_config_updated",
            subject_type="KNOWLEDGE", subject_id=str(doc_version_id),
            object_type="document_version", object_id=str(doc_version_id),
            detail={"strategy": cfg.get("strategy"),
                    "strategy_id": cfg.get("strategy_id")},
            created_by=created_by,
        )
        return {
            "doc_version_id": int(doc_version_id), "status": version.status,
            "clean_config": cfg,
        }

    # ---- 列表（状态查询）-----------------------------------------------------
    def list_documents(
        self, session: Any, *, status: str | None = None, page: int = 1,
        page_size: int = 20, knowledge_set_id: int | None = None,
    ) -> dict:

        cond = "WHERE 1=1"
        params: dict[str, Any] = {}
        if status:
            cond += " AND v.status = :st"
            params["st"] = status
        if knowledge_set_id:
            cond += (
                " AND EXISTS (SELECT 1 FROM knowledge_set_member m "
                "WHERE m.document_version_id = v.doc_version_id "
                "AND m.ks_id = :ks AND m.status = 'ACTIVE')")
            params["ks"] = int(knowledge_set_id)
        total = session.execute(
            text(f"SELECT count(*) FROM document_version v {cond}"), params,
        ).scalar_one()
        rows = session.execute(
            text(
                "SELECT d.doc_id, d.public_id, d.title, d.doc_type, d.status AS doc_status, "
                "v.doc_version_id, v.version, v.status AS version_status, "
                "v.process_step, v.error_summary, v.published_at, "
                "(SELECT string_agg(m.ks_id::text, ',' ORDER BY m.ks_id) "
                " FROM knowledge_set_member m WHERE m.document_version_id = v.doc_version_id "
                " AND m.status = 'ACTIVE') AS ks_ids "
                "FROM document_version v JOIN knowledge_document d "
                "ON d.doc_id = v.document_id "
                f"{cond} ORDER BY v.doc_version_id DESC LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": page_size, "off": (page - 1) * page_size},
        ).mappings().all()
        items = []
        for r in rows:
            item = dict(r)
            raw = item.get("ks_ids")
            item["ks_ids"] = [int(x) for x in str(raw).split(",") if x] if raw else []
            items.append(item)
        return {"items": items, "page": page,
                "page_size": page_size, "total": int(total)}

    # ---- 知识集 CRUD（06 §8.4；检索策略收口 retriever_config_json） ------------
    def list_knowledge_sets(
        self, session: Any, *, status: str | None = "ACTIVE",
        include_disabled: bool = False, keyword: str | None = None,
    ) -> list[dict]:
        """知识集列表（含成员数/文档数与外部引用数，供管理页与下拉复用）。

        status=None 或 include_disabled=True 时返回全部；默认只返回 ACTIVE，
        保持既有上传/同步下拉语义不变。
        """

        stmt = select(KnowledgeSet)
        if include_disabled:
            pass
        elif status and status != "ALL":
            stmt = stmt.where(KnowledgeSet.status == status)
        if keyword:
            like = f"%{keyword.strip()}%"
            if keyword.strip():
                stmt = stmt.where(KnowledgeSet.name.like(like))
        rows = session.execute(
            stmt.order_by(KnowledgeSet.ks_id)).scalars().all()
        counts = self._member_counts(session)
        return [self._ks_view(session, r, counts) for r in rows]

    def get_knowledge_set(self, session: Any, ks_id: int) -> dict:
        """单个知识集详情（含成员文档列表）。"""
        ks = _get_knowledge_set(session, ks_id)
        counts = self._member_counts(session)
        view = self._ks_view(session, ks, counts)
        view["members"] = self.list_set_members(session, ks_id)
        return view

    def create_knowledge_set(
        self, session: Any, *, name: str, retriever_config: dict | None = None,
        created_by: str = "api", owner_user_id: int | None = None,
        category: str | None = None, grade: str = "INTERNAL",
    ) -> dict:
        """新建知识库（目录）：名称唯一（COMMON-0409），检索策略按白名单校验。

        创建者自动获得本知识库的 DATA 维度授权（resource_grant）：检索/问答按
        用户授权裁剪，若不自动授权，创建者本人也检索不到自己刚建的库。
        """

        clean_name = _require_ks_name(name)
        _assert_ks_name_unique(session, clean_name)
        ks = KnowledgeSet(
            public_id=new_public_id(), name=clean_name,
            category=_normalize_category(category), grade=_normalize_grade(grade),
            retriever_config_json=_normalize_retriever_config(retriever_config),
            status="ACTIVE", revision=1, created_by=created_by,
            updated_by=created_by,
        )
        session.add(ks)
        session.flush()
        if owner_user_id:
            self._grant_owner(session, int(owner_user_id), int(ks.ks_id),
                              created_by=created_by)
        record(session, event_code="knowledge_set_created",
               subject_type="knowledge", subject_id=ks.public_id,
               object_type="knowledge_set", object_id=str(ks.ks_id),
               detail={"name": ks.name}, created_by=created_by)
        return self._ks_view(session, ks, {})

    @staticmethod
    def _grant_owner(session: Any, user_id: int, ks_id: int, *,
                     created_by: str = "api") -> None:
        """幂等写入 USER×KNOWLEDGE_SET 授权（经授权服务，禁止直接依赖其 models）。"""
        from backend.core.modules.authorization.service import AuthorizationService

        AuthorizationService.ensure_user_resource_grant(
            session, user_id=int(user_id), grant_dim="DATA",
            resource_type="KNOWLEDGE_SET", resource_id=int(ks_id),
            operator=created_by,
        )

    def update_knowledge_set(
        self, session: Any, ks_id: int, values: dict, *,
        expected_revision: int | None = None, updated_by: str = "api",
    ) -> dict:
        """更新名称/检索策略/状态；传 expected_revision 时做 CAS（COMMON-1409）。"""
        from backend.shared.persistence.base import guarded_update

        ks = _get_knowledge_set(session, ks_id)
        allowed: dict[str, Any] = {}
        if "name" in values and values["name"] is not None:
            clean_name = _require_ks_name(values["name"])
            if clean_name != ks.name:
                _assert_ks_name_unique(session, clean_name, exclude_id=ks_id)
            allowed["name"] = clean_name
        if "retriever_config" in values:
            incoming = values["retriever_config"]
            if incoming is None:
                allowed["retriever_config_json"] = _normalize_retriever_config(None)
            elif not isinstance(incoming, dict):
                raise ApiError("COMMON-0422", details={
                    "field": "retriever_config", "reason": "not_object"})
            else:
                # 部分提交按“现有策略 + 本次覆盖”合并，避免丢字段后检索取不到默认值。
                merged = dict(ks.retriever_config_json or {})
                merged.update(incoming)
                allowed["retriever_config_json"] = _normalize_retriever_config(merged)
        if "status" in values and values["status"] is not None:
            status = str(values["status"]).strip().upper()
            if status not in ("ACTIVE", "DISABLED"):
                raise ApiError("COMMON-0422", details={
                    "field": "status", "allowed": ["ACTIVE", "DISABLED"]})
            if status == "DISABLED":
                _assert_ks_not_in_use_by_assistant(session, ks_id)
            allowed["status"] = status
        if "category" in values:
            allowed["category"] = _normalize_category(values["category"])
        if "grade" in values and values["grade"] is not None:
            allowed["grade"] = _normalize_grade(values["grade"])

        if not allowed:
            raise ApiError("COMMON-0422", details={
                "field": "knowledge_set", "reason": "empty"})
        allowed["updated_at"] = utcnow()
        allowed["updated_by"] = updated_by
        if expected_revision is None:
            for key, val in allowed.items():
                setattr(ks, key, val)
            ks.revision = int(ks.revision or 1) + 1
            session.flush()
        else:
            guarded_update(session, KnowledgeSet, ks_id, expected_revision, allowed)
            session.expire(ks)
        record(session, event_code="knowledge_set_updated",
               subject_type="knowledge", subject_id=ks.public_id,
               object_type="knowledge_set", object_id=str(ks_id),
               detail={"fields": sorted(k for k in allowed if k not in (
                   "updated_at", "updated_by"))}, created_by=updated_by)
        return self._ks_view(session, _get_knowledge_set(session, ks_id), {})

    def delete_knowledge_set(
        self, session: Any, ks_id: int, *, deleted_by: str = "api",
    ) -> dict:
        """删除知识集：有 ACTIVE 成员或仍被助手/Wiki 源引用时拒绝（COMMON-0409）。"""
        from backend.core.modules.knowledge.models import (
            DocumentVersion, KnowledgeSetMember)

        ks = _get_knowledge_set(session, ks_id)
        # 只有“仍启用”的成员才拦截删除：文档下架后版本为 DEPRECATED，
        # 成员行按三通道分离规范保持 ACTIVE，但不应再阻塞知识库删除。
        active_members = int(session.scalar(
            select(func.count()).select_from(KnowledgeSetMember)
            .join(DocumentVersion,
                  DocumentVersion.doc_version_id == KnowledgeSetMember.document_version_id)
            .where(
                KnowledgeSetMember.ks_id == ks_id,
                KnowledgeSetMember.status == "ACTIVE",
                DocumentVersion.status != "DEPRECATED")
        ) or 0)
        if active_members:
            raise ApiError("COMMON-0409", details={
                "resource": "knowledge_set", "ks_id": ks_id,
                "reason": "has_active_members", "active_members": active_members})
        _assert_ks_not_in_use_by_assistant(session, ks_id)
        _assert_ks_not_in_use_by_wiki(session, ks_id)

        public_id = ks.public_id
        name = ks.name
        # 先删历史成员行（REMOVED），再删知识集本体；无 FK，顺序仅为可读性。
        session.execute(
            text("DELETE FROM knowledge_set_member WHERE ks_id = :i"), {"i": ks_id})
        session.delete(ks)
        session.flush()
        record(session, event_code="knowledge_set_deleted",
               subject_type="knowledge", subject_id=public_id,
               object_type="knowledge_set", object_id=str(ks_id),
               detail={"name": name}, created_by=deleted_by)
        return {"ks_id": ks_id, "deleted": True}

    def list_set_members(self, session: Any, ks_id: int) -> list[dict]:
        """知识集成员（只列 ACTIVE；带文档与版本状态，供页面移除操作）。"""
        _get_knowledge_set(session, ks_id)
        rows = session.execute(text(
            "SELECT m.member_id, m.ks_id, m.document_version_id, m.status, "
            "d.doc_id, d.public_id AS doc_public_id, d.title, d.doc_type, "
            "d.status AS doc_status, v.version, v.status AS version_status, "
            "v.published_at "
            "FROM knowledge_set_member m "
            "JOIN document_version v ON v.doc_version_id = m.document_version_id "
            "JOIN knowledge_document d ON d.doc_id = v.document_id "
            "WHERE m.ks_id = :i AND m.status = 'ACTIVE' "
            "ORDER BY m.member_id DESC"
        ), {"i": ks_id}).mappings().all()
        return [dict(r) for r in rows]

    def add_set_member(
        self, session: Any, ks_id: int, document_version_id: int, *,
        created_by: str = "api",
    ) -> dict:
        """挂载文档版本到知识集：已存在 REMOVED 则复活，ACTIVE 幂等返回。"""
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgeSetMember,
        )

        _get_knowledge_set(session, ks_id)
        version = session.get(DocumentVersion, int(document_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={
                "doc_version_id": int(document_version_id)})
        member = session.execute(
            select(KnowledgeSetMember).where(
                KnowledgeSetMember.ks_id == ks_id,
                KnowledgeSetMember.document_version_id == int(document_version_id))
        ).scalar_one_or_none()
        if member is None:
            member = KnowledgeSetMember(
                ks_id=ks_id, document_version_id=int(document_version_id),
                status="ACTIVE", created_by=created_by, updated_by=created_by)
            session.add(member)
            session.flush()
        elif member.status != "ACTIVE":
            member.status = "ACTIVE"
            member.updated_at = utcnow()
            member.updated_by = created_by
        record(session, event_code="knowledge_set_member_added",
               subject_type="knowledge", subject_id=str(ks_id),
               object_type="knowledge_set_member", object_id=str(member.member_id),
               detail={"document_version_id": int(document_version_id)},
               created_by=created_by)
        return {"member_id": member.member_id, "ks_id": ks_id,
                "document_version_id": int(document_version_id), "status": "ACTIVE"}

    def remove_set_member(
        self, session: Any, ks_id: int, document_version_id: int, *,
        removed_by: str = "api",
    ) -> dict:
        """从知识集移除：只置成员 REMOVED，不动文档/版本/chunk/向量。"""
        _get_knowledge_set(session, ks_id)
        out = self.remove_from_set(
            session, ks_id, int(document_version_id), created_by=removed_by)
        record(session, event_code="knowledge_set_member_removed",
               subject_type="knowledge", subject_id=str(ks_id),
               object_type="knowledge_set_member", object_id=str(out["member_id"]),
               detail={"document_version_id": int(document_version_id)},
               created_by=removed_by)
        return out

    @staticmethod
    def retriever_policy_fields() -> list[dict]:
        """检索策略字段目录（前端表单渲染用；与校验白名单同源）。"""
        return [
            {"key": key, "type": spec["type"], "default": spec["default"],
             "min": spec.get("min"), "max": spec.get("max")}
            for key, spec in RETRIEVER_POLICY_FIELDS.items()
        ]

    @staticmethod
    def _member_counts(session: Any) -> dict[int, dict[str, int]]:
        rows = session.execute(text(
            "SELECT m.ks_id, count(*) AS member_count, "
            "count(DISTINCT v.document_id) AS document_count "
            "FROM knowledge_set_member m "
            "JOIN document_version v ON v.doc_version_id = m.document_version_id "
            "WHERE m.status = 'ACTIVE' GROUP BY m.ks_id"
        )).mappings().all()
        return {int(r["ks_id"]): {"member_count": int(r["member_count"]),
                                  "document_count": int(r["document_count"])}
                for r in rows}

    def _ks_view(self, session: Any, ks: Any,
                 counts: dict[int, dict[str, int]]) -> dict:
        count = counts.get(int(ks.ks_id), {})
        return {
            "ks_id": int(ks.ks_id), "public_id": ks.public_id, "name": ks.name,
            "category": ks.category, "grade": ks.grade or "INTERNAL",
            "status": ks.status, "revision": int(ks.revision or 1),
            "retriever_config": dict(ks.retriever_config_json or {}),
            "member_count": int(count.get("member_count", 0)),
            "document_count": int(count.get("document_count", 0)),
            "assistant_ref_count": _assistant_ref_count(session, int(ks.ks_id)),
            "wiki_ref_count": _wiki_ref_count(session, int(ks.ks_id)),
            "created_at": ks.created_at, "updated_at": ks.updated_at,
        }

    # ---- Wiki 增量同步（M3-04；04 §8 / 03 §6.5）--------------------------------
    def list_wiki_sources(
        self, session: Any, *, status: str | None = None, page: int = 1,
        page_size: int = 20,
    ) -> dict:
        from backend.core.modules.knowledge.models import KnowledgeWikiSource

        stmt = select(KnowledgeWikiSource)
        if status:
            stmt = stmt.where(KnowledgeWikiSource.status == status)
        total = int(session.scalar(
            select(func.count()).select_from(stmt.subquery())) or 0)
        rows = session.execute(
            stmt.order_by(KnowledgeWikiSource.source_id)
            .limit(page_size).offset((page - 1) * page_size)
        ).scalars().all()
        return {"items": [self._wiki_view(r) for r in rows], "page": page,
                "page_size": page_size, "total": total}

    def create_wiki_source(
        self, session: Any, *, name: str, base_url: str, space_key: str,
        knowledge_set_ids: list[int] | None = None,
        credential_ref: int | None = None, created_by: str = "api",
    ) -> dict:
        """新建 Wiki 同步源：保存前 EgressGuard 出站校验（02 §11）。"""
        from backend.core.modules.knowledge.models import KnowledgeWikiSource

        name, base_url, space_key = _require_wiki_fields(name, base_url, space_key)
        _check_wiki_egress(base_url)
        dup = session.scalar(
            select(KnowledgeWikiSource.source_id)
            .where(KnowledgeWikiSource.name == name)
        )
        if dup is not None:
            raise ApiError("COMMON-0409", details={
                "field": "name", "value": name, "reason": "duplicate"})
        src = KnowledgeWikiSource(
            public_id=new_public_id(), name=name, base_url=base_url,
            space_key=space_key, knowledge_set_ids=_ks_ids(knowledge_set_ids),
            credential_ref=credential_ref, cursor_json={}, status="ACTIVE",
            created_by=created_by, updated_by=created_by,
        )
        session.add(src)
        session.flush()
        record(session, event_code="knowledge_wiki_source_created",
               subject_type="knowledge", subject_id=src.public_id,
               object_type="knowledge_wiki_source",
               object_id=str(src.source_id),
               detail={"space_key": space_key}, created_by=created_by)
        return self._wiki_view(src)

    def update_wiki_source(
        self, session: Any, source_id: int, values: dict, *,
        expected_revision: int | None = None, updated_by: str = "api",
    ) -> dict:
        """更新名称/地址/空间/知识集/凭据；base_url 变更时重新做出站校验。"""
        from backend.core.modules.knowledge.models import KnowledgeWikiSource
        from backend.shared.persistence.base import guarded_update

        src = _get_wiki_source(session, source_id)
        allowed = {k: v for k, v in values.items() if k in (
            "name", "base_url", "space_key", "knowledge_set_ids", "credential_ref")}
        if not allowed:
            raise ApiError("COMMON-0422", details={"field": "wiki_source", "reason": "empty"})
        if "name" in allowed:
            allowed["name"] = str(allowed["name"] or "").strip()
            if not allowed["name"]:
                raise ApiError("COMMON-0422", details={"field": "name"})
            dup = session.scalar(
                select(KnowledgeWikiSource.source_id).where(
                    KnowledgeWikiSource.name == allowed["name"],
                    KnowledgeWikiSource.source_id != source_id)
            )
            if dup is not None:
                raise ApiError("COMMON-0409", details={
                    "field": "name", "value": allowed["name"], "reason": "duplicate"})
        if "base_url" in allowed:
            allowed["base_url"] = str(allowed["base_url"] or "").strip()
            if not allowed["base_url"]:
                raise ApiError("COMMON-0422", details={"field": "base_url"})
            _check_wiki_egress(allowed["base_url"])
        if "space_key" in allowed:
            allowed["space_key"] = str(allowed["space_key"] or "").strip()
            if not allowed["space_key"]:
                raise ApiError("COMMON-0422", details={"field": "space_key"})
        if "knowledge_set_ids" in allowed:
            allowed["knowledge_set_ids"] = _ks_ids(allowed["knowledge_set_ids"])
        allowed["updated_at"] = utcnow()
        allowed["updated_by"] = updated_by
        if expected_revision is None:
            for key, val in allowed.items():
                setattr(src, key, val)
            src.revision = int(src.revision or 1) + 1
            session.flush()
        else:
            guarded_update(session, KnowledgeWikiSource, source_id,
                           expected_revision, allowed)
            session.expire(src)
        record(session, event_code="knowledge_wiki_source_updated",
               subject_type="knowledge", subject_id=src.public_id,
               object_type="knowledge_wiki_source", object_id=str(source_id),
               detail={"fields": sorted(k for k in allowed if k not in (
                   "updated_at", "updated_by"))}, created_by=updated_by)
        return self._wiki_view(_get_wiki_source(session, source_id))

    def set_wiki_source_status(
        self, session: Any, source_id: int, status: str, *,
        expected_revision: int | None = None, actor: str = "api",
    ) -> dict:
        """启停：DISABLED 后 /sync 拒绝（COMMON-0409），水位保留可再启用。"""
        from backend.core.modules.knowledge.models import KnowledgeWikiSource
        from backend.shared.persistence.base import guarded_update

        if status not in WIKI_ALLOWED_STATUSES:
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": list(WIKI_ALLOWED_STATUSES)})
        src = _get_wiki_source(session, source_id)
        values = {"status": status, "updated_at": utcnow(), "updated_by": actor}
        if expected_revision is None:
            src.status = status
            src.updated_at = values["updated_at"]
            src.updated_by = actor
            src.revision = int(src.revision or 1) + 1
            session.flush()
        else:
            guarded_update(session, KnowledgeWikiSource, source_id,
                           expected_revision, values)
            session.expire(src)
        record(session, event_code="knowledge_wiki_source_status",
               subject_type="knowledge", subject_id=src.public_id,
               object_type="knowledge_wiki_source", object_id=str(source_id),
               detail={"status": status}, created_by=actor)
        return self._wiki_view(_get_wiki_source(session, source_id))

    def sync_wiki(self, session: Any, source_id: int, *,
                  actor: str = "wiki.sync") -> dict:
        """按水位增量拉取 Wiki 页面 → 建文档/版本 → 入 q.document 管道。

        - 水位 `cursor_json.last_updated_at/last_page_id`：只处理严格大于水位的页面；
          空页/无新页时原样保留水位；失败保留原水位并把 last_error 写独立事务。
        - `external_ref = "{space_key}:{page_id}"` + (source, external_ref) 唯一索引，
          重复抓取只更新内容变化的页面（同 file_hash 视为 unchanged）。
        - 上游 trashed/deleted 页面 → 文档下架（reason=WIKI_DELETED）。
        """
        from backend.shared.security.egress import EgressDenied, guard_from_settings

        src = _get_wiki_source(session, source_id)
        if src.status != "ACTIVE":
            raise ApiError("COMMON-0409", details={
                "resource": "knowledge_wiki_source", "source_id": source_id,
                "reason": "not_active"})
        cursor_before = dict(src.cursor_json or {})
        watermark = str(cursor_before.get("last_updated_at") or "")
        page_id_watermark = str(cursor_before.get("last_page_id") or "")
        headers = _wiki_headers(src)
        url = src.base_url.rstrip("/") + "/rest/api/content"
        started = time.monotonic()
        counts = {"fetched": 0, "created": 0, "updated": 0,
                  "unchanged": 0, "skipped": 0, "deprecated": 0}
        latest = (watermark, page_id_watermark)
        page_size = WIKI_PAGE_LIMIT
        start = 0
        try:
            with guard_from_settings().client(
                    purpose=WIKI_PURPOSE, timeout_s=WIKI_TIMEOUT_S) as client:
                for _ in range(WIKI_MAX_PAGES):
                    params: dict[str, Any] = {
                        "spaceKey": src.space_key,
                        "expand": "body.storage,version",
                        "limit": page_size, "start": start,
                    }
                    if watermark:
                        params["updatedAfter"] = watermark
                    resp = client.get(url, params=params, headers=headers)
                    if not 200 <= int(resp.status_code) < 300:
                        raise RuntimeError(f"wiki non-2xx: {resp.status_code}")
                    payload = resp.json()
                    results = payload.get("results") if isinstance(payload, dict) else None
                    if not isinstance(results, list):
                        raise TypeError("wiki response missing results")
                    counts["fetched"] += len(results)
                    for page in results:
                        if not isinstance(page, dict):
                            counts["skipped"] += 1
                            continue
                        key = (_page_when(page), str(page.get("id") or ""))
                        if _not_newer(key, latest):
                            continue
                        outcome = self._sync_wiki_page(
                            session, src, page, actor=actor,
                            knowledge_set_ids=src.knowledge_set_ids or [])
                        counts[outcome] = counts.get(outcome, 0) + 1
                        latest = max(latest, key)
                    start += len(results)
                    if len(results) < page_size:
                        break
        except EgressDenied as exc:
            _record_wiki_failure(source_id, f"egress denied: {exc.reason}", actor)
            raise ApiError("DS-1002", message=WIKI_DENY_MSG) from None
        except Exception as exc:  # 对外统一文案，细节只留 last_error
            logger.warning("wiki sync failed source=%s", source_id, exc_info=True)
            _record_wiki_failure(source_id, f"{type(exc).__name__}: {exc}"[:500], actor)
            raise ApiError("COMMON-0503", details={
                "resource": "knowledge_wiki_source.sync"}) from None

        now = utcnow()
        next_cursor = dict(cursor_before)
        if latest[0] or latest[1]:
            next_cursor["last_updated_at"] = latest[0]
            next_cursor["last_page_id"] = latest[1]
        advanced = (next_cursor.get("last_updated_at") != cursor_before.get("last_updated_at")
                    or next_cursor.get("last_page_id") != cursor_before.get("last_page_id"))
        next_cursor["synced_at"] = now.isoformat()
        src.cursor_json = next_cursor
        src.last_sync_at = now
        src.last_error = None
        src.revision = int(src.revision or 1) + 1
        src.updated_at = now
        src.updated_by = actor
        session.flush()
        duration_ms = int((time.monotonic() - started) * 1000)
        record(session, event_code="knowledge_wiki_sync",
               subject_type="knowledge", subject_id=src.public_id,
               object_type="knowledge_wiki_source", object_id=str(source_id),
               detail={"space_key": src.space_key, "advanced": advanced,
                       "duration_ms": duration_ms, **counts},
               created_by=actor)
        return {"source_id": int(source_id), "space_key": src.space_key,
                **counts, "advanced": advanced, "cursor_before": cursor_before,
                "next_cursor": next_cursor, "revision": int(src.revision),
                "last_sync_at": now, "duration_ms": duration_ms}

    def _sync_wiki_page(
        self, session: Any, src: Any, page: dict, *, actor: str,
        knowledge_set_ids: list,
    ) -> str:
        """单页 upsert：文档（source=WIKI_SYNC）+ 新版本 + 成员 + 入队。"""
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgeDocument,
            KnowledgeSetMember,
        )

        page_id = str(page.get("id") or "").strip()
        page_status = str(page.get("status") or "").lower()
        external_ref = f"{src.space_key}:{page_id}" if page_id else ""
        if not external_ref:
            return "skipped"
        if page_status in ("trashed", "deleted"):
            doc = session.scalar(select(KnowledgeDocument).where(
                KnowledgeDocument.source == "WIKI_SYNC",
                KnowledgeDocument.external_ref == external_ref))
            if doc is None:
                return "skipped"
            try:
                self.deprecate_document(session, doc.doc_id, reason="WIKI_DELETED",
                                        created_by=actor)
            except ApiError as exc:
                if exc.code == ERR_DOC_STATE:   # 已被下架：幂等
                    return "skipped"
                raise
            return "deprecated"

        body = page.get("body") or {}
        storage = body.get("storage") if isinstance(body, dict) else None
        html = str((storage or {}).get("value") or "") if isinstance(storage, dict) else ""
        text_body = _html_to_text(html)
        if not text_body.strip():
            return "skipped"
        title = (str(page.get("title") or "").strip() or f"Wiki {page_id}")[:512]
        digest = hashlib.sha256(text_body.encode("utf-8")).hexdigest()

        doc = session.scalar(select(KnowledgeDocument).where(
            KnowledgeDocument.source == "WIKI_SYNC",
            KnowledgeDocument.external_ref == external_ref))
        last: Any = None
        if doc is None:
            doc = KnowledgeDocument(
                public_id=new_public_id(), title=title, doc_type="WIKI",
                source="WIKI_SYNC", external_ref=external_ref, status="DISABLED",
                created_by=actor, updated_by=actor,
            )
            session.add(doc)
            session.flush()
        else:
            last = session.execute(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == doc.doc_id)
                .order_by(DocumentVersion.version.desc()).limit(1)
            ).scalar_one_or_none()
            if last is not None and last.file_hash == digest:
                return "unchanged"
            doc.title = title
            doc.updated_at = utcnow()
            doc.updated_by = actor
            if doc.status != "ACTIVE":
                doc.status = "DISABLED"

        version_no = 1 if last is None else int(last.version) + 1
        minio_key = f"knowledge/{doc.public_id}/v{version_no}"
        _put_original(minio_key, text_body.encode("utf-8"), content_type="text/markdown")
        version = DocumentVersion(
            public_id=new_public_id(), document_id=doc.doc_id, version=version_no,
            minio_key=minio_key, file_hash=digest, status="UPLOADED",
            created_by=actor, updated_by=actor,
        )
        session.add(version)
        session.flush()
        for ks_id in knowledge_set_ids or []:
            session.add(KnowledgeSetMember(
                ks_id=int(ks_id), document_version_id=version.doc_version_id,
                created_by=actor, updated_by=actor,
            ))
        # 新版本未发布前文档维持 DISABLED（04 §8：有活动版本才 ACTIVE）
        TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload={"doc_version_id": version.doc_version_id},
            idempotency_key=f"document.process:{version.doc_version_id}",
            queue=QUEUE_DOCUMENT, session=session,
        )
        return "created" if last is None else "updated"

    # ---- 已复核案例入库（M3-04；06 §8.1 CASE 字段）-----------------------------
    def ingest_review_case(
        self, session: Any, review_id: int, *,
        knowledge_set_ids: list[int] | None = None, created_by: str = "api",
    ) -> dict:
        """把复核结论写成案例文档（doc_type=CASE，source=CASE_REVIEW）。

        案例字段（content_json）：phenomenon/environment/root_cause/actions/outcome；
        `external_ref = "review:{review_id}"` 保证同一复核只入库一次，内容变化才升版本。
        """
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.incident.service import IncidentService
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgeDocument,
            KnowledgeSetMember,
        )

        case = IncidentService().get_review_case(session, review_id)
        external_ref = f"review:{int(review_id)}"
        content = {
            "review_id": int(review_id),
            "incident_id": case.get("incident_id"),
            "incident_public_id": case.get("incident_public_id"),
            "biz_no": case.get("biz_no"),
            "title": case.get("title"),
            "severity": case.get("severity"),
            "business": case.get("business"),
            "phenomenon": case.get("basis") or case.get("actual_root_cause") or "",
            "environment": case.get("environment") or "",
            "root_cause": case.get("actual_root_cause") or "",
            "actions": case.get("disposal_result") or "",
            "outcome": case.get("incident_status") or "",
            "cause_code": case.get("cause_code"),
            "reviewer": case.get("reviewer"),
        }
        rendered = _render_case_markdown(content)
        digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
        title = f"案例 {content['biz_no'] or review_id} {content['title'] or ''}".strip()[:512]

        doc = session.scalar(select(KnowledgeDocument).where(
            KnowledgeDocument.source == "CASE_REVIEW",
            KnowledgeDocument.external_ref == external_ref))
        last: Any = None
        if doc is None:
            doc = KnowledgeDocument(
                public_id=new_public_id(), title=title, doc_type="CASE",
                source="CASE_REVIEW", external_ref=external_ref, status="DISABLED",
                content_json=content, created_by=created_by, updated_by=created_by,
            )
            session.add(doc)
            session.flush()
        else:
            last = session.execute(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == doc.doc_id)
                .order_by(DocumentVersion.version.desc()).limit(1)
            ).scalar_one_or_none()
            if last is not None and last.file_hash == digest:
                return {"doc_id": doc.doc_id, "doc_public_id": doc.public_id,
                        "doc_version_id": last.doc_version_id, "status": "UNCHANGED",
                        "external_ref": external_ref}
            doc.title = title
            doc.content_json = content
            doc.updated_at = utcnow()
            doc.updated_by = created_by

        version_no = 1 if last is None else int(last.version) + 1
        minio_key = f"knowledge/{doc.public_id}/v{version_no}"
        _put_original(minio_key, rendered.encode("utf-8"), content_type="text/markdown")
        version = DocumentVersion(
            public_id=new_public_id(), document_id=doc.doc_id, version=version_no,
            minio_key=minio_key, file_hash=digest, status="UPLOADED",
            created_by=created_by, updated_by=created_by,
        )
        session.add(version)
        session.flush()
        for ks_id in knowledge_set_ids or []:
            session.add(KnowledgeSetMember(
                ks_id=int(ks_id), document_version_id=version.doc_version_id,
                created_by=created_by, updated_by=created_by,
            ))
        TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload={"doc_version_id": version.doc_version_id},
            idempotency_key=f"document.process:{version.doc_version_id}",
            queue=QUEUE_DOCUMENT, session=session,
        )
        record(session, event_code="knowledge_case_ingested",
               subject_type="knowledge", subject_id=doc.public_id,
               object_type="knowledge_document", object_id=str(doc.doc_id),
               detail={"review_id": int(review_id),
                       "version": version.version}, created_by=created_by)
        return {"doc_id": doc.doc_id, "doc_public_id": doc.public_id,
                "doc_version_id": version.doc_version_id,
                "version": version.version, "status": "QUEUED",
                "external_ref": external_ref}

    # ---- 三类失效 1 的反向：文档重新上架（DEPRECATED → 重新走管道） --------
    def republish_document(
        self, session: Any, doc_id: int, *, created_by: str = "api",
    ) -> dict:
        """把已下架的文档重新上架：复用原版本与原件，重新解析/索引后发布。

        - 只接受最新版本为 DEPRECATED 且文档当前没有其他活动版本；
        - 状态重置为 UPLOADED，清除下架标记后重新入队 document.process；
        - 原 chunk 布局不变时管道直接复用（向量重新 upsert）。
        """
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import DocumentVersion

        version = session.execute(
            select(DocumentVersion).where(DocumentVersion.document_id == doc_id)
            .order_by(DocumentVersion.version.desc()).limit(1)
        ).scalar_one_or_none()
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_id": doc_id})
        if version.status != "DEPRECATED":
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": doc_id, "status": version.status, "action": "republish"})
        active = session.execute(
            select(DocumentVersion.doc_version_id).where(
                DocumentVersion.document_id == doc_id,
                DocumentVersion.active_document_id.is_not(None),
                DocumentVersion.doc_version_id != version.doc_version_id,
            ).limit(1)
        ).first()
        if active is not None:
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": doc_id, "reason": "another_version_active"})

        now = utcnow()
        session.execute(
            text("UPDATE document_version SET status = 'UPLOADED', "
                 "active_document_id = NULL, deprecated_at = NULL, "
                 "deprecate_reason = NULL, process_step = NULL, error_summary = NULL, "
                 "index_vector_ok = FALSE, index_keyword_ok = FALSE, "
                 "revision = revision + 1, updated_at = :now, updated_by = :by "
                 "WHERE doc_version_id = :i"),
            {"now": now, "by": created_by, "i": version.doc_version_id},
        )
        payload: dict[str, Any] = {"doc_version_id": version.doc_version_id}
        if version.embedding_collection:
            payload["rebuild_collection"] = version.embedding_collection
        TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=f"document.process:{version.doc_version_id}",
            queue=QUEUE_DOCUMENT,
            session=session,
            requeue=True,
        )
        record(session, event_code="knowledge_document_republished",
               subject_type="knowledge", subject_id=str(doc_id),
               object_type="knowledge_document", object_id=str(doc_id),
               detail={"doc_version_id": version.doc_version_id, "version": version.version},
               created_by=created_by)
        return {"doc_id": doc_id, "doc_version_id": version.doc_version_id,
                "status": "QUEUED"}

    @staticmethod
    def _wiki_view(src: Any) -> dict:
        return {
            "source_id": int(src.source_id), "public_id": src.public_id,
            "name": src.name, "base_url": src.base_url, "space_key": src.space_key,
            "knowledge_set_ids": list(src.knowledge_set_ids or []),
            "credential_ref": src.credential_ref,
            "cursor_json": dict(src.cursor_json or {}),
            "status": src.status, "revision": int(src.revision or 1),
            "last_sync_at": src.last_sync_at, "last_error": src.last_error,
            "created_at": src.created_at, "updated_at": src.updated_at,
        }

    # ---- 三类失效 1：文档下架（全局；M2-KN-04）--------------------------------
    def deprecate_document(
        self, session: Any, doc_id: int, *, reason: str = "DELISTED",
        created_by: str = "api",
    ) -> dict:
        """版本 DEPRECATED + chunk PURGE_PENDING + outbox(VECTOR_PURGE)（同事务）。

        提交即不可检索（查询按激活键过滤），向量删除异步；knowledge_set_member
        不动（三通道分离规范）。
        """
        from backend.core.engines.task.models import Outbox
        from backend.core.modules.knowledge.models import DocumentVersion

        version = session.execute(
            select(DocumentVersion).where(
                DocumentVersion.document_id == doc_id,
                DocumentVersion.active_document_id.is_not(None),
            ).with_for_update()
        ).scalar_one_or_none()
        if version is None:
            # 无活动版本：查询是否存在该文档（404 / 409 区分）
            exists = session.execute(
                select(DocumentVersion.doc_version_id)
                .where(DocumentVersion.document_id == doc_id).limit(1)
            ).first()
            if exists is None:
                raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_id": doc_id})
            raise ApiError(ERR_DOC_STATE, details={"doc_id": doc_id,
                                                   "status": "no_active_version"})
        now = utcnow()
        session.execute(
            text("UPDATE document_version SET active_document_id = NULL, "
                 "status = 'DEPRECATED', deprecated_at = :now, deprecate_reason = :r, "
                 "revision = revision + 1, updated_at = :now, updated_by = :by "
                 "WHERE doc_version_id = :i"),
            {"now": now, "r": reason, "by": created_by, "i": version.doc_version_id},
        )
        session.execute(
            text("UPDATE chunk SET vector_state = 'PURGE_PENDING', "
                 "updated_at = :now, updated_by = :by "
                 "WHERE document_version_id = :i AND vector_state = 'DONE'"),
            {"now": now, "by": created_by, "i": version.doc_version_id},
        )
        session.execute(
            text("UPDATE knowledge_document SET status = 'DISABLED', "
                 "revision = revision + 1, updated_at = :now, updated_by = :by "
                 "WHERE doc_id = :d"),
            {"now": now, "by": created_by, "d": doc_id},
        )
        session.add(Outbox(
            public_id=new_public_id(),
            purpose="VECTOR_PURGE",
            operation_key=f"VECTOR_PURGE:{version.doc_version_id}",
            payload_json={"version_id": version.doc_version_id,
                          "collection": version.embedding_collection},
            created_by=created_by,
        ))
        record(session, event_code="knowledge_deprecate",
               subject_type="knowledge", subject_id=str(doc_id),
               object_type="document_version",
               object_id=str(version.doc_version_id),
               detail={"reason": reason}, created_by=created_by)
        return {"doc_version_id": version.doc_version_id, "status": "DEPRECATED",
                "reason": reason}

    # ---- 三类失效 2：从知识集移除（成员关系；M2-KN-04）--------------------------
    def remove_from_set(
        self, session: Any, ks_id: int, doc_version_id: int, *, created_by: str = "api",
    ) -> dict:
        """只改 knowledge_set_member → REMOVED；文档/chunk/向量/状态机全部不动。"""
        from backend.core.modules.knowledge.models import KnowledgeSetMember

        member = session.execute(
            select(KnowledgeSetMember).where(
                KnowledgeSetMember.ks_id == ks_id,
                KnowledgeSetMember.document_version_id == doc_version_id,
            )
        ).scalar_one_or_none()
        if member is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={
                "ks_id": ks_id, "doc_version_id": doc_version_id})
        member.status = "REMOVED"
        member.updated_at = utcnow()
        member.updated_by = created_by
        return {"member_id": member.member_id, "status": "REMOVED"}


def _get_knowledge_set(session: Any, ks_id: int) -> Any:

    ks = session.get(KnowledgeSet, int(ks_id))
    if ks is None:
        raise ApiError("COMMON-0404", details={
            "resource": "knowledge_set", "ks_id": int(ks_id)})
    return ks


def _require_ks_name(name: Any) -> str:
    value = str(name or "").strip()
    if not value:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "required"})
    if len(value) > 256:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "too_long", "max": 256})
    return value


KS_GRADES = ("PUBLIC", "INTERNAL", "CONFIDENTIAL")


def _normalize_category(category: Any) -> str | None:
    """知识库分类：自由文本（如“运维手册”），空值表示未分类。"""
    if category is None:
        return None
    value = str(category).strip()
    if not value:
        return None
    if len(value) > 64:
        raise ApiError("COMMON-0422", details={
            "field": "category", "reason": "too_long", "max": 64})
    return value


def _normalize_grade(grade: Any) -> str:
    """知识库分级：PUBLIC 公开 / INTERNAL 内部 / CONFIDENTIAL 机密。"""
    value = str(grade or "INTERNAL").strip().upper()
    if value not in KS_GRADES:
        raise ApiError("COMMON-0422", details={
            "field": "grade", "allowed": list(KS_GRADES)})
    return value


CLEAN_STRATEGY_STATUSES = ("ACTIVE", "DISABLED")


def _require_strategy_name(name: Any) -> str:
    value = str(name or "").strip()
    if not value:
        raise ApiError("COMMON-0422", details={"field": "name", "reason": "empty"})
    if len(value) > 128:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "too_long", "max": 128})
    return value


def _normalize_strategy_status(status: Any) -> str:
    value = str(status or "ACTIVE").strip().upper()
    if value not in CLEAN_STRATEGY_STATUSES:
        raise ApiError("COMMON-0422", details={
            "field": "status", "allowed": list(CLEAN_STRATEGY_STATUSES)})
    return value


def _assert_ks_name_unique(session: Any, name: str,
                           exclude_id: int | None = None) -> None:

    stmt = select(KnowledgeSet.ks_id).where(KnowledgeSet.name == name)
    if exclude_id is not None:
        stmt = stmt.where(KnowledgeSet.ks_id != int(exclude_id))
    if session.scalar(stmt) is not None:
        raise ApiError("COMMON-0409", details={
            "field": "name", "value": name, "reason": "duplicate"})


def _normalize_retriever_config(config: Any) -> dict:
    """检索策略规整与校验：未知键/类型/范围不符 → COMMON-0422。

    None/空对象返回默认策略（与字段目录一致），避免前端显式清空后策略丢失。
    """
    if config is None:
        return {k: v["default"] for k, v in RETRIEVER_POLICY_FIELDS.items()}
    if not isinstance(config, dict):
        raise ApiError("COMMON-0422", details={
            "field": "retriever_config", "reason": "not_object"})
    normalized: dict[str, Any] = {}
    for key, raw in config.items():
        spec = RETRIEVER_POLICY_FIELDS.get(key)
        if spec is None:
            raise ApiError("COMMON-0422", details={
                "field": "retriever_config", "reason": "unknown_key", "key": key})
        kind = spec["type"]
        if kind == "bool":
            if not isinstance(raw, bool):
                raise ApiError("COMMON-0422", details={
                    "field": key, "reason": "not_bool"})
            normalized[key] = raw
            continue
        if isinstance(raw, bool) or raw in (None, ""):
            raise ApiError("COMMON-0422", details={
                "field": key, "reason": "not_number"})
        try:
            value = int(raw) if kind == "int" else float(raw)
        except (TypeError, ValueError):
            raise ApiError("COMMON-0422", details={
                "field": key, "reason": "not_number"}) from None
        if kind == "int" and value != float(raw):
            raise ApiError("COMMON-0422", details={
                "field": key, "reason": "not_integer"})
        if "min" in spec and value < spec["min"]:
            raise ApiError("COMMON-0422", details={
                "field": key, "reason": "below_min", "min": spec["min"]})
        if "max" in spec and value > spec["max"]:
            raise ApiError("COMMON-0422", details={
                "field": key, "reason": "above_max", "max": spec["max"]})
        normalized[key] = value
    return normalized


def _assistant_ref_count(session: Any, ks_id: int) -> int:
    """被助手配置引用的数量（只读完整性检查；知识集删除/停用前置护栏）。"""
    return int(session.execute(
        text("SELECT count(*) FROM assistant_config WHERE :ks = ANY(knowledge_set_ids)"),
        {"ks": int(ks_id)},
    ).scalar_one() or 0)


def _wiki_ref_count(session: Any, ks_id: int) -> int:
    from backend.core.modules.knowledge.models import KnowledgeWikiSource

    rows = session.execute(
        select(KnowledgeWikiSource.knowledge_set_ids)).all()
    return sum(1 for (ids,) in rows if ks_id in [int(x) for x in (ids or [])])


def _assert_ks_not_in_use_by_assistant(session: Any, ks_id: int) -> None:
    count = _assistant_ref_count(session, ks_id)
    if count:
        raise ApiError("COMMON-0409", details={
            "resource": "knowledge_set", "ks_id": int(ks_id),
            "reason": "referenced_by_assistant", "assistant_refs": count})


def _assert_ks_not_in_use_by_wiki(session: Any, ks_id: int) -> None:
    count = _wiki_ref_count(session, ks_id)
    if count:
        raise ApiError("COMMON-0409", details={
            "resource": "knowledge_set", "ks_id": int(ks_id),
            "reason": "referenced_by_wiki_source", "wiki_refs": count})


def _get_wiki_source(session: Any, source_id: int) -> Any:
    from backend.core.modules.knowledge.models import KnowledgeWikiSource

    src = session.get(KnowledgeWikiSource, int(source_id))
    if src is None:
        raise ApiError("COMMON-0404", details={
            "resource": "knowledge_wiki_source", "source_id": int(source_id)})
    return src


def _require_wiki_fields(name: str, base_url: str, space_key: str) -> tuple[str, str, str]:
    """名称/地址/空间必填与长度校验（COMMON-0422）。"""
    limits = {"name": (name, 128), "base_url": (base_url, 512),
              "space_key": (space_key, 128)}
    cleaned: dict[str, str] = {}
    for field, (value, max_len) in limits.items():
        text_value = str(value or "").strip()
        if not text_value:
            raise ApiError("COMMON-0422", details={"field": field, "reason": "required"})
        if len(text_value) > max_len:
            raise ApiError("COMMON-0422", details={
                "field": field, "reason": "too_long", "max": max_len})
        cleaned[field] = text_value
    return cleaned["name"], cleaned["base_url"], cleaned["space_key"]


def _ks_ids(values: Any) -> list[int]:
    """知识集 ID 列表规整（去重排序；非整数 → COMMON-0422）。"""
    if values in (None, ""):
        return []
    if not isinstance(values, (list, tuple)):
        raise ApiError("COMMON-0422", details={"field": "knowledge_set_ids"})
    out: set[int] = set()
    for value in values:
        try:
            out.add(int(value))
        except (TypeError, ValueError):
            raise ApiError("COMMON-0422", details={
                "field": "knowledge_set_ids", "reason": "not_integer"}) from None
    return sorted(out)


def _check_wiki_egress(base_url: str) -> None:
    """保存配置时出站校验：私网/回环默认拒绝（02 §11 规则 2/3）。"""
    from backend.shared.security.egress import EgressDenied, guard_from_settings

    try:
        guard_from_settings().check_url(base_url, purpose=WIKI_PURPOSE)
    except EgressDenied as exc:
        logger.warning("wiki egress denied url=%s: %s", base_url, exc.reason)
        raise ApiError("DS-1002", message=WIKI_DENY_MSG) from None


def _wiki_headers(src: Any) -> dict[str, str]:
    """同步请求头：可选凭据以 Bearer 注入（凭据仅内存使用，不落日志）。"""
    headers = {"Accept": "application/json"}
    if getattr(src, "credential_ref", None):
        from backend.core.modules.identity.service import IdentityService

        secret = IdentityService().inject_credential_by_id(int(src.credential_ref))
        headers["Authorization"] = f"Bearer {secret}"
    return headers


def _page_when(page: dict) -> str:
    version = page.get("version") or {}
    when = version.get("when") if isinstance(version, dict) else None
    return str(when or "")


def _not_newer(key: tuple[str, str], watermark: tuple[str, str]) -> bool:
    """复合水位比较：(version.when, page_id) 严格大于水位才算新页面。"""
    when, page_id = key
    mark_when, mark_page = watermark
    if not mark_when and not mark_page:
        return False
    if when != mark_when:
        return when < mark_when
    if not page_id or not mark_page:
        return page_id == mark_page
    return page_id <= mark_page


def _html_to_text(raw: str) -> str:
    """Wiki storage 格式 HTML → 纯文本（段落/换行保留，标签剥离）。"""
    if not raw:
        return ""
    body = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    body = re.sub(r"(?i)<br\s*/?>", "\n", body)
    body = re.sub(r"(?i)</(p|div|li|h[1-6]|tr|table)>", "\n", body)
    body = _TAG_RE.sub(" ", body)
    body = html_lib.unescape(body)
    lines = [line.strip() for line in body.splitlines()]
    body = "\n".join(line for line in lines)
    body = re.sub(r"[ \t]{2,}", " ", body)
    return _BLANK_LINE_RE.sub("\n\n", body).strip()


def _render_case_markdown(content: dict) -> str:
    """案例文档正文（供 chunk/向量化；字段与 content_json 一致）。"""
    lines = [
        f"# 案例：{content.get('title') or content.get('biz_no') or ''}".strip(),
        "",
        f"- 事件编号：{content.get('biz_no') or '—'}",
        f"- 严重度：{content.get('severity') or '—'}",
        f"- 业务系统：{content.get('business') or '—'}",
        f"- 环境：{content.get('environment') or '—'}",
        f"- 现象：{content.get('phenomenon') or '—'}",
        (f"- 根因：{content.get('root_cause') or '—'}"
         f"（{content.get('cause_code') or 'UNCLASSIFIED'}）"),
        f"- 处置动作：{content.get('actions') or '—'}",
        f"- 处置结果：{content.get('outcome') or '—'}",
        f"- 复核人：{content.get('reviewer') or '—'}",
    ]
    return "\n".join(lines) + "\n"


def _record_wiki_failure(source_id: int, message: str, actor: str) -> None:
    """失败登记（REQUIRES_NEW）：水位不推进，last_error 独立提交。"""
    from backend.shared.persistence import transactional as tx

    @tx("REQUIRES_NEW")
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        current_session().execute(text(
            "UPDATE knowledge_wiki_source SET last_error = :e, updated_at = now(), "
            "updated_by = :by, revision = revision + 1 WHERE source_id = :i"
        ), {"e": message, "by": actor, "i": int(source_id)})

    try:
        _run()
    except Exception:  # 登记失败不掩盖原始同步异常
        logger.warning("record wiki sync failure failed source=%s", source_id, exc_info=True)


def _content_type(doc_type: str) -> str:
    return {"MD": "text/markdown", "PDF": "application/pdf", "WORD":
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "EXCEL": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "IMAGE": "application/octet-stream",
            "HTML": "text/html"}.get(doc_type, "application/octet-stream")


def _put_original(key: str, data: bytes, content_type: str) -> None:
    """原件入 MinIO 原件桶（键前缀 knowledge/ 与分析运行大对象隔离；
    缺 OPS_MINIO_ENDPOINT 时仅登记键（开发态降级），生产环境必配）。"""
    import os

    from backend.settings import get_settings

    if not (os.environ.get("OPS_MINIO_ENDPOINT") or get_settings().minio_endpoint):
        logger.warning("MinIO 未配置，原件 %s 仅登记未上传（开发态降级）", key)
        return
    from backend.core.infrastructure.minio import ORIGINALS_BUCKET, ArtifactStore

    ArtifactStore(ORIGINALS_BUCKET).put_bytes(key, data, content_type=content_type)
