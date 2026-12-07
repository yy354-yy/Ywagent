"""告警域 ORM 模型（映射 m1_0001_alert；06 §4.1~§4.4）。

仅映射，不定义 schema 演进；跨生命周期引用（credential/asset/incident/episode 归档链）
按 06 §1 用逻辑引用，不建物理 FK。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Integer, JSON, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class AlertBase(DeclarativeBase):
    pass


class AlertSource(AlertBase):
    """alert_source（06 §4.1，A 档）。"""

    __tablename__ = "alert_source"

    source_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    source_type: Mapped[str] = mapped_column(String(16))          # WEBHOOK/POLLING/PROBE/MONITOR_ADAPTER
    auth_type: Mapped[str] = mapped_column(String(16))            # CREDENTIAL/HMAC
    auth_credential_ref: Mapped[int | None] = mapped_column(BigInteger)
    # M0 简化：bearer 明文比对（TODO M1：换 credential 密文校验，走 shared credential 服务）
    source_token: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    rate_limit_per_min: Mapped[int] = mapped_column(Integer, default=1000)
    bp_concurrency: Mapped[int] = mapped_column(Integer, default=8)
    bp_batch_max: Mapped[int] = mapped_column(Integer, default=500)
    circuit_state: Mapped[str] = mapped_column(String(16), default="CLOSED")
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AlertSourceContract(AlertBase):
    """alert_source_contract（06 §4.2，来源契约六项 + 确认窗/无恢复超时）。"""

    __tablename__ = "alert_source_contract"

    contract_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    supports_retry: Mapped[bool] = mapped_column(Boolean, default=False)
    supports_backfill: Mapped[bool] = mapped_column(Boolean, default=False)
    delivery_id_field: Mapped[str] = mapped_column(String(64), default="delivery_key")
    retry_window_s: Mapped[int | None] = mapped_column(Integer)
    max_batch_size: Mapped[int] = mapped_column(Integer, default=500)
    reconciliation_mode: Mapped[str] = mapped_column(String(32), default="DELIVERY_LOG")
    reliability_note: Mapped[str | None] = mapped_column(Text)
    recovery_confirm_window_s: Mapped[int] = mapped_column(Integer, default=300)
    no_recovery_timeout_s: Mapped[int] = mapped_column(Integer, default=86400)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AlertDelivery(AlertBase):
    """alert_delivery（06 §4.3，不可变原始投递：仅 created_at/by，无 UPDATE 语义）。"""

    __tablename__ = "alert_delivery"

    delivery_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    source_id: Mapped[int] = mapped_column(BigInteger)
    delivery_key: Mapped[str] = mapped_column(String(256))
    raw_payload_json: Mapped[dict] = mapped_column(JSON)
    standard_fields_json: Mapped[dict | None] = mapped_column(JSON)
    asset_id: Mapped[int | None] = mapped_column(BigInteger)
    match_status: Mapped[str | None] = mapped_column(String(16))
    source_captured_at: Mapped[datetime | None] = mapped_column()
    received_at: Mapped[datetime] = mapped_column(default=utcnow)
    source_timezone: Mapped[str | None] = mapped_column(String(64))
    episode_id: Mapped[int | None] = mapped_column(BigInteger)
    derived_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    is_recovery: Mapped[bool] = mapped_column(Boolean, default=False)
    backfill_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    late_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    batch_no: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")


class AlertReceiveLog(AlertBase):
    """alert_receive_log（06 §4.3a，B 档审计：每次接收一条，不做唯一）。"""

    __tablename__ = "alert_receive_log"

    receive_log_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_id: Mapped[int] = mapped_column(BigInteger)
    request_id: Mapped[str | None] = mapped_column(String(64))
    delivery_key: Mapped[str | None] = mapped_column(String(256))
    batch_size: Mapped[int] = mapped_column(Integer, default=0)
    result: Mapped[str] = mapped_column(String(24))   # ACCEPTED/DUPLICATE/REJECTED/RATE_LIMITED
    reason: Mapped[str | None] = mapped_column(String(256))
    delivery_id: Mapped[int | None] = mapped_column(BigInteger)
    received_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")


class AlertEpisode(AlertBase):
    """alert_episode（06 §4.4，A 档；open_key 可空激活键，06 §1.1 R1 / 04 §3）。"""

    __tablename__ = "alert_episode"

    episode_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    source_id: Mapped[int] = mapped_column(BigInteger)
    fingerprint: Mapped[str] = mapped_column(String(64))
    open_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    asset_id: Mapped[int | None] = mapped_column(BigInteger)
    # 原始资产键明文（ingest asset_ref.external_key；资产未登记时供图谱取证回溯）
    asset_external_key: Mapped[str | None] = mapped_column(String(256))
    alert_type: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="OPEN")
    first_triggered_at: Mapped[datetime] = mapped_column()
    last_triggered_at: Mapped[datetime] = mapped_column()
    trigger_count: Mapped[int] = mapped_column(Integer, default=0)
    jitter_count: Mapped[int] = mapped_column(Integer, default=0)
    recovery_confirm_window_s: Mapped[int] = mapped_column(Integer, default=300)
    recovery_received_at: Mapped[datetime | None] = mapped_column()
    recovery_deadline_at: Mapped[datetime | None] = mapped_column()
    recovered_at: Mapped[datetime | None] = mapped_column()
    recovered_reason: Mapped[str | None] = mapped_column(String(16))
    no_recovery_deadline_at: Mapped[datetime | None] = mapped_column()
    incident_id: Mapped[int | None] = mapped_column(BigInteger)
    merged_into_episode_id: Mapped[int | None] = mapped_column(BigInteger)
    group_fields_json: Mapped[dict | None] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class DeliveryProcessing(AlertBase):
    """delivery_processing（06 §4.3b，领域待办；q.episode 消费队列语义落表）。"""

    __tablename__ = "delivery_processing"

    delivery_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    processing_state: Mapped[str] = mapped_column(String(16), default="PENDING")
    episode_id: Mapped[int | None] = mapped_column(BigInteger)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column()
    last_error: Mapped[str | None] = mapped_column(Text)
    locked_by: Mapped[str | None] = mapped_column(String(128))
    locked_until: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
