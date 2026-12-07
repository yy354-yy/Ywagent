"""M2-AG-03(部分)/04/07/08/10 + M2-SSE-02/03/04 集成测试（真金仓 + 真 Redis）。

- ModelGateway 注入 fake（scripted 增量；计数断言 retrieval 能力不调生成模型）。
- 检索注入 fake port（并行工卡在建；检索真实接入留 TODO）。
- 会话消息契约实现为 DB-backed fake（写真 message 表，client_message_id unique）。
- 前缀 TESTAG 清理；run 终态轮询等待。
"""

from __future__ import annotations

import asyncio
import time
import uuid

import jwt as pyjwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.shared import contracts
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id  # noqa: F401 —— 保持标识口径可查
from backend.shared.common.timeutil import utcnow
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

TERMINAL = ("SUCCEEDED", "FAILED", "CANCELED", "INTERRUPTED")
USER_ID = 4201


@pytest.fixture()
def redis_client():
    import redis as redis_lib

    try:
        client = redis_lib.Redis.from_url(REDIS_URL, decode_responses=True)
        client.ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Redis 不可达: {exc}")
    yield client


# ---- fake 契约实现 -----------------------------------------------------------

class AuthStore:
    """可变授权存储（撤权 = perm_version 递增）。"""

    def __init__(self) -> None:
        self.version = 1
        self.perms = frozenset({
            "agent:chat", "incident:read", "diagnosis:read",
            "tool:incident:read", "tool:evidence:read",
            "tool:knowledge:read", "tool:metric:read",
        })

    def revoke(self) -> None:
        self.version += 1

    def resolve_token(self, run_token: str) -> contracts.AuthContext:
        return contracts.AuthContext(
            user_id=USER_ID, perm_version=self.version, permission_codes=self.perms,
        )

    def snapshot(self, claims: dict) -> perm_cache.PermSnapshot:
        return perm_cache.PermSnapshot(
            user_id=int(claims["user_id"]), perm_version=int(claims.get("perm_version", 0)),
            permission_codes=self.perms,
        )


class FakeModel:
    """scripted chat_stream：块序列 + 可选节流 + 调用计数。"""

    def __init__(self) -> None:
        self.calls = 0
        self.chunks = ["根因是连接池耗尽"]
        self.delay_s = 0.0
        self.fail = False

    async def chat_stream(self, messages, *, route_key=None, **kw):
        import traceback
        self.calls += 1
        print('MODEL CALL #', self.calls)
        print(''.join(traceback.format_stack()[-8:-1]))
        if self.fail:
            raise RuntimeError("model unavailable")
        for piece in self.chunks:
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            yield piece


class FakeRetrieval:
    def __init__(self) -> None:
        self.calls = 0

    def search(self, req, run_token):
        self.calls += 1
        return {
            "citations": [{"doc_id": "DOC1", "version": 1, "page": 1, "section": "troubleshooting"}],
            "summary": f"命中 1 段（query={req.get('query')}）",
        }


FACT_CARD = {
    "incident": {
        "id": "INC-20261202-000001", "biz_no": "INC-20261202-000001",
        "status": "ACTIVE", "occurred_at": "2026-12-02T00:00:00Z",
    },
    "root_cause_status": {
        "conclusion": "SUSPECTED", "evidence_completeness": "PARTIAL",
        "review_required": True,
    },
    "candidates": [{
        "asset_id": "A1", "cause_code": "CONNECTION_PRESSURE",
        "supporting": ["E01"], "missing": ["E03"],
    }],
    "impact": {"observed": [], "potential": [], "confirmed_no": [], "unknown": []},
    "metrics": [{
        "metric_code": "db.connection_usage", "value": 96.4,
        "unit": "percent", "at": "2026-12-02T00:00:00Z",
    }],
    "tickets": [],
    "meta": {"analysis_version": 3},
}


