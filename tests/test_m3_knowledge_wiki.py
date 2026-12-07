"""M3-04 知识库 Wiki 增量同步与已复核案例入库（连真金仓；前缀 TESTM3KB）。

覆盖：水位推进与空页保水位、重复抓取不升版本、失败保水位并登记 last_error、
上游 trashed → WIKI_DELETED 下架、案例入库字段与幂等、REST 全链路、迁移结构。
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
from sqlalchemy import inspect, text

from backend.core.api.v1.knowledge import router as knowledge_router
from backend.core.modules.knowledge.models import KnowledgeSet
from backend.core.modules.knowledge.service import KnowledgeService
from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.persistence.base import transactional
from backend.shared.security import perm_cache
from backend.shared.security.deps import set_authorization_resolver

pytestmark = pytest.mark.usefixtures("kingbase_engine")

OPERATOR = "pytest-m3kb"

WIKI_PAGE_101 = {
    "id": "101",
    "title": "备份手册",
    "body": {"storage": {"value": "<h1>备份</h1><p>核心库每日全量备份</p>"}},
    "version": {"when": "2026-12-02T10:00:00.000Z"},
}
WIKI_PAGE_102 = {
    "id": "102",
    "title": "连接池排障",
    "body": {"storage": {"value": "<p>连接池耗尽时先扩容再限流</p>"}},
    "version": {"when": "2026-12-02T10:01:00.000Z"},
}


def _run(fn):
    @transactional()
    def _inner():
        from backend.shared.persistence.base import current_session

        return fn(current_session())

    return _inner()


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Client:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, params=None, headers=None, **kw):
        self.calls.append({"params": dict(params or {}), "headers": dict(headers or {})})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _Resp(item)


def _patch_egress(monkeypatch, responses):
    """替换 EgressGuard（出站校验放行）+ 记录客户端调用。"""
    from backend.core.modules.knowledge import service as service_mod
    from backend.shared.security import egress as egress_mod

    client = _Client(responses)
    monkeypatch.setattr(egress_mod.EgressGuard, "client",
                        lambda self, purpose, timeout_s: client)
    monkeypatch.setattr(egress_mod.EgressGuard, "check_url",
                        lambda self, url, purpose: None)
    monkeypatch.setattr(service_mod, "_put_original",
                        lambda key, data, content_type: None)
    return client


def _mk_ks(session) -> int:
    ks = KnowledgeSet(public_id=new_public_id(),
                      name=f"TESTM3KB-{uuid.uuid4().hex[:10]}",
                      created_by=OPERATOR, updated_by=OPERATOR)
    session.add(ks)
    session.flush()
    return int(ks.ks_id)


def _mk_source(ks_ids: list[int]) -> int:
    return _run(lambda s: KnowledgeService().create_wiki_source(
        s, name=f"TESTM3KB-wiki-{uuid.uuid4().hex[:8]}",
        base_url="https://wiki.example.invalid", space_key="OPS",
        knowledge_set_ids=ks_ids, created_by=OPERATOR)["source_id"])


def _sync(source_id: int) -> dict:
    return _run(lambda s: KnowledgeService().sync_wiki(
        s, source_id, actor=OPERATOR))


def _docs() -> list:
    rows = _run(lambda s: s.execute(text(
        "SELECT doc_id, public_id, title, doc_type, source, external_ref, status "
        "FROM knowledge_document WHERE source IN ('WIKI_SYNC', 'CASE_REVIEW') "
        "AND created_by = :by ORDER BY doc_id"), {"by": OPERATOR}).mappings().all())
    return [dict(r) for r in rows]


# ---- 1. 水位推进与空页保水位 ---------------------------------------------------
def test_wiki_sync_creates_documents_and_advances_watermark(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ks_id = _mk_ks(db)
        db.commit()
    _patch_egress(monkeypatch, [{"results": [WIKI_PAGE_101, WIKI_PAGE_102]}])
    source_id = _mk_source([ks_id])

    first = _sync(source_id)
    assert first["created"] == 2 and first["fetched"] == 2, first
    assert first["next_cursor"]["last_updated_at"] == "2026-12-02T10:01:00.000Z"
    assert first["next_cursor"]["last_page_id"] == "102"
    assert first["advanced"] is True

    docs = _docs()
    assert [d["external_ref"] for d in docs] == ["OPS:101", "OPS:102"]
    assert {d["doc_type"] for d in docs} == {"WIKI"}
    assert {d["status"] for d in docs} == {"DISABLED"}   # 未发布 → DISABLED（04 §8）
    assert "备份手册" in docs[0]["title"]

    versions = _run(lambda s: s.execute(text(
        "SELECT doc_version_id, document_id, status, minio_key, file_hash "
        "FROM document_version WHERE document_id IN (SELECT doc_id FROM "
        "knowledge_document WHERE created_by = :by) ORDER BY doc_version_id"),
        {"by": OPERATOR}).mappings().all())
    assert len(versions) == 2
    assert {v["status"] for v in versions} == {"UPLOADED"}
    assert all(v["minio_key"].startswith("knowledge/") for v in versions)
    assert len({v["file_hash"] for v in versions}) == 2

    members = _run(lambda s: s.execute(text(
        "SELECT count(*) FROM knowledge_set_member WHERE ks_id = :k"), {"k": ks_id}
    ).scalar_one())
    assert members == 2

    jobs = _run(lambda s: s.execute(text(
        "SELECT count(*) FROM job WHERE business_key IN ("
        "SELECT 'knowledge:' || doc_version_id::text FROM document_version "
        "WHERE document_id IN (SELECT doc_id FROM knowledge_document "
        "WHERE created_by = :by))"), {"by": OPERATOR}).scalar_one())
    assert jobs == 2

    # 空页：不再推进水位，但同步时间刷新
    _patch_egress(monkeypatch, [{"results": []}])
    second = _sync(source_id)
    assert second["fetched"] == 0 and second["advanced"] is False
    assert second["next_cursor"]["last_updated_at"] == "2026-12-02T10:01:00.000Z"
    assert second["next_cursor"]["last_page_id"] == "102"


# ---- 2. 重复抓取不升版本 + 水位过滤 --------------------------------------------
def test_wiki_sync_is_idempotent_by_external_ref(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ks_id = _mk_ks(db)
        db.commit()
    _patch_egress(monkeypatch, [{"results": [WIKI_PAGE_101]}])
    source_id = _mk_source([ks_id])
    _sync(source_id)

    same_body_newer = {**WIKI_PAGE_101, "version": {"when": "2026-12-02T10:05:00.000Z"}}
    page_103 = {
        "id": "103", "title": "发布流程",
        "body": {"storage": {"value": "<p>变更窗口内禁止发布</p>"}},
        "version": {"when": "2026-12-02T10:06:00.000Z"},
    }
    _patch_egress(monkeypatch, [{"results": [same_body_newer, page_103]}])
    out = _sync(source_id)
    assert out["unchanged"] == 1 and out["created"] == 1
    assert out["next_cursor"]["last_updated_at"] == "2026-12-02T10:06:00.000Z"

    assert len(_docs()) == 2
    version_count = _run(lambda s: s.execute(text(
        "SELECT count(*) FROM document_version WHERE document_id = ("
        "SELECT doc_id FROM knowledge_document WHERE external_ref = 'OPS:101')"
    )).scalar_one())
    assert version_count == 1

    # 相同水位再次返回旧页面（源端重复返回）→ 全部被水位过滤
    _patch_egress(monkeypatch, [{"results": [WIKI_PAGE_101, page_103]}])
    again = _sync(source_id)
    assert again["created"] == 0 and again["updated"] == 0
    assert again["advanced"] is False


# ---- 3. 失败保水位 + last_error（REQUIRES_NEW） --------------------------------
def test_wiki_sync_failure_keeps_watermark_and_records_error(sessionmaker_, monkeypatch):
    _patch_egress(monkeypatch, [RuntimeError("wiki 502")])
    with sessionmaker_() as db:
        ks_id = _mk_ks(db)
        db.commit()
    source_id = _mk_source([ks_id])
    cursor = {"last_updated_at": "2026-12-02T09:00:00.000Z", "last_page_id": "9"}
    _run(lambda s: s.execute(text(
        "UPDATE knowledge_wiki_source SET cursor_json = CAST(:c AS JSON) "
        "WHERE source_id = :i"),
        {"c": json.dumps(cursor), "i": source_id}))

    with pytest.raises(ApiError) as exc:
        _sync(source_id)
    assert exc.value.code == "COMMON-0503"

    state = _run(lambda s: s.execute(text(
        "SELECT cursor_json, last_error, revision FROM knowledge_wiki_source "
        "WHERE source_id = :i"), {"i": source_id}).mappings().one())
    assert state["cursor_json"]["last_updated_at"] == "2026-12-02T09:00:00.000Z"
    assert state["cursor_json"]["last_page_id"] == "9"
    assert state["last_error"].startswith("RuntimeError: wiki 502")
    assert _docs() == []


# ---- 4. 上游删除 → WIKI_DELETED 下架 -------------------------------------------
def test_wiki_sync_trashed_page_deprecates_document(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ks_id = _mk_ks(db)
        db.commit()
    _patch_egress(monkeypatch, [{"results": [WIKI_PAGE_101]}])
    source_id = _mk_source([ks_id])
    _sync(source_id)

    doc = _docs()[0]
    _run(lambda s: s.execute(text(
        "UPDATE document_version SET status = 'PUBLISHED', active_document_id = :d, "
        "published_at = now() WHERE document_id = :d"), {"d": doc["doc_id"]}))
    _run(lambda s: s.execute(text(
        "UPDATE knowledge_document SET status = 'ACTIVE', current_version_id = ("
        "SELECT doc_version_id FROM document_version WHERE document_id = :d) "
        "WHERE doc_id = :d"), {"d": doc["doc_id"]}))

    trashed = {**WIKI_PAGE_101, "status": "trashed",
               "version": {"when": "2026-12-02T10:09:00.000Z"}}
    _patch_egress(monkeypatch, [{"results": [trashed]}])
    out = _sync(source_id)
    assert out["deprecated"] == 1

    after = _run(lambda s: s.execute(text(
        "SELECT d.status AS doc_status, v.status AS version_status, v.deprecate_reason "
        "FROM knowledge_document d JOIN document_version v "
        "ON v.document_id = d.doc_id WHERE d.doc_id = :d"),
        {"d": doc["doc_id"]}).mappings().one())
    assert after["doc_status"] == "DISABLED"
    assert after["version_status"] == "DEPRECATED"
    assert after["deprecate_reason"] == "WIKI_DELETED"
    purge = _run(lambda s: s.execute(text(
        "SELECT count(*) FROM outbox WHERE operation_key = ("
        "SELECT 'VECTOR_PURGE:' || doc_version_id::text FROM document_version "
        "WHERE document_id = :d)"), {"d": doc["doc_id"]}).scalar_one())
    assert purge == 1


# ---- 5. 已复核案例入库：字段 + 幂等 --------------------------------------------
def _seed_case(session) -> tuple[int, int]:
    suffix = uuid.uuid4().hex[:8]
    incident_id = int(session.execute(text(
        "INSERT INTO incident (public_id, biz_no, title, status, review_status, "
        "business, environment) VALUES (:p, :b, :t, 'RECOVERED', 'REVIEWED', "
        "'订单中心', 'production') RETURNING incident_id"
    ), {"p": f"TESTM3KB{suffix}", "b": f"TESTM3KB-{suffix}",
        "t": "数据库连接池耗尽"}).scalar_one())
    review_id = int(session.execute(text(
        "INSERT INTO review_record (incident_id, reviewer, actual_root_cause, "
        "cause_code, basis, disposal_result, expected_revision, created_by) "
        "VALUES (:i, 'zhangsan', '连接池上限过低', 'DB_POOL', '指标与告警时序', "
        "'扩容连接池并限流', 1, :by) RETURNING review_id"
    ), {"i": incident_id, "by": OPERATOR}).scalar_one())
    return incident_id, review_id


def test_case_ingest_fields_and_idempotent(sessionmaker_):
    with sessionmaker_() as db:
        ks_id = _mk_ks(db)
        _, review_id = _seed_case(db)
        db.commit()

    out = _run(lambda s: KnowledgeService().ingest_review_case(
        s, review_id, knowledge_set_ids=[ks_id], created_by=OPERATOR))
    assert out["status"] == "QUEUED" and out["version"] == 1
    assert out["external_ref"] == f"review:{review_id}"

    doc = _run(lambda s: s.execute(text(
        "SELECT doc_id, doc_type, source, status, content_json FROM knowledge_document "
        "WHERE external_ref = :r"), {"r": f"review:{review_id}"}).mappings().one())
    assert doc["doc_type"] == "CASE" and doc["source"] == "CASE_REVIEW"
    assert doc["status"] == "DISABLED"
    content = doc["content_json"]
    assert content["phenomenon"] == "指标与告警时序"
    assert content["root_cause"] == "连接池上限过低"
    assert content["actions"] == "扩容连接池并限流"
    assert content["outcome"] == "RECOVERED"
    assert content["environment"] == "production"

    again = _run(lambda s: KnowledgeService().ingest_review_case(
        s, review_id, knowledge_set_ids=[ks_id], created_by=OPERATOR))
    assert again["status"] == "UNCHANGED"
    assert _run(lambda s: s.execute(text(
        "SELECT count(*) FROM document_version WHERE document_id = :d"),
        {"d": doc["doc_id"]}).scalar_one()) == 1

    with pytest.raises(ApiError) as missing:
        _run(lambda s: KnowledgeService().ingest_review_case(
            s, 2_000_000_000, created_by=OPERATOR))
    assert missing.value.code == "COMMON-0404"


# ---- 6. REST 全链路 ------------------------------------------------------------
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
    app.include_router(knowledge_router, prefix="/api/v1")

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    def _resolver(claims):
        return perm_cache.PermSnapshot(
            user_id=int(claims.get("user_id", 0)),
            perm_version=int(claims.get("perm_version", 0)),
            permission_codes=frozenset({"knowledge:manage", "knowledge:read"}),
        )

    set_authorization_resolver(_resolver)
    perm_cache.clear()
    return TestClient(app, raise_server_exceptions=True)


def test_wiki_rest_endpoints(sessionmaker_, monkeypatch):
    with sessionmaker_() as db:
        ks_id = _mk_ks(db)
        _, review_id = _seed_case(db)
        db.commit()
    client = _patch_egress(monkeypatch, [
        {"results": [WIKI_PAGE_101]},   # 同步一次
        {"results": []},                # 再同步（空页）
    ])
    api = _api_client()
    try:
        hdr = {"Authorization": f"Bearer {_admin_token()}"}
        sets = api.get("/api/v1/knowledge/sets", headers=hdr)
        assert sets.status_code == 200 and any(
            s["ks_id"] == ks_id for s in sets.json()["data"])

        created = api.post("/api/v1/knowledge/wiki-sources", headers=hdr, json={
            "name": f"TESTM3KB-rest-{uuid.uuid4().hex[:6]}",
            "base_url": "https://wiki.example.invalid",
            "space_key": "OPS", "knowledge_set_ids": [ks_id],
        })
        assert created.status_code == 200, created.text
        src = created.json()["data"]
        assert src["status"] == "ACTIVE" and src["revision"] == 1
        source_id = src["source_id"]

        listed = api.get("/api/v1/knowledge/wiki-sources?status=ACTIVE", headers=hdr)
        assert listed.status_code == 200
        assert listed.json()["total"] >= 1

        synced = api.post(f"/api/v1/knowledge/wiki-sources/{source_id}/sync",
                          headers=hdr)
        assert synced.status_code == 200, synced.text
        body = synced.json()["data"]
        assert body["created"] == 1
        assert client.calls[0]["params"]["spaceKey"] == "OPS"
        assert client.calls[0]["params"]["expand"] == "body.storage,version"

        current = api.get("/api/v1/knowledge/wiki-sources?status=ACTIVE", headers=hdr)
        src_rev = next(
            row["revision"] for row in current.json()["data"]
            if row["source_id"] == source_id)
        updated = api.put(f"/api/v1/knowledge/wiki-sources/{source_id}", headers=hdr,
                          json={"space_key": "OPS2", "expected_revision": src_rev})
        assert updated.status_code == 200
        assert updated.json()["data"]["space_key"] == "OPS2"
        conflict = api.put(f"/api/v1/knowledge/wiki-sources/{source_id}", headers=hdr,
                           json={"space_key": "OPS3", "expected_revision": src_rev})
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "COMMON-1409"

        disabled = api.post(f"/api/v1/knowledge/wiki-sources/{source_id}/status",
                            headers=hdr, json={"status": "DISABLED"})
        assert disabled.status_code == 200
        assert disabled.json()["data"]["status"] == "DISABLED"
        blocked = api.post(f"/api/v1/knowledge/wiki-sources/{source_id}/sync",
                           headers=hdr)
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "COMMON-0409"

        ingested = api.post(f"/api/v1/knowledge/cases/{review_id}/ingest",
                            headers=hdr, json={"knowledge_set_ids": [ks_id]})
        assert ingested.status_code == 200, ingested.text
        assert ingested.json()["data"]["status"] == "QUEUED"
    finally:
        set_authorization_resolver(None)
        perm_cache.clear()


# ---- 7. 迁移结构 --------------------------------------------------------------
def test_wiki_migration_structure(kingbase_engine):
    insp = inspect(kingbase_engine)
    cols = {c["name"] for c in insp.get_columns("knowledge_wiki_source")}
    assert {"source_id", "public_id", "name", "base_url", "space_key",
            "knowledge_set_ids", "cursor_json", "credential_ref", "status",
            "revision", "last_sync_at", "last_error"} <= cols
    doc_cols = {c["name"] for c in insp.get_columns("knowledge_document")}
    assert "external_ref" in doc_cols
    indexes = {i["name"]: (tuple(i["column_names"]), i["unique"])
               for i in insp.get_indexes("knowledge_document")}
    assert indexes["ux_knowledge_document_source_ref"] == (("source", "external_ref"), True)
    # 外部键幂等：同一 (source, external_ref) 不能插两行
    with kingbase_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM knowledge_document WHERE public_id LIKE 'TESTM3KB%' "
            "OR external_ref = 'UX:1'"))
        conn.execute(text(
            "INSERT INTO knowledge_document (public_id, title, doc_type, source, "
            "external_ref, status, created_by) VALUES ('TESTM3KB-a', 't', 'WIKI', "
            "'WIKI_SYNC', 'UX:1', 'DISABLED', 'pytest-m3kb')"))
        with pytest.raises(Exception) as dup, conn.begin_nested():
            conn.execute(text(
                "INSERT INTO knowledge_document (public_id, title, doc_type, source, "
                "external_ref, status, created_by) VALUES ('TESTM3KB-b', 't', 'WIKI', "
                "'WIKI_SYNC', 'UX:1', 'DISABLED', 'pytest-m3kb')"))
        assert ("ux_knowledge_document_source_ref" in str(dup.value)
                or "duplicate" in str(dup.value).lower())
