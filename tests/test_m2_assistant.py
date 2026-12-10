"""M2-AC-01/02 集成单测（真金仓 + 真 Redis + 真 MinIO + 真 Milvus；TESTASST 前缀清理）。

覆盖：
- AC-01 assistant_config REST：PUT config 草稿 / POST publish（release_record(ASSISTANT)
  快照 + 指针切换）/ GET active（无活动发布 → data null）；重复发布旧版本 SUPERSEDED。
- 检索真实绑定：composition 绑定 core RetrievalPort 后，QA 能力对话引用命中
  （citations.ready 携带文档引用）；embedding 未配置时向量通道降级（degraded
  标注），精确/关键词通道仍可命中。
- AC-02 数据维度：检索范围 = assistant_config.knowledge_set_ids ∩ 用户
  resource_grant(KNOWLEDGE_SET) 授权（通配/收缩/未授权三态）。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests import m2ac_common as common

pytestmark = pytest.mark.usefixtures("kingbase_engine")


@pytest.fixture(autouse=True)
def _cleanup(kingbase_engine):
    collections: list[str] = []
    yield collections
    common.cleanup(kingbase_engine, collections=collections)


@pytest.fixture()
def collection(_cleanup) -> str:
    name = f"embed_TESTASST_{uuid.uuid4().hex[:10]}"
    _cleanup.append(name)
    return name


def _new_collection(_cleanup) -> str:
    name = f"embed_TESTASST_{uuid.uuid4().hex[:10]}"
    _cleanup.append(name)
    return name


# ---- AC-01 REST：草稿/发布/活动快照 ----------------------------------------------
ALL_CODES = frozenset({"assistant:manage", "knowledge:manage", "knowledge:read"})


@pytest.fixture()
def client(monkeypatch):
    from fastapi.responses import JSONResponse

    from backend.core.api.v1.router import api_v1_router
    from backend.shared.common.errors import ApiError
    from backend.shared.security import deps as deps_mod
    from backend.shared.security.deps import AuthContext

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990001, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990001, username="TESTASST-op", permission_codes=ALL_CODES),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


def test_assistant_config_rest_flow(client, sessionmaker_, monkeypatch) -> None:
    from backend.core.modules.release.service import ReleaseService
    from backend.shared.persistence.base import transactional

    # 真实路由键（capability_routes 护栏要求 route_key 存在且启用）
    route_tag = uuid.uuid4().hex[:8]
    with sessionmaker_() as s, s.begin():
        # 历史残留清理（按 FK 逆序：usage_log → route → config → provider）
        s.execute(text(
            "DELETE FROM public.usage_log WHERE config_id IN "
            "(SELECT config_id FROM public.model_config WHERE model_name = 'TESTROUTE-model')"))
        s.execute(text(
            "DELETE FROM public.model_route WHERE config_id IN "
            "(SELECT config_id FROM public.model_config WHERE model_name = 'TESTROUTE-model') "
            "OR route_key IN ('ROUTE_QA','ROUTE_RCA','ROUTE_QA_V2')"))
        s.execute(text(
            "DELETE FROM public.model_config WHERE model_name = 'TESTROUTE-model'"))
        s.execute(text(
            "DELETE FROM public.model_provider WHERE name LIKE 'TESTROUTE-provider%'"))
        pid = s.execute(text(
            "INSERT INTO public.model_provider (name, base_url, enabled, "
            "created_by, updated_by) VALUES (:n, 'http://test', "
            "true, 'test', 'test') RETURNING provider_id"),
            {"n": "TESTROUTE-provider-" + route_tag}).scalar_one()
        cid_r = s.execute(text(
            "INSERT INTO public.model_config (provider_id, model_name, "
            "capability, enabled, created_by, updated_by) "
            "VALUES (:provider, 'TESTROUTE-model', 'CHAT', true, 'test', 'test') "
            "RETURNING config_id"), {"provider": pid}).scalar_one()
        for rk in ("ROUTE_QA", "ROUTE_RCA", "ROUTE_QA_V2"):
            s.execute(text(
                "INSERT INTO public.model_route (capability, route_key, "
                "config_id, enabled, created_by, updated_by) "
                "VALUES ('CHAT', :rk, :cfg, true, 'test', 'test')"),
                {"rk": rk, "cfg": cid_r})

    # 真实知识集（发布校验引用存在；TESTASST 前缀由 conftest 清理）
    with sessionmaker_() as s, s.begin():
        ks_a = int(common.new_ks(s, f"TESTASST-ks-a-{uuid.uuid4().hex[:6]}"))
        ks_b = int(common.new_ks(s, f"TESTASST-ks-b-{uuid.uuid4().hex[:6]}"))

    # 草稿保存（新建）
    resp = client.put("/api/v1/assistant/config", json={
        "name": "TESTASST-cfg-1",
        "capability_routes": {"QA": "ROUTE_QA", "RCA": "ROUTE_RCA"},
        "knowledge_set_ids": [ks_a, ks_b],
        "tool_enabled": {"knowledge.search": True},
        "prompt_template_ref": None,
    }, headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200, resp.text
    cfg = resp.json()["data"]
    assert cfg["status"] == "DRAFT" and cfg["knowledge_set_ids"] == [ks_a, ks_b]
    cid = cfg["config_id"]

    # 未发布 → 活动快照不是本次配置（真实库可能已有其他活动发布）
    resp = client.get("/api/v1/assistant/active", headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200
    assert (resp.json()["data"] or {}).get("config_id") != cid

    # 发布：release_record(ASSISTANT) 快照 + 指针切换 + 激活历史
    resp = client.post("/api/v1/assistant/publish", json={"config_id": cid},
                       headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200, resp.text
    pub = resp.json()["data"]
    assert pub["status"] == "PUBLISHED" and pub["release"]["status"] == "PUBLISHED"

    resp = client.get("/api/v1/assistant/active", headers={"Authorization": "Bearer t"})
    active = resp.json()["data"]
    assert active["name"] == "TESTASST-cfg-1"
    assert active["capability_routes"] == {"QA": "ROUTE_QA", "RCA": "ROUTE_RCA"}
    assert active["knowledge_set_ids"] == [ks_a, ks_b]
    assert active["release_record_id"] == pub["release"]["public_id"]

    # 再保存再发布 → 旧 release SUPERSEDED，指针指向新版本
    resp = client.put("/api/v1/assistant/config", json={
        "name": "TESTASST-cfg-1", "capability_routes": {"QA": "ROUTE_QA_V2"},
        "knowledge_set_ids": [ks_a], "tool_enabled": {}, "config_id": cid,
    }, headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200
    resp = client.post("/api/v1/assistant/publish", json={"config_id": cid},
                       headers={"Authorization": "Bearer t"})
    assert resp.status_code == 200

    @transactional()
    def _releases():
        from backend.shared.persistence.base import current_session

        rows = current_session().execute(text(
            "SELECT version, status FROM release_record WHERE object_type = 'ASSISTANT'"
            " AND snapshot_json::text LIKE '%TESTASST-cfg-1%' ORDER BY version")).all()
        return [tuple(r) for r in rows]

    releases = _releases()
    assert releases == [(1, "SUPERSEDED"), (2, "PUBLISHED")]
    resp = client.get("/api/v1/assistant/active", headers={"Authorization": "Bearer t"})
    assert resp.json()["data"]["capability_routes"] == {"QA": "ROUTE_QA_V2"}

    ReleaseService().rollback("ASSISTANT", str(cid), pub["release"]["release_id"],
                              operator=common.CREATOR)
    resp = client.get("/api/v1/assistant/active", headers={"Authorization": "Bearer t"})
    assert resp.json()["data"] == active

    # 无 assistant:manage → AUTH-1403（403）
    from backend.shared.security import deps as deps_mod
    from backend.shared.security.deps import AuthContext

    deps_mod.resolve_from_claims = lambda claims, use_cache=True: AuthContext(  # type: ignore[assignment]
        user_id=990001, username="TESTASST-op", permission_codes=frozenset({"agent:chat"}))
    resp = client.put("/api/v1/assistant/config", json={"name": "x"},
                      headers={"Authorization": "Bearer t"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "AUTH-1403"


# ---- 检索真实绑定：QA 对话引用命中（真检索 + 假模型） -------------------------------

class _Harness:
    pass


@pytest.fixture()
def harness(sessionmaker_, kingbase_engine):
    import redis as redis_lib

    from backend.agent.memory.manager import MemoryManager
    from backend.agent.runtime.runtime import AgentRuntime
    from backend.agent.sse.bus import SseBus
    from backend.agent.tools.executor import ToolExecutor, bind_default_tools, declare_default_tools
    from backend.agent.tools.registry import ToolRegistry
    from backend.shared import contracts

    redis = redis_lib.Redis.from_url(common.REDIS_URL, decode_responses=True)
    common.clean_redis(redis)

    env = _Harness()
    env.sm = sessionmaker_
    env.engine = kingbase_engine
    env.redis = redis
    env.model = common.FakeModel()
    common.bind_real(env)
    contracts.bind_contract_impl("model", env.model)
    contracts.bind_contract_impl("incident", common.FakeIncident())
    contracts.bind_contract_impl("metric", common.FakeMetric())
    contracts.bind_contract_impl("conversation", common.DbConversation(sessionmaker_))

    registry = ToolRegistry()
    declare_default_tools(registry)
    bind_default_tools(registry)
    executor = ToolExecutor(registry, sessionmaker_)
    memory = MemoryManager(sessionmaker_, redis)
    env.runtime = AgentRuntime(sessionmaker_, SseBus(redis_client=redis, ttl_s=600),
                               executor, memory, redis)

    env.api = common.build_app()

    def make_session(user_id: int) -> str:
        return common.make_session(sessionmaker_, user_id)

    def send(session_pub: str, token: str, body: dict):
        return env.api.post(
            f"/api/v1/conversations/{session_pub}/messages", json=body,
            headers={"Authorization": f"Bearer {token}"},
        )

    env.make_session, env.send, env.wait_terminal = (
        make_session, send,
        lambda run_id: common.wait_terminal(sessionmaker_, run_id))
    env.pull_events = lambda sess, tok: common.pull_events(env.api, sess, tok)
    yield env
    common.clean_redis(redis)
    from backend.shared.security import perm_cache

    perm_cache.clear()


def _setup_doc(env, collection, ks_name: str, *, content: str = common.MD_DOC) -> int:
    with env.sm() as s, s.begin():
        ks_id = common.new_ks(s, ks_name)
    common.upload_and_publish(ks_id, collection, content=content)
    return int(ks_id)


def _publish_config(env, ks_ids: list[int], routes: dict | None = None,
                    prompt_ref: str | None = None) -> dict:
    """经 Service 保存草稿 + 发布（操作者 pytest-m2ac 便于清理）。"""
    from backend.core.modules.assistant.service import AssistantService
    from backend.shared.persistence.base import current_session, transactional

    svc = AssistantService()

    @transactional()
    def _run() -> dict:
        cfg = svc.save_draft(
            name=f"TESTASST-cfg-{uuid.uuid4().hex[:8]}",
            capability_routes=routes or {}, knowledge_set_ids=ks_ids,
            tool_enabled={}, prompt_template_ref=prompt_ref, operator=common.CREATOR)
        return svc.publish(int(cfg["config_id"]), operator=common.CREATOR)

    _ = current_session
    return _run()


def test_retrieval_binding_qa_citation_hit(harness, collection, monkeypatch) -> None:
    """上传→管道 PUBLISHED→QA 对话引用命中；embedding 不可用时向量通道 degraded 标注。"""
    from backend.core.modules.assistant.service import (
        RetrievalPort,
        assistant_config_contract_impl,
    )
    from backend.shared import contracts

    # 显式模拟"embedding 不可用"（真实环境已配置模型路由，不能再依赖缺省配置）
    def _embed_unavailable():
        raise RuntimeError("embedding disabled for test")

    monkeypatch.setattr(
        "backend.core.modules.knowledge.pipeline.resolve_embed_route", _embed_unavailable)

    ks_id = _setup_doc(harness, collection, "TESTASST-set-bind")
    uid, jti = common.make_user(harness.engine, "TESTASST-u1", common.CHAT_PERMS)
    common.grant_ks(uid, ks_id)
    cfg = _publish_config(harness, [ks_id])
    contracts.bind_assistant_config(assistant_config_contract_impl)

    # ① 直连检索真实现：命中 + degraded 标注 + 数据范围回显
    token = common.mint_token(uid, jti)
    port = RetrievalPort()
    out = port.search({"query": "ODB-2001 连接池耗尽", "top_k": 5,
                       "knowledge_set_ids": [ks_id]}, token)
    assert out["total"] >= 1, out
    assert out["citations"] and out["citations"][0]["doc_name"] == "manual"
    assert "vector:embed_unavailable" in out["degraded"], "embedding 未配置应降级标注"
    assert out["knowledge_set_scope"] == [ks_id]

    # ② QA 能力对话：run SUCCEEDED，citations.ready 携带引用；模型收到 route_key=None
    sess = harness.make_session(uid)
    resp = harness.send(sess, token, {
        "message": "ODB-2001 连接池耗尽怎么处理",
        "client_message_id": f"cm-{uuid.uuid4().hex[:12]}", "capability": "QA",
    })
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    assert harness.wait_terminal(run_id) == "SUCCEEDED"
    evs = harness.pull_events(sess, token)
    names = [e["event"] for e in evs]
    assert "citations.ready" in names
    cited = next(e for e in evs if e["event"] == "citations.ready")
    assert cited["data"]["citations"][0]["doc_name"] == "manual"
    started = next(e for e in evs if e["event"] == "run.started")
    assert started["data"]["release_record_id"] == cfg["release"]["public_id"]
    assert harness.model.calls == 1
    detail = harness.api.get(f"/api/v1/runs/{run_id}", headers={"Authorization": f"Bearer {token}"})
    assert detail.status_code == 200
    assert detail.json()["data"]["citations"][0]["doc_name"] == "manual"


def test_prompt_template_snapshot_and_run_binding(harness) -> None:
    """AC-01：版本化提示模板随发布快照冻结，run 启动装载；旧快照不可变。"""
    from backend.core.engines.model_gateway.models import PromptVersion
    from backend.core.modules.assistant.service import assistant_config_contract_impl
    from backend.shared import contracts
    from backend.shared.common.timeutil import utcnow
    from backend.shared.persistence.base import current_session, transactional

    name = f"TESTASST-prompt-{uuid.uuid4().hex[:8]}"

    @transactional()
    def _mk(version: int, text: str) -> int:
        session = current_session()
        assert session is not None
        row = PromptVersion(
            name=name, version=version, template=text, enabled=True,
            created_at=utcnow(), created_by=common.CREATOR,
            updated_at=utcnow(), updated_by=common.CREATOR,
        )
        session.add(row)
        session.flush()
        return int(row.prompt_id)

    _mk(1, f"TESTASST-PROMPT-V1:{name} 先给事实与引用。")
    _publish_config(harness, [], prompt_ref=f"{name}:1")
    contracts.bind_assistant_config(assistant_config_contract_impl)
    active = contracts.resolve_assistant_config()
    assert active["prompt_template"].startswith(f"TESTASST-PROMPT-V1:{name}")
    assert active["prompt_version"] == {"name": name, "version": 1}

    uid, jti = common.make_user(harness.engine, "TESTASST-u4", common.CHAT_PERMS)
    token = common.mint_token(uid, jti)
    sess = harness.make_session(uid)
    resp = harness.send(sess, token, {
        "message": "生成一段处理建议", "capability": "GENERATION",
        "client_message_id": f"cm-{uuid.uuid4().hex[:12]}",
    })
    assert resp.status_code == 202, resp.text
    assert harness.wait_terminal(resp.json()["run_id"]) == "SUCCEEDED"
    system = harness.model.messages[-1][0]
    assert system["role"] == "system"
    assert f"TESTASST-PROMPT-V1:{name}" in system["content"]

    # 发布 v2（name 形式取最高启用版本）→ 新请求用 v2；旧快照仍为 v1
    _mk(2, f"TESTASST-PROMPT-V2:{name} 先给事实与引用。")
    _publish_config(harness, [], prompt_ref=name)
    contracts.bind_assistant_config(assistant_config_contract_impl)
    assert contracts.resolve_assistant_config()["prompt_version"]["version"] == 2

    resp2 = harness.send(sess, token, {
        "message": "再生成一段", "capability": "GENERATION",
        "client_message_id": f"cm-{uuid.uuid4().hex[:12]}",
    })
    assert resp2.status_code == 202, resp2.text
    assert harness.wait_terminal(resp2.json()["run_id"]) == "SUCCEEDED"
    assert f"TESTASST-PROMPT-V2:{name}" in harness.model.messages[-1][0]["content"]

    with harness.sm() as session:
        snaps = session.execute(text(
            "SELECT snapshot_json FROM release_record WHERE object_type = 'ASSISTANT'"
            " AND snapshot_json::text LIKE :pat"), {"pat": f"%{name}%"}
        ).scalars().all()
    templates = {
        (s.get("prompt_template") or "") for s in snaps
        if isinstance(s, dict) and s.get("prompt_template_ref")
    }
    assert any(t.startswith("TESTASST-PROMPT-V1:") for t in templates)
    assert any(t.startswith("TESTASST-PROMPT-V2:") for t in templates)

    # 引用不存在的模板 → 发布被拒（COMMON-0422）
    from backend.core.modules.assistant.service import AssistantService
    from backend.shared.common.errors import ApiError
    from backend.shared.persistence.base import transactional as _tx

    @_tx()
    def _bad_publish() -> None:
        svc = AssistantService()
        cfg = svc.save_draft(
            name=f"TESTASST-cfg-{uuid.uuid4().hex[:8]}", capability_routes={},
            knowledge_set_ids=[], tool_enabled={},
            prompt_template_ref=f"{name}:99", operator=common.CREATOR)
        svc.publish(int(cfg["config_id"]), operator=common.CREATOR)

    with pytest.raises(ApiError) as ei:
        _bad_publish()
    assert ei.value.code == "COMMON-0422"
    assert ei.value.details.get("reason") == "prompt_template_not_found"


def test_data_scope_grant_filter(harness, collection, _cleanup) -> None:
    """AC-02 数据维度：assistant 配置知识集 ∩ 用户授权 → 未授权集检索 0 命中。"""
    from backend.core.modules.assistant.service import RetrievalPort
    from backend.shared import contracts

    ks1 = _setup_doc(harness, collection, "TESTASST-set-scope1")
    ks2 = _setup_doc(harness, _new_collection(_cleanup), "TESTASST-set-scope2",
                     content=common.MD_DOC.replace("ODB-2001", "QUX-9000"))
    uid, jti = common.make_user(harness.engine, "TESTASST-u2", common.CHAT_PERMS)
    common.grant_ks(uid, ks1)   # 仅授予 ks1
    _publish_config(harness, [ks1, ks2])
    contracts.bind_assistant_config(lambda: {
        "capability_routes": {}, "knowledge_set_ids": [ks1, ks2],
        "tool_enabled": {}, "prompt_template_ref": None})

    port = RetrievalPort()
    token = common.mint_token(uid, jti)
    # ks2 独有内容：未授权 → 0 命中
    scope = {"top_k": 5, "knowledge_set_ids": [ks1, ks2]}
    out = port.search({**scope, "query": "QUX-9000"}, token)
    assert out["total"] == 0 and out["knowledge_set_scope"] == [ks1]
    # ks1 内容仍可命中
    out2 = port.search({**scope, "query": "ODB-2001 连接池耗尽"}, token)
    assert out2["total"] >= 1 and out2["knowledge_set_scope"] == [ks1]

    # 追加 ks2 授权（perm_version 传播）→ 命中
    common.grant_ks(uid, ks2)
    out3 = port.search({**scope, "query": "QUX-9000"}, token)
    assert out3["total"] >= 1

    # 通配授权（resource_id NULL）→ 配置范围内全放行
    uid3, jti3 = common.make_user(harness.engine, "TESTASST-u3", common.CHAT_PERMS)
    common.grant_ks(uid3, None)
    out4 = RetrievalPort().search({**scope, "query": "QUX-9000"},
                                  common.mint_token(uid3, jti3))
    assert out4["knowledge_set_scope"] == sorted([ks1, ks2])
    assert out4["total"] >= 1


# ---- 删除护栏：只允许删未发布草稿（M4-76） --------------------------------------
def test_delete_config_only_drafts(client, sessionmaker_) -> None:
    """未发布草稿可删（写审计行）；已发布对象 409（release_record 不可变）。"""
    headers = {"Authorization": "Bearer t"}

    resp = client.put("/api/v1/assistant/config", json={
        "name": f"TESTASST-del-{uuid.uuid4().hex[:6]}",
        "capability_routes": {},
        "knowledge_set_ids": [],
        "tool_enabled": {"knowledge.search": True},
    }, headers=headers)
    assert resp.status_code == 200, resp.text
    draft = resp.json()["data"]
    # 空能力路由 = 跟随平台默认路由（route_key NULL），保存不应被 422 拦下
    assert draft["capability_routes"] == {}

    resp = client.delete(f"/api/v1/assistant/configs/{draft['config_id']}",
                         headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["deleted"] is True

    resp = client.delete(f"/api/v1/assistant/configs/{draft['config_id']}",
                         headers=headers)
    assert resp.status_code == 404

    with sessionmaker_() as s:
        hit = int(s.execute(text(
            "SELECT count(*) FROM public.audit_log WHERE event_code = "
            "'assistant_config_deleted' AND object_id = :oid"),
            {"oid": str(draft["config_id"])}).scalar_one())
    assert hit >= 1

    # 已发布对象：删除被拒，记录保留
    resp = client.put("/api/v1/assistant/config", json={
        "name": f"TESTASST-del-pub-{uuid.uuid4().hex[:6]}",
        "capability_routes": {},
        "knowledge_set_ids": [],
        "tool_enabled": {"knowledge.search": True},
    }, headers=headers)
    assert resp.status_code == 200, resp.text
    cid = resp.json()["data"]["config_id"]
    resp = client.post("/api/v1/assistant/publish", json={"config_id": cid},
                       headers=headers)
    assert resp.status_code == 200, resp.text

    resp = client.delete(f"/api/v1/assistant/configs/{cid}", headers=headers)
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "COMMON-0409"
    assert body["details"]["reason"] == "published"

    rows = client.get("/api/v1/assistant/configs", headers=headers).json()["data"]
    assert any(int(r["config_id"]) == int(cid) for r in rows)
