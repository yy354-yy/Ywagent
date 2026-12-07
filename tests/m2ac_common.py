"""M2-AC 共享 harness（M2-AC-01/02 + M2-E2E-01；真金仓 + 真 Redis + 真 MinIO + 真 Milvus）。

- 真实绑定：composition.bind_security（权威授权解析）+ core RetrievalPort
  （检索真实绑定）+ assistant_config 契约（活动发布快照）。
- 用户/角色/会话造数：sys_user + sys_role + sys_role_permission + sys_user_role
  + sys_session（token_jti）+ resource_grant（AuthorizationService.grant）。
- 前缀 TESTASST / TESTE2E 清理；Milvus 集合随集合名删除。
"""

from __future__ import annotations

import math
import time
import uuid

import jwt as pyjwt
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.shared.common.errors import ApiError
from backend.shared.common.timeutil import utcnow

PREFIX = "TESTASST"
PREFIX_E2E = "TESTE2E"
CREATOR = "pytest-m2ac"
DIM = 32
TERMINAL = ("SUCCEEDED", "FAILED", "CANCELED", "INTERRUPTED")

REDIS_URL = "redis://192.168.27.129:16379/0"

MD_DOC = """# 运维手册

## 备份策略

核心数据库每日凌晨执行全量备份，备份窗口两小时，采用 xtrabackup 物理备份，
备份前需要确认磁盘剩余容量满足备份集大小的一点五倍以上，并提前通知值班负责人。

## 常见错误

当网关返回 ODB-2001 错误码时，表示上游数据库连接池耗尽，应检查连接池上限配置。
"""

# agent:chat + 工具/知识读权限（AG-04 工具鉴权已覆盖；本卡补数据/智能体维度验证）
CHAT_PERMS = ["agent:chat", "tool:knowledge:read", "tool:incident:read",
              "tool:metric:read", "knowledge:read"]


