"""agent_artifact 服务（Item68）：执行受控 Python、产物落 MinIO/DB、鉴权下载与临时签名。

调用关系：
- 工具循环经 shared.contracts ArtifactContractAdapter 进入 generate_python；
- API 经 download/signed_url 做鉴权下载（仅产物归属用户可读）；
- 结果元数据返回模型/运行时写入最终消息 artifacts 字段并生成 Markdown 链接。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from dataclasses import replace
from datetime import timedelta
from typing import Any
from urllib.parse import quote

from sqlalchemy import delete, select, text, update

from backend.core.infrastructure.agent_artifact import (
    ArtifactData,
    SandboxError,
    SandboxRunner,
    get_default_runner,
)
from backend.core.infrastructure.agent_artifact.sanitize import sanitize_text
from backend.core.infrastructure.minio import ORIGINALS_BUCKET, ArtifactStore
from backend.shared.common.artifact_naming import (
    clean_artifact_title,
    ensure_unique_filename,
    fallback_artifact_title,
    is_generic_or_typo_filename,
    is_meaningful_title,
    sanitize_filename_stem,
)
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

from .models import AgentArtifact
from .preview import build_artifact_preview

logger = logging.getLogger(__name__)

ARTIFACT_BUCKET_DEFAULT = "agent-artifacts"
DEFAULT_SIGN_TTL_S = 300
MAX_SIGN_TTL_S = 3600
DEFAULT_STDERR_CHARS = 1500
DEFAULT_RETENTION_DAYS = 90
DEFAULT_PURGE_BATCH = 200
MAX_PURGE_BATCH = 1000
ARTIFACT_OBJECT_PREFIX = "agent-artifacts/"


def artifact_bucket() -> str:
    return os.environ.get("OPS_AGENT_ARTIFACT_BUCKET") or ARTIFACT_BUCKET_DEFAULT


def artifact_retention_days() -> int:
    """产物保留天数（默认 90 天，允许 1–3650 天）。"""
    raw = os.environ.get("OPS_AGENT_ARTIFACT_RETENTION_DAYS")
    try:
        value = int(str(raw).strip()) if raw else DEFAULT_RETENTION_DAYS
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS
    return max(1, min(value, 3650))


def artifact_purge_batch() -> int:
    raw = os.environ.get("OPS_AGENT_ARTIFACT_PURGE_BATCH")
    try:
        value = int(str(raw).strip()) if raw else DEFAULT_PURGE_BATCH
    except (TypeError, ValueError):
        return DEFAULT_PURGE_BATCH
    return max(1, min(value, MAX_PURGE_BATCH))


def sign_ttl_s() -> int:
    raw = os.environ.get("OPS_AGENT_ARTIFACT_SIGN_TTL_S")
    if not raw:
        return DEFAULT_SIGN_TTL_S
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_SIGN_TTL_S
    return max(30, min(value, MAX_SIGN_TTL_S))


class AgentArtifactService:
    """产物执行/存储/下载服务；sessionmaker/store/runner 可注入便于单测。"""

    def __init__(self, sessionmaker: Any = None, store: Any = None,
                 runner: SandboxRunner | None = None, bucket: str | None = None) -> None:
        self._sm = sessionmaker
        self._store_obj = store
        self._runner = runner
        self._bucket = bucket

    def _session(self):
        if self._sm is not None:
            return self._sm()
        from backend.shared.persistence import base as pbase

        return pbase._get_default_sessionmaker()()

    def _store(self) -> Any:
        if self._store_obj is not None:
            return self._store_obj
        return ArtifactStore(self._bucket or artifact_bucket())

    def _store_for_bucket(self, bucket: str | None) -> Any:
        if self._store_obj is not None:
            return self._store_obj
        return ArtifactStore(bucket or self._bucket or artifact_bucket())

    def _runner_obj(self) -> SandboxRunner:
        if self._runner is not None:
            return self._runner
        return get_default_runner()

    @staticmethod
    def artifact_view(row: AgentArtifact) -> dict[str, Any]:
        download_url = f"/api/v1/agent-artifacts/{row.public_id}/download"
        return {
            "artifact_id": row.public_id,
            "name": row.filename,
            "filename": row.filename,
            "extension": row.extension,
            "content_type": row.content_type,
            "size": int(row.size_bytes or 0),
            "size_bytes": int(row.size_bytes or 0),
            "sha256": row.sha256,
            "status": "READY",
            "download_url": download_url,
        }

    # ---- 工具执行入口 --------------------------------------------------------

    def generate_python(self, args: dict[str, Any], *, user_id: int,
                        run_id: int | None = None,
                        tool_invocation_id: int | None = None) -> dict[str, Any]:
        """在独立沙箱子进程执行模型 Python，收集白名单产物并落库/MinIO。

        脚本失败/超时/无产物均返回 ok=False + stderr 尾部（供智能体循环回传模型重试），
        不抛异常击穿 run；只有参数缺失按校验错误返回结构化结果。
        """
        args = args if isinstance(args, dict) else {}
        code = args.get("code")
        if not isinstance(code, str) or not code.strip():
            return self._failure(
                "missing_code", "缺少可执行 Python 代码 code",
                stderr="缺少非空参数 code（完整可执行 Python 代码）")
        timeout_s = args.get("timeout_s")
        if timeout_s is not None:
            try:
                timeout_s = float(timeout_s)
            except (TypeError, ValueError):
                timeout_s = None
        try:
            result = self._runner_obj().run(code, timeout_s=timeout_s)
        except SandboxError as exc:
            return self._failure(str(exc), "文件生成执行器不可用", stderr=str(exc))
        except Exception as exc:  # noqa: BLE001 —— 执行器异常降级，不击穿 run
            logger.warning("artifact runner crashed", exc_info=True)
            return self._failure(
                "runner_error", "文件生成执行器内部错误",
                stderr=f"{type(exc).__name__}: {exc}")

        base = {
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "duration_ms": result.duration_ms,
            "stdout": sanitize_text(result.stdout, DEFAULT_STDERR_CHARS),
            "stderr": sanitize_text(result.stderr, DEFAULT_STDERR_CHARS),
            "error_reason": result.error_reason,
        }
        if not result.ok:
            if result.timed_out:
                message = "文件生成超时，已强杀进程树"
            elif result.error_reason:
                message = f"文件生成失败（{result.error_reason}）"
            else:
                message = "文件生成脚本执行失败"
            return {
                **base,
                "ok": False,
                "message": message,
                "artifacts": [],
                "artifact_count": 0,
            }
        if not result.artifacts:
            hint = ("脚本执行成功但未在当前工作目录生成白名单产物"
                    "（可生成 docx/pptx/xlsx/csv/pdf/png/jpg/md/txt）")
            stderr = (result.stderr + "\n" + hint).strip() if result.stderr else hint
            return {
                **base,
                "ok": False,
                "error_reason": "no_artifacts",
                "message": "脚本未生成可交付文件",
                "stderr": sanitize_text(stderr, DEFAULT_STDERR_CHARS),
                "artifacts": [],
                "artifact_count": 0,
            }
        try:
            existing_names = self._existing_session_filenames(
                user_id=user_id, run_id=run_id)
            artifacts = self._apply_semantic_filenames(
                result.artifacts, args, existing_names=existing_names)
            rows = self._persist(
                user_id=user_id, run_id=run_id, artifacts=artifacts,
                tool_invocation_id=tool_invocation_id)
        except Exception as exc:  # noqa: BLE001 —— 存储失败结构化回传模型
            logger.warning("persist agent artifacts failed", exc_info=True)
            return {
                **base,
                "ok": False,
                "error_reason": "artifact_save_failed",
                "message": "产物保存失败",
                "stderr": sanitize_text(
                    (result.stderr + f"\nartifact_save_failed: {exc}").strip(),
                    DEFAULT_STDERR_CHARS),
                "artifacts": [],
                "artifact_count": 0,
            }
        views = [self.artifact_view(row) for row in rows]
        return {
            **base,
            "ok": True,
            "message": f"已生成 {len(views)} 个文件",
            "artifacts": views,
            "artifact_count": len(views),
        }

    @staticmethod
    def _failure(reason: str, message: str, *, stderr: str = "") -> dict[str, Any]:
        return {
            "ok": False,
            "exit_code": None,
            "timed_out": False,
            "duration_ms": 0,
            "stdout": "",
            "stderr": sanitize_text(stderr, DEFAULT_STDERR_CHARS),
            "error_reason": reason,
            "message": message,
            "artifacts": [],
            "artifact_count": 0,
        }

    @staticmethod
    def _requested_semantic_title(args: dict[str, Any]) -> str:
        """从工具参数取语义主题（filename 优先，其次 title）；通用占位名视为未指定。"""
        for key in ("filename", "title"):
            raw = str(args.get(key) or "").strip()
            if not raw:
                continue
            cleaned = clean_artifact_title(raw, from_request=True)
            if is_meaningful_title(cleaned):
                return cleaned
        return ""

    def _existing_session_filenames(
        self, *, user_id: int, run_id: int | None,
    ) -> set[str]:
        """Item72：同会话已有 ACTIVE 产物文件名，用于跨 run 重名追加 _2/_3。"""
        if run_id is None:
            return set()
        try:
            with self._session() as session:
                rows = session.execute(text(
                    "SELECT a.filename FROM agent_artifact a "
                    "JOIN agent_run r ON r.run_id = a.run_id "
                    "WHERE a.user_id = :uid AND a.status = 'ACTIVE' "
                    "AND r.session_id = (SELECT session_id FROM agent_run "
                    "WHERE run_id = :rid)"
                ), {"uid": user_id, "rid": run_id}).fetchall()
            return {str(row[0]).casefold() for row in rows if row and row[0]}
        except Exception:  # noqa: BLE001 —— 查询失败不阻断产物生成
            logger.warning("load existing session filenames failed", exc_info=True)
            return set()

    @classmethod
    def _apply_semantic_filenames(
        cls, artifacts: list[ArtifactData], args: dict[str, Any],
        *, existing_names: set[str] | None = None,
    ) -> list[ArtifactData]:
        """Item72：通用/口误默认名替换为本次主题名，安全清洗、限长与同批/同会话防重名。

        已是语义化业务名的产物保留原名；仅当存在明确主题（filename/title）时，
        英文通用名（report/document/untitled 等）也一并替换；无主题时仅替换
        中文明确占位名/口误（“报告/分析报告/新建文档/生策划给你”）。
        """
        desired = cls._requested_semantic_title(args)
        used: set[str] = {str(name).casefold() for name in (existing_names or ()) if name}
        resolved: list[ArtifactData] = []
        for artifact in artifacts:
            ext = str(artifact.extension or os.path.splitext(artifact.filename)[1]).lower()
            raw_name = str(artifact.filename or "")
            stem = raw_name[:-len(ext)] if ext and raw_name.lower().endswith(ext) \
                else os.path.splitext(raw_name)[0]
            clean_stem = sanitize_filename_stem(stem, fallback="")
            replace_name = (
                not clean_stem
                or is_generic_or_typo_filename(clean_stem, include_english=False)
                or (bool(desired) and is_generic_or_typo_filename(
                    clean_stem, include_english=True))
            )
            if replace_name:
                base = sanitize_filename_stem(
                    desired or fallback_artifact_title(),
                    fallback=fallback_artifact_title())
                if not base or is_generic_or_typo_filename(
                        base, include_english=True):
                    base = fallback_artifact_title()
            else:
                base = clean_stem
            new_name = ensure_unique_filename(base, ext, used)
            resolved.append(replace(artifact, filename=new_name, extension=ext))
        return resolved

    def _persist(self, *, user_id: int, run_id: int | None,
                 artifacts: list[ArtifactData],
                 tool_invocation_id: int | None = None) -> list[AgentArtifact]:
        conversation_id: int | None = None
        if run_id is not None:
            conversation_id = self._conversation_id_for_run(run_id)
        store = self._store()
        bucket = self._bucket or artifact_bucket()
        rows: list[AgentArtifact] = []
        uploaded_keys: list[str] = []
        try:
            with self._session() as session, session.begin():
                for data in artifacts:
                    public_id = new_public_id()
                    key = (f"agent-artifacts/{user_id}/{run_id or 'adhoc'}/"
                           f"{public_id}/{data.filename}")
                    store.put_bytes(key, data.data, data.content_type)
                    uploaded_keys.append(key)
                    row = AgentArtifact(
                        public_id=public_id,
                        run_id=run_id,
                        tool_invocation_id=tool_invocation_id,
                        conversation_id=conversation_id,
                        message_id=None,
                        user_id=user_id,
                        filename=data.filename,
                        extension=data.extension,
                        content_type=data.content_type,
                        size_bytes=data.size,
                        sha256=data.sha256,
                        bucket=bucket,
                        object_key=key,
                        status="ACTIVE",
                        revision=1,
                        created_by=str(user_id),
                        updated_by=str(user_id),
                    )
                    session.add(row)
                    session.flush()
                    rows.append(row)
            return rows
        except Exception:
            # 回滚已上传对象，避免 DB 失败留下孤儿文件
            remover = getattr(store, "remove_object", None)
            if callable(remover):
                for key in uploaded_keys:
                    try:
                        remover(key)
                    except Exception:  # noqa: BLE001
                        logger.debug("cleanup orphan artifact failed key=%s", key)
            raise

    def _conversation_id_for_run(self, run_id: int) -> int | None:
        try:
            with self._session() as session:
                row = session.execute(text(
                    "SELECT conversation_id, session_id FROM agent_run "
                    "WHERE run_id = :rid"), {"rid": int(run_id)}).first()
                if row is None:
                    return None
                return row[0] if row[0] is not None else row[1]
        except Exception:  # noqa: BLE001 —— 关联读取失败不阻断产物保存
            logger.debug("resolve run conversation failed run_id=%s", run_id,
                         exc_info=True)
            return None

    # ---- 关联回写 ------------------------------------------------------------

    def link_invocation(self, run_id: int | None, invocation_id: int | None) -> None:
        """把当前 run 尚未关联调用的产物绑定到本次 tool_invocation。"""
        if run_id is None or invocation_id is None:
            return
        try:
            with self._session() as session, session.begin():
                session.execute(
                    update(AgentArtifact)
                    .where(
                        AgentArtifact.run_id == int(run_id),
                        AgentArtifact.tool_invocation_id.is_(None))
                    .values(tool_invocation_id=int(invocation_id),
                            updated_at=utcnow(), updated_by="agent"))
        except Exception:  # noqa: BLE001 —— 关联落库失败仅告警，不阻断 tool 成功
            logger.warning("link artifact invocation failed run_id=%s inv=%s",
                           run_id, invocation_id, exc_info=True)

    def bind_message(self, run_id: int | None, message_public_id: str) -> None:
        """最终 assistant 消息落库后，把本 run 产物关联到 message/conversation。"""
        if run_id is None or not message_public_id:
            return
        try:
            with self._session() as session, session.begin():
                row = session.execute(text(
                    "SELECT message_id, session_id FROM message "
                    "WHERE public_id = :pid"), {"pid": str(message_public_id)}).first()
                if row is None:
                    return
                message_id, session_id = int(row[0]), int(row[1])
                session.execute(
                    update(AgentArtifact)
                    .where(
                        AgentArtifact.run_id == int(run_id),
                        AgentArtifact.message_id.is_(None))
                    .values(message_id=message_id, conversation_id=session_id,
                            updated_at=utcnow(), updated_by="agent"))
        except Exception:  # noqa: BLE001
            logger.warning("bind artifacts to message failed run_id=%s msg=%s",
                           run_id, message_public_id, exc_info=True)

    # ---- 鉴权读取/下载/临时签名 ---------------------------------------------

    def _get_owned(self, session: Any, artifact_id: str, user_id: int) -> AgentArtifact:
        row = session.execute(
            select(AgentArtifact).where(AgentArtifact.public_id == str(artifact_id))
        ).scalar_one_or_none()
        if row is None or row.status != "ACTIVE" or int(row.user_id) != int(user_id):
            raise ApiError("COMMON-0404", details={
                "resource": "agent_artifact", "artifact_id": str(artifact_id)})
        return row

    def get_artifact(self, artifact_id: str, user_id: int) -> AgentArtifact:
        with self._session() as session:
            return self._get_owned(session, artifact_id, user_id)

    def download(self, artifact_id: str, user_id: int) -> tuple[AgentArtifact, bytes]:
        row = self.get_artifact(artifact_id, user_id)
        try:
            data = self._store().get_bytes(row.object_key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("read artifact object failed key=%s", row.object_key,
                           exc_info=True)
            raise ApiError("COMMON-0500", details={
                "resource": "agent_artifact", "reason": "storage_read_failed"}) from exc
        return row, data

    def preview(self, artifact_id: str, user_id: int) -> dict[str, Any]:
        """Item72：仅归属用户可读的安全预览；不返回对象存储公开链接。"""
        row, data = self.download(artifact_id, user_id)
        info = build_artifact_preview(
            filename=row.filename,
            extension=row.extension,
            content_type=row.content_type,
            data=data,
        )
        return {
            "artifact_id": row.public_id,
            "name": row.filename,
            **info,
            "download_url": f"/api/v1/agent-artifacts/{row.public_id}/download",
            "preview_url": f"/api/v1/agent-artifacts/{row.public_id}/preview",
        }

    # ---- 到期产物清理 --------------------------------------------------------

    def purge_expired(
        self, *, retention_days: int | None = None,
        batch_size: int | None = None,
    ) -> dict[str, Any]:
        """清理超过保留期的产物：先严格删 MinIO 对象，再删 DB 行。

        默认保留 90 天；对象删除失败时保留 DB 行，下一轮自动重试。
        按 artifact_id 游标分页，单次任务清理完所有到期记录。
        """
        days = artifact_retention_days() if retention_days is None else int(retention_days)
        days = max(1, min(days, 3650))
        size = artifact_purge_batch() if batch_size is None else int(batch_size)
        size = max(1, min(size, MAX_PURGE_BATCH))
        cutoff = utcnow() - timedelta(days=days)
        purge_bucket = self._bucket or artifact_bucket()
        if purge_bucket == ORIGINALS_BUCKET:
            raise RuntimeError(
                "artifact purge refused: originals bucket is reserved for knowledge source files")
        last_id = 0
        scanned = 0
        deleted = 0
        failed = 0
        while True:
            with self._session() as session:
                rows = session.execute(text(
                    "SELECT artifact_id, public_id, bucket, object_key "
                    "FROM public.agent_artifact "
                    "WHERE created_at < :cutoff AND artifact_id > :last_id "
                    "AND bucket = :bucket AND object_key LIKE :object_prefix "
                    "ORDER BY artifact_id LIMIT :limit"
                ), {"cutoff": cutoff, "last_id": last_id, "limit": size,
                    "bucket": purge_bucket,
                    "object_prefix": ARTIFACT_OBJECT_PREFIX + "%"}).mappings().all()
            if not rows:
                break
            for row in rows:
                scanned += 1
                artifact_id = int(row["artifact_id"])
                last_id = artifact_id
                try:
                    store = self._store_for_bucket(purge_bucket)
                    remover = getattr(store, "remove_object_strict", None)
                    if callable(remover):
                        remover(str(row["object_key"]))
                    else:
                        store.remove_object(str(row["object_key"]))
                except Exception:  # noqa: BLE001 —— 保留 DB 行，下轮重试
                    failed += 1
                    logger.warning(
                        "artifact purge object delete failed id=%s key=%s",
                        row.get("public_id"), row.get("object_key"), exc_info=True)
                    continue
                try:
                    with self._session() as session, session.begin():
                        session.execute(delete(AgentArtifact).where(
                            AgentArtifact.artifact_id == artifact_id))
                    deleted += 1
                except Exception:  # noqa: BLE001 —— 对象已删，下轮会删除 DB 行
                    failed += 1
                    logger.warning(
                        "artifact purge row delete failed id=%s",
                        row.get("public_id"), exc_info=True)
            if len(rows) < size:
                break
        return {
            "retention_days": days,
            "cutoff": cutoff.isoformat(),
            "batch_size": size,
            "scanned": scanned,
            "deleted": deleted,
            "failed": failed,
        }

    # ---- Item73：确定性 docx → PDF 转换 --------------------------------------

    def _resolve_docx_source(
        self, args: dict[str, Any], *, user_id: int,
        run_id: int | None,
    ) -> AgentArtifact | None:
        """定位当前会话最近 ACTIVE docx 产物（显式 source id 优先）并校验归属。"""
        source_id = args.get("source_artifact_id") or args.get("artifact_id")
        try:
            with self._session() as session:
                if source_id:
                    try:
                        row = self._get_owned(session, str(source_id), user_id)
                    except ApiError:
                        return None
                else:
                    if run_id is None:
                        return None
                    found = session.execute(text(
                        "SELECT a.public_id FROM agent_artifact a "
                        "JOIN agent_run r ON r.run_id = a.run_id "
                        "WHERE a.user_id = :uid AND a.status = 'ACTIVE' "
                        "AND (lower(COALESCE(a.extension, '')) IN ('.docx', 'docx') "
                        "OR lower(a.filename) LIKE '%.docx') "
                        "AND r.session_id = (SELECT session_id FROM agent_run "
                        "WHERE run_id = :rid) "
                        "ORDER BY a.artifact_id DESC LIMIT 1"
                    ), {"uid": int(user_id), "rid": int(run_id)}).first()
                    if found is None or not found[0]:
                        return None
                    row = self._get_owned(session, str(found[0]), user_id)
                if row is None:
                    return None
                ext = str(row.extension or "").lower().lstrip(".")
                name = str(row.filename or "")
                if ext != "docx" and not name.lower().endswith(".docx"):
                    return None
                return row
        except Exception:  # noqa: BLE001 —— 查询失败走写码兜底，不阻断请求
            logger.warning("resolve docx source failed run_id=%s", run_id,
                           exc_info=True)
            return None

    @classmethod
    def _conversion_pdf_filename(
        cls, source_filename: str, args: dict[str, Any],
        existing_names: set[str],
    ) -> str:
        source_stem = sanitize_filename_stem(
            os.path.splitext(str(source_filename or ""))[0], fallback="")
        requested = cls._requested_semantic_title(args)
        instruction = str(args.get("instruction") or "")
        rename_hint = bool(re.search(
            r"命名|文件名|保存为|另存为|改名|名称", instruction))
        if rename_hint and requested:
            base = requested
        elif source_stem and not is_generic_or_typo_filename(
                source_stem, include_english=True):
            base = source_stem
        elif requested:
            base = requested
        else:
            base = source_stem or fallback_artifact_title()
        base = sanitize_filename_stem(
            base or fallback_artifact_title(),
            fallback=fallback_artifact_title())
        if not base or is_generic_or_typo_filename(base, include_english=True):
            base = fallback_artifact_title()
        return ensure_unique_filename(base, ".pdf", set(existing_names))

    def convert_docx_to_pdf(
        self, args: dict[str, Any], *, user_id: int,
        run_id: int | None = None,
    ) -> dict[str, Any]:
        """Item73：确定性读取会话既有 docx 并用 reportlab 重建 PDF 产物。

        不调用模型/不走沙箱；失败返回结构化失败由调用方回退原写码路径。
        成功落库/MinIO 并返回与 generate_python 同构 artifacts 视图。
        """
        started = time.monotonic()
        payload = args if isinstance(args, dict) else {}
        try:
            source = self._resolve_docx_source(
                payload, user_id=user_id, run_id=run_id)
            if source is None:
                return {
                    "ok": False, "error_reason": "no_source_docx",
                    "message": "未找到可转换的 docx 文件",
                    "artifacts": [], "artifact_count": 0,
                }
            try:
                source_bytes = self._store().get_bytes(source.object_key)
            except Exception:  # noqa: BLE001
                logger.warning("read docx source failed key=%s",
                               source.object_key, exc_info=True)
                return {
                    "ok": False, "error_reason": "source_read_failed",
                    "message": "读取源 docx 文件失败",
                    "artifacts": [], "artifact_count": 0,
                }
            if not source_bytes:
                return {
                    "ok": False, "error_reason": "source_read_failed",
                    "message": "源 docx 文件为空",
                    "artifacts": [], "artifact_count": 0,
                }
            try:
                from .pdf_convert import (
                    PdfConversionError,
                    convert_docx_to_pdf_bytes,
                )

                pdf_bytes = convert_docx_to_pdf_bytes(source_bytes)
            except PdfConversionError as exc:
                logger.info("docx to pdf conversion failed source=%s reason=%s",
                            source.public_id, exc)
                return {
                    "ok": False, "error_reason": "convert_failed",
                    "message": "源 docx 转换 PDF 失败",
                    "artifacts": [], "artifact_count": 0,
                }
            existing_names = self._existing_session_filenames(
                user_id=user_id, run_id=run_id)
            filename = self._conversion_pdf_filename(
                source.filename, payload, existing_names)
            artifact = ArtifactData(
                filename=filename,
                extension=".pdf",
                content_type="application/pdf",
                size=len(pdf_bytes),
                sha256=hashlib.sha256(pdf_bytes).hexdigest(),
                data=pdf_bytes,
            )
            rows = self._persist(
                user_id=user_id, run_id=run_id, artifacts=[artifact])
            views = [self.artifact_view(row) for row in rows]
            return {
                "ok": True,
                "artifacts": views,
                "artifact_count": len(views),
                "message": f"已将 {source.filename} 转换为 PDF",
                "source_artifact_id": source.public_id,
                "source_filename": source.filename,
                "deterministic": True,
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
        except Exception:  # noqa: BLE001 —— 含保存失败，交由写码路径兜底
            logger.warning("convert docx to pdf failed run_id=%s", run_id,
                           exc_info=True)
            return {
                "ok": False, "error_reason": "convert_failed",
                "message": "转换为 PDF 失败",
                "artifacts": [], "artifact_count": 0,
            }

    def signed_url(self, artifact_id: str, user_id: int,
                   expires_s: int | None = None) -> dict[str, Any]:
        row = self.get_artifact(artifact_id, user_id)
        ttl = sign_ttl_s() if expires_s is None else max(30, min(int(expires_s), MAX_SIGN_TTL_S))
        try:
            url = self._store().presigned_get_url(row.object_key, ttl)
        except Exception as exc:  # noqa: BLE001
            logger.warning("presign artifact failed key=%s", row.object_key,
                           exc_info=True)
            raise ApiError("COMMON-0500", details={
                "resource": "agent_artifact", "reason": "presign_failed"}) from exc
        expires_at = utcnow() + timedelta(seconds=ttl)
        return {
            "artifact_id": row.public_id,
            "filename": row.filename,
            "url": str(url),
            "expires_in": ttl,
            "expires_at": expires_at.isoformat(),
        }

    @staticmethod
    def content_disposition(filename: str) -> str:
        """安全 Content-Disposition：ASCII 回退 + RFC 5987 UTF-8 文件名。"""
        safe = filename.replace("\\", "_").replace("/", "_").replace('"', "_")
        ascii_name = safe.encode("ascii", "replace").decode("ascii").replace("?", "_")
        return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(safe)}"
