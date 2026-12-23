"""document.process / document.vector_purge（M2-KN-02；q.document 消费入口）。

- document.process：领取 job → 调管道 process_document（parse→chunk→embed→
  index→publish）；终态 SUCCEEDED（PUBLISHED 或 KN-1001 等待配置的 INDEXING）/ FAILED。
  执行期两件取消/租约保障：
  ① 领取时若 cancel_requested 已置位 → 直接 CANCELED（不再白跑一遍管道）；
  ② 管道跑动期间由 `_LeaseKeeper` 线程周期续租（默认 600s 租约、200s 心跳），
     避免 LLM 清洗/大批量 embedding 超过租约后被失租回收、出现"同一版本被两个
     worker 同时索引"；收尾前再检查一次 cancel_requested，命中则落 CANCELED。
- document.vector_purge：VECTOR_PURGE outbox dispatcher（02 §9.4）——领取
  PENDING 行 → Milvus 按 version_id 删除 → CONFIRMED；失败留 PENDING 重试。
"""

from __future__ import annotations

import logging
import socket
import threading

from sqlalchemy import text

from backend.core.workers.base import ContextTask
from backend.core.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

# 文档管道领取租约（长：含 LLM 清洗/embedding/Milvus 写）
LEASE_S = 600
_MIN_HEARTBEAT_S = 15


def _document_failure_retryable(doc_version_id: int) -> bool:
    """确定性内容解析失败（KB-1001 坏 PDF 等）不可自动重试。"""
    try:
        from backend.core.modules.knowledge.pipeline import (
            document_failure_non_retryable,
        )

        return not document_failure_non_retryable(doc_version_id)
    except Exception:  # noqa: BLE001 — 判定异常按可重试处理，避免误伤瞬时异常
        return True


