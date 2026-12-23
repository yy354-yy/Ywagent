"""ConversationContract 的消息持久化实现，复用基线会话与消息表。"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import Column, MetaData, Table, Text, insert, text, update

from backend.core.modules.audit.service import record
from backend.core.modules.authorization.service import AuthorizationService
from backend.shared.common.errors import ApiError, RevisionConflictError
from backend.shared.conversation_policy import normalize_policy, validate_overrides
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow
from backend.shared.persistence.base import current_session, transactional
from backend.shared.persistence.dialects.upsert import upsert


_MESSAGE = Table(
    "message", MetaData(),
    Column("public_id"), Column("session_id"), Column("role"),
    Column("content", Text), Column("client_message_id"),
    Column("created_at"), Column("created_by"), Column("updated_at"), Column("updated_by"),
)


def conversation_title(question: str | None, title: str | None = None, summary: str | None = None) -> str:
    """Only display user-facing text, never the serialized attachment block."""
    for value in (title, summary, question):
        if not value or not isinstance(value, str):
            continue
        body, marker, attachments = value.partition('<user_attachments>')
        label = ' '.join(body.split())
        if marker and label in ('', '请分析我上传的附件'):
            match = re.search(r'^【附件：([^】\r\n]+)】', attachments, re.M)
            label = match.group(1) if match else ''
        if label:
            return label if value is title or len(label) <= 40 else label[:40] + '…'
    return ''


class ConversationService:
    @transactional()
    def open_for_message(self, user_id: int, assistant_id: str, client_message_id: str) -> str:
        session = current_session()
        owner = session.execute(text(
            "SELECT sys_user_id FROM public.sys_user WHERE sys_user_id = :id FOR UPDATE"
        ), {"id": user_id}).scalar_one_or_none()
        if owner is None:
            raise ApiError("AUTH-1403")
        key = {"assistant": assistant_id, "client_message_id": client_message_id}
        params = {"owner": user_id, "assistant": assistant_id, "client": client_message_id}
        existing = session.execute(text(
            "SELECT public_id FROM session_state WHERE user_id = :owner "
            "AND dynamic_state_json->>'deleted_at' IS NULL "
            "AND dynamic_state_json->'initial_message'->>'assistant' = :assistant "
            "AND dynamic_state_json->'initial_message'->>'client_message_id' = :client"
        ), params).scalar_one_or_none()
        if existing is not None:
            return str(existing)
        public_id = new_public_id()
        session.execute(text(
            "INSERT INTO session_state (public_id, user_id, mode, dynamic_state_json, created_by) "
            "VALUES (:public_id, :owner, 'CHAT', CAST(:state AS JSON), :actor)"
        ), {"public_id": public_id, "owner": user_id, "state": json.dumps({"initial_message": key}),
            "actor": str(user_id)})
        return public_id

    @transactional()
    def list_conversations(self, user_id: int, page: int, page_size: int) -> dict[str, Any]:
        session = current_session()
        params = {"user_id": user_id, "limit": page_size, "offset": (page - 1) * page_size}
        rows = session.execute(text(
            "SELECT s.public_id AS conversation_id, s.created_at, s.last_active_at, "
            "       COALESCE(s.dynamic_state_json->>'manual_title', s.dynamic_state_json->>'title') AS saved_title, "
            "       s.dynamic_state_json->>'summary' AS saved_summary, "
            "       (SELECT m.content FROM message m "
            "         WHERE m.session_id = s.session_id AND m.role = 'user' "
            "         ORDER BY m.message_id ASC LIMIT 1) AS first_question, "
            "       (SELECT count(*) FROM message m2 WHERE m2.session_id = s.session_id) AS message_count "
            "FROM session_state s "
            "WHERE s.user_id = :user_id AND s.dynamic_state_json->>'deleted_at' IS NULL "
            "ORDER BY COALESCE(s.last_active_at, s.created_at) DESC, s.session_id DESC "
            "LIMIT :limit OFFSET :offset"
        ), params).mappings().all()
        total = session.execute(text(
            "SELECT count(*) FROM session_state WHERE user_id = :user_id "
            "AND dynamic_state_json->>'deleted_at' IS NULL"
        ), {"user_id": user_id}).scalar_one()
        data = []
        for row in rows:
            item = dict(row)
            item["title"] = conversation_title(
                item.pop("first_question"), item.pop("saved_title", None), item.pop("saved_summary", None),
            )
            data.append(item)
        return {"data": data, "page": page, "page_size": page_size, "total": total}

    @transactional()
    def delete_conversation(self, conversation_id: str, user_id: int) -> dict[str, Any]:
        """Only remove from the owner's history. Run creation locks this same row."""
        session = current_session()
        row = session.execute(text(
            "SELECT session_id, dynamic_state_json FROM session_state "
            "WHERE public_id = :pid AND user_id = :uid FOR UPDATE"
        ), {"pid": conversation_id, "uid": user_id}).one_or_none()
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "conversation"})
        state = dict(row.dynamic_state_json or {})
        if state.get("deleted_at") is not None:
            return {"conversation_id": conversation_id, "deleted": True}
        active = session.execute(text(
            "SELECT 1 FROM agent_run WHERE session_id = :sid "
            "AND status NOT IN ('SUCCEEDED', 'FAILED', 'CANCELED', 'INTERRUPTED') LIMIT 1"
        ), {"sid": row.session_id}).scalar_one_or_none()
        if active is not None:
            raise ApiError("COMMON-1409", "对话正在运行，请先停止或等待完成后再删除。",
                           details={"reason": "conversation_running"})
        now = utcnow()
        state["deleted_at"] = now.isoformat()
        session.execute(text(
            "UPDATE session_state SET dynamic_state_json = CAST(:state AS JSON), "
            "state_revision = state_revision + 1, updated_at = :now, updated_by = :actor "
            "WHERE session_id = :sid"
        ), {"state": json.dumps(state, ensure_ascii=False), "now": now,
            "actor": str(user_id), "sid": row.session_id})
        record(session, event_code="conversation_deleted", subject_type="USER",
               subject_id=str(user_id), object_type="CONVERSATION", object_id=conversation_id,
               detail={"deleted_at": state["deleted_at"]}, created_by=str(user_id))
        return {"conversation_id": conversation_id, "deleted": True}

    @transactional()
    def list_all_conversations(
        self, page: int, page_size: int, *,
        user_id: int | None = None, keyword: str | None = None,
    ) -> dict[str, Any]:
        """历史会话留存（audit:read）：跨用户列出会话，按最近活跃倒序。

        只读查询，不改变会话归属；user_id / keyword 用于审计筛选。
        """
        session = current_session()
        where: list[str] = []
        params: dict[str, Any] = {"limit": page_size, "offset": (page - 1) * page_size}
        if user_id is not None:
            where.append("s.user_id = :user_id")
            params["user_id"] = int(user_id)
        if keyword:
            where.append("(s.public_id ILIKE :kw OR u.username ILIKE :kw OR u.display_name ILIKE :kw)")
            params["kw"] = f"%{keyword.strip()}%"
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        rows = session.execute(text(
            "SELECT s.public_id AS conversation_id, s.user_id, u.username, u.display_name, "
            "       s.created_at, s.last_active_at, "
            "       (SELECT count(*) FROM message m WHERE m.session_id = s.session_id) AS message_count "
            "FROM session_state s LEFT JOIN public.sys_user u ON u.sys_user_id = s.user_id "
            f"{where_sql} "
            "ORDER BY COALESCE(s.last_active_at, s.created_at) DESC, s.session_id DESC "
            "LIMIT :limit OFFSET :offset"
        ), params).mappings().all()
        total_sql = (
            "SELECT count(*) FROM session_state s "
            "LEFT JOIN public.sys_user u ON u.sys_user_id = s.user_id "
            f"{where_sql}"
        )
        total = session.execute(text(total_sql), params).scalar_one()
        return {"data": [dict(row) for row in rows], "page": page,
                "page_size": page_size, "total": total}

    @transactional()
    def get_conversation_admin(self, conversation_id: str) -> dict[str, Any]:
        """审计视角读取任意会话（不做归属校验，权限由端点 audit:read 保证）。"""
        session = current_session()
        row = session.execute(text(
            "SELECT s.public_id AS conversation_id, s.user_id, u.username, u.display_name, "
            "       s.created_at, s.last_active_at "
            "FROM session_state s LEFT JOIN public.sys_user u ON u.sys_user_id = s.user_id "
            "WHERE s.public_id = :pid"
        ), {"pid": conversation_id}).mappings().one_or_none()
        if row is None:
            raise ApiError("COMMON-0404", details={"conversation_id": conversation_id})
        return dict(row)

    @transactional()
    def get_conversation(self, conversation_id: str, user_id: int) -> dict[str, Any]:
        conversation = self._session_row(current_session(), conversation_id)
        if conversation.user_id != user_id:
            raise ApiError("AUTH-1403")
        return {"conversation_id": conversation_id, "created_at": conversation.created_at,
                "last_active_at": conversation.last_active_at}

    @transactional()
    def read_messages(self, conversation_id: str, user_id: int, limit: int) -> list[dict[str, Any]]:
        self.get_conversation(conversation_id, user_id)
        return self.list_messages(conversation_id, limit)

    # ---- 对话策略（M4-13）：助手默认（版本化） + 单会话覆盖 -------------------
    @staticmethod
    def _assistant_policy(state: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """按会话打开时记录的 assistant 引用解析活动发布策略。

        只认活动发布快照（草稿不生效）；无法匹配（旧会话/未发布/其他助手）
        时回落内置默认，并在 sources 中如实标注 BUILTIN_DEFAULT。
        """
        ref = ((state or {}).get("initial_message") or {}).get("assistant")
        if not ref:
            return normalize_policy({}), None
        from backend.core.modules.assistant.service import AssistantService

        snap = AssistantService().active_snapshot()
        if snap is None:
            return normalize_policy({}), None
        accepted = {str(snap.get("public_id")), str(snap.get("name")), "default"}
        if str(ref) not in accepted:
            return normalize_policy({}), None
        return normalize_policy(snap.get("conversation_policy") or {}), {
            "public_id": snap.get("public_id"),
            "name": snap.get("name"),
            "release_version": snap.get("release_version"),
        }

    def _policy_payload(
        self, conversation_id: str, state: dict[str, Any], state_revision: int,
    ) -> dict[str, Any]:
        overrides = validate_overrides((state or {}).get("conversation_policy") or {})
        assistant_policy, assistant_source = self._assistant_policy(state or {})
        merged = normalize_policy(overrides, base=assistant_policy)
        return {
            "conversation_id": conversation_id,
            "policy": merged,
            "assistant_default": assistant_policy,
            "overrides": overrides,
            "sources": {
                "assistant": "ACTIVE_RELEASE" if assistant_source else "BUILTIN_DEFAULT",
                "assistant_ref": assistant_source,
                "session_override_keys": sorted(overrides),
            },
            "state_revision": int(state_revision),
        }

    @transactional()
    def effective_policy(self, conversation_id: str, user_id: int | None = None, *,
                         audit: bool = False) -> dict[str, Any]:
        """当前生效策略：内置默认 ← 助手活动发布 ← 会话覆盖。"""
        session = current_session()
        row = session.execute(text(
            "SELECT session_id, user_id, dynamic_state_json, state_revision "
            "FROM session_state WHERE public_id = :pid"
        ), {"pid": conversation_id}).one_or_none()
        if row is None or (not audit and (row.dynamic_state_json or {}).get("deleted_at") is not None):
            raise ApiError("COMMON-0404", details={
                "resource": "conversation", "id": conversation_id})
        if user_id is not None and int(row.user_id) != int(user_id):
            raise ApiError("AUTH-1403")
        return self._policy_payload(conversation_id, dict(row.dynamic_state_json or {}),
                                    int(row.state_revision or 1))

    @transactional()
    def update_policy_overrides(
        self, conversation_id: str, user_id: int, values: dict[str, Any], *,
        clear_keys: list[str] | None = None, expected_revision: int,
        operator: str = "api",
    ) -> dict[str, Any]:
        """更新单会话覆盖（state_revision CAS）；clear_keys 用于回落到助手默认。"""
        from backend.shared.conversation_policy import SESSION_OVERRIDE_FIELDS

        session = current_session()
        row = session.execute(text(
            "SELECT session_id, user_id, dynamic_state_json, state_revision "
            "FROM session_state WHERE public_id = :pid"
        ), {"pid": conversation_id}).one_or_none()
        if row is None or (row.dynamic_state_json or {}).get("deleted_at") is not None:
            raise ApiError("COMMON-0404", details={
                "resource": "conversation", "id": conversation_id})
        if int(row.user_id) != int(user_id):
            raise ApiError("AUTH-1403")

        incoming = validate_overrides(values)
        clears = [str(key) for key in (clear_keys or [])]
        unknown = [key for key in clears if key not in SESSION_OVERRIDE_FIELDS]
        if unknown:
            raise ApiError("COMMON-0422", details={
                "field": "clear_keys", "reason": "not_session_override",
                "unknown": unknown, "allowed": list(SESSION_OVERRIDE_FIELDS)})

        state = dict(row.dynamic_state_json or {})
        overrides = dict(state.get("conversation_policy") or {})
        for key in clears:
            overrides.pop(key, None)
        overrides.update(incoming)
        if overrides:
            state["conversation_policy"] = overrides
        else:
            state.pop("conversation_policy", None)

        next_revision = int(expected_revision) + 1
        result = session.execute(text(
            "UPDATE session_state SET dynamic_state_json = CAST(:state AS JSON), "
            "state_revision = :next, updated_at = :now "
            "WHERE session_id = :sid AND state_revision = :expected "
            "AND dynamic_state_json->>'deleted_at' IS NULL"
        ), {
            "state": json.dumps(state, ensure_ascii=False),
            "next": next_revision, "now": utcnow(),
            "sid": row.session_id, "expected": int(expected_revision),
        })
        if result.rowcount == 0:
            raise RevisionConflictError("session_state", conversation_id, expected_revision)
        record(
            session, event_code="conversation_policy_updated",
            subject_type="USER", subject_id=str(user_id),
            object_type="CONVERSATION", object_id=conversation_id,
            detail={"overrides": overrides, "clear_keys": clears},
            created_by=operator,
        )
        return self._policy_payload(conversation_id, state, next_revision)

    # ---- 长期偏好（user_preference；M4-17） ----------------------------------
    _PREF_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
    _PREF_MAX_BYTES = 8192

    @classmethod
    def _validate_pref_key(cls, key: str) -> str:
        value = str(key or "").strip()
        if not cls._PREF_KEY_RE.fullmatch(value):
            raise ApiError("COMMON-0422", details={
                "field": "pref_key", "reason": "invalid_key",
                "pattern": cls._PREF_KEY_RE.pattern})
        return value

    @classmethod
    def _validate_pref_value(cls, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ApiError("COMMON-0422", details={
                "field": "value", "reason": "must_be_object"})
        encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > cls._PREF_MAX_BYTES:
            raise ApiError("COMMON-0422", details={
                "field": "value", "reason": "too_large",
                "max_bytes": cls._PREF_MAX_BYTES})
        return value

    @staticmethod
    def _pref_payload(row: Any) -> dict[str, Any]:
        return {
            "key": str(row.pref_key),
            "value": dict(row.value_json or {}),
            "revision": int(row.revision),
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @transactional()
    def list_preferences(self, user_id: int) -> list[dict[str, Any]]:
        """当前用户显式设置的长期偏好（按 key 排序）。"""
        rows = current_session().execute(text(
            "SELECT pref_key, value_json, revision, created_at, updated_at "
            "FROM public.user_preference WHERE user_id = :uid ORDER BY pref_key"
        ), {"uid": int(user_id)}).all()
        return [self._pref_payload(row) for row in rows]

    @transactional()
    def get_preference(self, user_id: int, key: str) -> dict[str, Any] | None:
        pref_key = self._validate_pref_key(key)
        row = current_session().execute(text(
            "SELECT pref_key, value_json, revision, created_at, updated_at "
            "FROM public.user_preference WHERE user_id = :uid AND pref_key = :k"
        ), {"uid": int(user_id), "k": pref_key}).one_or_none()
        return self._pref_payload(row) if row is not None else None

    @transactional()
    def set_preference(
        self, user_id: int, key: str, value: dict[str, Any], *,
        expected_revision: int | None = None, operator: str = "api",
    ) -> dict[str, Any]:
        """UPSERT 偏好；expected_revision 提供时做 CAS（冲突 COMMON-1409）。"""
        pref_key = self._validate_pref_key(key)
        payload = self._validate_pref_value(value)
        session = current_session()
        row = session.execute(text(
            "SELECT pref_id, revision FROM public.user_preference "
            "WHERE user_id = :uid AND pref_key = :k FOR UPDATE"
        ), {"uid": int(user_id), "k": pref_key}).one_or_none()
        now = utcnow()
        if row is None:
            if expected_revision not in (None, 0):
                raise RevisionConflictError("user_preference", pref_key, expected_revision)
            revision = 1
            session.execute(text(
                "INSERT INTO public.user_preference "
                "(user_id, pref_key, value_json, revision, created_at, created_by, updated_at, updated_by) "
                "VALUES (:uid, :k, CAST(:v AS JSON), :rev, :now, :by, :now, :by)"
            ), {"uid": int(user_id), "k": pref_key, "v": json.dumps(payload, ensure_ascii=False),
                "rev": revision, "now": now, "by": operator})
        else:
            if expected_revision is not None and int(expected_revision) != int(row.revision):
                raise RevisionConflictError("user_preference", pref_key, expected_revision)
            revision = int(row.revision) + 1
            session.execute(text(
                "UPDATE public.user_preference SET value_json = CAST(:v AS JSON), "
                "revision = :rev, updated_at = :now, updated_by = :by "
                "WHERE pref_id = :pid"
            ), {"v": json.dumps(payload, ensure_ascii=False), "rev": revision,
                "now": now, "by": operator, "pid": row.pref_id})
        record(
            session, event_code="user_preference_set",
            subject_type="USER", subject_id=str(user_id),
            object_type="USER_PREFERENCE", object_id=pref_key,
            detail={"revision": revision, "keys": sorted(payload)},
            created_by=operator,
        )
        return {"key": pref_key, "value": payload, "revision": revision,
                "created_at": None, "updated_at": now}

    @transactional()
    def delete_preference(
        self, user_id: int, key: str, *, expected_revision: int | None = None,
        operator: str = "api",
    ) -> dict[str, Any]:
        pref_key = self._validate_pref_key(key)
        session = current_session()
        row = session.execute(text(
            "SELECT pref_id, revision FROM public.user_preference "
            "WHERE user_id = :uid AND pref_key = :k FOR UPDATE"
        ), {"uid": int(user_id), "k": pref_key}).one_or_none()
        if row is None:
            return {"key": pref_key, "deleted": False}
        if expected_revision is not None and int(expected_revision) != int(row.revision):
            raise RevisionConflictError("user_preference", pref_key, expected_revision)
        session.execute(text(
            "DELETE FROM public.user_preference WHERE pref_id = :pid"
        ), {"pid": row.pref_id})
        record(
            session, event_code="user_preference_deleted",
            subject_type="USER", subject_id=str(user_id),
            object_type="USER_PREFERENCE", object_id=pref_key,
            created_by=operator,
        )
        return {"key": pref_key, "deleted": True}

    @staticmethod
    def _session_row(session: Any, conversation_id: str, *, audit: bool = False, lock: bool = False) -> Any:
        active = "" if audit else " AND dynamic_state_json->>'deleted_at' IS NULL"
        row = session.execute(text(
            "SELECT session_id, user_id, created_at, last_active_at "
            "FROM session_state WHERE public_id = :pid" + active + (" FOR UPDATE" if lock else "")
        ), {"pid": conversation_id}).one_or_none()
        if row is None:
            raise ApiError("COMMON-0404", details={"resource": "conversation", "id": conversation_id})
        return row

    @transactional()
    def append_user_message(
        self, conversation_id: str, client_message_id: str, content: str, run_id: str,
    ) -> dict[str, Any]:
        session = current_session()
        conversation = self._session_row(session, conversation_id, lock=True)
        public_id = new_public_id()
        now = utcnow()
        upsert(session, _MESSAGE, ("session_id", "client_message_id"), {
            "public_id": public_id, "session_id": conversation.session_id,
            "role": "user", "content": content, "client_message_id": client_message_id,
            "created_at": now, "created_by": str(conversation.user_id),
            "updated_at": now, "updated_by": str(conversation.user_id),
        })
        saved = session.execute(text(
            "SELECT message_id, public_id, content FROM message "
            "WHERE session_id = :session_id AND client_message_id = :client_id"
        ), {"session_id": conversation.session_id, "client_id": client_message_id}).one()
        if saved.content != content:
            raise ApiError("COMMON-1409", details={"field": "client_message_id"})
        if saved.public_id == public_id:
            session.execute(text(
                "UPDATE session_state SET last_active_at = :now WHERE session_id = :id"
            ), {"id": conversation.session_id, "now": now})
        return {"message_id": saved.public_id, "message_pk": saved.message_id,
                "duplicate": saved.public_id != public_id}

    @transactional()
    def append_message(
        self, conversation_id: str, role: str, content: dict[str, Any], run_id: str,
    ) -> str:
        session = current_session()
        conversation = self._session_row(session, conversation_id, lock=True)
        public_id = new_public_id()
        now = utcnow()
        session.execute(insert(_MESSAGE).values(
            public_id=public_id, session_id=conversation.session_id, role=role,
            content=json.dumps({**content, "run_id": run_id}, ensure_ascii=False),
            created_at=now, created_by="agent", updated_at=now, updated_by="agent",
        ))
        return public_id

    @transactional()
    def finalize_message(self, message_id: str, content: dict[str, Any], status: str) -> None:
        session = current_session()
        session.execute(update(_MESSAGE).where(
            _MESSAGE.c.public_id == message_id, _MESSAGE.c.role == "assistant",
            text("EXISTS (SELECT 1 FROM session_state s WHERE s.session_id = message.session_id "
                 "AND s.dynamic_state_json->>'deleted_at' IS NULL FOR UPDATE)"),
        ).values(content=json.dumps({**content, "status": status}, ensure_ascii=False),
                 updated_at=utcnow(), updated_by="agent"))

    @transactional()
    def list_messages(self, conversation_id: str, limit: int = 50, *, audit: bool = False) -> list[dict[str, Any]]:
        session = current_session()
        conversation = self._session_row(session, conversation_id, audit=audit)
        perm_version = AuthorizationService().resolve_permissions(conversation.user_id)["perm_version"]
        rows = session.execute(text(
            "SELECT public_id, role, content, created_at FROM message WHERE session_id = :id "
            "ORDER BY message_id DESC LIMIT :limit"
        ), {"id": conversation.session_id, "limit": limit}).all()
        # Item68：assistant 消息若含生成文件产物，DTO 顶层携带 artifacts（文件卡片/下载）
        messages: list[dict[str, Any]] = []
        for row in rows:
            metadata = {"message_id": row.public_id, "created_at": row.created_at, "role": row.role}
            if row.role == "user":
                messages.append({**metadata, "content": row.content})
                continue
            try:
                saved = json.loads(row.content or "null")
            except ValueError:
                continue
            if isinstance(saved, dict) and saved.get("perm_version") == perm_version:
                view = {**metadata, "content": saved.get("text", ""),
                        "citations": saved.get("citations", [])}
                artifacts = saved.get("artifacts")
                if isinstance(artifacts, list) and artifacts:
                    view["artifacts"] = artifacts
                artifact_result = saved.get("artifact_result")
                if isinstance(artifact_result, dict) and artifact_result:
                    view["artifact_result"] = artifact_result
                messages.append(view)
        return messages