# ---- 确定性 TestEmbeddingPort（词项哈希袋装向量；KN 同款） ------------------------
def embed_port(texts: list[str]) -> list[list[float]]:
    from backend.core.infrastructure.search import tokenize

    vecs = []
    for t in texts:
        v = [0.0] * DIM
        for tok in tokenize(t):
            v[hash(tok) % DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        vecs.append([x / norm for x in v])
    return vecs


# ---- 清理 ---------------------------------------------------------------------
def cleanup(engine, prefixes=(PREFIX, PREFIX_E2E), collections=()) -> None:
    from backend.core.infrastructure.milvus import MilvusVectorStore

    for col in collections:
        try:
            MilvusVectorStore(col).drop_collection()
        except Exception:  # noqa: BLE001 —— Milvus 不可达时跳过集合清理
            pass
    like = [f"{p}%" for p in prefixes]
    test_session = ("public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR "
                    "user_id IN (SELECT sys_user_id FROM public.sys_user "
                    "WHERE username LIKE 'TESTE2E-first%')")
    stmts = [
        "DELETE FROM assistant_config WHERE name LIKE 'TESTASST%' OR created_by = 'pytest-m2ac'",
        "DELETE FROM prompt_version WHERE name LIKE 'TESTASST%' OR created_by = 'pytest-m2ac'",
        "DELETE FROM release_activation_history WHERE object_type = 'ASSISTANT' AND (created_by = 'pytest-m2ac' OR release_id IN (SELECT release_id FROM release_record WHERE object_type = 'ASSISTANT' AND (created_by = 'pytest-m2ac' OR snapshot_json::text LIKE '%TESTASST%')))",
        "DELETE FROM release_active_pointer WHERE object_type = 'ASSISTANT' AND (created_by = 'pytest-m2ac' OR release_id IN (SELECT release_id FROM release_record WHERE object_type = 'ASSISTANT' AND (created_by = 'pytest-m2ac' OR snapshot_json::text LIKE '%TESTASST%')))",
        "DELETE FROM release_record WHERE object_type = 'ASSISTANT' AND (created_by = 'pytest-m2ac' OR snapshot_json::text LIKE '%TESTASST%')",
        "DELETE FROM audit_log WHERE created_by = 'pytest-m2ac' OR subject_id LIKE 'TESTASST%' OR subject_id LIKE 'TESTE2E%'",
        "DELETE FROM outbox WHERE purpose = 'VECTOR_PURGE' AND (payload_json::text LIKE '%TESTASST%' OR payload_json::text LIKE '%TESTE2E%' OR created_by = 'pytest-m2ac')",
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR created_by = 'pytest-m2ac'))",
        "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR created_by = 'pytest-m2ac')",
        "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id FROM knowledge_set WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR created_by = 'pytest-m2ac') OR document_version_id IN (SELECT doc_version_id FROM document_version WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR created_by = 'pytest-m2ac')",
        "DELETE FROM document_version WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR document_id IN (SELECT doc_id FROM knowledge_document WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR created_by = 'pytest-m2ac') OR created_by = 'pytest-m2ac'",
        "DELETE FROM knowledge_set WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR created_by = 'pytest-m2ac'",
        "DELETE FROM knowledge_document WHERE public_id LIKE 'TESTASST%' OR public_id LIKE 'TESTE2E%' OR created_by = 'pytest-m2ac'",
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE business_key LIKE 'knowledge:%' OR idempotency_key LIKE 'document.process:%')",
        "DELETE FROM job WHERE business_key LIKE 'knowledge:%' OR idempotency_key LIKE 'document.process:%'",
        f"DELETE FROM tool_invocation WHERE run_id IN (SELECT run_id FROM agent_run WHERE session_id IN (SELECT session_id FROM session_state WHERE {test_session})) OR created_by = 'pytest-m2ac'",
        f"DELETE FROM agent_node_run WHERE run_id IN (SELECT run_id FROM agent_run WHERE session_id IN (SELECT session_id FROM session_state WHERE {test_session}))",
        f"DELETE FROM candidate_set WHERE session_id IN (SELECT session_id FROM session_state WHERE {test_session}) OR created_by = 'pytest-m2ac'",
        f"DELETE FROM agent_run WHERE session_id IN (SELECT session_id FROM session_state WHERE {test_session}) OR created_by = 'pytest-m2ac'",
        f"DELETE FROM message WHERE session_id IN (SELECT session_id FROM session_state WHERE {test_session}) OR created_by = 'pytest-m2ac'",
        f"DELETE FROM session_state WHERE ({test_session}) OR created_by = 'pytest-m2ac'",
        "DELETE FROM public.sys_session WHERE user_id IN (SELECT sys_user_id FROM public.sys_user WHERE username LIKE 'TESTASST%' OR username LIKE 'TESTE2E%')",        "DELETE FROM public.resource_grant WHERE created_by = 'pytest-m2ac' OR subject_id IN (SELECT sys_user_id FROM public.sys_user WHERE username LIKE 'TESTASST%' OR username LIKE 'TESTE2E%')",
        "DELETE FROM public.sys_user_role WHERE user_id IN (SELECT sys_user_id FROM public.sys_user WHERE username LIKE 'TESTASST%' OR username LIKE 'TESTE2E%')",
        "DELETE FROM public.sys_role_permission WHERE role_id IN (SELECT role_id FROM public.sys_role WHERE code LIKE 'TESTASST%' OR code LIKE 'TESTE2E%')",
        "DELETE FROM public.sys_role WHERE code LIKE 'TESTASST%' OR code LIKE 'TESTE2E%'",
        "DELETE FROM public.sys_user WHERE username LIKE 'TESTASST%' OR username LIKE 'TESTE2E%'",
        "DELETE FROM biz_no_seq WHERE prefix = 'KN'",
    ]
    with engine.begin() as conn:
        for stmt in stmts:
            table = stmt.split("FROM")[1].split("WHERE")[0].strip()
            schema_table = table.split(".", 1)[-1].strip()
            exists = conn.execute(
                text("SELECT count(*) FROM information_schema.tables "
                     "WHERE table_schema = 'public' AND table_name = :t"),
                {"t": schema_table},
            ).scalar()
            if exists:
                conn.execute(text(stmt))


# ---- fake 契约实现 -------------------------------------------------------------

class FakeModel:
    """scripted chat_stream（真检索 + 假模型；route_key 由 assistant 配置驱动）。"""

    def __init__(self) -> None:
        self.calls = 0
        self.route_keys: list = []
        self.messages: list = []
        self.chunks = ["根据", "引用作答", "完毕"]
        self.delay_s = 0.0

    async def chat_stream(self, messages, *, route_key=None, **kw):  # noqa: ANN001, ANN202
        self.calls += 1
        self.route_keys.append(route_key)
        self.messages.append(messages)
        import asyncio

        for piece in self.chunks:
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            yield piece


class FakeIncident:
    def search_incidents(self, q, run_token):  # noqa: ANN001, ANN202
        return {"total": 0, "incidents": []}

    def get_incident(self, incident_id, run_token):  # noqa: ANN001, ANN202
        return {"incident": {"incident_id": incident_id}}


class FakeMetric:
    def query_metric(self, req, run_token):  # noqa: ANN001, ANN202
        return {"total": 0, "points": []}