class FakeIncident:
    def __init__(self) -> None:
        self.incidents = [{"incident_id": "INC-1", "title": "DB 高连接", "summary": "连接池耗尽"}]

    def search_incidents(self, q, run_token):
        return {"total": len(self.incidents), "incidents": self.incidents}

    def get_incident(self, incident_id, run_token):
        return {"incident": {"incident_id": incident_id, "public_id": incident_id,
                             "biz_no": "INC-20261202-000001", "status": "ACTIVE",
                             "severity": "HIGH", "asset": "db-01"}}

    def get_evidence(self, incident_id, analysis_version, run_token):
        import copy

        return {"incident_id": incident_id, "analysis_version": 3,
                "fact_card": copy.deepcopy(FACT_CARD)}


class FakeKnowledge:
    def retrieve(self, query, knowledge_set_ids, run_token):
        return {"total": 1, "chunks": [{"chunk_id": "c1"}]}


class FakeMetric:
    def query_metric(self, req, run_token):
        return {"total": 2, "points": [1, 2]}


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

    def append_user_message(self, conversation_id, client_message_id, content, run_id=""):
        with self.sm() as s, s.begin():
            pk = self._session_pk(s, conversation_id)
            existing = s.execute(
                text("SELECT public_id FROM message WHERE session_id = :s AND client_message_id = :c"),
                {"s": pk, "c": client_message_id},
            ).scalar()
            if existing:
                return {"message_id": existing, "duplicate": True}
            pid = "TESTAG" + uuid.uuid4().hex[:20]
            s.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, client_message_id,"
                " created_at, created_by) VALUES (:p, :s, 'user', :c, :cm, :t, 'pytest-m2ag')"),
                {"p": pid, "s": pk, "c": content, "cm": client_message_id, "t": utcnow()},
            )
            return {"message_id": pid, "duplicate": False}

    def append_message(self, conversation_id, role, content, run_id):
        import json as _json

        with self.sm() as s, s.begin():
            pk = self._session_pk(s, conversation_id)
            pid = "TESTAG" + uuid.uuid4().hex[:20]
            s.execute(text(
                "INSERT INTO message (public_id, session_id, role, content, created_at, created_by)"
                " VALUES (:p, :s, :r, :c, :t, 'pytest-m2ag')"),
                {"p": pid, "s": pk, "r": role, "c": _json.dumps(content, ensure_ascii=False), "t": utcnow()},
            )
            return pid

    def finalize_message(self, message_id, content, status):
        import json as _json

        with self.sm() as s, s.begin():
            s.execute(text(
                "UPDATE message SET content = :c WHERE public_id = :p"),
                {"p": message_id, "c": _json.dumps(content, ensure_ascii=False)},
            )

    def list_messages(self, conversation_id, limit=50):

        with self.sm() as s:
            pk = self._session_pk(s, conversation_id)
            rows = s.execute(text(
                "SELECT role, content FROM message WHERE session_id = :s"
                " ORDER BY message_id DESC LIMIT :n"),
                {"s": pk, "n": limit},
            ).fetchall()
        return [{"role": r[0], "content": r[1]} for r in rows]


# ---- 夹具 ---------------------------------------------------------------------

REDIS_URL = "redis://192.168.27.129:16379/0"

CLEANUP_STMTS = [
    "DELETE FROM tool_invocation WHERE run_id IN (SELECT run_id FROM agent_run WHERE session_id IN (SELECT session_id FROM session_state WHERE public_id LIKE 'TESTAG%') OR created_by = 'pytest-m2ag')",
    "DELETE FROM agent_node_run WHERE run_id IN (SELECT run_id FROM agent_run WHERE session_id IN (SELECT session_id FROM session_state WHERE public_id LIKE 'TESTAG%') OR created_by = 'pytest-m2ag')",
    "DELETE FROM candidate_set WHERE session_id IN (SELECT session_id FROM session_state WHERE public_id LIKE 'TESTAG%') OR created_by = 'pytest-m2ag'",
    "DELETE FROM agent_run WHERE session_id IN (SELECT session_id FROM session_state WHERE public_id LIKE 'TESTAG%') OR created_by = 'pytest-m2ag'",
    "DELETE FROM message WHERE session_id IN (SELECT session_id FROM session_state WHERE public_id LIKE 'TESTAG%') OR created_by = 'pytest-m2ag'",
    "DELETE FROM session_state WHERE public_id LIKE 'TESTAG%' OR created_by = 'pytest-m2ag'",
]


