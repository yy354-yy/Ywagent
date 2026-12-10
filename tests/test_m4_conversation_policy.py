"""M4-13 对话策略契约（连真金仓；前缀 TESTCVP / pytest-cvp）。

覆盖：字段目录与默认值、未知键/越界/类型校验、助手默认策略随草稿保存与发布
快照冻结（未提交字段保留）、生效策略分层（内置默认 ← 活动发布 ← 会话覆盖）、
会话覆盖 CAS 与清除回落、越权/非法覆盖键、MemoryManager 读取策略窗口、REST。
"""

from __future__ import annotations

import json
import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.assistant import router as assistant_router
from backend.core.api.v1.conversation import router as conversation_router
from backend.core.modules.assistant.service import AssistantService
from backend.core.modules.conversation.service import ConversationService
from backend.shared.common.errors import ApiError
from backend.shared.contracts import contracts
from backend.shared.conversation_policy import (
    DEFAULT_POLICY,
    normalize_policy,
    policy_schema,
    validate_overrides,
)
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-cvp"


def _run(fn):
    @transactional()
    def _inner():
        return fn()

    return _inner()


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


def _mk_user(sessionmaker_) -> int:
    with sessionmaker_() as session, session.begin():
        return int(session.execute(text(
            "INSERT INTO public.sys_user (username, password_hash, display_name, "
            "status, perm_version, created_by, updated_by) "
            "VALUES (:u, 'x', 'TESTCVP user', 'ACTIVE', 1, :by, :by) "
            "RETURNING sys_user_id"
        ), {"u": f"TESTCVP-{_suffix()}", "by": OPERATOR}).scalar_one())


def _mk_session(sessionmaker_, user_id: int, assistant_ref: str | None = None) -> str:
    public_id = f"TESTCVP{_suffix()}"
    state = {"initial_message": {"assistant": assistant_ref}} if assistant_ref else {}
    with sessionmaker_() as session, session.begin():
        session.execute(text(
            "INSERT INTO session_state (public_id, user_id, mode, state_revision, "
            "dynamic_state_json, created_by, updated_by) "
            "VALUES (:p, :u, 'CHAT', 1, CAST(:state AS JSON), :by, :by)"
        ), {"p": public_id, "u": user_id, "by": OPERATOR,
            "state": json.dumps(state)})
    return public_id


def _save(**kw) -> dict:
    kw.setdefault("name", f"TESTCVP-{_suffix()}")
    kw.setdefault("capability_routes", {})
    kw.setdefault("knowledge_set_ids", [])
    kw.setdefault("tool_enabled", {})
    return _run(lambda: AssistantService().save_draft(operator=OPERATOR, **kw))


def _publish(config_id: int) -> dict:
    return _run(lambda: AssistantService().publish(config_id, operator=OPERATOR))


# ---- 1. 目录与校验 ------------------------------------------------------------
def test_policy_schema_and_validation():
    schema = policy_schema()
    keys = [field["key"] for field in schema["fields"]]
    assert keys == list(DEFAULT_POLICY)
    assert schema["session_override_fields"] == [
        "memory_enabled", "long_term_memory_enabled", "short_term_window",
    ]
    assert schema["defaults"]["short_term_window"] == 12
    assert any(layer["name"] == "assistant_default" and layer["versioned"]
               for layer in schema["layers"])

    merged = normalize_policy({"short_term_window": 20})
    assert merged["short_term_window"] == 20
    assert merged["context_token_budget"] == 8192   # 未提交字段取默认
    assert merged["retention_days"] == 180

    with pytest.raises(ApiError) as unknown:
        normalize_policy({"not_a_field": 1})
    assert unknown.value.code == "COMMON-0422"
    assert unknown.value.details["reason"] == "unknown_keys"

    for bad in ({"short_term_window": 0}, {"short_term_window": 51},
                {"memory_enabled": "true"}, {"context_token_budget": 1.5}):
        with pytest.raises(ApiError) as exc:
            normalize_policy(bad)
        assert exc.value.code == "COMMON-0422"

    with pytest.raises(ApiError) as not_session:
        validate_overrides({"context_token_budget": 4096})
    assert not_session.value.code == "COMMON-0422"
    assert not_session.value.details["reason"] == "not_session_override"


