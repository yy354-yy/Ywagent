"""知识集 CRUD 与成员管理（金仓实库；前缀 TESTKSC / 操作者 pytest-ksc）。

覆盖：新建/重名 409/检索策略白名单校验、列表与详情、CAS 更新、成员挂载幂等、
移除只置 REMOVED、删除护栏（有 ACTIVE 成员 / 被智能体引用）、删除成功、
策略字段目录、未授权 401。
"""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from backend.core.api.v1.knowledge import router as knowledge_router
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-ksc"
GRANTED = {"knowledge:manage", "knowledge:read"}


def _token() -> str:
    from backend.settings import get_settings

    cfg = get_settings()
    now = int(time.time())
    return jwt.encode(
        {"user_id": 1, "perm_version": 1, "username": OPERATOR,
         "jti": f"t-{uuid.uuid4().hex[:8]}", "iat": now, "exp": now + 600},
        cfg.jwt_secret, algorithm=cfg.jwt_algorithm,
    )


def _hdr() -> dict:
    return {"Authorization": f"Bearer {_token()}"}


@pytest.fixture()
def client():
    def _resolver(claims):  # noqa: ANN001, ANN202
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset(GRANTED),
        )

    app = FastAPI()
    app.include_router(knowledge_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):  # noqa: ANN001, ANN202
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    try:
        yield TestClient(app, raise_server_exceptions=True)
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


def _sfx() -> str:
    return uuid.uuid4().hex[:8]


def _mk_set(api: TestClient, name: str | None = None) -> dict:
    resp = api.post("/api/v1/knowledge/sets", headers=_hdr(),
                    json={"name": name or f"TESTKSC-{_sfx()}"})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _seed_version(sessionmaker_) -> tuple[int, int]:
    """直接落一条文档 + PUBLISHED 版本（成员挂载用）。"""
    from backend.core.modules.knowledge.models import DocumentVersion, KnowledgeDocument

    with sessionmaker_() as db:
        doc = KnowledgeDocument(
            public_id=new_public_id(), title=f"TESTKSC-doc-{_sfx()}",
            doc_type="MD", source="UPLOAD", status="ACTIVE",
            created_by=OPERATOR, updated_by=OPERATOR,
        )
        db.add(doc)
        db.flush()
        version = DocumentVersion(
            public_id=new_public_id(), document_id=doc.doc_id, version=1,
            status="PUBLISHED", created_by=OPERATOR, updated_by=OPERATOR,
        )
        db.add(version)
        db.flush()
        doc.current_version_id = version.doc_version_id
        db.commit()
        return doc.doc_id, version.doc_version_id


def test_create_update_list_delete(client):
    api = client
    name = f"TESTKSC-crud-{_sfx()}"
    created = _mk_set(api, name)
    assert created["name"] == name and created["status"] == "ACTIVE"
    assert created["revision"] == 1 and created["member_count"] == 0
    assert len(created["retriever_config"]) == 10
    assert created["retriever_config"]["vector_top_k"] == 8

    dup = api.post("/api/v1/knowledge/sets", headers=_hdr(), json={"name": name})
    assert dup.status_code == 409 and dup.json()["code"] == "COMMON-0409"

    bad = api.post("/api/v1/knowledge/sets", headers=_hdr(), json={
        "name": f"TESTKSC-bad-{_sfx()}", "retriever_config": {"unknown": 1}})
    assert bad.status_code == 422 and bad.json()["code"] == "COMMON-0422"

    bad_range = api.post("/api/v1/knowledge/sets", headers=_hdr(), json={
        "name": f"TESTKSC-bad2-{_sfx()}", "retriever_config": {"vector_top_k": 999}})
    assert bad_range.status_code == 422 and bad_range.json()["code"] == "COMMON-0422"

    listing = api.get("/api/v1/knowledge/sets?include_disabled=true", headers=_hdr())
    assert listing.status_code == 200
    assert any(s["ks_id"] == created["ks_id"] for s in listing.json()["data"])

    detail = api.get(f"/api/v1/knowledge/sets/{created['ks_id']}", headers=_hdr())
    assert detail.status_code == 200 and detail.json()["data"]["members"] == []

    updated = api.patch(f"/api/v1/knowledge/sets/{created['ks_id']}", headers=_hdr(), json={
        "name": f"{name}-v2",
        "retriever_config": {"vector_top_k": 12, "rerank_enabled": True},
        "expected_revision": created["revision"],
    })
    assert updated.status_code == 200, updated.text
    body = updated.json()["data"]
    assert body["revision"] == 2 and body["name"] == f"{name}-v2"
    assert body["retriever_config"]["vector_top_k"] == 12
    assert body["retriever_config"]["rerank_enabled"] is True
    # 未提交的键回落默认（保存即完整策略）
    assert body["retriever_config"]["keyword_top_k"] == 8

    stale = api.patch(f"/api/v1/knowledge/sets/{created['ks_id']}", headers=_hdr(), json={
        "name": "TESTKSC-stale", "expected_revision": 1})
    assert stale.status_code == 409 and stale.json()["code"] == "COMMON-1409"

    deleted = api.delete(f"/api/v1/knowledge/sets/{created['ks_id']}", headers=_hdr())
    assert deleted.status_code == 200 and deleted.json()["data"]["deleted"] is True
    assert api.get(f"/api/v1/knowledge/sets/{created['ks_id']}",
                   headers=_hdr()).status_code == 404