@pytest.fixture()
def env(sessionmaker_, redis_client, monkeypatch):
    import redis as redis_lib

    from backend.agent.api.runs import agent_router
    from backend.agent.api.state import set_runtime
    from backend.agent.memory.manager import MemoryManager
    from backend.agent.runtime.runtime import AgentRuntime
    from backend.agent.sse.bus import SseBus
    from backend.agent.tools.executor import ToolExecutor, bind_default_tools, declare_default_tools
    from backend.agent.tools.registry import ToolRegistry

    client = redis_lib.Redis.from_url(REDIS_URL, decode_responses=True)
    # 前置清理
    with sessionmaker_() as s, s.begin():
        for stmt in CLEANUP_STMTS:
            s.execute(text(stmt))
    for key in list(client.scan_iter("lock:sess:TESTAG*")) + list(client.scan_iter("run:cancel:*")) + list(client.scan_iter("sse:run:TESTAG*")):
        client.delete(key)

    store = AuthStore()
    model, retrieval = FakeModel(), FakeRetrieval()
    contracts.bind_authorization(store.resolve_token)
    contracts.bind_contract_impl("retrieval", retrieval)
    contracts.bind_contract_impl("model", model)
    contracts.bind_contract_impl("incident", FakeIncident())
    contracts.bind_contract_impl("knowledge", FakeKnowledge())
    contracts.bind_contract_impl("metric", FakeMetric())
    contracts.bind_contract_impl("conversation", DbConversation(sessionmaker_))
    set_authorization_resolver(store.snapshot)
    perm_cache.clear()

    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    executor = ToolExecutor(registry, sessionmaker_)
    memory = MemoryManager(sessionmaker_, client)
    bus = SseBus(redis_client=client, ttl_s=600)
    runtime = AgentRuntime(sessionmaker_, bus, executor, memory, client)
    set_runtime(runtime)

    from backend.shared.common.errors import ApiError as _ApiError

    app = FastAPI()
    app.include_router(agent_router)

    async def _handler(request, exc):
        from fastapi.responses import ORJSONResponse

        return ORJSONResponse(status_code=exc.status_code, content=exc.envelope())

    app.add_exception_handler(_ApiError, _handler)
    api = TestClient(app)

    def make_session() -> str:
        pub = "TESTAGSES" + uuid.uuid4().hex[:17]
        with sessionmaker_() as s, s.begin():
            s.execute(text(
                "INSERT INTO session_state (public_id, user_id, mode, state_revision,"
                " created_at, created_by, updated_at) VALUES (:p, :u, 'CHAT', 1, :t, 'pytest-m2ag', :t)"),
                {"p": pub, "u": USER_ID, "t": utcnow()},
            )
        return pub

    def token(perm_version: int | None = None) -> str:
        from backend.settings import get_settings

        return pyjwt.encode(
            {"user_id": USER_ID, "perm_version": perm_version or store.version},
            get_settings().jwt_secret, algorithm="HS256",
        )

    def wait_terminal(run_id: str, timeout_s: float = 15.0) -> str:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with sessionmaker_() as s:
                status = s.execute(
                    text("SELECT status FROM agent_run WHERE public_id = :p"), {"p": run_id},
                ).scalar()
            if status in TERMINAL:
                return status
            time.sleep(0.1)
        raise AssertionError(f"run {run_id} 未在 {timeout_s}s 内到达终态")

    def send(session: str, body: dict):
        return api.post(
            f"/api/v1/conversations/{session}/messages",
            json=body, headers={"Authorization": f"Bearer {token()}"},
        )

    def events(session: str, run_id: str) -> list[dict]:
        got: list[dict] = []
        with api.stream(
            "GET", f"/api/v1/conversations/{session}/events?after_seq=0",
            headers={"Authorization": f"Bearer {token()}"},
        ) as resp:
            assert resp.status_code == 200
            event_name = None
            for line in resp.iter_lines():
                if line.startswith("event: "):
                    event_name = line[len("event: "):]
                elif line.startswith("data: ") and event_name:
                    import json as _json

                    got.append({"event": event_name, "data": _json.loads(line[len("data: "):])})
                    if event_name in ("run.completed", "run.canceled", "run.failed", "run.interrupted"):
                        break
                    event_name = None
        return got

    env = type("Env", (), {})()
    env.sm, env.redis, env.store, env.model, env.retrieval = sessionmaker_, client, store, model, retrieval
    env.runtime, env.memory, env.bus, env.api = runtime, memory, bus, api
    env.make_session, env.token, env.wait_terminal, env.send, env.events = (
        make_session, token, wait_terminal, send, events)
    yield env

    with sessionmaker_() as s, s.begin():
        for stmt in CLEANUP_STMTS:
            s.execute(text(stmt))
    for key in list(client.scan_iter("lock:sess:TESTAG*")) + list(client.scan_iter("run:cancel:*")) + list(client.scan_iter("sse:run:TESTAG*")):
        client.delete(key)
    perm_cache.clear()


