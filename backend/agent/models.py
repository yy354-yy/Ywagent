"""agent 王国自有表 ORM 模型（映射 m2_0001_agent_tables + m0_0001 复用列；
06 §12.9~12.13）。agent 王国自有运行类表由本模块读写，core 不直接访问
（06 §5 王国边界）；session_state / candidate_set 归 agent 王国。

- SessionState：m0_0001 基础表 + m2_0001 ALTER 补齐列（06 §12.9）。
  原 state_json/state_revision 列名保留兼容。
- CandidateSet：候选快照（06 §12.10），resolved_index CAS 写入。
- AgentRun / AgentNodeRun / ToolInvocation：run 运行审计链（06 §12.11~12.13）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Integer, JSON, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.shared.common.timeutil import utcnow

# agent_run 状态机（04 §11）
AGENT_RUN_STATUSES: tuple[str, ...] = (
    "RUNNING", "SUCCEEDED", "FAILED", "CANCELED", "INTERRUPTED",
)
# candidate_set 类型（06 §12.10）
CANDIDATE_KINDS: tuple[str, ...] = ("SELECT_INCIDENT", "SELECT_ASSET", "CONFIRM")


class AgentBase(DeclarativeBase):
    pass


class SessionState(AgentBase):
    """session_state（06 §12.9；m0_0001 建表 + m2_0001 ALTER 复用）。"""

    __tablename__ = "session_state"

    session_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    conversation_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    mode: Mapped[str | None] = mapped_column(String(16))
    capability: Mapped[str | None] = mapped_column(String(32))
    state_json: Mapped[dict | None] = mapped_column(JSON)          # 旧列（兼容保留）
    state_revision: Mapped[int] = mapped_column(BigInteger, default=1)  # 06 §12.9 revision
    state_schema_version: Mapped[int] = mapped_column(Integer, default=1)
    dynamic_state_json: Mapped[dict | None] = mapped_column(JSON)
    pending_action_json: Mapped[dict | None] = mapped_column(JSON)  # type/candidate_set_id/expires_at
    summary_blocks_json: Mapped[list | None] = mapped_column(JSON)
    last_active_at: Mapped[datetime | None] = mapped_column()
    locked_by: Mapped[str | None] = mapped_column(String(128))      # 会话串行兜底
    lock_until: Mapped[datetime | None] = mapped_column()
    expires_at: Mapped[datetime | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AgentRun(AgentBase):
    """agent_run（06 §12.11，A 档）。"""

    __tablename__ = "agent_run"

    run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    biz_no: Mapped[str | None] = mapped_column(String(32), unique=True)  # RN 前缀
    session_id: Mapped[int | None] = mapped_column(BigInteger)
    conversation_id: Mapped[int | None] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    release_record_id: Mapped[int | None] = mapped_column(BigInteger)
    capability: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="RUNNING")
    perm_version: Mapped[int] = mapped_column(BigInteger, default=1)
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column()
    heartbeat_at: Mapped[datetime | None] = mapped_column()
    sse_last_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    cancel_reason: Mapped[str | None] = mapped_column(String(32))  # USER/PERMISSION_REVOKED/TIMEOUT
    request_id: Mapped[str | None] = mapped_column(String(64))
    error_json: Mapped[dict | None] = mapped_column(JSON)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column()
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class AgentNodeRun(AgentBase):
    """agent_node_run（06 §12.12）。"""

    __tablename__ = "agent_node_run"

    node_run_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(BigInteger)
    node_id: Mapped[str] = mapped_column(String(128))
    node_version: Mapped[str | None] = mapped_column(String(32))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="RUNNING")
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column()
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    input_digest: Mapped[str | None] = mapped_column(String(64))
    output_summary_json: Mapped[dict | None] = mapped_column(JSON)
    error_json: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class ToolInvocation(AgentBase):
    """tool_invocation（06 §12.13 + 任务卡口径；只存摘要不存原始结果）。"""

    __tablename__ = "tool_invocation"

    invocation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(BigInteger)
    tool_name: Mapped[str] = mapped_column(String(128))
    tool_version: Mapped[str | None] = mapped_column(String(32))
    contract_method: Mapped[str | None] = mapped_column(String(128))
    required_permissions_json: Mapped[list | None] = mapped_column(JSON)
    args_digest: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="RUNNING")
    timeout_s: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    request_json: Mapped[dict | None] = mapped_column(JSON)   # 摘要
    response_json: Mapped[dict | None] = mapped_column(JSON)  # 摘要
    summary_text: Mapped[str | None] = mapped_column(String(200))  # 授权摘要 ≤200
    error_code: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")


class CandidateSet(AgentBase):
    """candidate_set（06 §12.10，B 档）。resolved_index CAS：
    `UPDATE ... SET resolved_index=:i WHERE cs_id=? AND resolved_index IS NULL
    AND expires_at > now()`；重复确认返回同一 resolved_run_id。"""

    __tablename__ = "candidate_set"

    cs_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(26), unique=True)
    biz_no: Mapped[str | None] = mapped_column(String(32), unique=True)  # CS 前缀
    session_id: Mapped[int | None] = mapped_column(BigInteger)
    source_run_id: Mapped[int | None] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(32))
    options_json: Mapped[list] = mapped_column(JSON)  # 不可变
    expires_at: Mapped[datetime] = mapped_column()
    resolved_index: Mapped[int | None] = mapped_column(Integer)
    resolved_at: Mapped[datetime | None] = mapped_column()
    resolved_run_id: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(BigInteger, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_by: Mapped[str] = mapped_column(default="system")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by: Mapped[str] = mapped_column(default="system")
