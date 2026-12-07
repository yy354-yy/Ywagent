"""M3-05 配置拆六类对象发布页（连真金仓；前缀 TESTCFG）。

覆盖：资产范围/工具集 CRUD 与名称唯一冲突、CAS（COMMON-1409）、
引用缺失或停用 → REL-1001、发布快照冻结被引用对象内容、历史版本列表与
回滚指针切回旧版本、REST 全链路、迁移结构（asset_scope/tool_set/三列）。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from backend.core.api.v1.assistant import router as assistant_router
from backend.core.modules.assistant.service import AssistantService
from backend.core.modules.release.service import ReleaseService
from backend.shared.common.errors import ApiError
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m3cfg"


def _run(fn):
    @transactional()
    def _inner():
        return fn()

    return _inner()


def _suffix() -> str:
    return uuid.uuid4().hex[:8]


def _mk_scope(**kw) -> dict:
    name = kw.pop("name", f"TESTCFG-scope-{_suffix()}")
    return _run(lambda: AssistantService().create_asset_scope(
        name=name, operator=OPERATOR, **kw))


def _mk_tool_set(**kw) -> dict:
    name = kw.pop("name", f"TESTCFG-tools-{_suffix()}")
    return _run(lambda: AssistantService().create_tool_set(
        name=name, operator=OPERATOR, **kw))


def _mk_rule_set(session) -> int:
    return int(session.execute(text(
        "INSERT INTO rule_set (name, description, created_by, updated_by) "
        "VALUES (:n, 'TESTCFG', :by, :by) RETURNING rule_set_id"
    ), {"n": f"TESTCFG-rule-{_suffix()}", "by": OPERATOR}).scalar_one())


def _save(**kw) -> dict:
    kw.setdefault("name", f"TESTCFG-{_suffix()}")
    kw.setdefault("capability_routes", {"QA": "ROUTE_QA"})
    kw.setdefault("knowledge_set_ids", [])
    kw.setdefault("tool_enabled", {"knowledge.search": True})
    return _run(lambda: AssistantService().save_draft(
        operator=OPERATOR, **kw))


def _publish(config_id: int) -> dict:
    return _run(lambda: AssistantService().publish(
        config_id, operator=OPERATOR))


# ---- 1. 资产范围 / 工具集 CRUD 与名称唯一 --------------------------------------
def test_asset_scope_and_tool_set_crud():
    scope = _mk_scope(business="订单中心", environments=["prod", "prod", "uat"],
                      asset_ids=[3, 1, 3])
    assert scope["status"] == "ACTIVE" and scope["revision"] == 1
    assert scope["environments"] == ["prod", "uat"]      # 去重 + 排序
    assert scope["asset_ids"] == [1, 3]

    name = scope["name"]
    with pytest.raises(ApiError) as dup:
        _run(lambda: AssistantService().create_asset_scope(
            name=name, operator=OPERATOR))
    assert dup.value.code == "COMMON-0409"

    tools = _mk_tool_set(tools=["knowledge.search", "knowledge.search", "metric.query"])
    assert tools["tools"] == ["knowledge.search", "metric.query"]
    with pytest.raises(ApiError) as dup_tool:
        _run(lambda: AssistantService().create_tool_set(
            name=tools["name"], operator=OPERATOR))
    assert dup_tool.value.code == "COMMON-0409"

    with pytest.raises(ApiError) as blank:
        _run(lambda: AssistantService().create_asset_scope(
            name="   ", operator=OPERATOR))
    assert blank.value.code == "COMMON-0422"

    listed = _run(lambda: AssistantService().list_asset_scopes())
    assert any(row["scope_id"] == scope["scope_id"] for row in listed)
    listed_tools = _run(lambda: AssistantService().list_tool_sets())
    assert any(row["tool_set_id"] == tools["tool_set_id"] for row in listed_tools)


def test_update_uses_expected_revision_cas():
    scope = _mk_scope()
    updated = _run(lambda: AssistantService().update_asset_scope(
        scope["scope_id"], {"business": "支付中心"},
        expected_revision=scope["revision"], operator=OPERATOR))
    assert updated["business"] == "支付中心" and updated["revision"] == 2

    with pytest.raises(ApiError) as conflict:
        _run(lambda: AssistantService().update_asset_scope(
            scope["scope_id"], {"business": "账务中心"},
            expected_revision=1, operator=OPERATOR))
    assert conflict.value.code == "COMMON-1409"

    disabled = _run(lambda: AssistantService().update_asset_scope(
        scope["scope_id"], {"status": "DISABLED"},
        expected_revision=2, operator=OPERATOR))
    assert disabled["status"] == "DISABLED" and disabled["revision"] == 3

    with pytest.raises(ApiError) as bad_status:
        _run(lambda: AssistantService().update_asset_scope(
            scope["scope_id"], {"status": "GONE"}, operator=OPERATOR))
    assert bad_status.value.code == "COMMON-0422"

    tool = _mk_tool_set()
    tool2 = _run(lambda: AssistantService().update_tool_set(
        tool["tool_set_id"], {"tools": ["runbook.exec"]},
        expected_revision=1, operator=OPERATOR))
    assert tool2["tools"] == ["runbook.exec"] and tool2["revision"] == 2
    with pytest.raises(ApiError) as tool_conflict:
        _run(lambda: AssistantService().update_tool_set(
            tool["tool_set_id"], {"tools": []},
            expected_revision=1, operator=OPERATOR))
    assert tool_conflict.value.code == "COMMON-1409"


# ---- 2. 引用校验（REL-1001）---------------------------------------------------
def test_save_draft_rejects_missing_or_disabled_references(sessionmaker_):
    with sessionmaker_() as db:
        rule_set_id = _mk_rule_set(db)
        db.commit()
    scope = _mk_scope()
    tools = _mk_tool_set()

    ok = _save(asset_scope_id=scope["scope_id"], rule_set_id=rule_set_id,
               tool_set_id=tools["tool_set_id"])
    assert ok["asset_scope_id"] == scope["scope_id"]
    assert ok["rule_set_id"] == rule_set_id
    assert ok["tool_set_id"] == tools["tool_set_id"]

    with pytest.raises(ApiError) as missing:
        _save(asset_scope_id=2_000_000_000)
    assert missing.value.code == "REL-1001"
    assert missing.value.details["missing"] == ["asset_scope:2000000000"]

    with pytest.raises(ApiError) as missing_rule:
        _save(rule_set_id=2_000_000_001)
    assert missing_rule.value.code == "REL-1001"

    _run(lambda: AssistantService().update_asset_scope(
        scope["scope_id"], {"status": "DISABLED"}, operator=OPERATOR))
    with pytest.raises(ApiError) as disabled:
        _save(asset_scope_id=scope["scope_id"])
    assert disabled.value.code == "REL-1001"

    # 已保存配置的引用在发布时也会复检
    config = _save(tool_set_id=tools["tool_set_id"])
    _run(lambda: AssistantService().update_tool_set(
        tools["tool_set_id"], {"status": "DISABLED"}, operator=OPERATOR))
    with pytest.raises(ApiError) as publish_blocked:
        _publish(config["config_id"])
    assert publish_blocked.value.code == "REL-1001"


# ---- 3. 发布快照冻结被引用对象内容 ---------------------------------------------
def test_publish_snapshot_freezes_referenced_objects(sessionmaker_):
    with sessionmaker_() as db:
        rule_set_id = _mk_rule_set(db)
        db.commit()
    scope = _mk_scope(business="订单中心", environments=["prod"], asset_ids=[7])
    tools = _mk_tool_set(tools=["knowledge.search"])
    config = _save(asset_scope_id=scope["scope_id"], rule_set_id=rule_set_id,
                   tool_set_id=tools["tool_set_id"])
    published = _publish(config["config_id"])
    release_id = published["release"]["release_id"]
    assert published["status"] == "PUBLISHED"

    snapshot = _run(lambda: ReleaseService().get_release(release_id))["snapshot_json"]
    assert snapshot["asset_scope"]["name"] == scope["name"]
    assert snapshot["asset_scope"]["environments"] == ["prod"]
    assert snapshot["tool_set"]["tools"] == ["knowledge.search"]
    assert snapshot["rule_set"]["rule_set_id"] == rule_set_id
    assert snapshot["knowledge_set_ids"] == []

    # 引用对象后续改动不影响已发布快照
    _run(lambda: AssistantService().update_asset_scope(
        scope["scope_id"], {"name": f"TESTCFG-renamed-{_suffix()}",
                               "asset_ids": [9]}, operator=OPERATOR))
    _run(lambda: AssistantService().update_tool_set(
        tools["tool_set_id"], {"tools": ["runbook.exec"]}, operator=OPERATOR))
    frozen = _run(lambda: ReleaseService().get_release(release_id))["snapshot_json"]
    assert frozen["asset_scope"]["name"] == scope["name"]
    assert frozen["asset_scope"]["asset_ids"] == [7]
    assert frozen["tool_set"]["tools"] == ["knowledge.search"]


# ---- 4. 历史版本列表与回滚 -----------------------------------------------------
def test_list_releases_and_rollback_switch_pointer():
    config = _save()
    first = _publish(config["config_id"])["release"]
    second_version = _run(lambda: AssistantService().save_draft(
        name=config["name"], capability_routes={"RCA": "ROUTE_RCA"},
        knowledge_set_ids=[], tool_enabled={},
        config_id=config["config_id"], operator=OPERATOR))
    assert second_version["revision"] >= 2
    second = _publish(config["config_id"])["release"]

    releases = _run(lambda: AssistantService().list_releases(
        config["config_id"]))
    assert [r["release_id"] for r in releases] == [
        second["release_id"], first["release_id"]]
    assert [r["version"] for r in releases] == [2, 1]
    assert [r["is_active"] for r in releases] == [True, False]
    assert releases[0]["status"] == "PUBLISHED"
    assert releases[1]["status"] == "SUPERSEDED"
    assert _run(lambda: ReleaseService().active_release_id(
        "ASSISTANT", str(config["config_id"]))) == second["release_id"]

    out = _run(lambda: AssistantService().rollback(
        config["config_id"], first["release_id"], operator=OPERATOR))
    assert out["rollback"]["active_release_id"] == first["release_id"]
    assert out["rollback"]["previous_release_id"] == second["release_id"]
    assert _run(lambda: ReleaseService().active_release_id(
        "ASSISTANT", str(config["config_id"]))) == first["release_id"]

    after = _run(lambda: AssistantService().list_releases(
        config["config_id"]))
    assert [r["is_active"] for r in after] == [False, True]
    def _history() -> list[str]:
        from backend.shared.persistence.base import current_session

        session = current_session()
        assert session is not None
        rows = session.execute(text(
            "SELECT operation_type FROM release_activation_history "
            "WHERE object_type = 'ASSISTANT' AND object_ref = :r "
            "ORDER BY activation_id"), {"r": str(config["config_id"])}).scalars().all()
        return list(rows)

    history = _run(_history)
    assert history == ["PUBLISH", "PUBLISH", "ROLLBACK"]

    with pytest.raises(ApiError) as already:
        _run(lambda: AssistantService().rollback(
            config["config_id"], first["release_id"], operator=OPERATOR))
    assert already.value.code == "REL-1002"


# ---- 5. REST 全链路 -----------------------------------------------------------
def _admin_token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}",
         "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(assistant_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"assistant:manage"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_config_objects_rest_endpoints(sessionmaker_):
    with sessionmaker_() as db:
        rule_set_id = _mk_rule_set(db)
        db.commit()
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        scope = api.post("/api/v1/assistant/asset-scopes", headers=hdr, json={
            "name": f"TESTCFG-rest-scope-{_suffix()}", "business": "订单中心",
            "environments": ["prod"], "asset_ids": [11],
        })
        assert scope.status_code == 200, scope.text
        scope_id = scope.json()["data"]["scope_id"]

        tools = api.post("/api/v1/assistant/tool-sets", headers=hdr, json={
            "name": f"TESTCFG-rest-tools-{_suffix()}",
            "tools": ["knowledge.search"],
        })
        assert tools.status_code == 200, tools.text
        tool_set_id = tools.json()["data"]["tool_set_id"]

        dup = api.post("/api/v1/assistant/asset-scopes", headers=hdr, json={
            "name": scope.json()["data"]["name"]})
        assert dup.status_code == 409 and dup.json()["code"] == "COMMON-0409"

        patched = api.put(f"/api/v1/assistant/asset-scopes/{scope_id}", headers=hdr,
                          json={"business": "支付中心", "expected_revision": 1})
        assert patched.status_code == 200
        assert patched.json()["data"]["business"] == "支付中心"
        stale = api.put(f"/api/v1/assistant/asset-scopes/{scope_id}", headers=hdr,
                        json={"business": "账务中心", "expected_revision": 1})
        assert stale.status_code == 409 and stale.json()["code"] == "COMMON-1409"

        saved = api.put("/api/v1/assistant/config", headers=hdr, json={
            "name": f"TESTCFG-rest-{_suffix()}", "capability_routes": {"QA": "ROUTE_QA"},
            "knowledge_set_ids": [], "tool_enabled": {},
            "asset_scope_id": scope_id, "rule_set_id": rule_set_id,
            "tool_set_id": tool_set_id,
        })
        assert saved.status_code == 200, saved.text
        config_id = saved.json()["data"]["config_id"]
        assert saved.json()["data"]["asset_scope_id"] == scope_id

        invalid = api.put("/api/v1/assistant/config", headers=hdr, json={
            "name": f"TESTCFG-rest-{_suffix()}", "asset_scope_id": 2_000_000_000})
        assert invalid.status_code == 422 and invalid.json()["code"] == "REL-1001"

        configs = api.get("/api/v1/assistant/configs", headers=hdr)
        assert configs.status_code == 200
        assert any(c["config_id"] == config_id for c in configs.json()["data"])

        first = api.post("/api/v1/assistant/publish", headers=hdr,
                         json={"config_id": config_id})
        assert first.status_code == 200, first.text
        first_release = first.json()["data"]["release"]["release_id"]

        # 改配置再发布第二版
        again = api.put("/api/v1/assistant/config", headers=hdr, json={
            "name": saved.json()["data"]["name"],
            "capability_routes": {"RCA": "ROUTE_RCA"},
            "knowledge_set_ids": [], "tool_enabled": {},
            "config_id": config_id,
        })
        assert again.status_code == 200, again.text
        second = api.post("/api/v1/assistant/publish", headers=hdr,
                          json={"config_id": config_id})
        assert second.status_code == 200, second.text
        second_release = second.json()["data"]["release"]["release_id"]

        releases = api.get(f"/api/v1/assistant/configs/{config_id}/releases",
                          headers=hdr)
        assert releases.status_code == 200
        rows = releases.json()["data"]
        assert [r["release_id"] for r in rows] == [second_release, first_release]
        assert rows[0]["is_active"] is True

        rolled = api.post(f"/api/v1/assistant/configs/{config_id}/rollback",
                          headers=hdr, json={"release_id": first_release})
        assert rolled.status_code == 200, rolled.text
        assert rolled.json()["data"]["rollback"]["active_release_id"] == first_release

        active = api.get("/api/v1/assistant/active", headers=hdr)
        assert active.status_code == 200
        assert active.json()["data"]["config_id"] == config_id
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 6. 迁移结构 --------------------------------------------------------------
def test_config_objects_migration_structure(kingbase_engine):
    insp = inspect(kingbase_engine)
    scope_cols = {c["name"] for c in insp.get_columns("asset_scope")}
    assert {"scope_id", "public_id", "name", "business", "environments_json",
            "asset_ids_json", "status", "revision"} <= scope_cols
    tool_cols = {c["name"] for c in insp.get_columns("tool_set")}
    assert {"tool_set_id", "public_id", "name", "tools_json", "status",
            "revision"} <= tool_cols
    cfg_cols = {c["name"] for c in insp.get_columns("assistant_config")}
    assert {"asset_scope_id", "rule_set_id", "tool_set_id"} <= cfg_cols
    uniques = {u["name"] for u in insp.get_unique_constraints("asset_scope")}
    assert "uq_asset_scope_name" in uniques or any(
        "name" in (u.get("column_names") or []) for u in insp.get_unique_constraints("asset_scope"))
    assert all(c["nullable"] for c in insp.get_columns("assistant_config")
               if c["name"] in ("asset_scope_id", "rule_set_id", "tool_set_id"))