# ---- 用例 ---------------------------------------------------------------------

def _send(env, session: str, capability: str, client_message_id: str, message: str = "数据库连不上"):
    resp = env.send(session, {
        "message": message, "client_message_id": client_message_id, "capability": capability,
    })
    assert resp.status_code == 202, resp.text
    return resp.json()


def test_capability_routing(env):
    """四能力路由：RETRIEVAL 不调生成模型（测试锚点）；QA/GENERATION 调；RCA 事实卡先行。"""
    base = int(time.time() * 1000)

    # retrieval：纯检索，不调模型
    s1 = env.make_session()
    r = _send(env, s1, "RETRIEVAL", f"cm-{base}-1")
    assert env.wait_terminal(r["run_id"]) == "SUCCEEDED"
    evs = env.events(s1, r["run_id"])
    assert evs[0]["event"] == "run.started"
    assert "run.completed" in [e["event"] for e in evs]
    assert env.model.calls == 0 and env.retrieval.calls == 1

    # qa：检索 + 模型流式
    m0 = env.model.calls
    r0 = env.retrieval.calls
    s2 = env.make_session()
    r = _send(env, s2, "QA", f"cm-{base}-2")
    env.wait_terminal(r["run_id"])
    env.events(s2, r["run_id"])
    assert env.model.calls == m0 + 1 and env.retrieval.calls == r0 + 1

    # generation：直达 compose，无检索
    r1 = env.retrieval.calls
    s3 = env.make_session()
    r = _send(env, s3, "GENERATION", f"cm-{base}-3")
    env.wait_terminal(r["run_id"])
    assert env.retrieval.calls == r1

    # rca：唯一对象 → factcard → 自主取证（含一次续步判定模型调用）→ compose（模型）
    m1 = env.model.calls
    s4 = env.make_session()
    r = _send(env, s4, "RCA", f"cm-{base}-4")
    env.wait_terminal(r["run_id"])
    evs = env.events(s4, r["run_id"])
    names = [e["event"] for e in evs]
    assert "evidence.ready" in names and "tool.completed" in names
    # RCA v2：plan_execute 含续步判定调用 + compose 解释调用 → 共 2 次
    assert env.model.calls == m1 + 2


def _events(evs: list[dict], name: str) -> list[dict]:
    return [e for e in evs if e["event"] == name]


def test_smalltalk_skips_retrieval(env):
    """寒暄/身份类问题不检索：不出引用、仍由模型回答（retrieval.calls 不增）。"""

    # 纯函数边界：短问跳过，带业务内容照常检索
    from backend.agent.runtime.graph import needs_retrieval

    assert needs_retrieval("你是谁") is False
    assert needs_retrieval("您好！") is False
    assert needs_retrieval("你能做什么？") is False
    assert needs_retrieval("你是谁配置的告警接收人") is True
    assert needs_retrieval("数据库连不上") is True
    assert needs_retrieval("你能做什么，顺便查一下数据库连接数") is True

    base = int(time.time() * 1000)
    r0 = env.retrieval.calls
    m0 = env.model.calls
    s = env.make_session()
    resp = _send(env, s, "QA", f"cm-{base}-st", "你是谁")
    assert env.wait_terminal(resp["run_id"]) == "SUCCEEDED"
    evs = env.events(s, resp["run_id"])
    names = [e["event"] for e in evs]
    assert env.retrieval.calls == r0 and env.model.calls == m0 + 1
    assert "citations.ready" not in names
    assert "run.completed" in names


