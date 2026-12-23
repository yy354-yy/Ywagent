"""MemoryManager 实装（M2-AG-07；02 §2）。

- 短期窗口：会话最近 N 条消息，经 shared/contracts ConversationContract.list_messages
  读取（core message 表；实现侧 composition 绑定，单测注入 DB-backed fake）。
- 会话状态：session_state.dynamic_state_json 读写 + state_revision CAS（冲突 COMMON-1409）。
- 长期偏好：user_preference 经 shared/contracts ConversationContract 读写（M4-17）。
- 候选快照：candidate_set（options_json 不可变 + expires_at）；resolve_candidate CAS
  写 resolved_index：过期 AGENT-1410 / 越界 COMMON-0422 / 无权 AUTH-1403；
  重复确认返回同一 resolved_run_id 不重复执行。
- 会话串行锁：Redis lock:sess:{public_id}（SET NX PX 30s，续租 10s；04 §11），
  MemoryManager 层 revision CAS 兜底。
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update

from ..models import CandidateSet, SessionState
from backend.shared.common.errors import ApiError, RevisionConflictError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared import contracts

LOCK_TTL_MS = 30_000
LOCK_RENEW_MS = 10_000


def lock_key(session_public_id: str) -> str:
    return f"lock:sess:{session_public_id}"


class MemoryManager:
    """会话记忆 + 动态状态 + 候选快照（agent 王国自有表读写）。"""

    def __init__(self, sessionmaker: Any = None, redis_client: Any = None) -> None:
        self._sm = sessionmaker
        self._redis = redis_client

    # ---- 基础设施 -----------------------------------------------------------

    def _session(self):  # noqa: ANN201
        if self._sm is not None:
            return self._sm()
        from backend.shared.persistence import base as pbase

        return pbase._get_default_sessionmaker()()

    def _client(self) -> Any:
        if self._redis is None:
            import redis as redis_lib

            from backend.settings import get_settings

            self._redis = redis_lib.Redis.from_url(get_settings().redis_url, decode_responses=True)
        return self._redis

    # ---- 会话 ---------------------------------------------------------------

    @staticmethod
    def lock_active_session(session: Any, session_id: int | None) -> None:
        # Serialize run creation and candidate writes with conversation soft deletion.
        active = session.scalar(select(SessionState.session_id).where(
            SessionState.session_id == session_id,
            SessionState.dynamic_state_json["deleted_at"].as_string().is_(None),
        ).with_for_update())
        if active is None:
            raise ApiError("COMMON-0404", details={"resource": "session"})

    def require_session(self, session_public_id: str) -> SessionState:
        """按 public_id 取会话；不存在 → COMMON-0404。"""
        with self._session() as session:
            row = session.execute(
                select(SessionState).where(SessionState.public_id == session_public_id,
                                           SessionState.dynamic_state_json["deleted_at"].as_string().is_(None))
            ).scalar_one_or_none()
            if row is None:
                raise ApiError("COMMON-0404", details={"resource": "session", "id": session_public_id})
            session.expunge(row)
            return row

    # ---- 短期窗口（02 §2.1 short_term_window） -------------------------------

    def short_term_window(
        self, session_public_id: str, limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """会话最近 N 条消息（经 ConversationContract 契约读取 core message 表）。

        limit 缺省时读生效对话策略的 short_term_window（M4-13）；契约实现未提供
        effective_policy 或读取失败时回落 12，保持旧行为。
        """
        conversation = contracts.contract_impl("conversation")
        if limit is None:
            limit = 12
            resolver = getattr(conversation, "effective_policy", None)
            if callable(resolver):
                try:
                    policy = resolver(session_public_id).get("policy") or {}
                    limit = int(policy.get("short_term_window") or 12)
                except Exception:  # noqa: BLE001 - 策略读取失败不阻断窗口装配
                    limit = 12
        return list(conversation.list_messages(session_public_id, limit=limit))

    # ---- 动态状态（session_state revision CAS） ------------------------------

    def get_state(self, session_public_id: str) -> dict[str, Any]:
        row = self.require_session(session_public_id)
        return {
            "session_id": row.public_id,
            "dynamic_state_json": row.dynamic_state_json or {},
            "state_revision": row.state_revision,
            "pending_action_json": row.pending_action_json,
        }

    def update_state(
        self, session_public_id: str, patch: dict[str, Any], expected_revision: int,
    ) -> dict[str, Any]:
        """JSON patch 合并 + state_revision CAS；影响 0 行 → COMMON-1409。"""
        with self._session() as session, session.begin():
            row = session.execute(
                select(SessionState).where(SessionState.public_id == session_public_id,
                                           SessionState.dynamic_state_json["deleted_at"].as_string().is_(None))
            ).scalar_one_or_none()
            if row is None:
                raise ApiError("COMMON-0404", details={"resource": "session", "id": session_public_id})
            merged = dict(row.dynamic_state_json or {})
            merged.update(patch)
            result = session.execute(
                update(SessionState)
                .where(SessionState.session_id == row.session_id, SessionState.state_revision == expected_revision)
                .values(dynamic_state_json=merged, state_revision=expected_revision + 1, updated_at=utcnow())
            )
            if result.rowcount == 0:
                raise RevisionConflictError("session_state", session_public_id, expected_revision)
            return {
                "session_id": row.public_id,
                "dynamic_state_json": merged,
                "state_revision": expected_revision + 1,
            }

    # ---- 长期偏好（user_preference；M4-17） ----------------------------------
    # 偏好属 core 业务表，agent 不直接连表：经 ConversationContract 读写
    # （02 §2.1）。契约未绑定时按依赖装配失败处理，不静默吞掉。

    def get_preference(self, user_id: int, key: str) -> dict[str, Any] | None:
        """读取用户显式设置的长期偏好；无记录返回 None。"""
        conversation = contracts.contract_impl("conversation")
        row = conversation.get_preference(user_id, key)
        return dict(row.get("value") or {}) if row else None

    def set_preference(self, user_id: int, key: str, value: dict[str, Any]) -> None:
        """写入/更新用户长期偏好（revision 由 core 维护）。"""
        conversation = contracts.contract_impl("conversation")
        conversation.set_preference(user_id, key, value)

    # ---- 候选快照（02 §2.2 / 06 §12.10） ------------------------------------

    def create_candidate_set(
        self, session_public_id: str, source_run_id: int, kind: str,
        options: list[dict[str, Any]], ttl_s: int = 300,
    ) -> str:
        """落 candidate_set（options_json 不可变 + expires_at=now+ttl）；返回 public_id。

        candidates.ready 事件由调用节点在写库成功后发射（本函数不 emit）。
        """
        sess = self.require_session(session_public_id)
        from backend.shared.persistence.biz_no import next_biz_no

        with self._session() as session, session.begin():
            biz_no = next_biz_no(session, "CS")
            row = CandidateSet(
                public_id=new_public_id(),
                biz_no=biz_no,
                session_id=sess.session_id,
                source_run_id=source_run_id,
                kind=kind,
                options_json=list(options),
                expires_at=utcnow() + timedelta(seconds=ttl_s),
                created_by="agent",
            )
            session.add(row)
            session.flush()
            return row.public_id

    def resolve_candidate(
        self, cs_public_id: str, index: int, ctx: contracts.AuthContext,
    ) -> dict[str, Any]:
        """CAS 解析候选（02 §2.2）。

        返回 {"duplicate": False, "option": {...}} 或 {"duplicate": True, "resolved_run_id": int}。
        过期 AGENT-1410；越界 COMMON-0422；所选对象已无权 AUTH-1403。
        """
        with self._session() as session:
            result = session.execute(
                select(CandidateSet, SessionState.user_id)
                .join(SessionState, SessionState.session_id == CandidateSet.session_id)
                .where(CandidateSet.public_id == cs_public_id,
                       SessionState.dynamic_state_json["deleted_at"].as_string().is_(None))
            ).one_or_none()
        if result is None:
            raise ApiError("COMMON-0404", details={"resource": "candidate_set", "id": cs_public_id})
        row, user_id = result
        if user_id != ctx.user_id:
            raise ApiError("AUTH-1403")
        if row.expires_at <= utcnow():
            raise ApiError("AGENT-1410", details={"candidate_set_id": cs_public_id})
        options = list(row.options_json or [])
        if index < 0 or index >= len(options):
            raise ApiError("COMMON-0422", details={"candidate_set_id": cs_public_id, "index": index, "size": len(options)})
        option = options[index]
        # 重新校验所选对象权限（选择时按当前权限复核，04 §11）
        required = tuple(option.get("required_permissions") or ())
        missing = [p for p in required if p not in ctx.permission_codes]
        if missing:
            raise ApiError("AUTH-1403", details={"candidate_set_id": cs_public_id, "required": missing})

        with self._session() as session, session.begin():
            self.lock_active_session(session, row.session_id)
            result = session.execute(
                update(CandidateSet)
                .where(
                    CandidateSet.cs_id == row.cs_id,
                    CandidateSet.resolved_index.is_(None),
                    CandidateSet.expires_at > utcnow(),
                )
                .values(resolved_index=index, resolved_at=utcnow(), updated_at=utcnow())
            )
            if result.rowcount == 1:
                return {"duplicate": False, "option": option, "cs_id": cs_public_id}
            # 0 行：已被并发方解析或恰好过期 —— 重读判定
            again = session.execute(
                select(CandidateSet).where(CandidateSet.cs_id == row.cs_id)
            ).scalar_one()
            if again.resolved_index is not None:
                return {"duplicate": True, "resolved_run_id": again.resolved_run_id, "cs_id": cs_public_id}
            raise ApiError("AGENT-1410", details={"candidate_set_id": cs_public_id})

    def mark_resolved_run(self, cs_public_id: str, run_pk: int) -> None:
        """resolved_run_id 回写（select 开新 run 后补记，重复确认口径依据）。"""
        with self._session() as session, session.begin():
            session.execute(
                update(CandidateSet)
                .where(CandidateSet.public_id == cs_public_id)
                .values(resolved_run_id=run_pk, updated_at=utcnow())
            )

    # ---- 会话串行锁（Redis SET NX PX + 续租；04 §11） -----------------------

    def acquire_session_lock(self, session_public_id: str, ttl_ms: int = LOCK_TTL_MS) -> str:
        """取得锁返回锁 token；已被占用 → AGENT-1002（会话忙）。"""
        token = uuid.uuid4().hex
        ok = self._client().set(lock_key(session_public_id), token, nx=True, px=ttl_ms)
        if not ok:
            raise ApiError("AGENT-1002", details={"session": session_public_id})
        return token

    def renew_session_lock(self, session_public_id: str, token: str, ttl_ms: int = LOCK_TTL_MS) -> bool:
        """续租（持锁 token 匹配才续；04 §11 每 10s 续期）。"""
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"
        )
        return bool(self._client().eval(script, 1, lock_key(session_public_id), token, ttl_ms))

    def release_session_lock(self, session_public_id: str, token: str) -> None:
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end"
        )
        self._client().eval(script, 1, lock_key(session_public_id), token)