def test_members_and_delete_guard(client, sessionmaker_):
    api = client
    ks = _mk_set(api)
    _, version_id = _seed_version(sessionmaker_)

    first = api.post(f"/api/v1/knowledge/sets/{ks['ks_id']}/members", headers=_hdr(),
                     json={"document_version_id": version_id})
    assert first.status_code == 200, first.text
    member_id = first.json()["data"]["member_id"]

    again = api.post(f"/api/v1/knowledge/sets/{ks['ks_id']}/members", headers=_hdr(),
                     json={"document_version_id": version_id})
    assert again.status_code == 200
    assert again.json()["data"]["member_id"] == member_id  # 幂等

    members = api.get(f"/api/v1/knowledge/sets/{ks['ks_id']}/members", headers=_hdr())
    assert members.status_code == 200
    rows = members.json()["data"]
    assert len(rows) == 1 and rows[0]["title"].startswith("TESTKSC-doc-")
    assert rows[0]["version_status"] == "PUBLISHED"

    blocked = api.delete(f"/api/v1/knowledge/sets/{ks['ks_id']}", headers=_hdr())
    assert blocked.status_code == 409
    assert blocked.json()["details"]["reason"] == "has_active_members"

    removed = api.delete(
        f"/api/v1/knowledge/sets/{ks['ks_id']}/members/{version_id}", headers=_hdr())
    assert removed.status_code == 200 and removed.json()["data"]["status"] == "REMOVED"
    assert api.get(f"/api/v1/knowledge/sets/{ks['ks_id']}/members",
                   headers=_hdr()).json()["data"] == []

    deleted = api.delete(f"/api/v1/knowledge/sets/{ks['ks_id']}", headers=_hdr())
    assert deleted.status_code == 200, deleted.text


def test_deprecated_documents_do_not_block_delete(client, sessionmaker_):
    """文档全部下架（版本 DEPRECATED）后，成员行仍为 ACTIVE 也不应阻塞删库。"""
    api = client
    ks = _mk_set(api)
    doc_id, version_id = _seed_version(sessionmaker_)
    added = api.post(f"/api/v1/knowledge/sets/{ks['ks_id']}/members", headers=_hdr(),
                     json={"document_version_id": version_id})
    assert added.status_code == 200, added.text

    with sessionmaker_() as db:
        db.execute(text(
            "UPDATE document_version SET status = 'DEPRECATED', active_document_id = NULL "
            "WHERE doc_version_id = :i"), {"i": version_id})
        db.execute(text(
            "UPDATE knowledge_document SET status = 'DISABLED' WHERE doc_id = :d"),
            {"d": doc_id})
        db.commit()

    deleted = api.delete(f"/api/v1/knowledge/sets/{ks['ks_id']}", headers=_hdr())
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"]["deleted"] is True


def test_failed_documents_do_not_block_delete(client, sessionmaker_):
    """解析/索引失败且无活动版本的成员不应阻塞删除知识库。"""
    api = client
    ks = _mk_set(api)
    doc_id, version_id = _seed_version(sessionmaker_)
    added = api.post(f"/api/v1/knowledge/sets/{ks['ks_id']}/members", headers=_hdr(),
                     json={"document_version_id": version_id})
    assert added.status_code == 200, added.text

    with sessionmaker_() as db:
        db.execute(text(
            "UPDATE document_version SET status = 'FAILED', active_document_id = NULL "
            "WHERE doc_version_id = :i"), {"i": version_id})
        db.commit()

    deleted = api.delete(f"/api/v1/knowledge/sets/{ks['ks_id']}", headers=_hdr())
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["data"]["deleted"] is True


def test_reference_guards(client, sessionmaker_):
    from backend.core.modules.assistant.models import AssistantConfig

    api = client
    ks = _mk_set(api)

    with sessionmaker_() as db:
        cfg = AssistantConfig(
            public_id=new_public_id(), name=f"TESTKSC-cfg-{_sfx()}",
            capability_routes_json={}, knowledge_set_ids=[ks["ks_id"]],
            tool_enabled_json={}, status="DRAFT",
            created_by=OPERATOR, updated_by=OPERATOR,
        )
        db.add(cfg)
        db.commit()

    blocked = api.delete(f"/api/v1/knowledge/sets/{ks['ks_id']}", headers=_hdr())
    assert blocked.status_code == 409
    assert blocked.json()["details"]["reason"] == "referenced_by_assistant"

    disabled = api.patch(f"/api/v1/knowledge/sets/{ks['ks_id']}", headers=_hdr(), json={
        "status": "DISABLED"})
    assert disabled.status_code == 409

    with sessionmaker_() as db:
        db.query(AssistantConfig).filter(AssistantConfig.created_by == OPERATOR).delete()


def test_policy_fields_catalog(client):
    resp = client.get("/api/v1/knowledge/sets/policy-fields", headers=_hdr())
    assert resp.status_code == 200
    fields = {f["key"]: f for f in resp.json()["data"]}
    assert fields["vector_top_k"]["type"] == "int"
    assert fields["vector_top_k"]["default"] == 8
    assert fields["rerank_enabled"]["type"] == "bool"
    assert {"vector_top_k", "keyword_top_k", "rrf_k", "min_score",
            "parent_expand", "budget_tokens", "exact_enabled", "ef"} <= set(fields)


def test_requires_authentication(client):
    resp = client.get("/api/v1/knowledge/sets")
    assert resp.status_code == 401