def test_rca_fact_card_backend_rendered(env):
    """AG-09：事实卡由后端 DTO 渲染，先于解释返回；模型编造根因不改写事实卡。"""
    s = env.make_session()
    r = _send(env, s, "RCA", f"cm-{int(time.time()*1000)}-fc")
    assert env.wait_terminal(r["run_id"]) == "SUCCEEDED"
    evs = env.events(s, r["run_id"])
    ready = _events(evs, "evidence.ready")
    assert ready, [e["event"] for e in evs]
    card = ready[0]["data"]["fact_card"]
    # 事实卡来自后端诊断 DTO（非 incident.get 的事件摘要）
    assert card["root_cause_status"]["conclusion"] == "SUSPECTED"
    assert card["root_cause_status"]["evidence_completeness"] == "PARTIAL"
    assert card["candidates"][0]["cause_code"] == "CONNECTION_PRESSURE"
    assert card["metrics"][0]["metric_code"] == "db.connection_usage"
    # evidence.ready 早于任何 text.delta（事实卡先出）
    names = [e["event"] for e in evs]
    if "text.delta" in names:
        assert names.index("evidence.ready") < names.index("text.delta")

    # 默认模型文本「根因是连接池耗尽」命中确定性规则 → 回退摘要，事实卡不变
    done = _events(evs, "run.completed")[0]["data"]
    assert done["explanation"] == {"mode": "FALLBACK_SUMMARY", "violation_recorded": True}
    text = "".join(e["data"]["text"] for e in _events(evs, "text.delta"))
    assert "初步分析" in text  # 回退说明已改为排查方向报告（2026-12-07）
    assert "根因是" not in text
    # 事实卡内容与后端 DTO 一致（模型输出不可能改写）
    assert card["incident"]["biz_no"] == "INC-20261202-000001"


def test_rca_valid_explanation_llm_mode(env):
    """AG-09：解释通过可判定校验 → LLM 模式，violation_recorded=false。"""
    env.model.chunks = ["连接池使用率 96.4%，候选根因包含连接池耗尽，见 [E01]。"]
    s = env.make_session()
    r = _send(env, s, "RCA", f"cm-{int(time.time()*1000)}-ok")
    assert env.wait_terminal(r["run_id"]) == "SUCCEEDED"
    evs = env.events(s, r["run_id"])
    done = _events(evs, "run.completed")[0]["data"]
    assert done["explanation"] == {"mode": "LLM", "violation_recorded": False}
    text = "".join(e["data"]["text"] for e in _events(evs, "text.delta"))
    assert "96.4%" in text and "[E01]" in text


def test_rca_model_unavailable_falls_back(env):
    """AG-09：模型不可用 → 事实卡照常返回，解释回退摘要，run 正常结束。"""
    env.model.fail = True
    s = env.make_session()
    r = _send(env, s, "RCA", f"cm-{int(time.time()*1000)}-mu")
    assert env.wait_terminal(r["run_id"]) == "SUCCEEDED"
    evs = env.events(s, r["run_id"])
    assert _events(evs, "evidence.ready")
    done = _events(evs, "run.completed")[0]["data"]
    assert done["explanation"] == {"mode": "FALLBACK_SUMMARY", "violation_recorded": True}
    text = "".join(e["data"]["text"] for e in _events(evs, "text.delta"))
    assert "初步分析" in text


def test_sse_event_sequence_monotonic(env):
    """SSE 全事件序列与 seq 单调（07 §4）。"""
    s = env.make_session()
    r = _send(env, s, "QA", f"cm-{int(time.time()*1000)}-seq")
    env.wait_terminal(r["run_id"])
    evs = env.events(s, r["run_id"])
    seqs = [e["data"]["sequence"] for e in evs]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert seqs[0] == 1
    names = [e["event"] for e in evs]
    assert names[0] == "run.started" and names[-1] == "run.completed"
    assert "node.started" in names and "node.completed" in names
    assert "text.delta" in names
    for e in evs:  # 通用字段
        assert e["data"]["run_id"] == r["run_id"]


