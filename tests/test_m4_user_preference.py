"""M4-17 长期记忆（user_preference）契约与 REST（前缀 TESTPREF）。

覆盖：表结构、CRUD、CAS、键/值校验、MemoryManager 契约委托、
运行时上下文装配（仅长期记忆开启时装载）。
"""

from __future__ import annotations

import time
import uuid

import anyio
import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from backend.core.api.v1.conversation import router as conversation_router
from backend.core.api.v1.preferences import router as preference_router
from backend.core.modules.conversation.service import ConversationService
from backend.shared.common.errors import ApiError
from backend.shared.contracts import contracts
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-pref"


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
            "VALUES (:u, 'x', 'TESTPREF user', 'ACTIVE', 1, :by, :by) "
            "RETURNING sys_user_id"
        ), {"u": f"TESTPREF-{_suffix()}", "by": OPERATOR}).scalar_one())


# ---- 1. 表结构 ---------------------------------------------------------------
def test_preference_migration_structure(kingbase_engine):
    columns = {c["name"] for c in inspect(kingbase_engine).get_columns("user_preference")}
    assert {"pref_id", "user_id", "pref_key", "value_json", "revision"} <= columns
    uniques = {u["name"] for u in inspect(kingbase_engine).get_unique_constraints("user_preference")}
    assert "ux_user_preference_user_key" in uniques


# ---- 2. Service CRUD + CAS + 校验 --------------------------------------------
def test_preference_crud_and_cas(sessionmaker_):
    user_id = _mk_user(sessionmaker_)
    svc = ConversationService()

    assert _run(lambda: svc.list_preferences(user_id)) == []

    created = _run(lambda: svc.set_preference(
        user_id, "response_style", {"tone": "concise"}, operator=OPERATOR))
    assert created["key"] == "response_style"
    assert created["value"] == {"tone": "concise"}
    assert created["revision"] == 1

    listed = _run(lambda: svc.list_preferences(user_id))
    assert [p["key"] for p in listed] == ["response_style"]
    assert _run(lambda: svc.get_preference(user_id, "response_style"))["value"] == {"tone": "concise"}

    updated = _run(lambda: svc.set_preference(
        user_id, "response_style", {"tone": "detailed"}, expected_revision=1,
        operator=OPERATOR))
    assert updated["revision"] == 2

    with pytest.raises(ApiError) as conflict:
        _run(lambda: svc.set_preference(
            user_id, "response_style", {"tone": "stale"}, expected_revision=1,
            operator=OPERATOR))
    assert conflict.value.code == "COMMON-1409"

    with pytest.raises(ApiError) as bad_key:
        _run(lambda: svc.set_preference(user_id, "bad key!", {}, operator=OPERATOR))
    assert bad_key.value.code == "COMMON-0422"

    with pytest.raises(ApiError) as bad_value:
        _run(lambda: svc.set_preference(user_id, "x", ["not", "object"], operator=OPERATOR))
    assert bad_value.value.code == "COMMON-0422"

    deleted = _run(lambda: svc.delete_preference(user_id, "response_style", expected_revision=2,
                                                 operator=OPERATOR))
    assert deleted["deleted"] is True
    assert _run(lambda: svc.list_preferences(user_id)) == []
    again = _run(lambda: svc.delete_preference(user_id, "response_style", operator=OPERATOR))
    assert again["deleted"] is False


# ---- 3. MemoryManager 经契约读写 ---------------------------------------------
def test_memory_manager_delegates_preference(sessionmaker_):
    from backend.agent.memory.manager import MemoryManager

    user_id = _mk_user(sessionmaker_)
    contracts.bind_conversation(ConversationService())
    memory = MemoryManager(sessionmaker_)

    assert memory.get_preference(user_id, "locale") is None
    memory.set_preference(user_id, "locale", {"lang": "zh-CN"})
    assert memory.get_preference(user_id, "locale") == {"lang": "zh-CN"}


# ---- 4. 上下文装配（长期记忆开启时） -----------------------------------------
def test_prompt_includes_preferences():
    from backend.agent.runtime.graph import ComposeNode, RunContext

    ctx = RunContext(
        run_pk=1, run_public_id="TESTRUN", session_public_id="TESTSESS", capability="QA",
        resolved_capability="QA", message_text="你好",
    )
    ctx.state["assistant"] = {"user_preferences": {"response_style": {"tone": "concise"}}}
    messages = anyio.run(ComposeNode()._build_messages, ctx)
    system = messages[0]["content"]
    assert "长期偏好" in system
    assert "concise" in system


# ---- 5. REST -----------------------------------------------------------------
def _token(user_id: int) -> str:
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
    app.include_router(conversation_router, prefix="/api/v1")
    app.include_router(preference_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"agent:chat"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_preference_rest_endpoints(sessionmaker_):
    user_id = _mk_user(sessionmaker_)
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_token(user_id)}"}

        empty = api.get("/api/v1/preferences", headers=hdr)
        assert empty.status_code == 200, empty.text
        assert empty.json()["data"] == []

        created = api.put("/api/v1/preferences/response_style", headers=hdr,
                          json={"value": {"tone": "concise"}})
        assert created.status_code == 200, created.text
        assert created.json()["data"]["revision"] == 1

        listed = api.get("/api/v1/preferences", headers=hdr)
        assert listed.json()["data"][0]["key"] == "response_style"

        stale = api.put("/api/v1/preferences/response_style", headers=hdr,
                        json={"value": {"tone": "stale"}, "expected_revision": 0})
        assert stale.status_code == 409
        assert stale.json()["code"] == "COMMON-1409"

        single = api.get("/api/v1/preferences/response_style", headers=hdr)
        assert single.status_code == 200
        assert single.json()["data"]["value"] == {"tone": "concise"}

        removed = api.delete("/api/v1/preferences/response_style", headers=hdr)
        assert removed.status_code == 200
        assert removed.json()["data"]["deleted"] is True

        missing = api.get("/api/v1/preferences/response_style", headers=hdr)
        assert missing.status_code == 404

        no_auth = api.get("/api/v1/preferences")
        assert no_auth.status_code == 401
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()