# ---- 2. 助手默认策略：保存、保留未提交字段、发布快照冻结 ------------------------
def test_assistant_policy_saved_and_frozen_in_release():
    cfg = _save(conversation_policy={
        "memory_enabled": False, "short_term_window": 20,
    })
    assert cfg["conversation_policy"]["memory_enabled"] is False
    assert cfg["conversation_policy"]["short_term_window"] == 20
    assert cfg["conversation_policy"]["summary_enabled"] is True

    # 更新时不提交 conversation_policy：保留原策略（旧客户端兼容）
    updated = _save(
        config_id=cfg["config_id"], name=cfg["name"],
        expected_revision=cfg["revision"],
    )
    assert updated["conversation_policy"] == cfg["conversation_policy"]

    # 提交部分字段：只覆盖提交项，其余保留
    updated = _save(
        config_id=cfg["config_id"], name=cfg["name"],
        expected_revision=updated["revision"],
        conversation_policy={"summary_trigger_rounds": 30},
    )
    assert updated["conversation_policy"]["summary_trigger_rounds"] == 30
    assert updated["conversation_policy"]["short_term_window"] == 20

    with pytest.raises(ApiError) as invalid:
        _save(config_id=updated["config_id"], name=updated["name"],
              expected_revision=updated["revision"],
              conversation_policy={"short_term_window": 999})
    assert invalid.value.code == "COMMON-0422"

    _publish(cfg["config_id"])
    active = _run(lambda: AssistantService().active_snapshot())
    assert active is not None
    assert active["conversation_policy"]["short_term_window"] == 20
    assert active["conversation_policy"]["memory_enabled"] is False
    assert active["conversation_policy"]["summary_trigger_rounds"] == 30


def test_new_config_without_policy_uses_defaults():
    cfg = _save()
    assert cfg["conversation_policy"] == DEFAULT_POLICY


# ---- 3. 生效策略分层 + 会话覆盖 CAS -------------------------------------------
def test_effective_policy_layers_and_session_override(sessionmaker_):
    user_id = _mk_user(sessionmaker_)
    cfg = _save(conversation_policy={
        "memory_enabled": False, "long_term_memory_enabled": False,
        "short_term_window": 20, "context_token_budget": 4096,
    })
    _publish(cfg["config_id"])
    conversation = _mk_session(sessionmaker_, user_id, cfg["public_id"])

    view = _run(lambda: ConversationService().effective_policy(conversation, user_id))
    assert view["sources"]["assistant"] == "ACTIVE_RELEASE"
    assert view["sources"]["assistant_ref"]["public_id"] == cfg["public_id"]
    assert view["policy"]["short_term_window"] == 20
    assert view["policy"]["memory_enabled"] is False
    assert view["policy"]["context_token_budget"] == 4096
    assert view["overrides"] == {}

    updated = _run(lambda: ConversationService().update_policy_overrides(
        conversation, user_id,
        {"memory_enabled": True, "short_term_window": 5},
        expected_revision=1, operator=OPERATOR,
    ))
    assert updated["state_revision"] == 2
    assert updated["policy"]["memory_enabled"] is True
    assert updated["policy"]["short_term_window"] == 5
    assert updated["policy"]["context_token_budget"] == 4096   # 会话不能覆盖
    assert updated["overrides"] == {"memory_enabled": True, "short_term_window": 5}

    with pytest.raises(ApiError) as conflict:
        _run(lambda: ConversationService().update_policy_overrides(
            conversation, user_id, {"short_term_window": 8},
            expected_revision=1, operator=OPERATOR,
        ))
    assert conflict.value.code == "COMMON-1409"

    cleared = _run(lambda: ConversationService().update_policy_overrides(
        conversation, user_id, {}, clear_keys=["memory_enabled"],
        expected_revision=2, operator=OPERATOR,
    ))
    assert cleared["state_revision"] == 3
    assert cleared["policy"]["memory_enabled"] is False   # 回落到助手默认
    assert cleared["overrides"] == {"short_term_window": 5}

    with pytest.raises(ApiError) as forbidden:
        _run(lambda: ConversationService().effective_policy(conversation, user_id + 1))
    assert forbidden.value.code == "AUTH-1403"

    with pytest.raises(ApiError) as bad_key:
        _run(lambda: ConversationService().update_policy_overrides(
            conversation, user_id, {"context_token_budget": 100},
            expected_revision=3, operator=OPERATOR,
        ))
    assert bad_key.value.code == "COMMON-0422"


def test_memory_manager_reads_policy_window(sessionmaker_):
    from backend.agent.memory.manager import MemoryManager

    user_id = _mk_user(sessionmaker_)
    cfg = _save(conversation_policy={"short_term_window": 20})
    _publish(cfg["config_id"])
    conversation = _mk_session(sessionmaker_, user_id, cfg["public_id"])
    _run(lambda: ConversationService().update_policy_overrides(
        conversation, user_id, {"short_term_window": 5},
        expected_revision=1, operator=OPERATOR,
    ))

    with sessionmaker_() as session, session.begin():
        session_id = session.execute(text(
            "SELECT session_id FROM session_state WHERE public_id = :p"
        ), {"p": conversation}).scalar_one()
        for index in range(12):
            session.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, "
                "client_message_id, created_by, updated_by) "
                "VALUES (:p, :s, 'user', :c, :client, :by, :by)"
            ), {
                "p": f"TESTCVPM{index:02d}{_suffix()}"[:26],
                "s": session_id, "c": f"消息 {index}", "by": OPERATOR,
                "client": f"TESTCVP-{index}-{_suffix()}",
            })

    contracts.bind_conversation(ConversationService())
    memory = MemoryManager(sessionmaker_)
    window = memory.short_term_window(conversation)
    assert len(window) == 5