class DbConversation:
    """ConversationContract 的 DB-backed fake（真 message 表 + unique 幂等）。"""

    def __init__(self, sm) -> None:
        self.sm = sm

    def _session_pk(self, conn, conversation_id: str) -> int:
        pk = conn.execute(
            text("SELECT session_id FROM session_state WHERE public_id = :p"),
            {"p": conversation_id},
        ).scalar()
        if pk is None:
            raise ApiError("COMMON-0404", details={"resource": "session", "id": conversation_id})
        return int(pk)

    def append_user_message(self, conversation_id, client_message_id, content, run_id=""):  # noqa: ANN001, ANN202
        with self.sm() as s, s.begin():
            pk = self._session_pk(s, conversation_id)
            existing = s.execute(
                text("SELECT public_id FROM message WHERE session_id = :s AND client_message_id = :c"),
                {"s": pk, "c": client_message_id},
            ).scalar()
            if existing:
                return {"message_id": existing, "duplicate": True}
            pid = PREFIX + uuid.uuid4().hex[: 26 - len(PREFIX)]
            s.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, client_message_id,"
                " created_at, created_by) VALUES (:p, :s, 'user', :c, :cm, :t, :cb)"),
                {"p": pid, "s": pk, "c": content, "cm": client_message_id,
                 "t": utcnow(), "cb": CREATOR},
            )
            return {"message_id": pid, "duplicate": False}

    def append_message(self, conversation_id, role, content, run_id):  # noqa: ANN001, ANN202
        import json as _json

        with self.sm() as s, s.begin():
            pk = self._session_pk(s, conversation_id)
            pid = PREFIX + uuid.uuid4().hex[: 26 - len(PREFIX)]
            s.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, created_at, created_by)"
                " VALUES (:p, :s, :r, :c, :t, :cb)"),
                {"p": pid, "s": pk, "r": role,
                 "c": _json.dumps(content, ensure_ascii=False), "t": utcnow(), "cb": CREATOR},
            )
            return pid

    def finalize_message(self, message_id, content, status):  # noqa: ANN001, ANN202
        import json as _json

        with self.sm() as s, s.begin():
            s.execute(text("UPDATE message SET content = :c WHERE public_id = :p"),
                      {"p": message_id, "c": _json.dumps(content, ensure_ascii=False)})

    def list_messages(self, conversation_id, limit=50):  # noqa: ANN001, ANN202
        import json as _json

        with self.sm() as s:
            pk = self._session_pk(s, conversation_id)
            rows = s.execute(text(
                "SELECT role, content FROM message WHERE session_id = :s"
                " ORDER BY message_id DESC LIMIT :n"),
                {"s": pk, "n": limit},
            ).fetchall()
        return [{"role": r[0], "content": r[1]} for r in rows]


# ---- 造数助手 -------------------------------------------------------------------

def new_ks(session, name: str) -> int:
    from backend.core.modules.knowledge.models import KnowledgeSet
    from backend.shared.common.ids import new_public_id

    ks = KnowledgeSet(public_id=new_public_id(), name=name,
                      created_by=CREATOR, updated_by=CREATOR)
    session.add(ks)
    session.flush()
    return int(ks.ks_id)


def upload_and_publish(ks_id: int, collection: str, filename: str = "manual.md",
                       content: str = MD_DOC) -> int:
    """上传 + 走管道至 PUBLISHED（确定性 embed 注入；返回 doc_version_id）。"""
    from backend.core.modules.knowledge.pipeline import process_document
    from backend.core.modules.knowledge.service import KnowledgeService
    from backend.shared.persistence.base import current_session, transactional

    @transactional()
    def _upload() -> int:
        out = KnowledgeService().upload_document(
            current_session(), filename=filename, data=content.encode("utf-8"),
            knowledge_set_ids=[ks_id], created_by=CREATOR)
        return int(out["doc_version_id"])

    vid = _upload()
    assert process_document(vid, embed_fn=embed_port, collection=collection) == "PUBLISHED"
    return vid


def make_user(engine, username: str, perms: list[str]) -> tuple[int, str]:
    """sys_user + sys_role + 权限 + sys_session 一套造数；返回 (user_id, token_jti)。"""
    from backend.shared.common.ids import new_public_id

    jti = uuid.uuid4().hex
    with engine.begin() as conn:
        uid = conn.execute(text(
            "INSERT INTO public.sys_user (username, password_hash, display_name, status,"
            " perm_version, created_at, created_by, updated_at, updated_by)"
            " VALUES (:u, 'x', :u, 'ACTIVE', 1, now(), :c, now(), :c) RETURNING sys_user_id"),
            {"u": username, "c": CREATOR},
        ).scalar_one()
        role_id = conn.execute(text(
            "INSERT INTO public.sys_role (public_id, code, name, is_builtin, status,"
            " revision, created_at, created_by, updated_at, updated_by)"
            " VALUES (:p, :code, :code, false, 'ACTIVE', 1, now(), :c, now(), :c)"
            " RETURNING role_id"),
            {"p": new_public_id(), "code": username + "-ROLE", "c": CREATOR},
        ).scalar_one()
        for code in perms:
            conn.execute(text(
                "INSERT INTO public.sys_role_permission (role_id, permission_code) VALUES (:r, :p)"),
                {"r": role_id, "p": code},
            )
        conn.execute(text(
            "INSERT INTO public.sys_user_role (user_id, role_id) VALUES (:u, :r)"),
            {"u": uid, "r": role_id},
        )
        conn.execute(text(
            "INSERT INTO public.sys_session (user_id, token_jti, expires_at, created_at,"
            " created_by) VALUES (:u, :j, now() + interval '2 hours', now(), :c)"),
            {"u": uid, "j": jti, "c": CREATOR},
        )
    return int(uid), jti