class _LeaseKeeper:
    """执行期续租线程：周期刷新 job.lease_until / heartbeat_at。

    续租判断口径与 TaskEngine.heartbeat 一致（RUNNING + execution_token 匹配 +
    租约未过）；线程内自开短事务，不干扰业务事务。
    """

    def __init__(self, job_id: int, token: int, lease_s: int = LEASE_S) -> None:
        self.job_id = job_id
        self.token = token
        self.lease_s = lease_s
        self.interval_s = max(_MIN_HEARTBEAT_S, lease_s // 3)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name=f"lease-keeper-{job_id}", daemon=True)

    def start(self) -> _LeaseKeeper:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def beat(self) -> bool:
        from backend.core.engines.task.engine import TaskEngine
        from backend.shared.persistence.base import transactional

        @transactional()
        def _beat() -> bool:
            from backend.shared.persistence.base import current_session

            return TaskEngine(current_session()).heartbeat(
                self.job_id, self.token, lease_s=self.lease_s, commit=False)

        return _beat()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.beat()
            except Exception:  # noqa: BLE001
                logger.debug("document.process heartbeat failed job=%s",
                             self.job_id, exc_info=True)


def _cancel_requested(job_id: int) -> bool:
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> bool:
        from backend.shared.persistence.base import current_session

        return bool(current_session().execute(
            text("SELECT cancel_requested FROM job WHERE job_id = :j"),
            {"j": job_id}).scalar())

    return _run()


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
                    lease_s: int = LEASE_S):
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
            RETURNING job_id, execution_token, attempts, payload_json, cancel_requested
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
    from backend.core.engines.task.engine import CANCELED, TaskEngine
    from backend.core.modules.knowledge.pipeline import process_document
    from backend.shared.persistence.base import transactional

    worker = f"document.process@{socket.gethostname()}"
    engine = TaskEngine()

    @transactional()
    def _claim():
        from backend.shared.persistence.base import current_session

        return _claim_specific(current_session(), job_id, worker)

    @transactional()
    def _transition(to_status: str, **kwargs) -> bool:
        from backend.shared.persistence.base import current_session

        return TaskEngine(current_session()).transition(job_id, to_status, **kwargs)

    claimed = _claim()
    if claimed is None:
        return "SKIPPED"
    payload = claimed.payload_json or {}
    doc_version_id = int((payload or {}).get("doc_version_id") or 0)

    def _payload_int(key: str) -> int | None:
        value = (payload or {}).get(key)
        if value is None or isinstance(value, bool):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    run_id = _payload_int("run_id")
    pipeline_id = _payload_int("pipeline_id")
    replan = bool((payload or {}).get("replan"))

    def _mark_run_canceled(reason: str) -> None:
        if run_id is None:
            return
        try:
            from backend.core.modules.knowledge.pipeline import mark_pipeline_run_canceled

            mark_pipeline_run_canceled(run_id, doc_version_id, reason)
        except Exception as exc:  # noqa: BLE001 — 运行留痕失败不改变任务取消结果
            logger.warning("document.process mark run canceled failed run=%s: %s",
                           run_id, exc)

    if claimed.cancel_requested:
        # 领取即认取消（点在"待执行/重试中"的取消已直接 CANCELED；这里覆盖
        # lease_recover 回收回来的 cancel_requested 残留，避免白跑一遍管道）
        try:
            _transition(CANCELED)
        except Exception:  # noqa: BLE001 — 已被他人收敛（revision 冲突）视为完成
            logger.info("document.process job=%s already canceled elsewhere", job_id)
        _mark_run_canceled("任务领取前已取消")
        return "CANCELED"
    from time import perf_counter

    started = perf_counter()
    logger.info("document.process start job=%s doc_version=%s mode=%s attempt=%s run=%s",
                job_id, doc_version_id, payload.get("mode") or "full",
                claimed.attempts, run_id)
    keeper = _LeaseKeeper(job_id, int(claimed.execution_token)).start()
    if run_id is not None:
        # P0-3：TaskEngine 自动重试（RETRYING）复用同 job/run；上次瞬时失败可能已把
        # run 置 FAILED，进入本次尝试前先恢复 RUNNING，后续阶段/决策/发布回写才生效。
        try:
            from backend.core.modules.knowledge.pipeline import resume_pipeline_run

            resume_pipeline_run(run_id, doc_version_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("document.process resume run failed run=%s: %s", run_id, exc)
    try:
        if payload.get("mode") == "vectors":
            from backend.core.modules.knowledge.pipeline import reindex_vectors

            final = reindex_vectors(
                doc_version_id,
                rebuild_collection=payload.get("rebuild_collection"),
                run_id=run_id)
        else:
            final = process_document(
                doc_version_id,
                rebuild_collection=payload.get("rebuild_collection"),
                run_id=run_id, pipeline_id=pipeline_id, replan=replan)
    except Exception as exc:  # noqa: BLE001 — 管道异常 → job FAILED/RETRYING（retryable）
        logger.error("document.process failed job=%s: %s", job_id, exc)
        reason = f"{type(exc).__name__}: {exc}"[:500]
        retryable = _document_failure_retryable(doc_version_id)

        @transactional()
        def _fail():
            from backend.shared.persistence.base import current_session

            return TaskEngine(current_session()).fail(
                job_id, claimed.execution_token, reason, retryable=retryable)

        job_status = _fail()
        # 旧 worker 失租/取消后 fail 返回 False（或 job 已被他人收敛）时，
        # 不得覆盖新 worker 已恢复 RUNNING 的 run；仅在本次失败确实落入
        # RETRYING/FAILED 时收敛 run。
        if run_id is not None and job_status in ("RETRYING", "FAILED"):
            try:
                from backend.core.modules.knowledge.pipeline import (
                    mark_pipeline_run_failed,
                )

                # 退避期间 run 不恢复 RUNNING（等 claim 成功后 resume）；
                # 若异常逃逸导致 run 仍 RUNNING，则先收敛 FAILED。
                mark_pipeline_run_failed(
                    run_id, doc_version_id, "KB-1001",
                    f"worker exception: {type(exc).__name__}: {exc}"[:500])
            except Exception as mark_exc:  # noqa: BLE001
                logger.warning("document.process mark run failed error run=%s: %s",
                               run_id, mark_exc)
        return "FAILED" if job_status in ("RETRYING", "FAILED") else "SKIPPED"
    finally:
        keeper.stop()
    if final == "FAILED":
        retryable = _document_failure_retryable(doc_version_id)

        @transactional()
        def _fail2():
            from backend.shared.persistence.base import current_session

            return TaskEngine(current_session()).fail(
                job_id, claimed.execution_token,
                "document pipeline FAILED（详见 document_version.error_summary）",
                retryable=retryable)

        job_status = _fail2()
        if run_id is not None and job_status in ("RETRYING", "FAILED"):
            try:
                from backend.core.modules.knowledge.pipeline import (
                    mark_pipeline_run_failed,
                )

                # 退避期间保持 run FAILED，不提前恢复 RUNNING；仅 job 终态失败同样保持 FAILED。
                mark_pipeline_run_failed(
                    run_id, doc_version_id, "KB-1001", "document pipeline FAILED")
            except Exception as exc:  # noqa: BLE001
                logger.warning("document.process mark run failed error run=%s: %s",
                               run_id, exc)
        if job_status not in ("RETRYING", "FAILED"):
            return "SKIPPED"
        logger.info("document.process end job=%s final=FAILED elapsed=%.1fs",
                    job_id, perf_counter() - started)
        return "FAILED"
    # 收尾检查点：管道期间用户点了取消 → 落 CANCELED（文档状态由管道自身决定）
    if _cancel_requested(job_id):
        try:
            _transition(CANCELED)
            _mark_run_canceled("任务执行收尾时检测到取消")
            logger.info("document.process end job=%s final=CANCELED(gil) elapsed=%.1fs",
                        job_id, perf_counter() - started)
            return "CANCELED"
        except Exception:  # noqa: BLE001 — 已被他人收敛
            logger.info("document.process job=%s canceled at finish checkpoint", job_id)
    # PUBLISHED 或 KN-1001 等待配置的 INDEXING → job SUCCEEDED（等待配置由重试接口续跑）
    @transactional()
    def _finish():
        engine.transition(job_id, "SUCCEEDED", params={
            "execution_token": claimed.execution_token,
            "result_json": {"doc_version_id": doc_version_id, "status": final},
        })

    _finish()
    logger.info("document.process end job=%s final=SUCCEEDED(%s) elapsed=%.1fs",
                job_id, final, perf_counter() - started)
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