# ---- 4. REST ----------------------------------------------------------------
def _admin_token(user_id: int) -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": user_id, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(assistant_router, prefix="/api/v1")
    app.include_router(conversation_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"assistant:manage", "agent:chat"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_policy_migration_structure(kingbase_engine):
    from sqlalchemy import inspect

    cols = {c["name"] for c in inspect(kingbase_engine).get_columns("assistant_config")}
    assert "conversation_policy_json" in cols
    assert "conversation_policy" not in cols   # 不建独立策略表/同名列


def test_policy_rest_endpoints(sessionmaker_):
    user_id = _mk_user(sessionmaker_)
    cfg = _save(conversation_policy={"short_term_window": 18})
    _publish(cfg["config_id"])
    conversation = _mk_session(sessionmaker_, user_id, cfg["public_id"])
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token(user_id)}"}

        schema = api.get("/api/v1/assistant/conversation-policy/schema", headers=hdr)
        assert schema.status_code == 200, schema.text
        assert schema.json()["data"]["defaults"]["short_term_window"] == 12

        policy = api.get(f"/api/v1/conversations/{conversation}/policy", headers=hdr)
        assert policy.status_code == 200, policy.text
        body = policy.json()["data"]
        assert body["policy"]["short_term_window"] == 18
        assert body["sources"]["assistant"] == "ACTIVE_RELEASE"

        updated = api.put(f"/api/v1/conversations/{conversation}/policy", headers=hdr,
                          json={"memory_enabled": False, "short_term_window": 4,
                                "expected_revision": body["state_revision"]})
        assert updated.status_code == 200, updated.text
        assert updated.json()["data"]["policy"]["short_term_window"] == 4

        stale = api.put(f"/api/v1/conversations/{conversation}/policy", headers=hdr,
                        json={"short_term_window": 6,
                              "expected_revision": body["state_revision"]})
        assert stale.status_code == 409
        assert stale.json()["code"] == "COMMON-1409"

        cleared = api.put(f"/api/v1/conversations/{conversation}/policy", headers=hdr,
                          json={"clear_keys": ["short_term_window"],
                                "expected_revision": updated.json()["data"]["state_revision"]})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["data"]["policy"]["short_term_window"] == 18

        no_auth = api.get(f"/api/v1/conversations/{conversation}/policy")
        assert no_auth.status_code == 401
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def test_conversation_list_title_and_message_count(sessionmaker_):
    """侧栏列表：标题取首条用户提问（压缩空白、40 字截断），并回传消息数。"""
    user_id = _mk_user(sessionmaker_)
    public_id = _mk_session(sessionmaker_, user_id)
    with sessionmaker_() as session, session.begin():
        session_id = session.execute(text(
            "SELECT session_id FROM session_state WHERE public_id = :p"
        ), {"p": public_id}).scalar_one()
        for seq, content in enumerate(["  Redis   连接数偏高怎么办  ", "顺便看看内存"], start=1):
            session.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, created_at, "
                "created_by, updated_at, updated_by) "
                "VALUES (:p, :s, 'user', :c, now(), :by, now(), :by)"
            ), {"p": f"TESTCVPMSG{_suffix()}-{seq}", "s": session_id, "c": content, "by": OPERATOR})

    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token(user_id)}"}
        listed = api.get("/api/v1/conversations?page=1&page_size=10", headers=hdr)
        assert listed.status_code == 200, listed.text
        body = listed.json()
        row = next(item for item in body["data"] if item["conversation_id"] == public_id)
        assert row["title"] == "Redis 连接数偏高怎么办"
        assert row["message_count"] == 2
        assert "first_question" not in row

        # 超长首问按 40 字截断并加省略号
        long_text = "数" * 45
        with sessionmaker_() as session, session.begin():
            session.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, created_at, "
                "created_by, updated_at, updated_by) "
                "VALUES (:p, :s, 'user', :c, now(), :by, now(), :by)"
            ), {"p": f"TESTCVPMSG{_suffix()}-3", "s": session_id, "c": long_text, "by": OPERATOR})
        # 首问仍是最早那条，标题不变；用新会话验证截断
        other = _mk_session(sessionmaker_, user_id)
        with sessionmaker_() as session, session.begin():
            sid2 = session.execute(text(
                "SELECT session_id FROM session_state WHERE public_id = :p"
            ), {"p": other}).scalar_one()
            session.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, created_at, "
                "created_by, updated_at, updated_by) "
                "VALUES (:p, :s, 'user', :c, now(), :by, now(), :by)"
            ), {"p": f"TESTCVPMSG{_suffix()}-4", "s": sid2, "c": long_text, "by": OPERATOR})
        again = api.get("/api/v1/conversations?page=1&page_size=10", headers=hdr)
        assert again.status_code == 200, again.text
        other_row = next(item for item in again.json()["data"] if item["conversation_id"] == other)
        assert other_row["title"] == "数" * 40 + "…"
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