def mint_token(user_id: int, jti: str) -> str:
    from backend.settings import get_settings

    return pyjwt.encode(
        {"user_id": user_id, "jti": jti, "perm_version": 0},
        get_settings().jwt_secret, algorithm="HS256",
    )


def grant_ks(user_id: int, ks_id: int | None) -> int:
    """resource_grant 授予知识集（resource_id NULL = 通配）；返回 grant_id。"""
    from backend.core.modules.authorization.service import AuthorizationService

    return AuthorizationService().grant(
        "USER", user_id, "DATA", "KNOWLEDGE_SET", resource_id=ks_id, operator=CREATOR)


def bind_real(harness) -> None:
    """真实绑定：权威授权 + 检索真实现 + assistant 活动配置契约。"""
    from backend.bootstrap.composition import _bind_agent_contracts, bind_security

    bind_security()
    _bind_agent_contracts()
    from backend.shared.security import perm_cache

    perm_cache.clear()
    harness.perm_cache = perm_cache


# ---- harness 夹具 ----------------------------------------------------------------

def make_redis():
    import redis as redis_lib

    client = redis_lib.Redis.from_url(REDIS_URL, decode_responses=True)
    client.ping()
    return client


def clean_redis(client) -> None:
    for pattern in ("lock:sess:TESTASST*", "lock:sess:TESTE2E*", "run:cancel:*",
                    "sse:run:TESTASST*", "sse:run:TESTE2E*"):
        for key in list(client.scan_iter(pattern)):
            client.delete(key)


def build_app() -> TestClient:
    from backend.agent.api.runs import agent_router
    from backend.agent.api.state import set_runtime
    from backend.agent.memory.manager import MemoryManager
    from backend.agent.runtime.runtime import AgentRuntime
    from backend.agent.sse.bus import SseBus
    from backend.agent.tools.executor import ToolExecutor, bind_default_tools, declare_default_tools
    from backend.agent.tools.registry import ToolRegistry
    from backend.core.api.v1.conversation import router as conversation_router
    from backend.core.api.v1.knowledge import router as knowledge_router

    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    executor = ToolExecutor(registry)
    memory = MemoryManager()
    runtime = AgentRuntime(bus=SseBus(), executor=executor, memory=memory)
    set_runtime(runtime)

    app = FastAPI()
    app.include_router(agent_router)
    app.include_router(knowledge_router, prefix="/api/v1")
    app.include_router(conversation_router, prefix="/api/v1")

    async def _handler(request, exc):
        from fastapi.responses import ORJSONResponse

        return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())

    app.add_exception_handler(ApiError, _handler)
    return TestClient(app)


def wait_terminal(sm, run_id: str, timeout_s: float = 20.0) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with sm() as s:
            status = s.execute(
                text("SELECT status FROM agent_run WHERE public_id = :p"), {"p": run_id},
            ).scalar()
        if status in TERMINAL:
            return str(status)
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} 未在 {timeout_s}s 内到达终态")


def pull_events(api: TestClient, session_pub: str, token: str) -> list[dict]:
    import json as _json

    got: list[dict] = []
    with api.stream(
        "GET", f"/api/v1/conversations/{session_pub}/events?after_seq=0",
        headers={"Authorization": f"Bearer {token}"},
    ) as resp:
        assert resp.status_code == 200
        event_name = None
        for line in resp.iter_lines():
            if line.startswith("event: "):
                event_name = line[len("event: "):]
            elif line.startswith("data: ") and event_name:
                got.append({"event": event_name,
                            "data": _json.loads(line[len("data: "):])})
                if event_name in ("run.completed", "run.canceled", "run.failed", "run.interrupted"):
                    break
                event_name = None
    return got


def make_session(sm, user_id: int, prefix: str = PREFIX) -> str:
    pub = prefix + "SES" + uuid.uuid4().hex[: 26 - len(prefix) - len("SES")]
    with sm() as s, s.begin():
        s.execute(text(
            "INSERT INTO session_state (public_id, user_id, mode, state_revision,"
            " created_at, created_by, updated_at) VALUES (:p, :u, 'CHAT', 1, :t, :c, :t)"),
            {"p": pub, "u": user_id, "t": utcnow(), "c": CREATOR},
        )
    return pub
