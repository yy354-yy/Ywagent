"""M2-KN-02/03/04 集成单测（真金仓 + 真 Redis broker + 真 MinIO + 真 Milvus；
TESTKN 前缀清理；embedding 用确定性 TestEmbeddingPort 避免依赖真模型）。

覆盖：md 全流程 UPLOADED→PUBLISHED（Milvus 集合有向量）、解析失败进 FAILED、
三通道检索各自命中、RRF 融合排序、父段恢复、未配置 embedding → INDEXING+KN-1001、
deprecate 后检索不再命中且 VECTOR_PURGE outbox 行生成、remove_from_set 后检索
不命中但文档仍 PUBLISHED、REST 端点冒烟。
"""

from __future__ import annotations

import math
import os
import uuid

import pytest
from sqlalchemy import text

# 真实基础设施默认值（get_settings 进程级缓存前注入；minio/milvus 客户端 env 直读）
os.environ.setdefault("OPS_MINIO_ENDPOINT", "http://192.168.27.129:19000")
os.environ.setdefault("OPS_MINIO_ACCESS_KEY", "ywops")
os.environ.setdefault("OPS_MINIO_SECRET_KEY", "ywops-minio-2026")
os.environ.setdefault("OPS_MILVUS_URI", "http://192.168.27.129:19530")

pytestmark = pytest.mark.usefixtures("kingbase_engine")

DIM = 32


# ---- 确定性 TestEmbeddingPort（词项哈希袋装向量，L2 归一） ----------------------
def _tokenize(text_body: str) -> list[str]:
    from backend.core.infrastructure.search import tokenize

    return tokenize(text_body)


def embed_port(texts: list[str]) -> list[list[float]]:
    vecs = []
    for t in texts:
        v = [0.0] * DIM
        for tok in _tokenize(t):
            v[hash(tok) % DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        vecs.append([x / norm for x in v])
    return vecs


def query_embed(query: str) -> list[float]:
    return embed_port([query])[0]


# ---- 清理（TESTKN 前缀，先子后父；Milvus 集合随集合名删除） --------------------
@pytest.fixture
def _cleanup_state():
    """用例间共享：collections 登记表（autouse 清理器用例后 drop）。"""
    return {"collections": []}


@pytest.fixture(autouse=True)
def _cleanup_kn(kingbase_engine, _cleanup_state):
    collections = _cleanup_state["collections"]
    yield collections
    from backend.core.infrastructure.milvus import MilvusVectorStore

    for col in collections:
        try:
            MilvusVectorStore(col).drop_collection()
        except Exception:  # noqa: BLE001 — Milvus 不可达时跳过集合清理
            pass
    stmts = [
        "DELETE FROM audit_log WHERE subject_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op') OR (event_code = 'knowledge_deprecate' AND object_id IN (SELECT doc_version_id::text FROM document_version WHERE public_id LIKE 'TESTKN%'))",
        "DELETE FROM outbox WHERE purpose = 'VECTOR_PURGE' AND (payload_json::text LIKE '%TESTKN%' OR operation_key IN (SELECT 'VECTOR_PURGE:' || doc_version_id::text FROM document_version WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op')))",
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op')))",
        "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op'))",
        "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id FROM knowledge_set WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op')) OR document_version_id IN (SELECT doc_version_id FROM document_version WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op'))",
        "DELETE FROM document_version WHERE public_id LIKE 'TESTKN%' OR document_id IN (SELECT doc_id FROM knowledge_document WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op')) OR created_by IN ('pytest-m2kn', 'TESTKN-op')",
        "DELETE FROM knowledge_set WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op')",
        "DELETE FROM knowledge_document WHERE public_id LIKE 'TESTKN%' OR created_by IN ('pytest-m2kn', 'TESTKN-op')",
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE business_key LIKE 'knowledge:%' OR idempotency_key LIKE 'document.process:%')",
        "DELETE FROM job WHERE business_key LIKE 'knowledge:%' OR idempotency_key LIKE 'document.process:%'",
        "DELETE FROM biz_no_seq WHERE prefix = 'KN'",
    ]
    with kingbase_engine.begin() as conn:
        for stmt in stmts:
            table = stmt.split("FROM")[1].split("WHERE")[0].strip().split(".", 1)[-1]
            exists = conn.execute(
                text("SELECT count(*) FROM information_schema.tables "
                     "WHERE table_schema = 'public' AND table_name = :t"),
                {"t": table},
            ).scalar()
            if exists:
                conn.execute(text(stmt))


