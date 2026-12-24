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
import json
import logging
from typing import Any, Mapping

from sqlalchemy import delete, func, select, text

from backend.core.modules.audit.service import record  # 跨模块唯一合法路径（importlinter 已登记）
from backend.core.modules.authorization.service import AuthorizationService
from backend.core.modules.knowledge.pipeline import (
    ERR_DOC_NOT_FOUND,
    ERR_DOC_STATE,
    ERR_VECTOR_UNAVAILABLE,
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
from backend.core.modules.knowledge.planner import (
    DEFAULT_PIPELINE_CLEAN_CONFIG,
    PIPELINE_POLICY_BOUNDS,
    PLANNER_PROMPT_VERSION,
    effective_pipeline_policy,
    normalize_pipeline_clean_config,
    normalize_pipeline_policy,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

logger = logging.getLogger(__name__)

QUEUE_DOCUMENT = "q.document"

PIPELINE_STATUSES: tuple[str, ...] = ("ACTIVE", "DISABLED")
PIPELINE_RUN_STATUSES: tuple[str, ...] = (
    "RUNNING", "SUCCEEDED", "FALLBACK", "FAILED", "CANCELED",
)
PIPELINE_RUN_STAGES: tuple[str, ...] = (
    "UPLOAD", "PARSE", "CLEAN", "PLAN", "CHUNK", "INDEX", "DONE",
)

# ---- 知识集检索策略（06 §8.4 retrieval_policy_json）---------------------------
# 字段白名单与默认值：前端表单、后端校验、检索引擎三处同源（改这里即生效）。
RETRIEVER_POLICY_FIELDS: dict[str, dict[str, Any]] = {
    "vector_top_k": {"type": "int", "default": 8, "min": 1, "max": 100},
    "keyword_top_k": {"type": "int", "default": 8, "min": 1, "max": 100},
    "rrf_k": {"type": "int", "default": 60, "min": 1, "max": 100},
    "rerank_enabled": {"type": "bool", "default": True},
    "rerank_top_n": {"type": "int", "default": 8, "min": 0, "max": 100},
    "min_score": {"type": "float", "default": 0.0, "min": 0.0, "max": 1.0},
    "parent_expand": {"type": "bool", "default": True},
    "budget_tokens": {"type": "int", "default": 4000, "min": 256, "max": 32000},
    "exact_enabled": {"type": "bool", "default": True},
    "ef": {"type": "int", "default": 64, "min": 16, "max": 512},
}
KS_STATUSES = ("ACTIVE", "DISABLED")


def converge_canceled_knowledge_job(
    session: Any, job_id: int, reason: str = "任务被取消",
) -> bool:
    """跨模块合法入口（task.service 仅允许 import 本模块 service）：收敛取消的 run/版本。"""
    from backend.core.modules.knowledge.pipeline import sync_canceled_job_run

    return sync_canceled_job_run(session, job_id, reason)


def _resolve_owner_org(session: Any, user_id: int | None) -> str | None:
    """按认证用户 sys_user.org_id 关联 sys_org.name 推导 owner_org；失败/无组织为 None。"""
    if user_id is None:
        return None
    try:
        value = session.execute(text(
            "SELECT o.name FROM public.sys_org o "
            "JOIN public.sys_user u ON u.org_id = o.org_id "
            "WHERE u.sys_user_id = :uid"), {"uid": int(user_id)}).scalar()
    except Exception as exc:  # noqa: BLE001 — 组织元数据不阻断上传
        logger.warning("resolve owner_org failed user=%s: %s", user_id, exc)
        return None
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value[:128] if text_value else None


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
            payload={"doc_version_id": version_id, "rebuild_collection": collection,
                     "mode": "vectors"},
            idempotency_key=f"document.process:{version_id}",
            queue=QUEUE_DOCUMENT, session=session,
            single_active=True,
        )
        record(session, event_code="knowledge_index_stale", subject_type="SYSTEM",
               subject_id="document.index_consistency", object_type="document_version",
               object_id=str(version_id), result="SUCCESS", detail={"collection": collection})
        return True

    def search(self, session: Any, user_id: int, knowledge_set_ids: list[int],
               query: str, top_k: int, keyword_weight: float | None = None) -> dict:
        allowed = AuthorizationService.granted_resource_ids(
            session, user_id, "KNOWLEDGE_SET", knowledge_set_ids)
        if knowledge_set_ids and not allowed:
            raise ApiError("AUTH-1403", message="当前角色没有可检索的知识库，请检查授权和知识库状态。")
        rerank_enabled, rerank_top_n = self.effective_rerank_policy(session, allowed)
        return KnowledgeSearchService().search(
            session, allowed, query, top_k=top_k,
            rerank_enabled=rerank_enabled if keyword_weight is None else False,
            rerank_top_n=rerank_top_n, keyword_weight=keyword_weight)

    @staticmethod
    def effective_rerank_policy(
        session: Any, ks_ids: list[int],
    ) -> tuple[bool | None, int | None]:
        """多库同检时的生效重排策略：任一库开启即开启，top_n 取开启库最大值。

        单库查询时等价于该库自己的检索策略；库配置缺失时返回 (None, None)，
        由检索服务回落到全局默认（settings 默认开启）。返回 None 表示交给默认值，
        这样「字段没存过」和「显式关闭」能区分开。
        """
        if not ks_ids:
            return None, None
        rows = session.execute(
            text("SELECT retriever_config_json FROM knowledge_set WHERE ks_id = ANY(:ids)"),
            {"ids": ks_ids},
        ).scalars().all()
        if not rows:
            return None, None
        enabled = False
        top_ns: list[int] = []
        for cfg in rows:
            if isinstance(cfg, str):
                try:
                    cfg = json.loads(cfg)
                except ValueError:
                    cfg = {}
            cfg = cfg if isinstance(cfg, dict) else {}
            if bool(cfg.get("rerank_enabled", True)):
                enabled = True
                try:
                    top_ns.append(int(cfg.get("rerank_top_n", 8)))
                except (TypeError, ValueError):
                    top_ns.append(8)
        if not enabled:
            return False, None
        return True, max(top_ns) if top_ns else None

    @staticmethod
    def require_document_access(session: Any, user_id: int, version_id: int) -> None:
        from backend.core.modules.knowledge.models import KnowledgeSetMember

        memberships = session.scalars(select(KnowledgeSetMember.ks_id).where(
            KnowledgeSetMember.document_version_id == version_id,
            KnowledgeSetMember.status == "ACTIVE",
        )).all()
        if not AuthorizationService.granted_resource_ids(session, user_id, "KNOWLEDGE_SET", memberships):
            raise ApiError("AUTH-1403")

    def read_attachment(self, session: Any, user_id: int, attachment_id: int) -> bytes:
        """按活动文档版本和当前知识集授权读取原件。"""
        from backend.core.infrastructure.minio import read_original
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgeDocument,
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

        self.require_document_access(session, user_id, attachment_id)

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
        pipeline_id: int | None = None,
        user_id: int | None = None,
    ) -> dict:
        """文件入 MinIO 原件桶 → 建 knowledge_document + document_version(UPLOADED)
        →（事务内）TaskEngine.submit document.process。返回文档/版本标识。

        chunk_config：分段配置（模式/分隔符/块大小/重叠），落
        document_version.parse_meta_json；缺省沿用父子分段 M1 口径。
        clean_config：清洗策略（strategy + custom_rules + exclude_patterns）。
        pipeline_id：可选知识流水线；提供时创建运行记录并把 pipeline_id/run_id
        放入 document.process payload（由 worker 内 LLM 规划分段）；缺省保持
        原有人工上传行为完全不变。"""
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgeDocument,
            KnowledgeSetMember,
            KnowledgePipelineRun,
        )

        # 上传四路径（冻结口径）：
        # 1) 带 pipeline_id 且显式传 chunk_config/clean_config 任一 → COMMON-0422，
        #    在任何写入（doc/version/MinIO/job/run）之前拒绝，保证无副作用；
        # 2) 带 pipeline_id、未传显式配置 → 指定模板，worker LLM 规划（chunk_config
        #    初始值取模板 defaults；clean_config 按模板 policy_json.clean_config 绑定
        #    解析并快照，引用策略缺失/停用时确定性回退 STANDARD 并记录审计）；
        # 3) 不带 pipeline_id、未传显式配置 → 查 is_default+enabled+ACTIVE 默认模板
        #    自动建 run；无可用默认模板时退回旧手动行为（不失败）；
        # 4) 不带 pipeline_id、显式传配置 → 旧手动上传行为完全不变（不建 run）。
        if pipeline_id is not None and (chunk_config is not None or clean_config is not None):
            raise ApiError("COMMON-0422", details={
                "field": "pipeline_id",
                "reason": "mutually_exclusive_with_manual_config"})
        pipeline = None
        if pipeline_id is not None:
            pipeline = self._get_upload_pipeline(session, pipeline_id)
        elif chunk_config is None and clean_config is None:
            pipeline = self._default_upload_pipeline(session)
        doc_type = doc_type_for(filename)
        title = title or filename.rsplit(".", 1)[0]
        clean_binding: dict[str, Any] | None = None
        if pipeline is not None:
            policy_invalid = False
            raw_policy_obj = getattr(pipeline, "policy_json", None)
            if isinstance(raw_policy_obj, dict):
                raw_policy = raw_policy_obj
            elif isinstance(raw_policy_obj, str):
                try:
                    parsed_policy = json.loads(raw_policy_obj or "{}")
                except ValueError:
                    parsed_policy = None
                if isinstance(parsed_policy, dict):
                    raw_policy = parsed_policy
                else:
                    policy_invalid = True
                    raw_policy = {}
            elif raw_policy_obj is None:
                raw_policy = {}
            else:
                policy_invalid = True
                raw_policy = {}
            raw_clean = raw_policy.get(
                "clean_config", raw_policy.get("cleanConfig"))
            try:
                pol = effective_pipeline_policy(pipeline)
            except ApiError:
                policy_invalid = True
                pol = normalize_pipeline_policy({})
            if policy_invalid:
                pol = normalize_pipeline_policy({})
            if policy_invalid:
                chunk_cfg = normalize_chunk_config(pol["defaults"])
                clean_cfg = normalize_clean_config({"strategy": "STANDARD"})
                raw_binding = raw_clean if isinstance(raw_clean, dict) else {}
                clean_binding = {
                    "source": "PIPELINE",
                    "pipeline_id": int(pipeline.pipeline_id),
                    "requested_strategy": raw_binding.get("strategy") or (
                        "STRATEGY" if raw_binding.get("strategy_id") else None),
                    "strategy_id": raw_binding.get("strategy_id"),
                    "effective_strategy": "STANDARD",
                    "fallback": True,
                    "reason": "policy_invalid",
                    "resolved_at": utcnow().isoformat(),
                }
            else:
                chunk_cfg = normalize_chunk_config(pol["defaults"])
                clean_cfg, clean_binding = self._resolve_pipeline_clean_config(
                    session, pol.get("clean_config"),
                    pipeline_id=int(pipeline.pipeline_id))
        else:
            chunk_cfg = normalize_chunk_config(chunk_config)
            clean_cfg = self.resolve_clean_config(session, clean_config)
        if clean_binding is not None and clean_binding.get("fallback"):
            logger.warning(
                "knowledge.upload clean_config fallback pipeline=%s reason=%s",
                int(pipeline.pipeline_id) if pipeline is not None else None,
                clean_binding.get("reason"))
        # 知识集必须存在/ACTIVE 且调用者具备资源权限；owner_org 服务端按认证用户
        # 的 sys_user.org_id → sys_org 推导，不信任客户端表单传入值，无组织时置空。
        clean_ks_ids: list[int] = []
        for ks_id in knowledge_set_ids or []:
            if ks_id not in clean_ks_ids:
                clean_ks_ids.append(int(ks_id))
        if clean_ks_ids:
            ks_rows = {
                int(row.ks_id): row
                for row in session.scalars(select(KnowledgeSet).where(
                    KnowledgeSet.ks_id.in_(clean_ks_ids))).all()
            }
            for ks_id in clean_ks_ids:
                ks = ks_rows.get(ks_id)
                if ks is None or str(ks.status or "").upper() != "ACTIVE":
                    raise ApiError("COMMON-0422", details={
                        "field": "knowledge_set_ids", "reason": "not_found_or_inactive",
                        "knowledge_set_id": ks_id})
            if user_id is not None:
                allowed = AuthorizationService.granted_resource_ids(
                    session, int(user_id), "KNOWLEDGE_SET", clean_ks_ids)
                if len(allowed) < len(clean_ks_ids):
                    raise ApiError("AUTH-1403", details={
                        "field": "knowledge_set_ids",
                        "reason": "resource_permission_denied"})
        owner_org = _resolve_owner_org(session, user_id)
        doc = KnowledgeDocument(
            public_id=new_public_id(), title=title, doc_type=doc_type,
            source="UPLOAD", owner_org=owner_org, created_by=created_by,
            updated_by=created_by,
        )
        session.add(doc)
        session.flush()
        parse_meta: dict[str, Any] = {
            "chunk_config": chunk_cfg, "clean_config": clean_cfg}
        if clean_binding is not None:
            parse_meta["clean_config_binding"] = clean_binding
        version = DocumentVersion(
            public_id=new_public_id(), document_id=doc.doc_id, version=1,
            minio_key=f"knowledge/{doc.public_id}/v1", file_hash=upload_payload_hash(data),
            status="UPLOADED",
            parse_meta_json=parse_meta,
            created_by=created_by, updated_by=created_by,
        )
        session.add(version)
        session.flush()
        for ks_id in clean_ks_ids:
            session.add(KnowledgeSetMember(
                ks_id=ks_id, document_version_id=version.doc_version_id,
                created_by=created_by, updated_by=created_by,
            ))
        # 原件入 MinIO（内网对象存储写；失败抛 KN-1004 语义由调用方回滚）
        _put_original(version.minio_key, data, content_type=_content_type(doc_type))
        doc.current_version_id = None  # 未发布前无活动版本（⇒ 文档 DISABLED 口径）
        payload: dict[str, Any] = {"doc_version_id": version.doc_version_id}
        run = None
        if pipeline is not None:
            run = KnowledgePipelineRun(
                public_id=new_public_id(),
                pipeline_id=int(pipeline.pipeline_id),
                pipeline_revision=int(pipeline.revision or 1),
                document_id=int(doc.doc_id),
                doc_version_id=int(version.doc_version_id),
                generation=1, trigger="UPLOAD",
                status="RUNNING", stage="UPLOAD",
                model_route_key=pipeline.model_route_key,
                decision_json={}, chunk_config_json=chunk_cfg,
                started_at=utcnow(), created_by=created_by, updated_by=created_by,
            )
            session.add(run)
            session.flush()
            meta = dict(version.parse_meta_json or {})
            meta["pipeline"] = {
                "pipeline_id": int(pipeline.pipeline_id),
                "pipeline_revision": int(pipeline.revision or 1),
                "run_id": int(run.run_id), "generation": 1,
            }
            version.parse_meta_json = meta
            payload.update({
                "pipeline_id": int(pipeline.pipeline_id),
                "run_id": int(run.run_id),
            })
            record(
                session, event_code="knowledge_pipeline_run_started",
                subject_type="KNOWLEDGE", subject_id=str(version.doc_version_id),
                object_type="knowledge_pipeline_run",
                object_id=str(run.run_id),
                detail={"pipeline_id": int(pipeline.pipeline_id),
                        "doc_version_id": int(version.doc_version_id),
                        "trigger": "UPLOAD", "generation": 1},
                created_by=created_by)
        # 任务入队（事务内写 job，提交后投递；02 §9.1）
        job_key = (f"document.process:{version.doc_version_id}:run:{run.run_id}"
                   if run is not None
                   else f"document.process:{version.doc_version_id}")
        job_id = TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=job_key,
            queue=QUEUE_DOCUMENT,
            single_active=True,
            session=session,
        )
        if run is not None:
            run.job_id = int(job_id)
            session.flush()
        result = {
            "doc_id": doc.doc_id, "doc_public_id": doc.public_id,
            "doc_version_id": version.doc_version_id,
            "version_public_id": version.public_id, "status": version.status,
            "chunk_config": chunk_cfg,
        }
        if run is not None:
            result.update({
                "pipeline_id": int(run.pipeline_id),
                "run_id": int(run.run_id),
                "pipeline_run_id": int(run.run_id),
                "pipeline_run_status": run.status,
                "pipeline_run_stage": run.stage,
            })
        return result

    # ---- 知识流水线（m4_0033）：CRUD / 选项 / 运行查询 --------------------------
    @staticmethod
    def _default_upload_pipeline(session: Any) -> Any:
        from backend.core.modules.knowledge.models import KnowledgePipeline

        return session.execute(
            select(KnowledgePipeline).where(
                KnowledgePipeline.is_default.is_(True),
                KnowledgePipeline.enabled.is_(True),
                KnowledgePipeline.status == "ACTIVE")
            .order_by(KnowledgePipeline.pipeline_id.asc()).limit(1)
        ).scalar_one_or_none()

    @staticmethod
    def _get_upload_pipeline(session: Any, pipeline_id: Any) -> Any:
        from backend.core.modules.knowledge.models import KnowledgePipeline

        if not isinstance(pipeline_id, int) or isinstance(pipeline_id, bool) or pipeline_id < 1:
            raise ApiError("COMMON-0422", details={
                "field": "pipeline_id", "reason": "must_be_positive_integer"})
        # 行锁串行化与 delete_pipeline 的引用检查：避免删除与建 run 并发。
        row = session.get(KnowledgePipeline, int(pipeline_id), with_for_update=True)
        if row is None:
            raise ApiError("COMMON-0422", details={
                "field": "pipeline_id", "reason": "not_found",
                "pipeline_id": int(pipeline_id)})
        if (not bool(row.enabled)) or str(row.status or "").upper() != "ACTIVE":
            raise ApiError("COMMON-0422", details={
                "field": "pipeline_id", "reason": "disabled",
                "pipeline_id": int(pipeline_id)})
        return row

    @staticmethod
    def _clean_config_audit_summary(clean_config: Any) -> dict[str, Any]:
        cfg = clean_config if isinstance(clean_config, dict) else {}
        summary: dict[str, Any] = {
            "strategy": cfg.get("strategy") or "STANDARD",
        }
        if summary["strategy"] == "STRATEGY":
            summary["strategy_id"] = cfg.get("strategy_id")
        return summary

    @staticmethod
    def _pipeline_view(row: Any) -> dict[str, Any]:
        try:
            policy = effective_pipeline_policy(row)
        except ApiError:
            policy = normalize_pipeline_policy({})
        return {
            "pipeline_id": int(row.pipeline_id),
            "public_id": row.public_id,
            "name": row.name,
            "description": row.description,
            "model_route_key": row.model_route_key,
            "enabled": bool(row.enabled),
            "is_default": bool(getattr(row, "is_default", False)),
            "policy": policy,
            "policy_json": policy,
            "clean_config": policy["clean_config"],
            "status": row.status,
            "revision": int(row.revision or 1),
            "created_at": row.created_at,
            "created_by": row.created_by,
            "updated_at": row.updated_at,
            "updated_by": row.updated_by,
        }

    @staticmethod
    def _get_pipeline_row(
        session: Any, pipeline_id: int, *, for_update: bool = False,
    ) -> Any:
        from backend.core.modules.knowledge.models import KnowledgePipeline

        row = (session.get(KnowledgePipeline, int(pipeline_id), with_for_update=True)
               if for_update else session.get(KnowledgePipeline, int(pipeline_id)))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "knowledge_pipeline", "pipeline_id": pipeline_id})
        return row

    @staticmethod
    def _assert_pipeline_name_unique(
        session: Any, name: str, *, exclude_id: int | None = None,
    ) -> None:
        from backend.core.modules.knowledge.models import KnowledgePipeline

        stmt = select(KnowledgePipeline.pipeline_id).where(
            KnowledgePipeline.name == name)
        if exclude_id is not None:
            stmt = stmt.where(KnowledgePipeline.pipeline_id != int(exclude_id))
        if session.execute(stmt).first() is not None:
            raise ApiError("COMMON-1409", details={
                "resource": "knowledge_pipeline", "reason": "name_exists",
                "name": name})

    @staticmethod
    def _assert_pipeline_route(session: Any, route_key: str | None) -> None:
        if not route_key:
            return
        row = session.execute(text(
            "SELECT r.route_id FROM public.model_route r "
            "JOIN public.model_config c ON c.config_id = r.config_id "
            "WHERE r.capability = 'CHAT' AND r.route_key = :k "
            "AND r.enabled = TRUE AND c.enabled = TRUE LIMIT 1"
        ), {"k": route_key}).first()
        if row is None:
            raise ApiError("COMMON-0422", details={
                "field": "model_route_key", "reason": "route_not_found_or_disabled",
                "allowed": "existing enabled CHAT route_key or null"})

    @staticmethod
    def _assert_pipeline_clean_strategy(
        session: Any, clean_config: dict[str, Any],
    ) -> None:
        if clean_config.get("strategy") != CLEAN_STRATEGY_STRATEGY:
            return
        from backend.core.modules.knowledge.models import KnowledgeCleanStrategy

        strategy_id = int(clean_config["strategy_id"])
        row = session.get(KnowledgeCleanStrategy, strategy_id)
        if row is None:
            raise ApiError("COMMON-0422", details={
                "field": "policy.clean_config.strategy_id",
                "reason": "strategy_not_found",
                "strategy_id": strategy_id})
        if row.status != "ACTIVE":
            raise ApiError("COMMON-0422", details={
                "field": "policy.clean_config.strategy_id",
                "reason": "strategy_disabled",
                "strategy_id": strategy_id})

    @staticmethod
    def _bind_clean_config(
        raw_policy: Any, clean_config: Any,
    ) -> dict[str, Any]:
        if raw_policy is not None and not isinstance(raw_policy, dict):
            raise ApiError("COMMON-0422", details={
                "field": "policy", "reason": "must_be_object"})
        base = dict(raw_policy or {})
        if clean_config is None:
            return base
        existing = base.get("clean_config", base.get("cleanConfig"))
        if existing is not None:
            if (normalize_pipeline_clean_config(existing)
                    != normalize_pipeline_clean_config(clean_config)):
                raise ApiError("COMMON-0422", details={
                    "field": "policy.clean_config",
                    "reason": "conflict_with_policy"})
        base.pop("cleanConfig", None)
        base["clean_config"] = clean_config
        return base

    @staticmethod
    def _resolve_pipeline_clean_config(
        session: Any, binding: Any, *, pipeline_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """按模板绑定解析版本 clean_config；STRATEGY 缺失/禁用/损坏回退 STANDARD。

        返回 (effective_clean_config, clean_config_binding)；clean_config_binding 仅在
        回退时返回，结构按冻结契约 v3：
        {source:PIPELINE,pipeline_id,requested_strategy,strategy_id,
         effective_strategy:STANDARD,fallback:true,reason,resolved_at}。
        """
        fallback = normalize_clean_config({"strategy": "STANDARD"})

        def _binding(requested_strategy: Any, strategy_id: Any,
                     reason: str) -> dict[str, Any]:
            return {
                "source": "PIPELINE",
                "pipeline_id": int(pipeline_id) if pipeline_id is not None else None,
                "requested_strategy": requested_strategy,
                "strategy_id": strategy_id,
                "effective_strategy": "STANDARD",
                "fallback": True,
                "reason": reason,
                "resolved_at": utcnow().isoformat(),
            }

        try:
            cfg = normalize_pipeline_clean_config(binding)
        except ApiError:
            raw = binding if isinstance(binding, dict) else {}
            return fallback, _binding(
                raw.get("strategy") or (
                    "STRATEGY" if raw.get("strategy_id") else None),
                raw.get("strategy_id"), "policy_invalid")
        if cfg.get("strategy") != CLEAN_STRATEGY_STRATEGY:
            return normalize_clean_config(cfg), None
        requested_strategy = cfg.get("strategy")
        strategy_id = cfg.get("strategy_id")
        try:
            return KnowledgeService().resolve_clean_config(session, cfg), None
        except ApiError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            if exc.code == "COMMON-0404":
                reason = "strategy_missing"
            elif details.get("reason") == "disabled":
                reason = "strategy_disabled"
            else:
                reason = "policy_invalid"
            return fallback, _binding(
                requested_strategy, int(strategy_id) if strategy_id else None, reason)

    @staticmethod
    def _pipeline_clean_strategy_options(session: Any) -> dict[str, Any]:
        """流水线清洗策略绑定选项：内置策略 + 策略库 ACTIVE 列表。"""
        from backend.core.modules.knowledge.models import KnowledgeCleanStrategy

        builtin = [
            {"value": "NONE", "label": "不清洗",
             "description": "保留解析原文，不执行清洗步骤"},
            {"value": "BASIC", "label": "基础清洗",
             "description": "去噪、压缩空白等基础清洗"},
            {"value": "STANDARD", "label": "标准清洗",
             "description": "平台默认清洗流程（推荐默认绑定）"},
            {"value": "CUSTOM", "label": "自定义规则",
             "description": "按流水线内自定义正则/排除规则清洗"},
        ]
        strategies: list[dict[str, Any]] = []
        try:
            rows = session.execute(
                select(KnowledgeCleanStrategy).where(
                    KnowledgeCleanStrategy.status == "ACTIVE"
                ).order_by(KnowledgeCleanStrategy.clean_strategy_id.desc())
            ).scalars().all()
            for row in rows:
                sid = int(row.clean_strategy_id)
                strategies.append({
                    "id": sid,
                    "strategy_id": sid,
                    "clean_strategy_id": sid,
                    "value": CLEAN_STRATEGY_STRATEGY,
                    "name": row.name,
                    "label": row.name,
                    "description": row.description,
                    "step_summary": clean_steps_summary(row.steps_json or []),
                    "revision": int(row.revision or 1),
                    "status": row.status,
                    "llm_failure_policy": (row.llm_failure_policy
                                           or LLM_FAILURE_FALLBACK),
                })
        except Exception as exc:  # noqa: BLE001 — 策略库异常不阻断模板编辑
            logger.warning("clean strategy options degraded: %s", exc)
        return {
            "builtin": builtin,
            "strategies": strategies,
            "default": dict(DEFAULT_PIPELINE_CLEAN_CONFIG),
        }

    @staticmethod
    def _pipeline_clean_strategy_builtin() -> list[dict[str, Any]]:
        return [
            {"value": "NONE", "label": "不清洗（原文入库）",
             "desc": "不做任何清洗，原文直接进入后续规划/切分"},
            {"value": "BASIC", "label": "基础清洗",
             "desc": "统一空白/换行等基础规范化"},
            {"value": "STANDARD", "label": "标准清洗（推荐）",
             "desc": "按平台标准口径清洗，适配大多数文档"},
            {"value": "CUSTOM", "label": "自定义规则",
             "desc": "使用自定义替换规则与排除行模式"},
        ]

    @staticmethod
    def _pipeline_model_routes(session: Any) -> list[dict[str, Any]]:
        from backend.core.modules.model.service import ModelQuotaService

        routes: list[dict[str, Any]] = []
        try:
            for row in ModelQuotaService().list_routes(session, capability="CHAT"):
                if not row.get("enabled"):
                    continue
                routes.append({
                    "route_key": row.get("route_key"),
                    "label": ("平台默认" if not row.get("route_key")
                              else str(row.get("route_key"))),
                    "model_name": row.get("model_name"),
                    "provider": row.get("provider"),
                })
        except Exception as exc:  # noqa: BLE001 — 模型未配置不阻断流水线编辑
            logger.warning("CHAT route options degraded: %s", exc)
        deduped: dict[str, dict[str, Any]] = {}
        for item in routes:
            deduped.setdefault(str(item["route_key"] or ""), item)
        options = list(deduped.values())
        if not options:
            options = [{"route_key": None, "label": "平台默认",
                        "model_name": None, "provider": None}]
        return options

    def list_pipelines(self, session: Any) -> list[dict[str, Any]]:
        from backend.core.modules.knowledge.models import KnowledgePipeline

        rows = session.execute(
            select(KnowledgePipeline).order_by(
                KnowledgePipeline.enabled.desc(),
                KnowledgePipeline.is_default.desc(),
                KnowledgePipeline.pipeline_id.asc())
        ).scalars().all()
        return [self._pipeline_view(r) for r in rows]

    def get_pipeline(self, session: Any, pipeline_id: int) -> dict[str, Any]:
        return self._pipeline_view(self._get_pipeline_row(session, pipeline_id))

    def create_pipeline(
        self, session: Any, *, name: Any, description: Any = None,
        model_route_key: Any = None, enabled: Any = True, status: Any = None,
        is_default: Any = None, policy_json: Any = None, policy: Any = None,
        clean_config: Any = None,
        created_by: str = "api",
    ) -> dict[str, Any]:
        from backend.core.modules.knowledge.models import KnowledgePipeline

        clean_name = _require_pipeline_name(name)
        self._assert_pipeline_name_unique(session, clean_name)
        desc = _normalize_pipeline_description(description)
        route_key = _normalize_pipeline_route_key(model_route_key)
        self._assert_pipeline_route(session, route_key)
        enabled_flag, status_value = _normalize_pipeline_state(
            enabled if enabled is not None else True, status)
        if is_default is not None and not isinstance(is_default, bool):
            raise ApiError("COMMON-0422", details={
                "field": "is_default", "reason": "must_be_bool"})
        default_flag = bool(is_default) if is_default is not None else False
        raw_policy = policy if policy is not None else policy_json
        if clean_config is not None:
            raw_policy = self._bind_clean_config(raw_policy, clean_config)
        normalized_policy = normalize_pipeline_policy(
            raw_policy if raw_policy is not None else {})
        self._assert_pipeline_clean_strategy(
            session, normalized_policy["clean_config"])
        if default_flag:
            # 设默认互斥：先对现有默认行加行锁串行化并发设默认，再原子清理。
            session.execute(
                select(KnowledgePipeline.pipeline_id)
                .where(KnowledgePipeline.is_default.is_(True))
                .with_for_update())
            session.execute(text(
                "UPDATE knowledge_pipeline SET is_default = FALSE, "
                "revision = revision + 1, updated_at = now(), updated_by = :op "
                "WHERE is_default = TRUE"), {"op": created_by})
        row = KnowledgePipeline(
            public_id=new_public_id(), name=clean_name, description=desc,
            model_route_key=route_key, enabled=enabled_flag,
            is_default=default_flag,
            policy_json=normalized_policy, status=status_value,
            created_by=created_by, updated_by=created_by,
        )
        session.add(row)
        session.flush()
        record(
            session, event_code="knowledge_pipeline_created",
            subject_type="KNOWLEDGE", subject_id=str(row.pipeline_id),
            object_type="knowledge_pipeline", object_id=str(row.pipeline_id),
            detail={"name": row.name, "model_route_key": row.model_route_key,
                    "enabled": bool(row.enabled), "status": row.status,
                    "is_default": bool(row.is_default), "revision": 1,
                    "clean_config": self._clean_config_audit_summary(
                        normalized_policy["clean_config"])},
            created_by=created_by,
        )
        return self._pipeline_view(row)

    def update_pipeline(
        self, session: Any, pipeline_id: int, *, patch: dict[str, Any],
        expected_revision: Any = None, updated_by: str = "api",
    ) -> dict[str, Any]:
        # 行锁 + 读取最新 revision 后再做 CAS：并发同 expected_revision 只有一个能提交。
        row = self._get_pipeline_row(session, pipeline_id, for_update=True)
        if not isinstance(patch, dict) or not patch:
            raise ApiError("COMMON-0422", details={
                "field": "pipeline", "reason": "empty"})
        if expected_revision is None:
            raise ApiError("COMMON-0422", details={
                "field": "expected_revision", "reason": "required"})
        if (not isinstance(expected_revision, int)
                or isinstance(expected_revision, bool)
                or expected_revision < 1):
            raise ApiError("COMMON-0422", details={
                "field": "expected_revision", "reason": "must_be_positive_integer"})
        current_revision = int(row.revision or 1)
        if current_revision != int(expected_revision):
            raise ApiError("COMMON-1409", details={
                "resource": "knowledge_pipeline",
                "pipeline_id": int(pipeline_id),
                "expected_revision": int(expected_revision),
                "current_revision": current_revision,
                "reason": "revision_conflict"})
        allowed = {"name", "description", "model_route_key", "enabled",
                   "status", "is_default", "policy", "policy_json",
                   "clean_config"}
        unknown = sorted(set(patch) - allowed)
        if unknown:
            raise ApiError("COMMON-0422", details={
                "field": unknown[0], "reason": "unknown_field"})
        changed: list[str] = []
        if "name" in patch:
            clean_name = _require_pipeline_name(patch["name"])
            self._assert_pipeline_name_unique(
                session, clean_name, exclude_id=int(pipeline_id))
            if clean_name != row.name:
                row.name = clean_name
                changed.append("name")
        if "description" in patch:
            row.description = _normalize_pipeline_description(patch["description"])
            changed.append("description")
        if "model_route_key" in patch:
            route_key = _normalize_pipeline_route_key(patch["model_route_key"])
            self._assert_pipeline_route(session, route_key)
            row.model_route_key = route_key
            changed.append("model_route_key")
        if "enabled" in patch or "status" in patch:
            enabled_value, status_value = _normalize_pipeline_state(
                patch["enabled"] if "enabled" in patch else None,
                patch["status"] if "status" in patch else None)
            if (bool(row.enabled) != enabled_value) or (row.status != status_value):
                row.enabled = enabled_value
                row.status = status_value
                changed.extend(["enabled", "status"])
        policy_changed = "policy" in patch or "policy_json" in patch
        clean_changed = "clean_config" in patch
        if policy_changed or clean_changed:
            if policy_changed:
                raw_policy = (patch["policy"] if "policy" in patch
                              else patch["policy_json"])
                if clean_changed:
                    raw_policy = self._bind_clean_config(
                        raw_policy, patch["clean_config"])
            else:
                raw_policy = dict(
                    row.policy_json if isinstance(row.policy_json, dict) else {})
                raw_policy.pop("cleanConfig", None)
                raw_policy["clean_config"] = patch["clean_config"]
            normalized_policy = normalize_pipeline_policy(raw_policy)
            self._assert_pipeline_clean_strategy(
                session, normalized_policy["clean_config"])
            row.policy_json = normalized_policy
            changed.append("policy" if policy_changed else "clean_config")
        if "is_default" in patch:
            new_default = patch["is_default"]
            if not isinstance(new_default, bool):
                raise ApiError("COMMON-0422", details={
                    "field": "is_default", "reason": "must_be_bool"})
            if bool(row.is_default) != new_default:
                row.is_default = new_default
                changed.append("is_default")
            if new_default:
                # 事务内保证唯一默认：原子清理其他模板默认标记（行锁 CAS 已在上方）
                session.execute(text(
                    "UPDATE knowledge_pipeline SET is_default = FALSE, "
                    "revision = revision + 1, updated_at = now(), updated_by = :op "
                    "WHERE pipeline_id != :pid AND is_default = TRUE"),
                    {"op": updated_by, "pid": int(pipeline_id)})
        if not changed:
            raise ApiError("COMMON-0422", details={
                "field": "pipeline", "reason": "no_changes"})
        row.revision = int(row.revision or 1) + 1
        row.updated_at = utcnow()
        row.updated_by = updated_by
        session.flush()
        record(
            session, event_code="knowledge_pipeline_updated",
            subject_type="KNOWLEDGE", subject_id=str(row.pipeline_id),
            object_type="knowledge_pipeline", object_id=str(row.pipeline_id),
            detail={"name": row.name, "changed": changed,
                    "revision": int(row.revision),
                    "model_route_key": row.model_route_key,
                    "enabled": bool(row.enabled), "status": row.status,
                    "clean_config": self._clean_config_audit_summary(
                        effective_pipeline_policy(row)["clean_config"])},
            created_by=updated_by,
        )
        return self._pipeline_view(row)

    def delete_pipeline(
        self, session: Any, pipeline_id: int, *, deleted_by: str = "api",
    ) -> dict[str, Any]:
        from backend.core.modules.knowledge.models import KnowledgePipelineRun

        row = self._get_pipeline_row(session, pipeline_id, for_update=True)
        if bool(getattr(row, "is_default", False)):
            raise ApiError("COMMON-1409", details={
                "resource": "knowledge_pipeline",
                "pipeline_id": int(pipeline_id),
                "reason": "default_pipeline_protected"})
        ref = session.execute(
            select(KnowledgePipelineRun.run_id).where(
                KnowledgePipelineRun.pipeline_id == int(pipeline_id)).limit(1)
        ).first()
        if ref is not None:
            raise ApiError("COMMON-1409", details={
                "resource": "knowledge_pipeline",
                "pipeline_id": int(pipeline_id),
                "reason": "referenced_by_runs"})
        name = row.name
        session.delete(row)
        session.flush()
        record(
            session, event_code="knowledge_pipeline_deleted",
            subject_type="KNOWLEDGE", subject_id=str(pipeline_id),
            object_type="knowledge_pipeline", object_id=str(pipeline_id),
            detail={"name": name}, created_by=deleted_by)
        return {"deleted": True, "pipeline_id": int(pipeline_id)}

    def pipeline_options(self, session: Any) -> dict[str, Any]:
        from backend.core.modules.knowledge.pipeline import chunk_options
        from backend.core.modules.knowledge.planner import fallback_chunk_config

        chunk_opts = chunk_options()
        default_policy = normalize_pipeline_policy({})
        fallback_cfg = fallback_chunk_config({})
        return {
            "model_routes": self._pipeline_model_routes(session),
            "modes": chunk_opts["modes"],
            "separator_presets": chunk_opts["separator_presets"],
            "clean_strategies": self._pipeline_clean_strategy_options(session),
            "clean_config": default_policy["clean_config"],
            "clean_config_default": default_policy["clean_config"],
            "clean_strategy_options": self._pipeline_clean_strategy_builtin(),
            "default_clean_strategy": DEFAULT_PIPELINE_CLEAN_CONFIG["strategy"],
            # 前端对齐：defaults 为扁平默认分段参数（含 llm_failure_policy），
            # bounds 为六项策略边界；默认流水线开箱即用。
            "defaults": {
                **default_policy["defaults"],
                "llm_failure_policy": "FALLBACK",
                "clean_config": default_policy["clean_config"],
                "clean_strategy": DEFAULT_PIPELINE_CLEAN_CONFIG["strategy"],
            },
            "bounds": {
                **default_policy["bounds"],
                "separator_max_length": default_policy["bounds"]["separator_max_length"],
            },
            "failure_policies": [{
                "value": "FALLBACK",
                "label": "回退默认机械分段",
                "desc": "模型失败/超时/输出非法时回退模板默认配置，不阻断入库",
            }],
            "policy_schema_version": default_policy["policy_schema_version"],
            "policy_defaults": default_policy,
            "policy_bounds": PIPELINE_POLICY_BOUNDS,
            "limits": {
                **chunk_opts["limits"],
                "parent_size_min": 32,
                "parent_size_max": 32768,
                "policy": PIPELINE_POLICY_BOUNDS,
            },
            "statuses": list(PIPELINE_STATUSES),
            "run_statuses": list(PIPELINE_RUN_STATUSES),
            "run_stages": list(PIPELINE_RUN_STAGES),
            "planner_prompt_version": PLANNER_PROMPT_VERSION,
            "fallback": {
                **fallback_cfg,
                "note": "LLM 规划失败时使用；受流水线 policy_json 边界约束",
            },
        }

    @staticmethod
    def _latest_pipeline_run(session: Any, doc_version_id: int) -> Any:
        from backend.core.modules.knowledge.models import KnowledgePipelineRun

        return session.execute(
            select(KnowledgePipelineRun)
            .where(KnowledgePipelineRun.doc_version_id == int(doc_version_id))
            .order_by(KnowledgePipelineRun.run_id.desc()).limit(1)
        ).scalar_one_or_none()

    def _active_document_job(
        self, session: Any, doc_version_id: int,
    ) -> Any:
        return session.execute(text(
            "SELECT job_id, status, payload_json FROM job "
            "WHERE type = 'document.process' AND business_key = :bk "
            "AND status IN ('PENDING', 'RETRYING', 'RUNNING') AND deleted_at IS NULL "
            "ORDER BY job_id LIMIT 1"
        ), {"bk": f"knowledge:{int(doc_version_id)}"}).first()

    def _begin_pipeline_requeue(
        self, session: Any, version: Any, *, stage: str,
        created_by: str = "api", trigger: str = "UPLOAD",
        parent_run_id: int | None = None, reuse_running: bool = False,
    ) -> tuple[Any, dict[str, Any]]:
        """为流水线文档的重跑/重建创建/复用运行记录（并收敛旧 RUNNING 运行）。

        返回 (run, payload_extra)；非流水线文档返回 (None, {})。
        - 同版本已有活动任务：复用其 run（避免重复任务/悬挂）；无 run 信息则交原任务；
        - reuse_running=True 且最新 run 仍 RUNNING（如等待 embedding 配置续跑）：
          复用该 run，不新建重复 run；
        - 否则创建新 run：generation=旧+1、parent_run_id=旧、trigger=RETRY/REPLAN/
          REPROCESS，保留旧 run 终态历史。
        """
        from backend.core.modules.knowledge.models import (
            KnowledgePipeline,
            KnowledgePipelineRun,
        )

        latest = self._latest_pipeline_run(session, int(version.doc_version_id))
        if latest is None:
            return None, {}
        active = self._active_document_job(session, int(version.doc_version_id))
        if active is not None:
            active_payload = active[2]
            if isinstance(active_payload, str):
                try:
                    active_payload = json.loads(active_payload or "{}")
                except ValueError:
                    active_payload = {}
            run_id = (active_payload or {}).get("run_id") if isinstance(active_payload, dict) else None
            run = (session.get(KnowledgePipelineRun, int(run_id))
                   if run_id else None)
            if run is not None and int(run.doc_version_id) == int(version.doc_version_id):
                return run, {"pipeline_id": int(run.pipeline_id),
                             "run_id": int(run.run_id)}
            # 已有活动任务但 payload 无运行信息：交给原任务继续，避免新运行悬挂。
            return None, {}
        if reuse_running and latest.status == "RUNNING" and trigger != "REPLAN":
            if latest.stage != stage:
                latest.stage = stage
            latest.updated_at = utcnow()
            latest.updated_by = created_by
            latest.revision = int(latest.revision or 1) + 1
            return latest, {"pipeline_id": int(latest.pipeline_id),
                            "run_id": int(latest.run_id)}
        # 无活动任务可复用：旧的 RUNNING 运行都是残留，置 CANCELED 防止悬挂
        session.execute(text(
            "UPDATE knowledge_pipeline_run SET status = 'CANCELED', "
            "error_code = 'SUPERSEDED', error_summary = '被新的流水线运行取代', "
            "finished_at = now(), revision = revision + 1, updated_at = now(), "
            "updated_by = :op WHERE doc_version_id = :v AND status = 'RUNNING'"
        ), {"op": created_by, "v": int(version.doc_version_id)})
        pipeline = session.get(KnowledgePipeline, int(latest.pipeline_id))
        run = KnowledgePipelineRun(
            public_id=new_public_id(), pipeline_id=int(latest.pipeline_id),
            pipeline_revision=int((pipeline.revision if pipeline is not None else None)
                                  or latest.pipeline_revision or 1),
            document_id=int(version.document_id),
            doc_version_id=int(version.doc_version_id),
            parent_run_id=(int(parent_run_id) if parent_run_id is not None
                           else int(latest.run_id)),
            generation=int(latest.generation or 1) + 1,
            trigger=(trigger or "REPROCESS"),
            status="RUNNING", stage=stage,
            model_route_key=(pipeline.model_route_key if pipeline is not None else None),
            decision_json={},
            chunk_config_json=dict(
                (version.parse_meta_json or {}).get("chunk_config") or {}),
            started_at=utcnow(), created_by=created_by, updated_by=created_by,
        )
        session.add(run)
        session.flush()
        return run, {"pipeline_id": int(run.pipeline_id), "run_id": int(run.run_id)}

    @staticmethod
    def _finish_requeue_run(session: Any, run: Any, job_id: Any) -> None:
        if run is not None and job_id is not None:
            run.job_id = int(job_id)
            session.flush()

    @staticmethod
    def _json_value(value: Any) -> Any:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return None
        return value

    @classmethod
    def _run_view_from_mapping(cls, row: Mapping[str, Any]) -> dict[str, Any]:
        from backend.core.modules.knowledge.planner import project_decision

        decision = project_decision(cls._json_value(row.get("decision_json")))
        chunk_config = cls._json_value(row.get("chunk_config_json"))
        status = str(row.get("status") or "")
        version_status = str(row.get("version_status") or "")
        return {
            "run_id": int(row["run_id"]),
            "public_id": row.get("public_id"),
            "pipeline_id": int(row["pipeline_id"]),
            "pipeline_name": row.get("pipeline_name"),
            "pipeline_revision": int(row.get("pipeline_revision") or 1),
            "document_id": int(row["document_id"]),
            "doc_version_id": int(row["doc_version_id"]),
            "job_id": (int(row["job_id"]) if row.get("job_id") is not None else None),
            "parent_run_id": (int(row["parent_run_id"])
                              if row.get("parent_run_id") is not None else None),
            "generation": int(row.get("generation") or 1),
            "trigger": row.get("trigger") or "UPLOAD",
            "status": status,
            "stage": row.get("stage"),
            "model_route_key": row.get("model_route_key"),
            "decision": decision if isinstance(decision, dict) else {},
            "decision_json": decision if isinstance(decision, dict) else {},
            "chunk_config": chunk_config if isinstance(chunk_config, dict) else {},
            "fallback": bool(status == "FALLBACK"
                             or (isinstance(decision, dict) and decision.get("fallback"))),
            "error_code": row.get("error_code"),
            "error_summary": row.get("error_summary"),
            "started_at": row.get("started_at"),
            "finished_at": row.get("finished_at"),
            "revision": int(row.get("revision") or 1),
            "created_at": row.get("created_at"),
            "created_by": row.get("created_by"),
            "updated_at": row.get("updated_at"),
            "updated_by": row.get("updated_by"),
            "doc_title": row.get("doc_title"),
            "filename": row.get("filename"),
            "can_retry": bool(status in ("FAILED", "CANCELED")),
            "can_replan": bool(status != "RUNNING"
                               and version_status in ("FAILED", "MANUAL_REVIEW", "INDEX_STALE")),
        }

    @classmethod
    def _run_view(cls, row: Any) -> dict[str, Any]:
        data = {
            "run_id": row.run_id, "public_id": row.public_id,
            "pipeline_id": row.pipeline_id,
            "pipeline_revision": getattr(row, "pipeline_revision", 1),
            "document_id": row.document_id,
            "doc_version_id": row.doc_version_id, "job_id": row.job_id,
            "parent_run_id": getattr(row, "parent_run_id", None),
            "generation": getattr(row, "generation", 1),
            "trigger": getattr(row, "trigger", "UPLOAD"),
            "status": row.status, "stage": row.stage,
            "model_route_key": row.model_route_key,
            "decision_json": row.decision_json, "error_code": row.error_code,
            "chunk_config_json": getattr(row, "chunk_config_json", {}),
            "error_summary": row.error_summary, "started_at": row.started_at,
            "finished_at": row.finished_at, "revision": row.revision,
            "created_at": row.created_at, "created_by": row.created_by,
            "updated_at": row.updated_at, "updated_by": row.updated_by,
        }
        return cls._run_view_from_mapping(data)

    _RUN_SELECT = (
        "SELECT r.run_id, r.public_id, r.pipeline_id, r.pipeline_revision, "
        "r.document_id, r.doc_version_id, r.job_id, r.parent_run_id, "
        "r.generation, r.trigger, r.status, r.stage, r.model_route_key, "
        "r.decision_json, r.chunk_config_json, r.error_code, r.error_summary, "
        "r.started_at, r.finished_at, r.revision, r.created_at, r.created_by, "
        "r.updated_at, r.updated_by, p.name AS pipeline_name, "
        "d.title AS doc_title, v.status AS version_status, v.minio_key AS filename "
        "FROM knowledge_pipeline_run r "
        "LEFT JOIN knowledge_pipeline p ON p.pipeline_id = r.pipeline_id "
        "LEFT JOIN knowledge_document d ON d.doc_id = r.document_id "
        "LEFT JOIN document_version v ON v.doc_version_id = r.doc_version_id "
    )

    def _run_visibility_cond(
        self, session: Any, *, reader_id: int | None, reader_username: str | None,
        params: dict[str, Any], alias: str = "r",
    ) -> str:
        """对象级可见性：需有知识集授权或为文档/运行创建者本人（manage 不绕过）。"""
        clauses: list[str] = []
        if reader_username:
            params["reader"] = reader_username
            clauses.append(f"{alias}.created_by = :reader")
            clauses.append(
                "EXISTS (SELECT 1 FROM knowledge_document d2 "
                f"WHERE d2.doc_id = {alias}.document_id AND d2.created_by = :reader)")
        if reader_id is not None:
            candidates = session.scalars(select(KnowledgeSet.ks_id)).all()
            allowed = AuthorizationService.granted_resource_ids(
                session, int(reader_id), "KNOWLEDGE_SET", candidates)
            if allowed:
                params["allowed"] = allowed
                clauses.append(
                    "EXISTS (SELECT 1 FROM knowledge_set_member m "
                    f"WHERE m.document_version_id = {alias}.doc_version_id "
                    "AND m.status = 'ACTIVE' AND m.ks_id = ANY(:allowed))")
        if not clauses:
            return " AND 1=0"
        return " AND (" + " OR ".join(clauses) + ")"

    def get_pipeline_run(
        self, session: Any, run_id: int, *, reader_id: int | None = None,
        reader_username: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"rid": int(run_id)}
        cond = self._run_visibility_cond(
            session, reader_id=reader_id, reader_username=reader_username, params=params)
        row = session.execute(text(
            self._RUN_SELECT + "WHERE r.run_id = :rid" + cond), params).mappings().first()
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "pipeline_run", "run_id": int(run_id)})
        return self._run_view_from_mapping(dict(row))

    def list_pipeline_runs(
        self, session: Any, *, pipeline_id: int | None = None,
        document_id: int | None = None, doc_version_id: int | None = None,
        status: str | None = None, stage: str | None = None,
        page: int = 1, page_size: int = 20, reader_id: int | None = None,
        reader_username: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            raise ApiError("COMMON-0422", details={
                "field": "page", "reason": "must_be_positive_integer"})
        if (not isinstance(page_size, int) or isinstance(page_size, bool)
                or page_size < 1 or page_size > 200):
            raise ApiError("COMMON-0422", details={
                "field": "page_size", "reason": "must_be_integer", "allowed": [1, 200]})
        cond = "WHERE 1=1"
        params: dict[str, Any] = {}
        for key, value in (("pipeline_id", pipeline_id),
                           ("document_id", document_id),
                           ("doc_version_id", doc_version_id)):
            if value is not None:
                if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                    raise ApiError("COMMON-0422", details={
                        "field": key, "reason": "must_be_positive_integer"})
                cond += f" AND r.{key} = :{key}"
                params[key] = int(value)
        if status:
            st = str(status).strip().upper()
            if st not in PIPELINE_RUN_STATUSES:
                raise ApiError("COMMON-0422", details={
                    "field": "status", "allowed": list(PIPELINE_RUN_STATUSES)})
            cond += " AND r.status = :st"
            params["st"] = st
        if stage:
            sg = str(stage).strip().upper()
            if sg not in PIPELINE_RUN_STAGES:
                raise ApiError("COMMON-0422", details={
                    "field": "stage", "allowed": list(PIPELINE_RUN_STAGES)})
            cond += " AND r.stage = :sg"
            params["sg"] = sg
        cond += self._run_visibility_cond(
            session, reader_id=reader_id, reader_username=reader_username, params=params)
        total = int(session.execute(
            text(f"SELECT count(*) FROM knowledge_pipeline_run r {cond}"), params,
        ).scalar() or 0)
        rows = session.execute(
            text(self._RUN_SELECT + cond +
                 " ORDER BY r.started_at DESC, r.run_id DESC LIMIT :lim OFFSET :off"),
            {**params, "lim": int(page_size), "off": (int(page) - 1) * int(page_size)},
        ).mappings().all()
        items = [self._run_view_from_mapping(dict(r)) for r in rows]
        return {"items": items, "page": int(page), "page_size": int(page_size),
                "total": total}

    def _assert_no_active_run_job(
        self, session: Any, doc_version_id: int, *, action: str,
    ) -> None:
        active_run = session.execute(text(
            "SELECT run_id FROM knowledge_pipeline_run "
            "WHERE doc_version_id = :v AND status = 'RUNNING' LIMIT 1"),
            {"v": int(doc_version_id)}).first()
        if active_run is not None:
            raise ApiError("COMMON-1409", details={
                "resource": "pipeline_run", "reason": "active_run_exists",
                "action": action, "active_run_id": int(active_run[0])})
        if self._active_document_job(session, int(doc_version_id)) is not None:
            raise ApiError("COMMON-1409", details={
                "resource": "pipeline_run", "reason": "active_job_exists",
                "action": action})

    def retry_pipeline_run(
        self, session: Any, run_id: int, *, created_by: str = "api",
    ) -> dict[str, Any]:
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgePipelineRun,
        )

        row = session.get(KnowledgePipelineRun, int(run_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "pipeline_run", "run_id": int(run_id)})
        if str(row.status) not in ("FAILED", "CANCELED"):
            raise ApiError("COMMON-1409", details={
                "resource": "pipeline_run", "reason": "run_not_retryable",
                "run_id": int(run_id), "status": row.status,
                "allowed": ["FAILED", "CANCELED"]})
        version = session.get(DocumentVersion, int(row.doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={
                "doc_version_id": int(row.doc_version_id)})
        if str(version.status) == "PUBLISHED":
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": int(row.document_id),
                "doc_version_id": int(row.doc_version_id),
                "status": version.status, "action": "retry",
                "hint": "已发布版本不可重试历史失败运行；请上传新版本或重新规划"})
        self._assert_no_active_run_job(
            session, int(row.doc_version_id), action="retry")
        result = self.reprocess(
            session, int(row.document_id), created_by=created_by, replan=False,
            trigger="RETRY", parent_run_id=int(run_id),
            doc_version_id=int(row.doc_version_id))
        record(
            session, event_code="knowledge_pipeline_run_retry",
            subject_type="KNOWLEDGE", subject_id=str(row.doc_version_id),
            object_type="knowledge_pipeline_run",
            object_id=str(result.get("run_id", "")),
            detail={"from_run_id": int(run_id), "new_run_id": result.get("run_id"),
                    "doc_version_id": int(row.doc_version_id)},
            created_by=created_by)
        result["from_run_id"] = int(run_id)
        return result

    def replan_pipeline_run(
        self, session: Any, run_id: int, *, created_by: str = "api",
    ) -> dict[str, Any]:
        from backend.core.modules.knowledge.models import (
            DocumentVersion,
            KnowledgePipelineRun,
        )

        row = session.get(KnowledgePipelineRun, int(run_id))
        if row is None:
            raise ApiError("COMMON-0404", details={
                "resource": "pipeline_run", "run_id": int(run_id)})
        if str(row.status) == "RUNNING":
            raise ApiError("COMMON-1409", details={
                "resource": "pipeline_run", "reason": "run_still_running",
                "run_id": int(run_id), "status": row.status})
        self._assert_no_active_run_job(
            session, int(row.doc_version_id), action="replan")
        version = session.get(DocumentVersion, int(row.doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={
                "doc_version_id": int(row.doc_version_id)})
        if str(version.status) == "PUBLISHED":
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": int(row.document_id),
                "doc_version_id": int(row.doc_version_id),
                "status": version.status, "action": "replan",
                "hint": "已发布文档不可直接重新规划；请上传新版本或先确认"})
        if str(version.status) not in ("FAILED", "MANUAL_REVIEW", "INDEX_STALE"):
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": int(row.document_id),
                "doc_version_id": int(row.doc_version_id),
                "status": version.status, "action": "replan"})
        result = self.reprocess(
            session, int(row.document_id), created_by=created_by, replan=True,
            trigger="REPLAN", parent_run_id=int(run_id),
            doc_version_id=int(row.doc_version_id))
        record(
            session, event_code="knowledge_pipeline_run_replan",
            subject_type="KNOWLEDGE", subject_id=str(row.doc_version_id),
            object_type="knowledge_pipeline_run",
            object_id=str(result.get("run_id", "")),
            detail={"from_run_id": int(run_id), "new_run_id": result.get("run_id"),
                    "doc_version_id": int(row.doc_version_id)},
            created_by=created_by)
        result["from_run_id"] = int(run_id)
        return result

    # ---- 重试/重建索引（从 process_step 续跑；04 §8 FAILED/MANUAL_REVIEW → PROCESSING）
    def reprocess(
        self, session: Any, doc_id: int, *, created_by: str = "api",
        replan: bool = False, trigger: str | None = None,
        parent_run_id: int | None = None, doc_version_id: int | None = None,
    ) -> dict:
        """失败重试；已发布/索引过期版本则触发整版重建（含 BM25 稀疏索引）。

        PUBLISHED / INDEX_STALE 走显式重建：先转 INDEX_STALE（revision+1，压过
        存量任务），再以 rebuild_collection 入队，重写向量与 text 字段。
        流水线文档默认复用已存决策快照；replan=True 时清空旧分段并强制重新
        LLM 规划（仅流水线文档生效，普通文档忽略）。
        """
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.modules.knowledge.models import DocumentVersion

        if doc_version_id is not None:
            # run 级 retry/replan 必须作用于该 run 对应的版本，不能误取最新版本（P0-2）。
            version = session.get(DocumentVersion, int(doc_version_id))
            if version is None or int(version.document_id) != int(doc_id):
                raise ApiError(ERR_DOC_NOT_FOUND, details={
                    "doc_id": int(doc_id), "doc_version_id": int(doc_version_id)})
        else:
            version = session.execute(
                select(DocumentVersion).where(DocumentVersion.document_id == doc_id)
                .order_by(DocumentVersion.version.desc()).limit(1)
            ).scalar_one_or_none()
            if version is None:
                raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_id": doc_id})
        if replan and str(version.status) == "PUBLISHED":
            # 通用 /documents/{id}/reprocess {"replan": true} 也不得绕过已发布保护（P0-1）。
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": int(doc_id),
                "doc_version_id": int(version.doc_version_id),
                "status": version.status, "action": "replan",
                "hint": "已发布文档不可直接重新规划；请上传新版本或先确认"})
        retryable = ("FAILED", "MANUAL_REVIEW", "INDEXING")
        rebuildable = ("PUBLISHED", "INDEX_STALE")
        if version.status not in retryable + rebuildable:
            raise ApiError(ERR_DOC_STATE, details={
                "doc_id": doc_id, "status": version.status})
        latest_run = self._latest_pipeline_run(session, int(version.doc_version_id))
        if replan and latest_run is None:
            replan = False
        from_step = version.process_step
        has_chunks = int(session.execute(text(
            "SELECT count(*) FROM chunk WHERE document_version_id = :i"),
            {"i": int(version.doc_version_id)}).scalar() or 0) > 0
        payload: dict[str, Any] = {"doc_version_id": version.doc_version_id}
        vector_only = False
        if replan:
            # 清空旧分段前必须确认无活动 run/job，避免在途任务与删除并发或
            # _begin_pipeline_requeue 复用活动 run 忽略 replan 意图（P1）。
            self._assert_no_active_run_job(
                session, int(version.doc_version_id), action="replan")
            # 强制重新规划会改变分段布局：先清空旧分段/词项，避免
            # chunk_layout_changed（PUBLISHED 已在上方拒绝 KN-1003）。
            session.execute(text(
                "DELETE FROM chunk_term WHERE chunk_id IN "
                "(SELECT chunk_id FROM chunk WHERE document_version_id = :i)"),
                {"i": int(version.doc_version_id)})
            session.execute(text(
                "DELETE FROM chunk WHERE document_version_id = :i"),
                {"i": int(version.doc_version_id)})
            session.execute(
                text("UPDATE document_version SET status = 'INDEX_STALE', "
                     "process_step = 'PARSE', index_vector_ok = FALSE, "
                     "revision = revision + 1, updated_at = now(), updated_by = :op "
                     "WHERE doc_version_id = :i"),
                {"op": created_by, "i": int(version.doc_version_id)},
            )
            action = "replan"
            payload["replan"] = True
            if version.embedding_collection:
                payload["rebuild_collection"] = version.embedding_collection
            record(session, event_code="knowledge_pipeline_replan_queued",
                   subject_type="KNOWLEDGE", subject_id=str(version.doc_version_id),
                   object_type="document_version",
                   object_id=str(version.doc_version_id),
                   detail={"from_status": version.status,
                           "collection": version.embedding_collection},
                   created_by=created_by)
        else:
            # 分段已落库且失败发生在 CHUNK/INDEX 之后 → 只重建向量/BM25，
            # 避免重跑 LLM 清洗造成分段漂移（KN-1003 chunk_layout_changed）。
            # 反例（必须走全量）：INDEX_STALE 但分段已被「改分段配置/改清洗策略」清空，
            # 此时只重建向量必然撞 no_chunks_to_reindex，永远修不好——见 P0 修复说明。
            vector_only = has_chunks and (
                version.status in rebuildable
                or version.process_step in ("CHUNK", "INDEX")
            )
            action = "rebuild" if vector_only else "retry"
            if vector_only:
                payload["mode"] = "vectors"
            if version.embedding_collection:
                payload["rebuild_collection"] = version.embedding_collection
            if action == "rebuild":
                session.execute(
                    text("UPDATE document_version SET status = 'INDEX_STALE', "
                         "process_step = 'INDEX', index_vector_ok = FALSE, "
                         "revision = revision + 1, updated_at = now(), updated_by = :op "
                         "WHERE doc_version_id = :i"),
                    {"op": created_by, "i": int(version.doc_version_id)},
                )
                record(session, event_code="knowledge_reindex_queued",
                       subject_type="KNOWLEDGE", subject_id=str(version.doc_version_id),
                       object_type="document_version",
                       object_id=str(version.doc_version_id),
                       detail={"collection": version.embedding_collection,
                               "from_status": version.status},
                       created_by=created_by)
        run, extra = self._begin_pipeline_requeue(
            session, version,
            stage=("INDEX" if vector_only else ("PARSE" if replan else "UPLOAD")),
            created_by=created_by,
            trigger=trigger or ("REPLAN" if replan else "REPROCESS"),
            parent_run_id=parent_run_id,
            reuse_running=bool(
                trigger is None and not replan and latest_run is not None
                and latest_run.status == "RUNNING"))
        if run is not None:
            payload.update(extra)
        job_key = (f"document.process:{version.doc_version_id}:run:{run.run_id}"
                   if run is not None
                   else f"document.process:{version.doc_version_id}")
        job_id = TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=job_key,
            queue=QUEUE_DOCUMENT,
            single_active=True,
            session=session,
        )
        self._finish_requeue_run(session, run, job_id)
        result: dict[str, Any] = {
            "doc_version_id": version.doc_version_id,
            "from_step": from_step, "action": action,
        }
        if run is not None:
            result.update({
                "pipeline_id": int(run.pipeline_id),
                "run_id": int(run.run_id),
                "pipeline_run_id": int(run.run_id),
            })
        return result

    # ---- 向量索引 / BM25 运维（诊断 + 旧集合升级）--------------------------------
    def vector_index_status(self, session: Any) -> dict:
        """当前 embedding 集合的结构与数据一致性快照（BM25 是否就绪）。"""
        from backend.core.infrastructure.milvus import MilvusVectorStore
        from backend.core.modules.knowledge.pipeline import resolve_embed_route
        from backend.settings import get_settings

        try:
            _, collection = resolve_embed_route()
        except ApiError as exc:
            return {"collection": None, "exists": False, "bm25_ready": False,
                    "bm25_enabled": get_settings().retrieval_bm25_enabled,
                    "reason": exc.code}
        status = MilvusVectorStore(collection).collection_status()
        db_chunks = int(session.execute(text(
            "SELECT count(*) FROM chunk WHERE embedding_collection = :c "
            "AND vector_state = 'DONE'"), {"c": collection}).scalar() or 0)
        db_versions = int(session.execute(text(
            "SELECT count(*) FROM document_version WHERE embedding_collection = :c "
            "AND status IN ('PUBLISHED', 'INDEX_STALE')"),
            {"c": collection}).scalar() or 0)
        settings = get_settings()
        return {
            "collection": collection,
            "exists": bool(status.get("exists")),
            "bm25_ready": bool(status.get("bm25_ready")),
            "bm25_enabled": bool(settings.retrieval_bm25_enabled),
            "bm25_drop_ratio_search": settings.retrieval_bm25_drop_ratio_search,
            "dim": status.get("dim"),
            "rows": int(status.get("rows") or 0),
            "db_chunks": db_chunks,
            "db_versions": db_versions,
            "drift": int(status.get("rows") or 0) != db_chunks,
            "fields": status.get("fields", []),
            "indexes": status.get("indexes", []),
        }

    def upgrade_vector_index(self, session: Any, *,
                             created_by: str = "api") -> dict:
        """把旧集合升级为 BM25 schema，并重排该集合内所有已发布版本。

        Milvus 不支持改 schema：缺 text/sparse 时只能删集合重建，向量本体
        不落库，因此必须把 embedding_collection 指向该集合的全部
        PUBLISHED / INDEX_STALE 版本重新入队；重建期间检索会缺少向量通道，
        BM25 通道同样为空，完成后自动恢复。
        """
        from backend.core.engines.task.engine import TaskEngine
        from backend.core.infrastructure.milvus import MilvusVectorStore
        from backend.core.modules.knowledge.pipeline import resolve_embed_route

        _, collection = resolve_embed_route()
        store = MilvusVectorStore(collection)
        status = store.collection_status()
        if not status.get("exists"):
            return {"collection": collection, "action": "none",
                    "reason": "collection_absent", "queued": 0,
                    "message": "集合尚不存在；下次索引会按 BM25 schema 自动创建"}
        if status.get("bm25_ready"):
            return {"collection": collection, "action": "already_ready",
                    "queued": 0, "rows": int(status.get("rows") or 0)}
        dim = int(status.get("dim") or 0)
        if dim <= 0:
            raise ApiError(ERR_VECTOR_UNAVAILABLE, details={
                "collection": collection, "reason": "dim_unknown"})
        rows_before = int(status.get("rows") or 0)
        store.ensure_collection(dim=dim, upgrade=True)

        version_ids = [int(v) for v in session.execute(text(
            "SELECT doc_version_id FROM document_version "
            "WHERE embedding_collection = :c AND status IN ('PUBLISHED', 'INDEX_STALE') "
            "ORDER BY doc_version_id"), {"c": collection}).scalars().all()]
        for vid in version_ids:
            session.execute(
                text("UPDATE document_version SET status = 'INDEX_STALE', "
                     "process_step = 'INDEX', index_vector_ok = FALSE, "
                     "revision = revision + 1, updated_at = now(), updated_by = :op "
                     "WHERE doc_version_id = :i"),
                {"op": created_by, "i": vid},
            )
            TaskEngine(session).submit(
                "document.process", business_key=f"knowledge:{vid}",
                payload={"doc_version_id": vid, "rebuild_collection": collection,
                         "mode": "vectors"},
                idempotency_key=f"document.process:{vid}",
                queue=QUEUE_DOCUMENT, session=session,
                single_active=True,
            )
        record(session, event_code="knowledge_vector_index_upgraded",
               subject_type="SYSTEM", subject_id="knowledge.bm25",
               object_type="milvus_collection", object_id=collection,
               detail={"rows_before": rows_before, "dim": dim,
                       "queued_versions": len(version_ids)},
               created_by=created_by)
        return {"collection": collection, "action": "rebuilt",
                "rows_before": rows_before, "dim": dim,
                "queued": len(version_ids), "version_ids": version_ids}

    # ---- 知识加工策略（M4-39）：可维护的清洗 / 语义分段步骤 ------------------
    def preview_upload(self, session: Any, filename: str, data: bytes,
                       chunk_config: dict | None, clean_config: dict | None) -> dict:
        from .pipeline import (
            apply_clean_strategy, chunk_sections, clean_sections, ocr_request_from_steps,
            parse_document,
        )

        cfg = self.resolve_clean_config(session, clean_config)
        kind = doc_type_for(filename)
        steps = cfg.get("steps") if cfg["strategy"] == CLEAN_STRATEGY_STRATEGY else None
        sections = parse_document(kind, data, filename=filename,
                                  ocr=ocr_request_from_steps(steps) if steps else None)
        warnings = []
        if steps:
            sections, warnings = apply_clean_strategy(
                sections, steps, llm_failure_policy=cfg["llm_failure_policy"], doc_type=kind)
        else:
            sections = clean_sections(sections, strategy=cfg["strategy"],
                                      custom_rules=cfg.get("custom_rules", []),
                                      exclude_patterns=cfg.get("exclude_patterns", []))
        drafts = chunk_sections(sections, chunk_config)
        return {"total": len(drafts), "warnings": warnings, "chunks": [
            {"text": d.content[:1200], "chars": len(d.content), "section": d.section_path,
             "child": d.parent is not None} for d in drafts[:20]]}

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
        """物理删除策略；被流水线模板绑定时返回 COMMON-1409，已上传版本为快照不受影响。"""
        from backend.core.modules.knowledge.models import KnowledgePipeline

        row = self._get_clean_strategy(session, strategy_id)
        name = row.name
        referrers: list[dict[str, Any]] = []
        pipeline_rows = session.execute(
            select(KnowledgePipeline.pipeline_id, KnowledgePipeline.name,
                   KnowledgePipeline.policy_json)
        ).all()
        for pipeline_id, pipeline_name, policy_json in pipeline_rows:
            policy = policy_json if isinstance(policy_json, dict) else {}
            binding = policy.get("clean_config", policy.get("cleanConfig"))
            if not isinstance(binding, dict):
                continue
            if (str(binding.get("strategy") or "").strip().upper()
                    != CLEAN_STRATEGY_STRATEGY):
                continue
            bound_sid = binding.get("strategy_id", binding.get("strategyId"))
            if isinstance(bound_sid, bool):
                continue
            try:
                matched = int(bound_sid) == int(strategy_id)
            except (TypeError, ValueError):
                matched = False
            if matched:
                referrers.append(
                    {"pipeline_id": int(pipeline_id), "name": pipeline_name})
        if referrers:
            raise ApiError("COMMON-1409", details={
                "resource": "clean_strategy",
                "clean_strategy_id": int(strategy_id),
                "reason": "referenced_by_pipelines",
                "pipelines": referrers,
                "pipeline_ids": [r["pipeline_id"] for r in referrers],
            })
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
        result = {
            "doc_version_id": int(doc_version_id),
            "status": version.status,
            "chunk_config": cfg,
            "chunk_total": int(counts[0] or 0),
            "parent_chunks": int(counts[1] or 0),
            "child_chunks": int(counts[2] or 0),
        }
        adjustment = meta.get("chunk_adjustment")
        if isinstance(adjustment, dict):
            result["chunk_adjustment"] = adjustment
        return result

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
            text=text_body,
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
            "page_no": getattr(chunk, "page_no", None),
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
        self._assert_no_active_run_job(
            session, int(doc_version_id), action="update_chunk_config")
        meta = dict(version.parse_meta_json or {})
        meta["chunk_config"] = cfg
        pipeline_linked = self._latest_pipeline_run(
            session, int(doc_version_id)) is not None
        if pipeline_linked:
            # 流水线文档人工调整分段：记录覆盖快照，重切时优先于 LLM 决策。
            meta["pipeline_manual_override"] = {
                "chunk_config": cfg,
                "updated_at": utcnow().isoformat(),
                "updated_by": created_by,
            }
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
        run, extra = self._begin_pipeline_requeue(
            session, version, stage="UPLOAD", created_by=created_by)
        if run is not None:
            payload.update(extra)
        job_id = TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=(
                f"document.process:{version.doc_version_id}:chunk:{version.revision}"),
            queue=QUEUE_DOCUMENT,
            single_active=True,
            session=session,
        )
        self._finish_requeue_run(session, run, job_id)
        record(
            session, event_code="knowledge_chunk_config_updated",
            subject_type="KNOWLEDGE", subject_id=str(doc_version_id),
            object_type="document_version", object_id=str(doc_version_id),
            detail={"chunk_config": cfg, "pipeline_linked": pipeline_linked},
            created_by=created_by,
        )
        result: dict[str, Any] = {
            "doc_version_id": int(doc_version_id), "status": version.status,
            "chunk_config": cfg,
        }
        if run is not None:
            result.update({"pipeline_id": int(run.pipeline_id),
                           "run_id": int(run.run_id),
                           "pipeline_run_id": int(run.run_id)})
        return result

    @staticmethod
    def chunk_options() -> dict:
        """分段模式/分隔符预设/默认值与约束（前端向导单一来源）。"""
        return chunk_options()

    # ---- 清洗结果回看（M4-47） ------------------------------------------------
    def get_clean_result(self, session: Any, doc_version_id: int) -> dict:
        """返回清洗后的章节文本快照；旧文档没有快照时回落为父段拼接。"""
        from backend.core.modules.knowledge.models import Chunk, DocumentVersion

        version = session.get(DocumentVersion, int(doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        meta = version.parse_meta_json if isinstance(version.parse_meta_json, dict) else {}
        chunk_total = int(session.execute(
            select(func.count(Chunk.chunk_id)).where(
                Chunk.document_version_id == int(doc_version_id))
        ).scalar() or 0)

        snapshot = meta.get("clean_result")
        if isinstance(snapshot, dict) and isinstance(snapshot.get("sections"), list):
            return {
                "doc_version_id": int(doc_version_id),
                "status": version.status,
                "source": "snapshot",
                "chunk_total": chunk_total,
                **snapshot,
            }

        cfg = normalize_clean_config(meta.get("clean_config"))
        rows = session.execute(
            select(Chunk.section_path, Chunk.page_no, Chunk.content)
            .where(Chunk.document_version_id == int(doc_version_id),
                   Chunk.parent_chunk_id.is_(None))
            .order_by(Chunk.seq)
        ).all()
        sections = [{
            "section_path": row[0] or "（未标注章节）",
            "page_no": row[1],
            "chars": len(row[2] or ""),
            "text": row[2] or "",
        } for row in rows]
        clean_chars = sum(item["chars"] for item in sections)
        return {
            "doc_version_id": int(doc_version_id),
            "status": version.status,
            "source": "chunks",
            "strategy": cfg.get("strategy"),
            "strategy_id": cfg.get("strategy_id"),
            "step_summary": (clean_steps_summary(cfg.get("steps"))
                             if cfg.get("strategy") == CLEAN_STRATEGY_STRATEGY else ""),
            "raw_chars": None,
            "clean_chars": clean_chars,
            "section_count": len(sections),
            "warnings": [],
            "truncated": False,
            "saved_at": None,
            "sections": sections,
            "chunk_total": chunk_total,
            "note": "该版本未保存清洗快照（旧文档），以下由已落库父段按顺序拼接；"
                    "重新索引一次即可生成完整快照。",
        }

    # ---- 清洗配置（M4-39：已失败/可重切版本改策略后重跑） --------------------
    def get_clean_config(self, session: Any, doc_version_id: int) -> dict:
        from backend.core.modules.knowledge.models import DocumentVersion

        version = session.get(DocumentVersion, int(doc_version_id))
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        meta = version.parse_meta_json if isinstance(version.parse_meta_json, dict) else {}
        cfg = normalize_clean_config(meta.get("clean_config"))
        result = {
            "doc_version_id": int(doc_version_id),
            "status": version.status,
            "clean_config": cfg,
            "step_summary": (clean_steps_summary(cfg.get("steps"))
                             if cfg["strategy"] == CLEAN_STRATEGY_STRATEGY else ""),
        }
        binding = meta.get("clean_config_binding")
        if isinstance(binding, dict):
            result["clean_config_binding"] = binding
        return result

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
        self._assert_no_active_run_job(
            session, int(doc_version_id), action="update_clean_config")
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
        run, extra = self._begin_pipeline_requeue(
            session, version, stage="UPLOAD", created_by=created_by)
        if run is not None:
            payload.update(extra)
        job_id = TaskEngine(session).submit(
            "document.process",
            business_key=f"knowledge:{version.doc_version_id}",
            payload=payload,
            idempotency_key=(
                f"document.process:{version.doc_version_id}:clean:{version.revision}"),
            queue=QUEUE_DOCUMENT,
            single_active=True,
            session=session,
        )
        self._finish_requeue_run(session, run, job_id)
        record(
            session, event_code="knowledge_clean_config_updated",
            subject_type="KNOWLEDGE", subject_id=str(doc_version_id),
            object_type="document_version", object_id=str(doc_version_id),
            detail={"strategy": cfg.get("strategy"),
                    "strategy_id": cfg.get("strategy_id"),
                    "pipeline_linked": run is not None},
            created_by=created_by,
        )
        result: dict[str, Any] = {
            "doc_version_id": int(doc_version_id), "status": version.status,
            "clean_config": cfg,
        }
        if run is not None:
            result.update({"pipeline_id": int(run.pipeline_id),
                           "run_id": int(run.run_id),
                           "pipeline_run_id": int(run.run_id)})
        return result

    # ---- 列表（状态查询）-----------------------------------------------------
    def list_documents(
        self, session: Any, *, status: str | None = None, page: int = 1,
        page_size: int = 20, knowledge_set_id: int | None = None,
        reader_id: int | None = None,
    ) -> dict:
        cond = "WHERE 1=1"
        params: dict[str, Any] = {}
        if reader_id is not None:
            candidates = [knowledge_set_id] if knowledge_set_id else session.scalars(select(KnowledgeSet.ks_id)).all()
            allowed = AuthorizationService.granted_resource_ids(session, reader_id, "KNOWLEDGE_SET", candidates)
            if not allowed:
                return {"items": [], "page": page, "page_size": page_size, "total": 0}
            params["allowed"] = allowed
            cond += (
                " AND v.status = 'PUBLISHED' AND v.active_document_id IS NOT NULL"
                " AND EXISTS (SELECT 1 FROM knowledge_set_member m"
                " WHERE m.document_version_id = v.doc_version_id AND m.status = 'ACTIVE'"
                " AND m.ks_id = ANY(:allowed))")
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
            if reader_id is not None:
                item["ks_ids"] = [key for key in item["ks_ids"] if key in allowed]
            items.append(item)
        return {"items": items, "page": page,
                "page_size": page_size, "total": int(total)}

    # ---- 知识库分类字典（M4-64；分类只能从字典选，不能随手输入） ------------
    def list_categories(
        self, session: Any, *, include_disabled: bool = False,
    ) -> list[dict]:
        """分类字典列表（带引用数，供管理页与新建知识库下拉复用）。"""
        from backend.core.modules.knowledge.models import KnowledgeCategory

        stmt = select(KnowledgeCategory)
        if not include_disabled:
            stmt = stmt.where(KnowledgeCategory.status == "ACTIVE")
        rows = session.execute(
            stmt.order_by(KnowledgeCategory.sort_order, KnowledgeCategory.category_id)
        ).scalars().all()
        counts: dict[int, int] = {}
        for cid, cnt in session.execute(
            select(KnowledgeSet.category_id, func.count())
            .where(KnowledgeSet.category_id.is_not(None))
            .group_by(KnowledgeSet.category_id)
        ).all():
            counts[int(cid)] = int(cnt)
        return [self._category_view(r, counts) for r in rows]

    def _category_view(self, row: Any, counts: dict[int, int]) -> dict:
        return {
            "category_id": int(row.category_id), "name": row.name,
            "sort_order": int(row.sort_order or 0), "status": row.status,
            "ks_count": counts.get(int(row.category_id), 0),
            "created_at": row.created_at, "updated_at": row.updated_at,
        }

    def create_category(
        self, session: Any, *, name: str, sort_order: int | None = None,
        created_by: str = "api",
    ) -> dict:
        """新建分类：名称唯一（去空白、≤64 字符）。"""
        from backend.core.modules.knowledge.models import KnowledgeCategory

        clean = _require_category_name(name)
        exists = session.scalar(
            select(KnowledgeCategory).where(KnowledgeCategory.name == clean))
        if exists is not None:
            raise ApiError("COMMON-0409", details={
                "resource": "knowledge_category", "reason": "name_exists",
                "name": clean})
        row = KnowledgeCategory(
            name=clean, sort_order=int(sort_order or 0), status="ACTIVE",
            created_by=created_by, updated_by=created_by)
        session.add(row)
        session.flush()
        record(session, event_code="knowledge_category_created",
               subject_type="knowledge", subject_id=str(row.category_id),
               object_type="knowledge_category", object_id=str(row.category_id),
               detail={"name": row.name}, created_by=created_by)
        return self._category_view(row, {})

    def update_category(
        self, session: Any, category_id: int, values: dict, *,
        updated_by: str = "api",
    ) -> dict:
        """改名/排序/启停；改名时同步刷新知识库上的名称快照。"""
        from backend.core.modules.knowledge.models import KnowledgeCategory

        row = _get_category(session, category_id)
        changed: dict[str, Any] = {}
        if "name" in values and values["name"] is not None:
            clean = _require_category_name(values["name"])
            if clean != row.name:
                dup = session.scalar(
                    select(KnowledgeCategory).where(KnowledgeCategory.name == clean))
                if dup is not None:
                    raise ApiError("COMMON-0409", details={
                        "resource": "knowledge_category", "reason": "name_exists",
                        "name": clean})
                changed["name"] = clean
        if "sort_order" in values and values["sort_order"] is not None:
            changed["sort_order"] = int(values["sort_order"])
        if "status" in values and values["status"] is not None:
            status = str(values["status"]).strip().upper()
            if status not in ("ACTIVE", "DISABLED"):
                raise ApiError("COMMON-0422", details={
                    "field": "status", "allowed": ["ACTIVE", "DISABLED"]})
            changed["status"] = status
        if not changed:
            raise ApiError("COMMON-0422", details={
                "field": "knowledge_category", "reason": "empty"})
        changed["updated_at"] = utcnow()
        changed["updated_by"] = updated_by
        for key, val in changed.items():
            setattr(row, key, val)
        if "name" in changed:
            # 名称快照同步（列表/搜索不 join 也能显示最新分类名）
            session.execute(
                text("UPDATE knowledge_set SET category = :n WHERE category_id = :i"),
                {"n": changed["name"], "i": int(category_id)})
        session.flush()
        record(session, event_code="knowledge_category_updated",
               subject_type="knowledge", subject_id=str(category_id),
               object_type="knowledge_category", object_id=str(category_id),
               detail={"fields": sorted(k for k in changed if k not in (
                   "updated_at", "updated_by"))}, created_by=updated_by)
        counts = {int(cid): int(cnt) for cid, cnt in session.execute(
            select(KnowledgeSet.category_id, func.count())
            .where(KnowledgeSet.category_id == int(category_id))
            .group_by(KnowledgeSet.category_id)).all()}
        return self._category_view(row, counts)

    def delete_category(
        self, session: Any, category_id: int, *, deleted_by: str = "api",
    ) -> dict:
        """删除分类：仍被知识库引用时拒绝，避免把已有分类改成孤立引用。"""
        row = _get_category(session, category_id)
        used = int(session.scalar(
            select(func.count()).select_from(KnowledgeSet)
            .where(KnowledgeSet.category_id == int(category_id))) or 0)
        if used:
            raise ApiError("COMMON-0409", details={
                "resource": "knowledge_category", "category_id": int(category_id),
                "reason": "in_use", "ks_count": used})
        name = row.name
        session.delete(row)
        session.flush()
        record(session, event_code="knowledge_category_deleted",
               subject_type="knowledge", subject_id=str(category_id),
               object_type="knowledge_category", object_id=str(category_id),
               detail={"name": name}, created_by=deleted_by)
        return {"category_id": int(category_id), "deleted": True}

    # ---- 知识集 CRUD（06 §8.4；检索策略收口 retriever_config_json） ------------
    def list_knowledge_sets(
        self, session: Any, *, status: str | None = "ACTIVE",
        include_disabled: bool = False, keyword: str | None = None,
        reader_id: int | None = None,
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
        if reader_id is not None:
            allowed = set(AuthorizationService.granted_resource_ids(
                session, reader_id, "KNOWLEDGE_SET", [row.ks_id for row in rows]))
            rows = [row for row in rows if row.ks_id in allowed]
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
        category_id: int | None = None,
    ) -> dict:
        """新建知识库（目录）：名称唯一（COMMON-0409），检索策略按白名单校验。

        分类只能引用 `knowledge_category` 里已启用的字典项（M4-64），
        同时把分类名写入 `category` 快照列，列表/搜索无需 join。

        新库由角色管理员明确分配检索范围。
        """

        clean_name = _require_ks_name(name)
        _assert_ks_name_unique(session, clean_name)
        cat_id, cat_name = _resolve_category(session, category_id)
        ks = KnowledgeSet(
            public_id=new_public_id(), name=clean_name,
            category=cat_name, category_id=cat_id,
            retriever_config_json=_normalize_retriever_config(retriever_config),
            status="ACTIVE", revision=1, created_by=created_by,
            updated_by=created_by,
        )
        session.add(ks)
        session.flush()
        record(session, event_code="knowledge_set_created",
               subject_type="knowledge", subject_id=ks.public_id,
               object_type="knowledge_set", object_id=str(ks.ks_id),
               detail={"name": ks.name}, created_by=created_by)
        return self._ks_view(session, ks, {})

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
        if "category_id" in values:
            cat_id, cat_name = _resolve_category(session, values["category_id"])
            allowed["category_id"] = cat_id
            allowed["category"] = cat_name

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
        """删除知识集：有 ACTIVE 成员或仍被智能体引用时拒绝（COMMON-0409）。"""
        from backend.core.modules.knowledge.models import (
            DocumentVersion, KnowledgeSetMember)

        ks = _get_knowledge_set(session, ks_id)
        # 只有“仍启用”的成员才拦截删除：文档下架后版本为 DEPRECATED，
        # 成员行按三通道分离规范保持 ACTIVE，但不应再阻塞知识库删除。
        # 同理，上传/解析失败且没有活动版本的成员不属于可检索文档；
        # 删除知识库只清理成员关系并保留失败文档本体，不应因历史失败版本被永久卡住。
        active_members = int(session.scalar(
            select(func.count()).select_from(KnowledgeSetMember)
            .join(DocumentVersion,
                  DocumentVersion.doc_version_id == KnowledgeSetMember.document_version_id)
            .where(
                KnowledgeSetMember.ks_id == ks_id,
                KnowledgeSetMember.status == "ACTIVE",
                DocumentVersion.status.not_in(("DEPRECATED", "FAILED")))
        ) or 0)
        if active_members:
            raise ApiError("COMMON-0409", details={
                "resource": "knowledge_set", "ks_id": ks_id,
                "reason": "has_active_members", "active_members": active_members})
        _assert_ks_not_in_use_by_assistant(session, ks_id)

        public_id = ks.public_id
        name = ks.name
        # 先删历史成员行（REMOVED），再删知识集本体；无 FK，顺序仅为可读性。
        session.execute(
            text("DELETE FROM knowledge_set_member WHERE ks_id = :i"), {"i": ks_id})
        from backend.core.modules.authorization.service import AuthorizationService
        AuthorizationService.purge_resource_grants(session, "KNOWLEDGE_SET", ks_id, operator=deleted_by)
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
            "category": ks.category, "category_id": (
                int(ks.category_id) if ks.category_id is not None else None),
            "status": ks.status, "revision": int(ks.revision or 1),
            "retriever_config": dict(ks.retriever_config_json or {}),
            "member_count": int(count.get("member_count", 0)),
            "document_count": int(count.get("document_count", 0)),
            "assistant_ref_count": _assistant_ref_count(session, int(ks.ks_id)),
            "created_at": ks.created_at, "updated_at": ks.updated_at,
        }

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
            single_active=True,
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
            single_active=True,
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


def _require_category_name(name: Any) -> str:
    """分类名：去空白、必填、≤64 字符。"""
    value = str(name or "").strip()
    if not value:
        raise ApiError("COMMON-0422", details={
            "field": "category_name", "reason": "required"})
    if len(value) > 64:
        raise ApiError("COMMON-0422", details={
            "field": "category_name", "reason": "too_long", "max": 64})
    return value


def _get_category(session: Any, category_id: int) -> Any:
    from backend.core.modules.knowledge.models import KnowledgeCategory

    row = session.get(KnowledgeCategory, int(category_id))
    if row is None:
        raise ApiError("COMMON-0404", details={
            "resource": "knowledge_category", "category_id": int(category_id)})
    return row


def _resolve_category(
    session: Any, category_id: Any,
) -> tuple[int | None, str | None]:
    """把入参 category_id 解析成 (id, 名称)；None/0 表示未分类。

    只允许引用 ACTIVE 分类，停用分类不能再被新知识库选用。
    """
    if category_id is None or str(category_id).strip() in ("", "0"):
        return None, None
    try:
        cid = int(category_id)
    except (TypeError, ValueError):
        raise ApiError("COMMON-0422", details={
            "field": "category_id", "reason": "not_integer"}) from None
    row = _get_category(session, cid)
    if row.status != "ACTIVE":
        raise ApiError("COMMON-0422", details={
            "field": "category_id", "reason": "category_disabled",
            "category_id": cid})
    return int(row.category_id), row.name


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


def _assert_ks_not_in_use_by_assistant(session: Any, ks_id: int) -> None:
    count = _assistant_ref_count(session, ks_id)
    if count:
        raise ApiError("COMMON-0409", details={
            "resource": "knowledge_set", "ks_id": int(ks_id),
            "reason": "referenced_by_assistant", "assistant_refs": count})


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


def _require_pipeline_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "must_be_string"})
    value = name.strip()
    if not value:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "required"})
    if len(value) > 128:
        raise ApiError("COMMON-0422", details={
            "field": "name", "reason": "too_long", "max": 128})
    return value


