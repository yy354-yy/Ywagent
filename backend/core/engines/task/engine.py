"""任务引擎（02 §9、04 §1 v1.4）：job 领取/租约/execution_token/guarded_write/状态机。

- submit：调用方事务内插 job（PENDING），提交后投递 Celery（P1-4 提交后投递）；
  投递失败留 PENDING，由 beat job.pending_rescan 补投。
- claim：原子领取（单条 UPDATE..WHERE..RETURNING），attempts+1、token+1、写 job_attempt。
- heartbeat：旧 worker 令牌/过期租约一律拒绝（TASK-1001/TASK-1002）。
- guarded_write：同事务 SELECT FOR UPDATE 校验 token+租约+revision 后执行 fn（02 §9.3）。
- 状态迁移：数据驱动迁移表 TASK_TRANSITIONS（边 → (守卫, 动作)），非法迁移 TASK-1409。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy import text, update

from backend.core.engines.task.models import Job, JobAttempt, ReconciliationRecord
from backend.shared.common.errors import ApiError
from backend.shared.common.logging import request_id_var
from backend.shared.common.timeutil import utcnow

# 状态常量（04 §1）
PENDING = "PENDING"
RUNNING = "RUNNING"
RETRYING = "RETRYING"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
CANCELED = "CANCELED"
UNKNOWN = "UNKNOWN"

TERMINAL_STATES = {SUCCEEDED, FAILED, CANCELED}
ACTIVE_STATES = {PENDING, RUNNING, RETRYING, UNKNOWN}

DEFAULT_LEASE_S = 120
DEFAULT_BACKOFF_BASE_S = 30
BACKOFF_CAP_S = 1800


class TaskStateError(ApiError):
    """非法状态迁移（TASK-1409）或守卫不满足（TASK-1410）。"""

    def __init__(self, code: str, message: str | None = None, details: dict | None = None) -> None:
        super().__init__(code, message=message, details=details or {})


# ---------------------------------------------------------------------------
# 数据驱动迁移表（04 §1 v1.4）：edge -> (守卫谓词名, 说明)
# 守卫谓词接收 (job_row: dict, params: dict)，返回 True/False；
# False → TASK-1410（守卫不满足）。执行时 CAS UPDATE 影响 0 行 → TASK-1410（他人已迁移）。
# ---------------------------------------------------------------------------

def _g_running_succeed(job: dict, params: dict) -> bool:
    return job["status"] == RUNNING and job.get("execution_token") == params.get("execution_token") \
        and _lease_valid(job)


def _g_running_retry(job: dict, params: dict) -> bool:
    return job["status"] == RUNNING and job.get("execution_token") == params.get("execution_token") \
        and _lease_valid(job) and job["attempts"] < job["max_attempts"]


def _g_running_failed(job: dict, params: dict) -> bool:
    # 不可重试失败，或失租后预算耗尽（lease_recover）
    if params.get("retryable") is False:
        return True
    if job["attempts"] >= job["max_attempts"]:
        return True
    return job["status"] == RUNNING and _lease_valid(job) and job.get("execution_token") == params.get("execution_token")


def _g_lease_expired_no_side_effect(job: dict, params: dict) -> bool:
    return (
        job["status"] == RUNNING
        and job["lease_until"] is not None
        and job["lease_until"] < utcnow()
        and job.get("side_effect_started_at") is None
        and job["attempts"] < job["max_attempts"]
    )


def _g_lease_expired_with_side_effect(job: dict, params: dict) -> bool:
    return (
        job["status"] == RUNNING
        and job["lease_until"] is not None
        and job["lease_until"] < utcnow()
        and job.get("side_effect_started_at") is not None
    )


def _g_lease_expired_budget_exhausted(job: dict, params: dict) -> bool:
    return (
        job["status"] == RUNNING
        and job["lease_until"] is not None
        and job["lease_until"] < utcnow()
        and job.get("side_effect_started_at") is None
        and job["attempts"] >= job["max_attempts"]
    )


def _g_cooperative_cancel(job: dict, params: dict) -> bool:
    return job.get("cancel_requested") is True and job.get("side_effect_started_at") is None


def _g_reconciled(job: dict, params: dict) -> bool:
    # UNKNOWN 终结必须人工对账：basis 非空 + expected_revision 匹配
    return bool(params.get("basis")) and job.get("revision") == params.get("expected_revision")


def _lease_valid(job: dict) -> bool:
    return job.get("lease_until") is None or job["lease_until"] >= utcnow()


def _g_always(job: dict, params: dict) -> bool:
    return True


TASK_TRANSITIONS: dict[tuple[str, str], tuple[Callable[[dict, dict], bool], str]] = {
    (PENDING, RUNNING): (_g_always, "worker 领取（claim 内 CAS 领取语义）"),
    (RETRYING, RUNNING): (_g_always, "worker 领取（next_retry_at 到期由 claim WHERE 过滤）"),
    (RUNNING, SUCCEEDED): (_g_running_succeed, "guarded_write 成功"),
    (RUNNING, RETRYING): (_g_running_retry, "可重试失败且有预算"),
    (RUNNING, FAILED): (_g_running_failed, "不可重试失败或预算耗尽"),
    (RUNNING, PENDING): (_g_lease_expired_no_side_effect, "失租且未开始外部写且有预算"),
    (RUNNING, UNKNOWN): (_g_lease_expired_with_side_effect, "失租且已开始外部写"),
    (RUNNING, CANCELED): (_g_cooperative_cancel, "协作式取消（检查点退出）"),
    (PENDING, CANCELED): (_g_always, "取消"),
    (RETRYING, CANCELED): (_g_always, "取消"),
    (UNKNOWN, SUCCEEDED): (_g_reconciled, "人工对账 CONFIRMED"),
    (UNKNOWN, FAILED): (_g_reconciled, "人工对账 ABANDONED"),
}


@dataclass
class ClaimedJob:
    """领取结果。"""

    job_id: int
    public_id: str
    type: str
    payload_json: dict | None
    checkpoint_json: dict | None
    execution_token: int
    attempts: int
    lease_until: Any = None
    cancel_requested: bool = False
    extra: dict = field(default_factory=dict)


def _row_to_dict(row: Any) -> dict:
    return {k: v for k, v in row._mapping.items()}  # noqa: SLF001


def _backoff_s(attempts: int) -> int:
    return min(DEFAULT_BACKOFF_BASE_S * (2 ** max(attempts - 1, 0)), BACKOFF_CAP_S)


def _wake_celery(task_type: str, job_id: int, queue: str | None) -> None:
    """提交后投递（best-effort）：失败留 PENDING 由 pending_rescan 补投。"""
    try:
        from backend.core.workers.celery_app import celery_app

        send_kwargs = {"args": [job_id]}
        if queue:
            send_kwargs["queue"] = queue
        celery_app.send_task(task_type, **send_kwargs)
    except Exception:  # noqa: BLE001 — 队列不可用不回滚业务事务（02 §9.1）
        pass


class TaskEngine:
    """任务引擎（02 §9）。"""

    def __init__(self, session: Any = None) -> None:
        self._session = session

    @property
    def session(self) -> Any:
        """惰性会话：优先显式注入，否则取事务栈顶（无事务时由 sessionmaker 新开）。"""
        if self._session is not None:
            return self._session
        from backend.shared.persistence import current_session

        return current_session()

    # ---- 提交 ------------------------------------------------------------

    def submit(
        self,
        task_type: str,
        business_key: str,
        payload: dict | None,
        idempotency_key: str,
        *,
        queue: str | None = None,
        may_have_side_effect: bool = False,
        max_attempts: int = 8,
        delay_s: int = 0,
        session: Any = None,
        requeue: bool = False,
    ) -> int:
        """事务内插 job（PENDING），事务提交后投递（P1-4）。

        - 传入 session → 加入调用方事务，提交后投递由调用方驱动（fire_post_commit）；
        - 不传 → 本方法内自开事务并提交后立即投递。
        - 非终态同 idempotency_key 重提返回原 job_id（激活键 UX 兜底，06 §13.1）；
          若 requeue=True，则把该 job 重置为 PENDING（清 next_retry_at/租约）并重新投递，
          用于用户点「重试」时 job 仍停在 RETRYING、又无 beat 补投的场景。
        """

        existing = self.session.execute(
            text(
                "SELECT job_id, status FROM job WHERE idempotency_key = :k "
                "ORDER BY job_id DESC LIMIT 1"
            ),
            {"k": idempotency_key},
        ).first()
        if existing is not None and existing.status not in TERMINAL_STATES:
            if requeue and existing.status in (PENDING, RETRYING):
                target = session if session is not None else self.session
                target.execute(
                    text(
                        "UPDATE job SET status = 'PENDING', next_retry_at = NULL, "
                        "lease_owner = NULL, lease_until = NULL, heartbeat_at = NULL, "
                        "updated_at = now(), updated_by = 'system' "
                        "WHERE job_id = :j AND status IN ('PENDING', 'RETRYING')"
                    ),
                    {"j": existing.job_id},
                )
                if session is not None:
                    hooks = session.info.setdefault("after_commit", [])
                    hooks.append(
                        lambda jid=existing.job_id: _wake_celery(task_type, jid, queue))
                else:
                    target.commit()
                    _wake_celery(task_type, existing.job_id, queue)
            return existing.job_id  # 非终态重复提交返回原 job

        from backend.shared.common.ids import new_public_id

        job = Job(
            public_id=new_public_id(),
            type=task_type,
            business_key=business_key,
            status=PENDING,
            idempotency_key=idempotency_key,
            queue=queue,
            payload_json=payload,
            may_have_side_effect=may_have_side_effect,
            max_attempts=max_attempts,
            next_retry_at=utcnow() if delay_s else None,
            request_id=request_id_var.get(),
            created_by="system",
            updated_by="system",
        )
        target = session if session is not None else self.session
        target.add(job)
        target.flush()

        if session is not None:
            # 加入调用方事务：登记 after-commit 投递钩子（session.info，02 §9.1）
            hooks = session.info.setdefault("after_commit", [])
            hooks.append(lambda jid=job.job_id: _wake_celery(task_type, jid, queue))
            return job.job_id

        # 自管事务：提交后立即投递
        target.commit()
        _wake_celery(task_type, job.job_id, queue)
        return job.job_id

    @staticmethod
    def fire_post_commit(session: Any) -> None:
        """事务提交后调用：发送本轮登记的全部投递钩子（bootstrap/测试装配点）。"""
        for hook in session.info.pop("after_commit", []):
            hook()

    # ---- 领取 ------------------------------------------------------------

    def claim(self, queue: str, worker_id: str, lease_s: int = DEFAULT_LEASE_S) -> ClaimedJob | None:
        """原子领取（02 §9.3 单条 UPDATE RETURNING；SKIP LOCKED 防两 worker 同行）。

        WHERE：status IN (PENDING, RETRYING) AND (lease_until IS NULL OR lease_until < now)
               AND (next_retry_at IS NULL OR next_retry_at <= now) AND attempts < max_attempts
        """
        claim_sql = text(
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
            WHERE job_id = (
                SELECT job_id FROM job
                WHERE queue = :queue
                  AND status IN ('PENDING', 'RETRYING')
                  AND (lease_until IS NULL OR lease_until < now())
                  AND (next_retry_at IS NULL OR next_retry_at <= now())
                  AND attempts < max_attempts
                ORDER BY job_id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING job_id, public_id, type, payload_json, checkpoint_json,
                      execution_token, attempts, lease_until, cancel_requested
            """
        )
        row = self.session.execute(
            claim_sql, {"worker": worker_id, "lease_s": lease_s, "queue": queue}
        ).first()
        if row is None:
            return None
        d = _row_to_dict(row)
        # 写 job_attempt（04 §1 PENDING→RUNNING 动作）
        self.session.add(
            JobAttempt(
                job_id=d["job_id"],
                attempt_no=d["attempts"],
                worker_id=worker_id,
                execution_token=d["execution_token"],
            )
        )
        self.session.flush()
        return ClaimedJob(
            job_id=d["job_id"],
            public_id=d["public_id"],
            type=d["type"],
            payload_json=d["payload_json"],
            checkpoint_json=d["checkpoint_json"],
            execution_token=d["execution_token"],
            attempts=d["attempts"],
            lease_until=d["lease_until"],
            cancel_requested=bool(d["cancel_requested"]),
        )

    # ---- 心跳 ------------------------------------------------------------

    def heartbeat(self, job_id: int, token: int, worker_id: str | None = None,
                  lease_s: int = DEFAULT_LEASE_S) -> bool:
        """续租：RUNNING + token 匹配 + 未过租约才续期（02 §9.3 规则 3）。"""
        stmt = text(
            """
            UPDATE job SET
                lease_until = now() + make_interval(secs => :lease_s),
                heartbeat_at = now(),
                revision = revision + 1,
                updated_at = now()
            WHERE job_id = :jid AND status = 'RUNNING'
              AND execution_token = :token
              AND lease_until > now()
            """
        )
        result = self.session.execute(
            stmt, {"jid": job_id, "token": token, "lease_s": lease_s}
        )
        self.session.commit()
        return result.rowcount > 0

    # ---- guarded_write（02 §9.3 规则 2）-----------------------------------

    def guarded_write(self, session: Any, job_id: int, token: int,
                      fn: Callable[[Any], Any]) -> Any:
        """同事务校验 token + 租约 + revision 后执行 fn，成功则推进 job 状态。

        - SELECT FOR UPDATE 锁 job 行；
        - 令牌不匹配 → TASK-1001（任务已易主，旧 worker 禁止再写）；
        - 租约过期 → TASK-1002；
        - fn(session) 成功 → RUNNING→SUCCEEDED（CAS revision），提交；
        - fn 抛可重试异常由调用方转 fail(retryable=True)。
        """
        job = self.session.execute(
            text("SELECT * FROM job WHERE job_id = :jid FOR UPDATE"), {"jid": job_id}
        ).mappings().first()
        if job is None:
            self.session.rollback()
            raise TaskStateError("COMMON-0404", details={"job_id": job_id})
        row = dict(job)
        if row["status"] != RUNNING or row.get("execution_token") != token:
            self.session.rollback()  # 释放 FOR UPDATE 锁（旧 worker 禁止再写）
            raise TaskStateError("TASK-1001", details={"job_id": job_id, "status": row["status"]})
        if row["lease_until"] is None or row["lease_until"] < utcnow():
            self.session.rollback()
            raise TaskStateError("TASK-1002", details={"job_id": job_id})

        try:
            result = fn(session)
        except Exception:
            self.session.rollback()
            raise
        # 完成迁移：RUNNING→SUCCEEDED，终态置 idempotency_key=NULL（激活键语义，06 §13.1）
        self.transition(job_id, SUCCEEDED, params={"execution_token": token})
        session.commit()
        return result

    # ---- 数据驱动状态迁移 --------------------------------------------------

    def _load_job(self, job_id: int) -> dict:
        row = self.session.execute(
            text("SELECT * FROM job WHERE job_id = :jid"), {"jid": job_id}
        ).mappings().first()
        if row is None:
            raise TaskStateError("COMMON-0404", details={"job_id": job_id})
        return dict(row)

    def transition(self, job_id: int, to_status: str, *, params: dict | None = None,
                   set_values: dict | None = None) -> bool:
        """按迁移表执行一次迁移：查边 → 守卫 → CAS UPDATE。

        - 边不存在 → TASK-1409（非法迁移）；
        - 守卫 False → TASK-1410；
        - CAS 影响 0 行（并发他人已迁移）→ TASK-1410。
        """
        params = params or {}
        job = self._load_job(job_id)
        edge = (job["status"], to_status)
        entry = TASK_TRANSITIONS.get(edge)
        if entry is None:
            self.session.rollback()
            raise TaskStateError(
                "TASK-1409",
                details={"from": job["status"], "to": to_status, "job_id": job_id},
            )
        guard, _desc = entry
        if not guard(job, params):
            self.session.rollback()
            raise TaskStateError(
                "TASK-1410",
                details={"from": job["status"], "to": to_status, "job_id": job_id},
            )

        values: dict[str, Any] = {
            "status": to_status,
            "revision": job["revision"] + 1,
            "updated_at": utcnow(),
        }
        if to_status in TERMINAL_STATES:
            values["idempotency_key"] = None  # 激活键置 NULL（06 §13.1）
            values["finished_at"] = utcnow()
            values["lease_owner"] = None
            values["lease_until"] = None
        if to_status == UNKNOWN:
            values["lease_owner"] = None
            values["lease_until"] = None
        if to_status == PENDING:
            values["lease_owner"] = None
            values["lease_until"] = None
        if to_status == FAILED:
            values["error_summary"] = params.get("error_summary") or job.get("error_summary")
        if to_status in (RETRYING, FAILED):
            self._close_attempt(job_id, job["attempts"], "RETRY" if to_status == RETRYING else "FAIL",
                                params.get("error_summary"))
        if to_status == SUCCEEDED:
            values["result_json"] = params.get("result_json")
            self._close_attempt(job_id, job["attempts"], "OK", None)
        if to_status in (SUCCEEDED, FAILED):
            values["reconciliation_result"] = params.get("reconciliation_result")
            values["reconciliation_basis"] = params.get("basis")
            values["reconciliation_ext_ref"] = params.get("external_ref")
            values["reconciled_at"] = utcnow() if params.get("basis") else None
            values["reconciled_by"] = params.get("operator")
        values.update(set_values or {})

        result = self.session.execute(
            update(Job)
            .where(Job.job_id == job_id, Job.status == job["status"], Job.revision == job["revision"])
            .values(**values)
        )
        if result.rowcount == 0:
            self.session.rollback()
            raise TaskStateError(
                "TASK-1410", details={"from": job["status"], "to": to_status, "job_id": job_id,
                                      "reason": "revision_conflict"},
            )
        return True

    def _close_attempt(self, job_id: int, attempt_no: int, outcome: str,
                       error_summary: str | None) -> None:
        self.session.execute(
            text(
                "UPDATE job_attempt SET finished_at = now(), outcome = :o, error_summary = :e "
                "WHERE job_id = :jid AND attempt_no = :n AND finished_at IS NULL"
            ),
            {"jid": job_id, "n": attempt_no, "o": outcome, "e": error_summary},
        )

    # ---- worker 常用动作 ---------------------------------------------------

    def fail(self, job_id: int, token: int, error_summary: str, retryable: bool) -> str:
        """worker 失败出口：可重试且有预算 → RETRYING（退避）；否则 FAILED。"""
        job = self._load_job(job_id)
        if retryable and job["attempts"] < job["max_attempts"]:
            self.transition(
                job_id, RETRYING,
                params={"execution_token": token, "error_summary": error_summary},
            )
            self.session.execute(
                text("UPDATE job SET next_retry_at = now() + make_interval(secs => :s) WHERE job_id = :jid"),
                {"s": _backoff_s(job["attempts"]), "jid": job_id},
            )
            return RETRYING
        self.transition(
            job_id, FAILED,
            params={"execution_token": token, "retryable": retryable,
                    "error_summary": error_summary},
        )
        return FAILED

    def request_cancel(self, job_id: int, reason: str, operator: str) -> str:
        """取消：PENDING/RETRYING 直接 CANCELED；RUNNING 置 cancel_requested 协作退出。"""
        job = self._load_job(job_id)
        if job["status"] in (PENDING, RETRYING):
            self.transition(job_id, CANCELED,
                            set_values={"cancel_reason": reason, "updated_by": operator})
            return CANCELED
        if job["status"] == RUNNING:
            if job.get("side_effect_started_at") is not None:
                raise TaskStateError("JOB-1410", details={"job_id": job_id})
            self.session.execute(
                text("UPDATE job SET cancel_requested = true, cancel_reason = :r, "
                     "revision = revision + 1, updated_at = now(), updated_by = :op "
                     "WHERE job_id = :jid"),
                {"r": reason, "op": operator, "jid": job_id},
            )
            return RUNNING
        raise TaskStateError("JOB-1411", details={"job_id": job_id, "status": job["status"]})

    def reconcile_unknown(self, job_id: int, expected_revision: int, outcome: str, basis: str,
                          external_ref: str | None = None, operator: str = "operator") -> str:
        """UNKNOWN 人工对账（04 §1 最后一行，P0-14 CAS）。"""
        final = SUCCEEDED if outcome == "CONFIRMED" else FAILED
        self.transition(
            job_id, final,
            params={"basis": basis, "expected_revision": expected_revision,
                    "external_ref": external_ref, "operator": operator,
                    "reconciliation_result": outcome},
        )
        return final

    # ---- 任务中心（M0-TK-06：list/get/retry） -------------------------------

    def get_job(self, job_id: int) -> dict:
        """任务详情（含 revision，仅供对账 CAS 传参；07 §2.8）。"""
        return self._load_job(job_id)

    def list_jobs(
        self, *, status: str | None = None, job_type: str | None = None,
        queue: str | None = None, page: int = 1, page_size: int = 20,
    ) -> dict:
        """分页列表（filter status/type/queue；job_id 倒序）。"""
        conds = ["1 = 1"]
        args: dict[str, Any] = {}
        if status:
            conds.append("status = :status")
            args["status"] = status
        if job_type:
            conds.append("type = :job_type")
            args["job_type"] = job_type
        if queue:
            conds.append("queue = :queue")
            args["queue"] = queue
        where = " AND ".join(conds)
        total = self.session.execute(
            text(f"SELECT count(*) FROM job WHERE {where}"), args
        ).scalar()
        rows = self.session.execute(
            text(
                f"SELECT * FROM job WHERE {where} "
                "ORDER BY job_id DESC LIMIT :limit OFFSET :offset"
            ),
            {**args, "limit": page_size, "offset": (page - 1) * page_size},
        ).mappings().all()
        return {
            "items": [dict(r) for r in rows],
            "total": int(total or 0),
            "page": page,
            "page_size": page_size,
        }

    def retry_job(self, job_id: int, operator: str = "operator") -> int:
        """终态 FAILED 才可重试：新建 job（同业务键语义），返回新 job_id。

        非终态/非 FAILED → JOB-1411；UNKNOWN → JOB-1409（须先对账，07 §2.8）。
        """
        job = self._load_job(job_id)
        if job["status"] == UNKNOWN:
            raise TaskStateError("JOB-1409", details={"job_id": job_id})
        if job["status"] != FAILED:
            raise TaskStateError("JOB-1411", details={"job_id": job_id, "status": job["status"]})
        from backend.shared.common.ids import new_public_id

        new_key = f"retry-{new_public_id()}"
        return self.submit(
            job["type"],
            job["business_key"],
            job["payload_json"],
            new_key,
            queue=job["queue"],
            may_have_side_effect=bool(job["may_have_side_effect"]),
            max_attempts=job["max_attempts"],
        )

    # ---- 人工对账留痕（M0-TK-06） -------------------------------------------

    def record_reconciliation(
        self, target_type: str, target_id: int, conclusion: str, basis: str,
        external_ref: str | None, reconciled_by: str, expected_revision: int,
    ) -> int:
        """写 reconciliation_record：并发唯一约束裁决，冲突 → COMMON-1409（重新加载）。

        与后续状态迁移同事务：迁移失败一并回滚留痕。
        """
        from sqlalchemy.exc import IntegrityError

        row = ReconciliationRecord(
            target_type=target_type,
            target_id=target_id,
            conclusion=conclusion,
            basis=basis,
            external_ref=external_ref,
            reconciled_by=reconciled_by,
            expected_revision=expected_revision,
        )
        row.created_by = reconciled_by
        row.updated_by = reconciled_by
        self.session.add(row)
        try:
            self.session.flush()
        except IntegrityError as exc:
            self.session.rollback()
            raise ApiError(
                "COMMON-1409",
                message="对账已被其他值班员处理，请刷新后重试",
                details={
                    "resource": target_type,
                    "id": str(target_id),
                    "expected_revision": expected_revision,
                    "reason": "reconciliation_record_conflict",
                },
            ) from exc
        return row.reconcile_id

    def reconcile_job(
        self, job_id: int, expected_revision: int, conclusion: str, basis: str,
        external_ref: str | None = None, operator: str = "operator",
    ) -> str:
        """job 人工对账：留痕 + 驱动 UNKNOWN→SUCCEEDED/FAILED（同事务）。"""
        if conclusion == "RETRY":
            raise TaskStateError("JOB-1411", details={"job_id": job_id,
                                                      "reason": "job_reconcile_no_retry"})
        if conclusion not in ("CONFIRMED", "ABANDONED"):
            raise TaskStateError("JOB-1411", details={"job_id": job_id,
                                                      "conclusion": conclusion})
        self.record_reconciliation(
            "JOB", job_id, conclusion, basis, external_ref, operator, expected_revision
        )
        return self.reconcile_unknown(
            job_id, expected_revision, conclusion, basis, external_ref, operator
        )

    def reconcile_outbox(
        self, outbox_id: int, expected_revision: int, conclusion: str, basis: str,
        external_ref: str | None = None, operator: str = "operator",
    ) -> str:
        """outbox 人工对账：留痕 + outbox.reconcile（CONFIRMED/RETRY/ABANDONED）。"""
        from backend.core.engines.task.outbox import OutboxEngine

        self.record_reconciliation(
            "OUTBOX", outbox_id, conclusion, basis, external_ref, operator, expected_revision
        )
        return OutboxEngine(self.session).reconcile(
            outbox_id, expected_revision, conclusion, basis, external_ref, operator
        )


# 组合根兼容别名（原骨架占位类；真实实现已落地，接口向后兼容）
TaskEngineStub = TaskEngine