@pytest.fixture
def collection(_cleanup_state) -> str:
    """每用例独立 Milvus 集合（embed_{测试标记}，用例后 drop）。"""
    name = f"embed_TESTKN_{uuid.uuid4().hex[:10]}"
    _cleanup_state["collections"].append(name)
    return name


def _new_ks(session, name: str) -> int:
    from backend.core.modules.knowledge.models import KnowledgeSet
    from backend.shared.common.ids import new_public_id

    ks = KnowledgeSet(public_id=new_public_id(), name=name,
                      created_by="pytest-m2kn", updated_by="pytest-m2kn")
    session.add(ks)
    session.flush()
    return ks.ks_id


def _upload(session, ks_id: int, filename: str, content: str | bytes) -> int:
    from backend.core.modules.knowledge.service import KnowledgeService

    data = content if isinstance(content, bytes) else content.encode("utf-8")
    out = KnowledgeService().upload_document(
        session, filename=filename, data=data,
        knowledge_set_ids=[ks_id], created_by="pytest-m2kn")
    session.commit()
    return out["doc_version_id"]


MD_DOC = """# 运维手册

## 备份策略

核心数据库每日凌晨执行全量备份，备份窗口两小时，采用 xtrabackup 物理备份，
备份前需要确认磁盘剩余容量满足备份集大小的一点五倍以上，并提前通知值班负责人。
备份完成后必须校验备份集可用性，恢复演练每季度执行一次，并保留最近三十天
备份副本以满足审计要求，超出保留期的备份集按归档策略转入低频存储。

## 常见错误

当网关返回 ODB-2001 错误码时，表示上游数据库连接池耗尽，应检查连接池上限配置。
"""

MD_LONG = """# 长文档

## 排障步骤

""" + ("当系统出现数据库连接抖动时应首先检查网络链路质量和数据库负载情况，"
        "随后查看慢查询日志定位阻塞会话，最后确认错误码 DBX-5001 是否出现在网关日志。 ") * 3


def _run_pipeline(vid: int, col: str) -> str:
    from backend.core.modules.knowledge.pipeline import process_document

    return process_document(vid, embed_fn=embed_port, collection=col)


def _search(ks_ids: list[int], query: str, col: str) -> dict:
    from backend.core.modules.knowledge.search import KnowledgeSearchService
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict:
        from backend.shared.persistence.base import current_session

        return KnowledgeSearchService(
            embed_fn=embed_port, collection=col,
        ).search(current_session(), ks_ids, query, top_k=8)

    return _run()