def _normalize_pipeline_description(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError("COMMON-0422", details={
            "field": "description", "reason": "must_be_string_or_null"})
    text_value = value.strip()
    if len(text_value) > 512:
        raise ApiError("COMMON-0422", details={
            "field": "description", "reason": "too_long", "max": 512})
    return text_value or None


def _normalize_pipeline_route_key(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError("COMMON-0422", details={
            "field": "model_route_key", "reason": "must_be_string_or_null"})
    key = value.strip()
    if not key:
        return None
    if len(key) > 64:
        raise ApiError("COMMON-0422", details={
            "field": "model_route_key", "reason": "too_long", "max": 64})
    return key


def _normalize_pipeline_state(
    enabled: Any, status: Any,
) -> tuple[bool, str]:
    """统一 enabled/status（ACTIVE ↔ enabled=true，DISABLED ↔ false），冲突报 0422。"""
    if status is not None:
        if not isinstance(status, str):
            raise ApiError("COMMON-0422", details={
                "field": "status", "reason": "must_be_string"})
        st = status.strip().upper()
        if st not in PIPELINE_STATUSES:
            raise ApiError("COMMON-0422", details={
                "field": "status", "allowed": list(PIPELINE_STATUSES)})
    else:
        st = None
    if enabled is not None and not isinstance(enabled, bool):
        raise ApiError("COMMON-0422", details={
            "field": "enabled", "reason": "must_be_bool"})
    if enabled is None and st is None:
        return True, "ACTIVE"
    if st is None:
        st = "ACTIVE" if enabled else "DISABLED"
    if enabled is None:
        enabled = (st == "ACTIVE")
    if bool(enabled) != (st == "ACTIVE"):
        raise ApiError("COMMON-0422", details={
            "field": "enabled", "reason": "inconsistent_with_status",
            "status": st})
    return bool(enabled), st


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
