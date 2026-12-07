"""probe 域 ORM 模型（映射 m1_0007_probes；06 §11、04 §10）。

- probe（A 档）：探针登记与运行状态；status 为 04 §10 状态机
  （PENDING_REGISTER/ACTIVE/OFFLINE/UPGRADING/EXPIRED/REVOKED）。
- probe_credential（A 档）：一次性注册凭证（register_token 未消费时非 NULL，
  消费/吊销置 NULL——可空激活键口径，06 §1.1 R1）与探针身份凭证
  （identity_secret AES-256-GCM 密文，复用 identity credential cipher 机制）。
- probe_report（B 档）：上报/补传明细，UX(probe_id, seq) 幂等去重。
- probe_upgrade_history（B 档）：升级历史（M4 记录，本迁移只建表）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, BigInteger, Integer, LargeBinary, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow


class ProbeBase(DeclarativeBase):
    pass


class Probe(ProbeBase):
    """probe（06 §11.1 探针登记，任务卡口径）。"""

    __tablename__ = "probe"

    probe_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    host_identifier: Mapped[str | None] = mapped_column(String(128))
    host_ip: Mapped[str | None] = mapped_column(String(64))
    arch: Mapped[str | None] = mapped_column(String(16))            # x86_64/aarch64
    agent_version: Mapped[str | None] = mapped_column(String(64))
    install_dir: Mapped[str | None] = mapped_column(String(256))
    collect_dir: Mapped[str | None] = mapped_column(String(256))
    collect_items_json: Mapped[dict | None] = mapped_column(JSON)
    report_period_s: Mapped[int] = mapped_column(Integer, default=60)
    heartbeat_period_s: Mapped[int] = mapped_column(Integer, default=30)
    clock_skew_s: Mapped[int] = mapped_column(Integer, default=120)
    # 04 §10：PENDING_REGISTER/ACTIVE/OFFLINE/UPGRADING/EXPIRED/REVOKED
    status: Mapped[str] = mapped_column(String(20), default="PENDING_REGISTER")
    credential_id: Mapped[int | None] = mapped_column(BigInteger)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column()
    offline_since: Mapped[datetime | None] = mapped_column()
    consecutive_missed: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_ok: Mapped[int] = mapped_column(Integer, default=0)
    dropped_count_cumulative: Mapped[int] = mapped_column(BigInteger, default=0)
    # M4-24：最近一次心跳携带的采集快照（白名单字段），供管理页展示服务器信息
    latest_snapshot_json: Mapped[dict | None] = mapped_column(JSON)
    snapshot_at: Mapped[datetime | None] = mapped_column()
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ProbeCredential(ProbeBase):
    """probe_credential（06 §11.2 激活键口径，任务卡列）。"""

    __tablename__ = "probe_credential"

    credential_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    probe_id: Mapped[int] = mapped_column(BigInteger)
    # 一次性注册凭证：未消费时非 NULL（可空激活键），消费/吊销置 NULL
    register_token: Mapped[str | None] = mapped_column(String(128), unique=True)
    # sha256 hex：消费后 register_token 置 NULL，重放判定（PROBE-1002）仍可回查
    register_token_hash: Mapped[str | None] = mapped_column(String(64))
    # 探针身份凭证密文（identity AES-256-GCM encrypt_secret，库中无明文）
    identity_secret_cipher: Mapped[bytes | None] = mapped_column(LargeBinary)
    issued_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column()
    consumed_at: Mapped[datetime | None] = mapped_column()
    revoked_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ProbeReport(ProbeBase):
    """probe_report（06 §11.3；UX(probe_id, seq) 上报/补传共用去重）。"""

    __tablename__ = "probe_report"

    report_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    probe_id: Mapped[int] = mapped_column(BigInteger)
    seq: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(16))                   # METRIC/ALERT/RECOVERY/HEARTBEAT
    captured_at: Mapped[datetime | None] = mapped_column()
    received_at: Mapped[datetime] = mapped_column(default=utcnow)
    payload_json: Mapped[dict | None] = mapped_column(JSON)
    dedup_result: Mapped[str] = mapped_column(String(16), default="FIRST")  # FIRST/DUPLICATE
    backfill_flag: Mapped[bool] = mapped_column(default=False)
    batch_no: Mapped[str | None] = mapped_column(String(64))
    delivery_id: Mapped[int | None] = mapped_column(BigInteger)     # 进入 alert_delivery 的回链
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="probe")


class ProbeUpgradeHistory(ProbeBase):
    """probe_upgrade_history（06 §11.4，M4 记录升级/回滚结果）。"""

    __tablename__ = "probe_upgrade_history"

    upgrade_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    probe_id: Mapped[int] = mapped_column(BigInteger)
    from_version: Mapped[str | None] = mapped_column(String(64))
    to_version: Mapped[str | None] = mapped_column(String(64))
    # M4-01：UPGRADE/ROLLBACK；审批与操作者留痕
    action: Mapped[str] = mapped_column(String(16), default="UPGRADE")
    operator: Mapped[str] = mapped_column(String(128), default="system")
    approval_id: Mapped[int | None] = mapped_column(BigInteger)
    result: Mapped[str | None] = mapped_column(String(32))          # SUCCEEDED/FAILED_ROLLBACK
    # 两阶段：PENDING（已下发）→ SUCCEEDED/FAILED_ROLLBACK（探针回调）
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    detail_json: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