# ---- KN-02：md 全流程 UPLOADED→PUBLISHED（Milvus 集合有向量） -------------------
def test_pipeline_md_publish(sessionmaker_, collection, monkeypatch) -> None:
    from backend.core.modules.knowledge import pipeline
    from backend.core.workers.celery_app import celery_app
    from backend.core.workers.tasks.document import document_index_consistency, document_process

    assert celery_app.conf.beat_schedule["document.index_consistency"]["options"]["queue"] == "q.maintenance"
    monkeypatch.setattr(pipeline, "resolve_embed_route", lambda: (embed_port, collection))
    s = sessionmaker_()
    # 全局一致性扫描可能包含其他测试残留的索引版本；用基线差值断言，避免串扰
    baseline = document_index_consistency()["mismatched"]
    try:
        ks = _new_ks(s, "TESTKN-set-pub")
        vid = _upload(s, ks, "manual.md", MD_DOC)
        job_id = s.execute(text("SELECT job_id FROM job WHERE business_key = :key"),
                           {"key": f"knowledge:{vid}"}).scalar_one()
        assert document_process(job_id) == "SUCCEEDED"
        job = s.execute(text("SELECT status, result_json FROM job WHERE job_id = :id"),
                        {"id": job_id}).one()
        assert job.status == "SUCCEEDED"
        assert job.result_json == {"doc_version_id": vid, "status": "PUBLISHED"}
        row = s.execute(text(
            "SELECT status, process_step, index_vector_ok, index_keyword_ok, "
            "active_document_id, embedding_collection FROM document_version "
            "WHERE doc_version_id = :i"
        ), {"i": vid}).mappings().first()
        assert row["status"] == "PUBLISHED"
        assert row["index_vector_ok"] and row["index_keyword_ok"]
        assert row["active_document_id"] is not None
        assert row["embedding_collection"] == collection
        # chunk 父子段 + chunk_term
        chunks = s.execute(text(
            "SELECT chunk_id, seq, parent_chunk_id, vector_state FROM chunk "
            "WHERE document_version_id = :i ORDER BY seq"
        ), {"i": vid}).fetchall()
        assert len(chunks) >= 3
        children = [c for c in chunks if c[2] is not None]
        assert children, "长章节应产生子段"
        assert all(c[2] == chunks[0][0] for c in children), "子段父指针应指向首父段"
        terms = s.execute(text(
            "SELECT count(*) FROM chunk_term ct JOIN chunk c ON c.chunk_id = ct.chunk_id "
            "WHERE c.document_version_id = :i"
        ), {"i": vid}).scalar_one()
        assert terms > 0
        # Milvus 集合有向量
        from backend.core.infrastructure.milvus import MilvusVectorStore

        stats = MilvusVectorStore(collection).collection_stats()
        assert stats.get("rows", 0) >= len(chunks)
        # 向量通道可命中
        hits = MilvusVectorStore(collection).search(
            query_embed("备份策略"), 5, expr=f"version_id in [{vid}]")
        assert hits
        store = MilvusVectorStore(collection)
        assert store.count_by_version(vid) == len(chunks)
        store.delete_by_version(vid)
        assert document_index_consistency()["mismatched"] == baseline + 1
        stale = s.execute(text(
            "SELECT status FROM document_version WHERE doc_version_id = :id"
        ), {"id": vid}).scalar_one()
        assert stale == "INDEX_STALE"
        rebuild_id = s.execute(text(
            "SELECT job_id FROM job WHERE business_key = :key AND status = 'PENDING'"
        ), {"key": f"knowledge:{vid}"}).scalar_one()
        assert document_process(rebuild_id) == "SUCCEEDED"
        assert store.count_by_version(vid) == len(chunks)
        recovered = s.execute(text(
            "SELECT status, index_vector_ok FROM document_version WHERE doc_version_id = :id"
        ), {"id": vid}).one()
        assert recovered == ("PUBLISHED", True)
        assert document_index_consistency()["mismatched"] == baseline
    finally:
        s.close()


# ---- KN-02：解析失败进 FAILED（KB-1001 记 error_summary） ----------------------
def test_parse_failure_failed(sessionmaker_) -> None:
    s = sessionmaker_()
    try:
        ks = _new_ks(s, "TESTKN-set-fail")
        vid = _upload(s, ks, "broken.md", b"\xff\xfe\xfd\xff bad-bytes")
        assert _run_pipeline(vid, "embed_TESTKN_unused") == "FAILED"
        row = s.execute(text(
            "SELECT status, process_step, error_summary FROM document_version "
            "WHERE doc_version_id = :i"
        ), {"i": vid}).first()
        assert row[0] == "FAILED"
        assert row[1] == "PARSE"
        assert "KB-1001" in (row[2] or "")
    finally:
        s.close()


# ---- KN-03：三通道各自命中 -----------------------------------------------------
def test_three_channels(sessionmaker_, collection) -> None:
    s = sessionmaker_()
    try:
        ks = _new_ks(s, "TESTKN-set-3ch")
        vid = _upload(s, ks, "manual.md", MD_DOC)
        _run_pipeline(vid, collection)
        svc = _make_search_service(collection)
        from backend.shared.persistence.base import transactional

        @transactional()
        def _versions():
            from backend.shared.persistence.base import current_session

            return svc.allowed_versions(current_session(), [ks])

        vids = _versions()
        assert vids == [vid]

        @transactional()
        def _channels():
            from backend.shared.persistence.base import current_session

            ses = current_session()
            return {
                "exact": [h.chunk_id for h in
                          svc.exact_channel(ses, "网关返回 ODB-2001 怎么办", vids)],
                "keyword": [h.chunk_id for h in
                            svc.keyword_channel(ses, "备份策略 全量备份", vids)],
                "vector": [h.chunk_id for h in
                           svc.vector_channel(ses, "数据库连接池耗尽怎么办", vids, [])],
            }

        ch = _channels()
        assert ch["exact"], "精确通道未命中 ODB-2001"
        assert ch["keyword"], "关键词通道未命中 备份策略"
        assert ch["vector"], "向量通道未命中"
        assert set(ch["exact"]) & set(ch["vector"]), "精确/向量应命中同一相关段"
        assert set(ch["keyword"]) & set(ch["vector"]), "关键词/向量应命中同一相关段"
    finally:
        s.close()


