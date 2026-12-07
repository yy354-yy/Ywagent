"""document.process / document.vector_purge（M2-KN-02；q.document 消费入口）。

- document.process：领取 job → 调管道 process_document（parse→chunk→embed→
  index→publish）；终态 SUCCEEDED（PUBLISHED 或 KN-1001 等待配置的 INDEXING）/ FAILED。
- document.vector_purge：VECTOR_PURGE outbox dispatcher（02 §9.4）——领取
  PENDING 行 → Milvus 按 version_id 删除 → CONFIRMED；失败留 PENDING 重试。
"""

from __future__ import annotations

import logging
import socket

from sqlalchemy import text

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(base=ContextTask, name="document.index_consistency")
def document_index_consistency() -> dict[str, int]:
    from backend.core.infrastructure.milvus import MilvusVectorStore
    from backend.core.modules.knowledge.service import KnowledgeService
    from backend.shared.persistence.base import current_session, transactional

    # 单活由 ContextTask 统一持有 `lock:beat:document.index_consistency`（M0-TK-08），
    # 本任务体不再自建锁，避免同一任务重复加锁导致自我跳过。
    totals = {"checked": 0, "mismatched": 0, "unavailable": 0}

    @transactional()
    def snapshot(after_id: int) -> list:
        return KnowledgeService.index_snapshot(current_session(), after_id)

    @transactional()
    def enqueue(version_id: int, revision: int, collection: str) -> bool:
        return KnowledgeService.queue_index_rebuild(current_session(), version_id, revision, collection)

    after_id = 0
    while rows := snapshot(after_id):
        for version_id, revision, collection, expected in rows:
            after_id = int(version_id)
            try:
                actual = MilvusVectorStore(collection).count_by_version(version_id)
            except Exception:
                logger.exception("Knowledge index check unavailable for version %s", version_id)
                totals["unavailable"] += 1
                continue
            totals["checked"] += 1
            if actual != expected:
                if enqueue(version_id, revision, collection):
                    totals["mismatched"] += 1
                    logger.warning("Knowledge index mismatch for version %s: database=%s milvus=%s",
                                   version_id, expected, actual)
    return totals


def _claim_specific(session, job_id: int, worker: str, task_type: str = "document.process",
                    lease_s: int = 600):
    """按 job_id 原子领取（同 TaskEngine.claim 口径：SKIP LOCKED + token+attempts）。"""
    from backend.core.engines.task.models import JobAttempt

    row = session.execute(
        text(
            """
            UPDATE job SET
                status = 'RUNNING',
                lease_owner = :worker,
                lease_until = now() + make_interval(secs => :lease_s),
                heartbeat_at = now(),
                started_at = coalesce(started_at, now()),
                execution_token = coalesce(execution_token, 0) + 1,
                attempts = attempts + 1,
                revision = revision + 1,
                updated_at = now(),
                updated_by = :worker
            WHERE job_id = :jid
              AND type = :ttype
              AND status IN ('PENDING', 'RETRYING')
              AND (lease_until IS NULL OR lease_until < now())
              AND (next_retry_at IS NULL OR next_retry_at <= now())
              AND attempts < max_attempts
            RETURNING job_id, execution_token, attempts, payload_json
            """
        ),
        {"worker": worker, "lease_s": lease_s, "jid": job_id, "ttype": task_type},
    ).first()
    if row is None:
        return None
    session.add(JobAttempt(job_id=job_id, attempt_no=row.attempts,
                           worker_id=worker, execution_token=row.execution_token))
    session.flush()
    return row


@celery_app.task(base=ContextTask, name="document.process")
def document_process(job_id: int) -> str:
    """q.document 消费：领取 job 并跑单版本入库管道；返回终态。"""
    from backend.core.engines.task.engine import TaskEngine
    from backend.core.modules.knowledge.pipeline import process_document
    from backend.shared.persistence.base import transactional

    worker = f"document.process@{socket.gethostname()}"
    engine = TaskEngine()

    @transactional()
    def _claim():
        from backend.shared.persistence.base import current_session

        return _claim_specific(current_session(), job_id, worker)

    claimed = _claim()
    if claimed is None:
        return "SKIPPED"
    doc_version_id = int((claimed.payload_json or {}).get("doc_version_id") or 0)
    try:
        final = process_document(doc_version_id, rebuild_collection=(claimed.payload_json or {}).get("rebuild_collection"))
    except Exception as exc:  # noqa: BLE001 — 管道异常 → job FAILED（retryable）
        logger.error("document.process failed job=%s: %s", job_id, exc)
        reason = f"{type(exc).__name__}: {exc}"[:500]

        @transactional()
        def _fail():
            from backend.shared.persistence.base import current_session

            TaskEngine(current_session()).fail(
                job_id, claimed.execution_token, reason, retryable=True)

        _fail()
        return "FAILED"
    if final == "FAILED":
        @transactional()
        def _fail2():
            from backend.shared.persistence.base import current_session

            TaskEngine(current_session()).fail(
                job_id, claimed.execution_token,
                "document pipeline FAILED（详见 document_version.error_summary）",
                retryable=True)

        _fail2()
        return "FAILED"
    # PUBLISHED 或 KN-1001 等待配置的 INDEXING → job SUCCEEDED（等待配置由重试接口续跑）
    @transactional()
    def _finish():
        engine.transition(job_id, "SUCCEEDED", params={
            "execution_token": claimed.execution_token,
            "result_json": {"doc_version_id": doc_version_id, "status": final},
        })

    _finish()
    return "SUCCEEDED"


@celery_app.task(base=ContextTask, name="document.vector_purge")
def document_vector_purge() -> int:
    """VECTOR_PURGE dispatcher：领取一批 PENDING outbox 行做 Milvus 删除 → CONFIRMED。"""
    from backend.core.modules.knowledge.pipeline import purge_vectors
    from backend.shared.common.timeutil import utcnow
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:
        from backend.shared.persistence.base import current_session

        s = current_session()
        rows = s.execute(
            text(
                "SELECT outbox_id, payload_json FROM outbox "
                "WHERE purpose = 'VECTOR_PURGE' AND status = 'PENDING' "
                "AND attempts < max_attempts "
                "ORDER BY outbox_id LIMIT 100 "
                "FOR UPDATE SKIP LOCKED"
            )
        ).mappings().all()
        done = 0
        for row in rows:
            payload = row["payload_json"] or {}
            collection = payload.get("collection")
            version_id = payload.get("version_id")
            if collection and version_id:
                purge_vectors(str(collection), int(version_id))
            s.execute(
                text("UPDATE outbox SET status = 'CONFIRMED', confirmed_at = :now, "
                     "sent_at = :now, attempts = attempts + 1, revision = revision + 1, "
                     "updated_at = :now, updated_by = 'vector_purge' "
                     "WHERE outbox_id = :i"),
                {"now": utcnow(), "i": row["outbox_id"]},
            )
            done += 1
        return done

    return _run()