def test_sse_last_event_id_resume(env):
    """Last-Event-ID: N → 从 N+1 起续传。"""
    s = env.make_session()
    r = _send(env, s, "GENERATION", f"cm-{int(time.time()*1000)}-le")
    env.wait_terminal(r["run_id"])
    full = env.events(s, r["run_id"])
    assert len(full) >= 3
    # 从 seq=1 之后续传
    got: list[dict] = []
    with env.api.stream(
        "GET", f"/api/v1/conversations/{s}/events",
        headers={"Authorization": f"Bearer {env.token()}", "Last-Event-ID": "1"},
    ) as resp:
        for line in resp.iter_lines():
            if line.startswith("id: "):
                got.append(int(line[len("id: "):]))
            elif line.startswith("event: run."):
                break
    assert got and got[0] == 2
    assert got == sorted(got)


def test_run_details_nodes_tools_evidence(env):
    """GET /runs/{id}：节点 / 工具 / 事实卡 / 引用齐备，供运行抽屉复盘。"""
    s = env.make_session()
    r = _send(env, s, "RCA", f"cm-{int(time.time()*1000)}-det")
    assert env.wait_terminal(r["run_id"]) == "SUCCEEDED"
    resp = env.api.get(
        f"/api/v1/runs/{r['run_id']}",
        headers={"Authorization": f"Bearer {env.token()}"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["run_id"] == r["run_id"] and data["status"] == "SUCCEEDED"
    assert data["nodes"] and all({"node_id", "status"} <= set(node) for node in data["nodes"])
    assert data["tools"] and data["tools"][0]["tool_name"]
    assert data["fact_card"]["incident"]["biz_no"] == "INC-20261202-000001"
    assert data["fact_card"]["root_cause_status"]["conclusion"] == "SUSPECTED"

    # QA：引用随详情返回（doc_id/doc_name/version）
    s2 = env.make_session()
    r2 = _send(env, s2, "QA", f"cm-{int(time.time()*1000)}-det-cite")
    assert env.wait_terminal(r2["run_id"]) == "SUCCEEDED"
    detail2 = env.api.get(
        f"/api/v1/runs/{r2['run_id']}",
        headers={"Authorization": f"Bearer {env.token()}"},
    ).json()["data"]
    assert detail2["fact_card"] is None
    assert detail2["citations"] and detail2["citations"][0]["doc_id"]


def test_client_message_id_idempotent(env):
    """client_message_id 幂等：重复提交返回原消息，不重复执行。"""
    s = env.make_session()
    cm = f"cm-{int(time.time()*1000)}-idem"
    first = _send(env, s, "QA", cm)
    env.wait_terminal(first["run_id"])
    with env.sm() as ses:
        n_runs = ses.execute(text(
            "SELECT count(*) FROM agent_run WHERE session_id IN"
            " (SELECT session_id FROM session_state WHERE public_id = :p)"), {"p": s},
        ).scalar()
    second = _send(env, s, "QA", cm)
    assert second["duplicate"] is True and second["run_id"] is None
    assert second["message_id"] == first["message_id"]
    with env.sm() as ses:
        n_runs2 = ses.execute(text(
            "SELECT count(*) FROM agent_run WHERE session_id IN"
            " (SELECT session_id FROM session_state WHERE public_id = :p)"), {"p": s},
        ).scalar()
    assert n_runs == 1 and n_runs2 == 1


def test_session_serial_lock(env):
    """串行锁互斥：持锁期间新消息 → AGENT-1002 409。"""
    s = env.make_session()
    tok = env.memory.acquire_session_lock(s)
    try:
        resp = env.send(s, {"message": "x", "client_message_id": f"cm-{int(time.time()*1000)}-lk", "capability": "QA"})
        assert resp.status_code == 409
        assert resp.json()["code"] == "AGENT-1002"
    finally:
        env.memory.release_session_lock(s, tok)


def test_session_lock_ttl_and_renew(env):
    """会话锁 TTL=30s、每 10s 续租、token 不匹配不续租/不误删（04 §11）。"""
    s = env.make_session()
    tok = env.memory.acquire_session_lock(s)
    key = f"lock:sess:{s}"
    try:
        ttl1 = env.redis.pttl(key)
        assert 0 < ttl1 <= 30_000
        assert env.memory.renew_session_lock(s, tok) is True
        assert env.redis.pttl(key) > 25_000
        assert env.memory.renew_session_lock(s, "other-token") is False
        assert env.redis.get(key) == tok  # 他人续租失败不改写
    finally:
        env.memory.release_session_lock(s, tok)
    assert env.redis.get(key) is None


def test_candidate_set_flow(env):
    """候选快照：创建 → candidates.ready → 选择开新 run → 重复选择幂等 → 过期拒绝。"""
    from datetime import timedelta

    s = env.make_session()
    env.model.calls = 0
    # 让 incident.search 返回两条
    incident_impl = contracts.contract_impl("incident")
    incident_impl.incidents = [
        {"incident_id": "INC-A", "title": "A", "summary": "a"},
        {"incident_id": "INC-B", "title": "B", "summary": "b"},
    ]
    r = _send(env, s, "RCA", f"cm-{int(time.time()*1000)}-cs")
    env.wait_terminal(r["run_id"])
    evs = env.events(s, r["run_id"])
    cand = [e for e in evs if e["event"] == "candidates.ready"]
    assert cand, [e["event"] for e in evs]
    cs_id = cand[0]["data"]["candidate_set_id"]
    assert len(cand[0]["data"]["options"]) == 2
    assert env.model.calls == 0  # 候选分支不调模型
    with env.sm() as ses:
        row = ses.execute(text(
            "SELECT resolved_index, options_json FROM candidate_set WHERE public_id = :p"),
            {"p": cs_id}).one()
    assert row[0] is None and len(row[1]) == 2

    # 选择 index 0 → 开新 run（模型被调用，factcard 带入已解析对象）
    sel = env.api.post(
        f"/api/v1/candidate-sets/{cs_id}/select", json={"index": 0},
        headers={"Authorization": f"Bearer {env.token()}"},
    )
    assert sel.status_code == 200, sel.text
    new_run = sel.json()["run_id"]
    assert new_run and env.wait_terminal(new_run) == "SUCCEEDED"
    m_after_select = env.model.calls
    assert m_after_select >= 1

    # 重复选择同一 cs 同 index → 返回已 resolved 结果，不重复执行
    sel2 = env.api.post(
        f"/api/v1/candidate-sets/{cs_id}/select", json={"index": 0},
        headers={"Authorization": f"Bearer {env.token()}"},
    )
    assert sel2.json()["duplicate"] is True and sel2.json()["run_id"] == new_run
    assert env.model.calls == m_after_select

    # 过期拒绝：插入一条已过期候选
    pub = "TESTAGCS" + uuid.uuid4().hex[:18]
    with env.sm() as ses, ses.begin():
        sess_pk = ses.execute(text(
            "SELECT session_id FROM session_state WHERE public_id = :p"), {"p": s}).scalar()
        ses.execute(text(
            "INSERT INTO candidate_set (public_id, biz_no, session_id, kind, options_json,"
            " expires_at, created_at, created_by, updated_at)"
            " VALUES (:p, 'CS-TEST-000001', :s, 'SELECT_INCIDENT', :o, :e, :t, 'pytest-m2ag', :t)"),
            {"p": pub, "s": sess_pk, "o": '[{"index":0,"label":"x","required_permissions":[]}]',
             "e": utcnow() - timedelta(seconds=1), "t": utcnow()},
        )
    sel3 = env.api.post(
        f"/api/v1/candidate-sets/{pub}/select", json={"index": 0},
        headers={"Authorization": f"Bearer {env.token()}"},
    )
    assert sel3.status_code == 410
    assert sel3.json()["code"] == "AGENT-1410"


def test_revocation_mid_run(env):
    """撤权中停：perm_version 变更 → run.canceled reason=PERMISSION_REVOKED。"""
    s = env.make_session()
    env.model.chunks = ["第一段", "第二段", "第三段"]
    env.model.delay_s = 0.4

    bumped = {"done": False}

    original_chat_stream = env.model.chat_stream

    async def bumping_chat_stream(messages, **kw):
        first = True
        async for piece in original_chat_stream(messages, **kw):
            yield piece
            if first and not bumped["done"]:
                bumped["done"] = True
                env.store.revoke()  # 撤权：递增 perm_version
            first = False

    env.model.chat_stream = bumping_chat_stream  # type: ignore[method-assign]

    r = _send(env, s, "QA", f"cm-{int(time.time()*1000)}-rv")
    assert env.wait_terminal(r["run_id"]) == "CANCELED"
    with env.sm() as ses:
        reason = ses.execute(text(
            "SELECT cancel_reason FROM agent_run WHERE public_id = :p"), {"p": r["run_id"]}).scalar()
    assert reason == "PERMISSION_REVOKED"
    evs = env.events(s, r["run_id"])
    canceled = [e for e in evs if e["event"] == "run.canceled"]
    assert canceled and canceled[0]["data"]["reason"] == "PERMISSION_REVOKED"


def test_cancel_cooperative_exit(env):
    """cancel 协作退出：检查点观测 → CANCELED reason=USER。"""
    s = env.make_session()
    env.model.chunks = ["a", "b", "c", "d", "e", "f"]
    env.model.delay_s = 0.4
    r = _send(env, s, "GENERATION", f"cm-{int(time.time()*1000)}-cx")
    time.sleep(0.8)  # 让 run 跑起来
    resp = env.api.post(
        f"/api/v1/runs/{r['run_id']}/cancel", json=None,
        headers={"Authorization": f"Bearer {env.token()}"},
    )
    assert resp.status_code == 200
    assert env.wait_terminal(r["run_id"]) == "CANCELED"
    with env.sm() as ses:
        reason = ses.execute(text(
            "SELECT cancel_reason FROM agent_run WHERE public_id = :p"), {"p": r["run_id"]}).scalar()
    assert reason == "USER"
    evs = env.events(s, r["run_id"])
    assert next(e for e in evs if e["event"] == "run.canceled")["data"]["reason"] == "USER"


def test_tool_forbidden_audited(env, sessionmaker_):
    """工具越权 403 + 审计 tool_invocation DENIED。"""
    store = AuthStore()
    store.perms = frozenset({"agent:chat"})  # 缺 tool:incident:read
    contracts.bind_authorization(store.resolve_token)
    try:
        # 造一条 run 以承载 tool_invocation 审计（run_id 非空列）
        with sessionmaker_() as ses, ses.begin():
            sess_pk = ses.execute(text(
                "SELECT session_id FROM session_state WHERE public_id LIKE 'TESTAG%' LIMIT 1"
            )).scalar()
            if sess_pk is None:
                pub = "TESTAGSES" + uuid.uuid4().hex[:17]
                ses.execute(text(
                    "INSERT INTO session_state (public_id, user_id, state_revision, created_at,"
                    " created_by, updated_at) VALUES (:p, :u, 1, :t, 'pytest-m2ag', :t)"),
                    {"p": pub, "u": USER_ID, "t": utcnow()})
                sess_pk = ses.execute(text(
                    "SELECT session_id FROM session_state WHERE public_id = :p"), {"p": pub}).scalar()
            ses.execute(text(
                "INSERT INTO agent_run (public_id, biz_no, session_id, capability, status,"
                " perm_version, created_at, created_by, updated_at)"
                " VALUES ('TESTAGRUN1', 'RN-19700101-000001', :s, 'QA', 'RUNNING', 1, :t,"
                " 'pytest-m2ag', :t)"),
                {"s": sess_pk, "t": utcnow()})
            run_pk = ses.execute(text(
                "SELECT run_id FROM agent_run WHERE public_id = 'TESTAGRUN1'")).scalar()
        with pytest.raises(ApiError) as ei:
            asyncio.run(env.runtime.executor.execute(
                "incident.search", {"q": {"text": "x"}}, "token", run_id=int(run_pk)))
        assert ei.value.code == "AUTH-1403"
        with sessionmaker_() as ses:
            row = ses.execute(text(
                "SELECT status, error_code FROM tool_invocation WHERE run_id = :r"
                " ORDER BY invocation_id DESC LIMIT 1"), {"r": int(run_pk)},
            ).fetchone()
        assert row[0] == "DENIED" and row[1] == "AUTH-1403"
    finally:
        contracts.bind_authorization(env.store.resolve_token)