def _make_search_service(collection):
    from backend.core.modules.knowledge.search import KnowledgeSearchService

    return KnowledgeSearchService(embed_fn=embed_port, collection=collection)


# ---- KN-03：RRF 融合排序（多通道命中的段排前） ----------------------------------
def test_rrf_fusion_ranking(sessionmaker_, collection) -> None:
    s = sessionmaker_()
    try:
        ks = _new_ks(s, "TESTKN-set-rrf")
        vid = _upload(s, ks, "manual.md", MD_DOC)
        _run_pipeline(vid, collection)
        out = _search([ks], "ODB-2001 连接池耗尽", collection)
        assert out["items"], "检索应命中"
        first = out["items"][0]
        assert set(first["channels"]) >= {"exact", "vector"}
        scores = [it["rrf_score"] for it in out["items"]]
        assert scores == sorted(scores, reverse=True), "RRF 分数应降序"
        # 引用结构
        cite = out["citations"][0]
        assert {"doc_name", "version", "chunk_seq", "snippet"} <= set(cite)
        assert "manual" == cite["doc_name"]  # title = 文件名主名（upload 缺省）
    finally:
        s.close()


# ---- KN-03：父段恢复（子段命中返回父段内容） ------------------------------------
def test_parent_restore(sessionmaker_, collection) -> None:
    s = sessionmaker_()
    try:
        ks = _new_ks(s, "TESTKN-set-parent")
        vid = _upload(s, ks, "long.md", MD_LONG)
        assert _run_pipeline(vid, collection) == "PUBLISHED"
        out = _search([ks], "DBX-5001", collection)
        assert out["items"], "父段恢复用例应命中"
        item = out["items"][0]
        assert len(item["content"]) > 128 and "DBX-5001" in item["content"]
        # 子段命中项必须恢复父段全文（parent_chunk_id 非空且 content 为父段内容）
        restored = [it for it in out["items"] if it["parent_chunk_id"] is not None]
        assert restored, "应存在子段命中并恢复父段的项"
        assert all(
            len(it["content"]) > 128 and "DBX-5001" in it["content"] for it in restored)
        assert out["citations"] and out["citations"][0]["chunk_seq"] >= 0
    finally:
        s.close()


# ---- KN-02：未配置 embedding → 停 INDEXING 前置 + KN-1001 ----------------------
def test_no_embedding_config_kn1001(sessionmaker_, monkeypatch, _cleanup_state) -> None:
    from backend.core.engines.model_gateway.engine import ModelGateway
    from backend.shared.common.errors import ApiError

    def _boom(self, capability, route_key=None):
        raise ApiError("MODEL-1003", details={"capability": capability})

    monkeypatch.setattr(ModelGateway, "resolve", _boom)
    s = sessionmaker_()
    retry_col = f"embed_TESTKN_{uuid.uuid4().hex[:10]}"
    _cleanup_state["collections"].append(retry_col)
    try:
        ks = _new_ks(s, "TESTKN-set-noemb")
        vid = _upload(s, ks, "manual.md", MD_DOC)
        # embed_fn 不注入 → 走 ModelGateway EMBEDDING 路由（已被 monkeypatch 置未配置）
        from backend.core.modules.knowledge.pipeline import process_document

        assert process_document(vid) == "INDEXING"
        row = s.execute(text(
            "SELECT status, process_step, error_summary FROM document_version "
            "WHERE doc_version_id = :i"
        ), {"i": vid}).first()
        assert row[0] == "INDEXING"
        assert row[1] == "INDEX"
        assert "KN-1001" in (row[2] or "")
        chunk_ids = text("SELECT chunk_id FROM chunk WHERE document_version_id = :i ORDER BY seq")
        before_retry = s.execute(chunk_ids, {"i": vid}).scalars().all()
        assert before_retry
        # 重试接口语义：配置完成后重新跑管道（此处注入确定性 embed 模拟配置完成）
        assert _run_pipeline(vid, retry_col) == "PUBLISHED"
        assert process_document(vid) == "PUBLISHED"
        assert s.execute(chunk_ids, {"i": vid}).scalars().all() == before_retry
    finally:
        s.close()


