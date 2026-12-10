"""任务引擎 ORM 模型（映射 m0_0001/m0_0002 迁移表；06 §13.1/§13.2/§13.2a）。

仅映射，不定义 schema 演进；生产模型随任务域 API 工卡并入统一 Base。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class TaskBase(DeclarativeBase):
    pass


class Job(TaskBase):
    """job（06 §13.1）。"""

    __tablename__ = "job"

    job_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    biz_no: Mapped[str | None] = mapped_column(String(32))
    type: Mapped[str] = mapped_column(String(64))
    business_key: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    idempotency_key: Mapped[str | None] = mapped_column(String(320), unique=True)
    queue: Mapped[str | None] = mapped_column(String(32))
    payload_json: Mapped[dict | None] = mapped_column(JSON)
    result_json: Mapped[dict | None] = mapped_column(JSON)
    may_have_side_effect: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column()
    heartbeat_at: Mapped[datetime | None] = mapped_column()
    execution_token: Mapped[int | None] = mapped_column(BigInteger)
    next_retry_at: Mapped[datetime | None] = mapped_column()
    max_attempts: Mapped[int] = mapped_column(Integer, default=8)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    cancel_reason: Mapped[str | None] = mapped_column(String(256))
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    checkpoint_json: Mapped[dict | None] = mapped_column(JSON)
    error_summary: Mapped[str | None] = mapped_column(Text)
    side_effect_started_at: Mapped[datetime | None] = mapped_column()
    started_at: Mapped[datetime | None] = mapped_column()
    finished_at: Mapped[datetime | None] = mapped_column()
    submitted_by: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str | None] = mapped_column(String(64))
    reconciliation_result: Mapped[str | None] = mapped_column(String(16))
    reconciliation_basis: Mapped[str | None] = mapped_column(Text)
    reconciliation_ext_ref: Mapped[str | None] = mapped_column(String(128))
    reconciled_at: Mapped[datetime | None] = mapped_column()
    reconciled_by: Mapped[str | None] = mapped_column(String(64))
    reconcile_suggestion_json: Mapped[dict | None] = mapped_column(JSON)
    # M4-63：软删除（任务中心「删除」只标记，不物理删；可恢复、可追溯）
    deleted_at: Mapped[datetime | None] = mapped_column()
    deleted_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class JobAttempt(TaskBase):
    """job_attempt（06 §13.2）：每次领取一行。"""

    __tablename__ = "job_attempt"

    attempt_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("job.job_id"), index=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    worker_id: Mapped[str | None] = mapped_column(String(128))
    execution_token: Mapped[int | None] = mapped_column(BigInteger)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column()
    outcome: Mapped[str | None] = mapped_column(String(16))  # OK/RETRY/FAIL/CANCEL/LOST_LEASE
    error_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ReconciliationRecord(TaskBase):
    """reconciliation_record（M0-TK-06）：人工对账留痕；并发唯一约束裁决后到者 409。"""

    __tablename__ = "reconciliation_record"

    reconcile_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    target_type: Mapped[str] = mapped_column(String(16))   # JOB / OUTBOX
    target_id: Mapped[int] = mapped_column(BigInteger)
    conclusion: Mapped[str] = mapped_column(String(16))    # CONFIRMED/RETRY/ABANDONED
    basis: Mapped[str] = mapped_column(Text)
    external_ref: Mapped[str | None] = mapped_column(String(128))
    reconciled_by: Mapped[str] = mapped_column(String(64))
    expected_revision: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class Outbox(TaskBase):
    """outbox（06 §13.2a）：TaskEngine 通用外部投递表。"""

    __tablename__ = "outbox"

    outbox_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    purpose: Mapped[str] = mapped_column(String(16))  # TICKET/NOTIFY/VECTOR_PURGE
    operation_key: Mapped[str] = mapped_column(String(320), unique=True)
    destination: Mapped[str | None] = mapped_column(String(128))
    payload_json: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24), default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=8)
    next_attempt_at: Mapped[datetime | None] = mapped_column()
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column()
    sent_at: Mapped[datetime | None] = mapped_column()
    sent_timeout_at: Mapped[datetime | None] = mapped_column()
    last_error: Mapped[str | None] = mapped_column(Text)
    external_ref: Mapped[str | None] = mapped_column(String(128))
    confirmed_at: Mapped[datetime | None] = mapped_column()
    reconcile_suggestion_json: Mapped[dict | None] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
