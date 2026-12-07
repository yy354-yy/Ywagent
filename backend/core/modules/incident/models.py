"""事件域 ORM 模型（映射 m1_0002_incident；06 §5.1/§5.2/§5.6）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class IncidentBase(DeclarativeBase):
    pass


class Incident(IncidentBase):
    """incident（06 §5.1，A 档；cluster_fingerprint 可空激活键，06 §1.1 R1 / 04 §4）。"""

    __tablename__ = "incident"

    incident_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    biz_no: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    # ACTIVE/RECOVERING/RECOVERED/CLOSED/MERGED
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    evidence_revision: Mapped[int] = mapped_column(BigInteger, default=1)
    review_status: Mapped[str] = mapped_column(String(16), default="PENDING")
    business: Mapped[str | None] = mapped_column(String(64))
    environment: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(256))
    cluster_fingerprint: Mapped[str | None] = mapped_column(String(64), unique=True)
    recovery_deadline_at: Mapped[datetime | None] = mapped_column()
    first_alert_at: Mapped[datetime | None] = mapped_column()
    recovered_at: Mapped[datetime | None] = mapped_column()
    closed_at: Mapped[datetime | None] = mapped_column()
    merged_into_incident_id: Mapped[int | None] = mapped_column(BigInteger)
    # 人工拆分产物指向源事件（M1-IN-05；SPLIT 是动作不是状态，04 §4）
    parent_incident_id: Mapped[int | None] = mapped_column(BigInteger)
    build_id: Mapped[int | None] = mapped_column(BigInteger)   # 逻辑引用 graph_build
    latest_analysis_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class IncidentAlert(IncidentBase):
    """incident_alert（06 §5.2，C 档成员关系）。"""

    __tablename__ = "incident_alert"

    incident_alert_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    incident_id: Mapped[int] = mapped_column(BigInteger)
    alert_episode_id: Mapped[int] = mapped_column(BigInteger)
    delivery_id: Mapped[int | None] = mapped_column(BigInteger)
    role: Mapped[str] = mapped_column(String(16))               # ANCHOR/SYMPTOM/DERIVED
    linked_at: Mapped[datetime] = mapped_column(default=utcnow)
    linked_by: Mapped[str] = mapped_column(String(16), default="SYSTEM")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")


class ReviewRecord(IncidentBase):
    """review_record（06 §5.6，B 档追加写）。"""

    __tablename__ = "review_record"

    review_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    incident_id: Mapped[int] = mapped_column(BigInteger)
    reviewer: Mapped[str] = mapped_column(String(128))
    actual_root_cause: Mapped[str] = mapped_column(Text)
    cause_code: Mapped[str | None] = mapped_column(String(64))
    basis: Mapped[str | None] = mapped_column(Text)
    disposal_result: Mapped[str | None] = mapped_column(Text)
    expected_revision: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