# ---- KN-04：deprecate 后检索不再命中 + VECTOR_PURGE outbox 行生成 ---------------
def test_deprecate_document(sessionmaker_, collection) -> None:
    s = sessionmaker_()
    try:
        ks = _new_ks(s, "TESTKN-set-dep")
        vid = _upload(s, ks, "manual.md", MD_DOC)
        _run_pipeline(vid, collection)
        doc_id = s.execute(text(
            "SELECT document_id FROM document_version WHERE doc_version_id = :i"
        ), {"i": vid}).scalar_one()
        assert _search([ks], "ODB-2001", collection)["items"]

        from backend.core.modules.knowledge.service import KnowledgeService

        out = KnowledgeService().deprecate_document(
            s, doc_id, reason="DELISTED", created_by="pytest-m2kn")
        s.commit()
        assert out["status"] == "DEPRECATED"
        row = s.execute(text(
            "SELECT status, active_document_id FROM document_version "
            "WHERE doc_version_id = :i"
        ), {"i": vid}).first()
        assert row[0] == "DEPRECATED" and row[1] is None
        # VECTOR_PURGE outbox 行生成
        ob = s.execute(text(
            "SELECT purpose, status, payload_json FROM outbox "
            "WHERE operation_key = :k"
        ), {"k": f"VECTOR_PURGE:{vid}"}).first()
        assert ob is not None
        assert ob[0] == "VECTOR_PURGE" and ob[1] == "PENDING"
        assert ob[2]["version_id"] == vid
        # 提交即不可检索（查询按激活键/成员状态过滤，不等向量删除）
        s.expire_all()
        assert _search([ks], "ODB-2001", collection)["items"] == []
        # dispatcher 消费 VECTOR_PURGE → CONFIRMED（Milvus 向量删除）
        from backend.core.workers.tasks.document import document_vector_purge

        purged = document_vector_purge.run()
        assert purged >= 1
        ob2 = s.execute(text(
            "SELECT status FROM outbox WHERE operation_key = :k"
        ), {"k": f"VECTOR_PURGE:{vid}"}).first()
        s.expire_all()
        assert ob2[0] == "CONFIRMED"
    finally:
        s.close()


# ---- KN-04：remove_from_set 后检索不命中但文档仍 PUBLISHED ----------------------
def test_remove_from_set(sessionmaker_, collection) -> None:
    s = sessionmaker_()
    try:
        ks1 = _new_ks(s, "TESTKN-set-rm1")
        ks2 = _new_ks(s, "TESTKN-set-rm2")
        vid = _upload(s, ks1, "manual.md", MD_DOC)
        from backend.core.modules.knowledge.models import KnowledgeSetMember

        s.add(KnowledgeSetMember(ks_id=ks2, document_version_id=vid,
                                 created_by="pytest-m2kn", updated_by="pytest-m2kn"))
        s.commit()
        _run_pipeline(vid, collection)
        assert _search([ks1], "ODB-2001", collection)["items"]

        from backend.core.modules.knowledge.service import KnowledgeService

        out = KnowledgeService().remove_from_set(
            s, ks1, vid, created_by="pytest-m2kn")
        s.commit()
        assert out["status"] == "REMOVED"
        # 检索不再命中（成员表实时过滤）
        assert _search([ks1], "ODB-2001", collection)["items"] == []
        # 文档本身仍 PUBLISHED、向量与 chunk 不动
        row = s.execute(text(
            "SELECT status, active_document_id FROM document_version "
            "WHERE doc_version_id = :i"
        ), {"i": vid}).first()
        assert row[0] == "PUBLISHED" and row[1] is not None
        # 其它知识集成员仍可检索
        assert _search([ks2], "ODB-2001", collection)["items"]
    finally:
        s.close()


# ---- REST 冒烟（upload multipart / list / search / reprocess / deprecate） -----
ALL_CODES = frozenset({"knowledge:manage", "knowledge:read"})


@pytest.fixture
def client(sessionmaker_, monkeypatch):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from backend.core.api.v1.router import api_v1_router
    from backend.core.modules.authorization.service import AuthorizationService
    from backend.shared.common.errors import ApiError
    from backend.shared.security import deps as deps_mod
    from backend.shared.security.deps import AuthContext

    monkeypatch.setattr(AuthorizationService, "granted_resource_ids",
                        staticmethod(lambda session, user_id, kind, ids: ids))

    monkeypatch.setattr(
        deps_mod, "decode_token",
        lambda token, secret=None, algorithm=None: {"user_id": 990002, "perm_version": 1},
    )
    monkeypatch.setattr(
        deps_mod, "resolve_from_claims",
        lambda claims, use_cache=True: AuthContext(
            user_id=990002, username="TESTKN-op", permission_codes=ALL_CODES),
    )
    app = FastAPI()
    app.include_router(api_v1_router)

    @app.exception_handler(ApiError)
    async def _handler(request, exc):
        return JSONResponse(status_code=exc.status_code, content=exc.envelope())

    return TestClient(app, raise_server_exceptions=True)


def test_rest_smoke(client, sessionmaker_, collection) -> None:
    s = sessionmaker_()
    try:
        ks = _new_ks(s, "TESTKN-set-rest")
        s.commit()
        # upload（multipart；不触发 celery 投递钩子 → job 留 PENDING，直跑管道）
        resp = client.post(
            "/api/v1/knowledge/documents",
            files={"file": ("rest-manual.md", MD_DOC.encode("utf-8"), "text/markdown")},
            data={"knowledge_set_ids": str(ks)},
            headers={"Authorization": "Bearer t"},
        )
        assert resp.status_code == 200, resp.text
        vid = resp.json()["data"]["doc_version_id"]
        # list
        resp = client.get("/api/v1/knowledge/documents", headers={"Authorization": "Bearer t"})
        assert resp.status_code == 200
        assert any(it["doc_version_id"] == vid for it in resp.json()["data"])
        # 直跑管道（模拟 worker）→ search 端点
        assert _run_pipeline(vid, collection) == "PUBLISHED"
        resp = client.post(
            "/api/v1/knowledge/search",
            json={"knowledge_set_ids": [ks], "query": "ODB-2001", "top_k": 5},
            headers={"Authorization": "Bearer t"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["items"]
        # deprecate 端点
        doc_id = s.execute(text(
            "SELECT document_id FROM document_version WHERE doc_version_id = :i"
        ), {"i": vid}).scalar_one()
        resp = client.post(
            f"/api/v1/knowledge/documents/{doc_id}/deprecate",
            json={"reason": "DELISTED"},
            headers={"Authorization": "Bearer t"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["status"] == "DEPRECATED"
        # reprocess 端点对 DEPRECATED 状态 → 409 KN-1003
        resp = client.post(
            f"/api/v1/knowledge/documents/{doc_id}/reprocess",
            headers={"Authorization": "Bearer t"},
        )
        assert resp.status_code == 409
        assert resp.json()["code"] == "KN-1003"
    finally:
        s.close()


# ---- 相关性闸门：无词面命中且向量分低 → 不返回引用（纯函数，不依赖库） ---------
def test_low_relevance_gate() -> None:
    from backend.core.engines.retrieval.engine import ChannelHit
    from backend.core.modules.knowledge.search import low_relevance

    weak = [ChannelHit(chunk_id=1, version_id=1, rank=1, score=0.39)]
    strong = [ChannelHit(chunk_id=2, version_id=1, rank=1, score=0.52)]

    # 无精确/关键词命中 + 向量 0.39 < 0.40 → 过滤
    skip, best = low_relevance([], [], weak, 0.4)
    assert skip is True
    assert best == 0.39
    # 阈值放低到 0.30 → 保留
    assert low_relevance([], [], weak, 0.3)[0] is False
    # 有精确命中的错误码 → 不看向量分，保留
    assert low_relevance([ChannelHit(chunk_id=3, version_id=1, rank=1, score=3.0)],
                         [], weak, 0.4)[0] is False
    # 有关键词命中 → 保留
    assert low_relevance([], [ChannelHit(chunk_id=4, version_id=1, rank=1, score=1.0)],
                         weak, 0.4)[0] is False
    # 向量足够强 → 保留
    assert low_relevance([], [], strong, 0.4)[0] is False
