"""M4-58 BM25 全文检索定向用例（真 Milvus 3.0.7 + 真金仓）。

覆盖：
- 新建集合自带 text/sparse/BM25 Function，schema 探测为就绪，中文 BM25 命中；
- 旧集合（仅向量字段）写入不报错、检索返回空、可显式升级重建；
- 关键词通道优先 BM25，旧集合降级 chunk_term 并在 debug 标记来源；
- 手工修改分段后 text 同步写回，BM25 能检索到新内容；
- 已发布文档 reprocess 走整版重建，重建后 BM25 恢复；
- 向量索引诊断接口字段（bm25_ready / drift）。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.test_m2_knowledge_kn import embed_port

pytestmark = pytest.mark.usefixtures("kingbase_engine")

DIM = 32
PREFIX = "TESTBM25"


# ---- 清理（每个语句独立事务，避免单条 FK 失败导致整体回滚） --------------------
@pytest.fixture(autouse=True)
def _cleanup(kingbase_engine):
    yield
    stmts = [
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id FROM document_version WHERE created_by = 'pytest-bm25'))",
        "DELETE FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id FROM document_version WHERE created_by = 'pytest-bm25')",
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-bm25'))",
        "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-bm25')",
        "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id FROM knowledge_set WHERE created_by = 'pytest-bm25')",
        "DELETE FROM document_version WHERE created_by = 'pytest-bm25'",
        "DELETE FROM knowledge_set WHERE created_by = 'pytest-bm25'",
        "DELETE FROM knowledge_document WHERE created_by = 'pytest-bm25'",
    ]
    for stmt in stmts:
        try:
            with kingbase_engine.begin() as conn:
                conn.execute(text(stmt))
        except Exception:  # noqa: BLE001 — 清理不阻断后续用例
            pass


def _collection(tag: str = "bm25") -> str:
    return f"embed_{PREFIX}_{tag}_{uuid.uuid4().hex[:8]}"


def _new_ks(session) -> int:
    from backend.core.modules.knowledge.models import KnowledgeSet
    from backend.shared.common.ids import new_public_id

    ks = KnowledgeSet(public_id=new_public_id(), name=f"{PREFIX}-{uuid.uuid4().hex[:8]}",
                      created_by="pytest-bm25", updated_by="pytest-bm25")
    session.add(ks)
    session.flush()
    return ks.ks_id


def _upload(session, ks_id: int, content: str) -> int:
    from backend.core.modules.knowledge.service import KnowledgeService

    out = KnowledgeService().upload_document(
        session, filename="bm25.md", data=content.encode(),
        knowledge_set_ids=[ks_id], created_by="pytest-bm25")
    session.commit()
    return int(out["doc_version_id"])


MD_DOC = """# 备份手册

## 全量备份

核心数据库每日凌晨执行全量备份，使用 xtrabackup 物理备份，
备份完成后必须校验备份集可用性，并保留最近三十天副本。

## 连接池

网关返回 ODB-2001 表示上游数据库连接池耗尽，应检查连接池上限配置。
"""


# ---- 1. 新集合 BM25 schema + 中文命中 ----------------------------------------
def test_new_collection_bm25_roundtrip():
    from backend.core.infrastructure.milvus import MilvusVectorStore, VectorRecord

    col = _collection("round")
    store = MilvusVectorStore(col)
    try:
        store.upsert([
            VectorRecord(chunk_id=1, doc_id=1, version_id=1, chunk_seq=1,
                         vector=[1.0] + [0.0] * (DIM - 1),
                         text="核心数据库每日凌晨执行全量备份，使用 xtrabackup"),
            VectorRecord(chunk_id=2, doc_id=1, version_id=1, chunk_seq=2,
                         vector=[0.0, 1.0] + [0.0] * (DIM - 2),
                         text="网关连接池耗尽时检查连接池上限"),
        ])
        status = store.collection_status()
        assert status["exists"] and status["bm25_ready"], status
        assert "text" in status["fields"] and "sparse" in status["fields"]

        hits = store.search_bm25("全量备份", 5)
        assert hits and hits[0].chunk_id == 1
        assert store.search_bm25("完全不存在的词项", 5) == []
    finally:
        store.drop_collection()


# ---- 2. 旧集合（仅向量）→ 写入不报错 / 检索为空 / 可升级重建 -------------------
def test_legacy_collection_upgrade():
    from pymilvus import Collection, CollectionSchema, DataType, FieldSchema, connections

    from backend.core.infrastructure.milvus import MilvusVectorStore, VectorRecord

    col = _collection("legacy")
    connections.connect(alias="default", uri="http://192.168.27.129:19530", timeout=10)
    fields = [
        FieldSchema("id", DataType.INT64, is_primary=True),
        FieldSchema("vec", DataType.FLOAT_VECTOR, dim=DIM),
        FieldSchema("doc_id", DataType.INT64),
        FieldSchema("version_id", DataType.INT64),
        FieldSchema("chunk_seq", DataType.INT64),
    ]
    legacy = Collection(col, CollectionSchema(fields))
    legacy.create_index("vec", {"index_type": "HNSW", "metric_type": "COSINE", "params": {}})
    legacy.load()
    store = MilvusVectorStore(col)
    try:
        assert store.collection_status()["bm25_ready"] is False
        store.upsert([VectorRecord(chunk_id=1, doc_id=1, version_id=1, chunk_seq=1,
                                   vector=[1.0] + [0.0] * (DIM - 1),
                                   text="旧集合写入不应报错")])
        assert store.search_bm25("旧集合", 5) == []

        assert store.ensure_collection(dim=DIM, upgrade=True) is True
        assert store.collection_status()["bm25_ready"] is True
        store.upsert([VectorRecord(chunk_id=2, doc_id=1, version_id=1, chunk_seq=2,
                                   vector=[1.0] + [0.0] * (DIM - 1),
                                   text="升级之后 BM25 检索可用")])
        hits = store.search_bm25("升级检索", 5)
        assert hits and hits[0].chunk_id == 2
    finally:
        store.drop_collection()


# ---- 3. 关键词通道 BM25 / 旧集合降级 chunk_term -------------------------------
def test_keyword_channel_sources(sessionmaker_, monkeypatch):
    from backend.core.infrastructure.milvus import MilvusVectorStore
    from backend.core.modules.knowledge import pipeline
    from backend.core.modules.knowledge.search import KnowledgeSearchService
    from backend.shared.persistence.base import transactional

    bm25_col = _collection("kw")
    legacy_col = _collection("kwlegacy")
    monkeypatch.setattr(pipeline, "resolve_embed_route", lambda: (embed_port, bm25_col))

    s = sessionmaker_()
    try:
        ks = _new_ks(s)
        vid = _upload(s, ks, MD_DOC)
        assert pipeline.process_document(vid, embed_fn=embed_port, collection=bm25_col) == "PUBLISHED"

        @transactional()
        def _bm25():
            from backend.shared.persistence.base import current_session

            svc = KnowledgeSearchService(embed_fn=embed_port, collection=bm25_col)
            ses = current_session()
            vids = svc.allowed_versions(ses, [ks])
            hits = svc.keyword_channel(ses, "全量备份 xtrabackup", vids)
            return svc.keyword_source, [h.chunk_id for h in hits]

        source, hits = _bm25()
        assert source == "bm25", source
        assert hits, "BM25 应命中备份段落"

        # 旧集合：管道只写 dense，关键词通道降级 chunk_term
        ks2 = _new_ks(s)
        vid2 = _upload(s, ks2, MD_DOC)
        s.commit()
        from pymilvus import Collection, CollectionSchema, DataType, FieldSchema

        fields = [
            FieldSchema("id", DataType.INT64, is_primary=True),
            FieldSchema("vec", DataType.FLOAT_VECTOR, dim=DIM),
            FieldSchema("doc_id", DataType.INT64),
            FieldSchema("version_id", DataType.INT64),
            FieldSchema("chunk_seq", DataType.INT64),
        ]
        legacy = Collection(legacy_col, CollectionSchema(fields))
        legacy.create_index("vec", {"index_type": "HNSW", "metric_type": "COSINE",
                                    "params": {}})
        legacy.load()
        assert pipeline.process_document(
            vid2, embed_fn=embed_port, collection=legacy_col) == "PUBLISHED"

        @transactional()
        def _fallback():
            from backend.shared.persistence.base import current_session

            svc = KnowledgeSearchService(embed_fn=embed_port, collection=legacy_col)
            ses = current_session()
            vids = svc.allowed_versions(ses, [ks2])
            hits = svc.keyword_channel(ses, "全量备份", vids)
            return svc.keyword_source, [h.chunk_id for h in hits]

        source2, hits2 = _fallback()
        assert source2 == "chunk_term_fallback", source2
        assert hits2, "chunk_term 兜底应命中"
    finally:
        s.close()
        MilvusVectorStore(bm25_col).drop_collection()
        MilvusVectorStore(legacy_col).drop_collection()


# ---- 4. 手工改分段：text 同步写回，BM25 可检索新内容 --------------------------
def test_update_chunk_reindexes_bm25(sessionmaker_, monkeypatch):
    from backend.core.infrastructure.milvus import MilvusVectorStore
    from backend.core.modules.knowledge import pipeline
    from backend.core.modules.knowledge.service import KnowledgeService
    import backend.core.engines.model_gateway.engine as mg_engine

    col = _collection("upd")
    monkeypatch.setattr(pipeline, "resolve_embed_route", lambda: (embed_port, col))

    class _FakeGateway:
        def embed(self, texts):
            return embed_port(texts)

    monkeypatch.setattr(mg_engine, "ModelGateway", _FakeGateway)

    s = sessionmaker_()
    try:
        ks = _new_ks(s)
        vid = _upload(s, ks, MD_DOC)
        assert pipeline.process_document(vid, embed_fn=embed_port, collection=col) == "PUBLISHED"
        chunk_id = int(s.execute(text(
            "SELECT chunk_id FROM chunk WHERE document_version_id = :v ORDER BY seq LIMIT 1"
        ), {"v": vid}).scalar_one())

        KnowledgeService().update_chunk(
            s, chunk_id, "蓝鲸专用备份口令 ZZZ-9911，仅用于 BM25 验证", operator="pytest-bm25")
        s.commit()

        hits = MilvusVectorStore(col).search_bm25("蓝鲸专用备份口令", 5)
        assert hits and hits[0].chunk_id == chunk_id
    finally:
        s.close()
        MilvusVectorStore(col).drop_collection()


# ---- 5. 已发布版本 reprocess = 整版重建（含 BM25） ----------------------------
def test_reprocess_published_rebuilds(sessionmaker_, monkeypatch):
    from backend.core.infrastructure.milvus import MilvusVectorStore
    from backend.core.modules.knowledge import pipeline
    from backend.core.modules.knowledge.service import KnowledgeService
    from backend.core.workers.tasks.document import document_process

    col = _collection("rebuild")
    monkeypatch.setattr(pipeline, "resolve_embed_route", lambda: (embed_port, col))

    s = sessionmaker_()
    try:
        ks = _new_ks(s)
        vid = _upload(s, ks, MD_DOC)
        assert pipeline.process_document(vid, embed_fn=embed_port, collection=col) == "PUBLISHED"
        doc_id = int(s.execute(text(
            "SELECT document_id FROM document_version WHERE doc_version_id = :v"
        ), {"v": vid}).scalar_one())
        chunks_before = s.execute(text(
            "SELECT chunk_id, seq, content FROM chunk WHERE document_version_id = :v "
            "ORDER BY seq"), {"v": vid}).all()

        out = KnowledgeService().reprocess(s, doc_id, created_by="pytest-bm25")
        assert out["action"] == "rebuild"
        row = s.execute(text(
            "SELECT status FROM document_version WHERE doc_version_id = :v"
        ), {"v": vid}).scalar_one()
        assert row == "INDEX_STALE"
        job_id = s.execute(text(
            "SELECT job_id FROM job WHERE business_key = :k AND status = 'PENDING'"
        ), {"k": f"knowledge:{vid}"}).scalar_one()

        # INDEX_STALE 版本再次 reprocess 仍应允许（覆盖重复点击）
        assert KnowledgeService().reprocess(s, doc_id, created_by="pytest-bm25")["action"] == "rebuild"
        s.commit()

        assert document_process(job_id) == "SUCCEEDED"
        assert s.execute(text(
            "SELECT status FROM document_version WHERE doc_version_id = :v"
        ), {"v": vid}).scalar_one() == "PUBLISHED"
        assert MilvusVectorStore(col).search_bm25("连接池耗尽", 3)
        chunks_after = s.execute(text(
            "SELECT chunk_id, seq, content FROM chunk WHERE document_version_id = :v "
            "ORDER BY seq"), {"v": vid}).all()
        assert chunks_after == chunks_before, "重建索引不应重跑解析/分段"

        # 诊断快照
        status = KnowledgeService().vector_index_status(s)
        assert status["collection"] == col
        assert status["bm25_ready"] is True and status["bm25_enabled"] is True
        assert status["drift"] is False
        assert status["db_chunks"] == status["rows"]
    finally:
        s.close()
        MilvusVectorStore(col).drop_collection()


# ---- 6. search() 端到端：三通道融合不因通道对象结构报 500 ----------------------
def test_search_end_to_end_three_channels(sessionmaker_, monkeypatch):
    from backend.core.infrastructure.milvus import MilvusVectorStore
    from backend.core.modules.knowledge import pipeline
    from backend.core.modules.knowledge.search import KnowledgeSearchService
    from backend.shared.persistence.base import transactional

    col = _collection("e2e")
    monkeypatch.setattr(pipeline, "resolve_embed_route", lambda: (embed_port, col))

    s = sessionmaker_()
    try:
        ks = _new_ks(s)
        vid = _upload(s, ks, MD_DOC)
        assert pipeline.process_document(vid, embed_fn=embed_port, collection=col) == "PUBLISHED"

        @transactional()
        def _search():
            from backend.shared.persistence.base import current_session

            svc = KnowledgeSearchService(embed_fn=embed_port, collection=col)
            return svc.search(current_session(), [ks], "全量备份 xtrabackup", top_k=3)

        out = _search()
        assert out["total"] >= 1, out
        assert out["items"] and out["citations"]
        # 三通道齐全：关键词走 BM25，向量通道有召回
        counts = out["debug"]["channel_counts"]
        assert {"exact", "keyword", "vector"} <= set(counts)
        assert out["debug"]["keyword_source"] == "bm25"
        assert counts["keyword"] > 0 and counts["vector"] > 0
        # 通用精确通道：查询里的「全量备份」应原文命中
        assert counts["exact"] > 0
    finally:
        s.close()
        MilvusVectorStore(col).drop_collection()


# ---- 7. 通用精确检索：任意短语/型号原文命中，不限于错误码 --------------------
def test_exact_phrase_channel_general(sessionmaker_, monkeypatch):
    from backend.core.infrastructure.milvus import MilvusVectorStore
    from backend.core.modules.knowledge import pipeline
    from backend.core.modules.knowledge.search import KnowledgeSearchService
    from backend.settings import get_settings
    from backend.shared.persistence.base import transactional

    col = _collection("phrase")
    monkeypatch.setattr(pipeline, "resolve_embed_route", lambda: (embed_port, col))

    s = sessionmaker_()
    try:
        ks = _new_ks(s)
        vid = _upload(s, ks, MD_DOC)
        assert pipeline.process_document(vid, embed_fn=embed_port, collection=col) == "PUBLISHED"

        @transactional()
        def _exact(query):
            from backend.shared.persistence.base import current_session

            svc = KnowledgeSearchService(embed_fn=embed_port, collection=col)
            ses = current_session()
            vids = svc.allowed_versions(ses, [ks])
            return [h.chunk_id for h in svc.exact_channel(ses, query, vids)]

        assert _exact("全量备份"), "普通中文短语应命中"
        assert _exact("xtrabackup"), "英文型号应命中"
        assert _exact("ODB-2001"), "登记精确项仍应命中"
        assert _exact("完全不存在的短语") == []
        # 中文长句无空格：整句落空后退回分词片段（数据库/备份…）
        assert _exact("核心数据库备份校验"), "长句应按分词片段原文命中"

        # 关闭开关 → 退回只认登记精确项
        monkeypatch.setattr(get_settings(), "retrieval_exact_phrase_enabled", False)
        assert _exact("全量备份") == []
        assert _exact("ODB-2001"), "关闭短语通道不影响错误码匹配"
    finally:
        s.close()
        MilvusVectorStore(col).drop_collection()


# ---- 8. RRF 融合容错：通道对象缺 rank 时按返回顺序计名次 ----------------------
def test_rrf_fuse_tolerates_missing_rank():
    from types import SimpleNamespace

    from backend.core.engines.retrieval.engine import RRFFusion

    hits = [
        SimpleNamespace(chunk_id=11, version_id=1, score=0.9),
        SimpleNamespace(chunk_id=12, version_id=1, score=0.8),
    ]
    fused = RRFFusion(k=60).fuse({"hybrid": hits})
    assert [c.chunk_id for c in fused] == [11, 12]
    assert fused[0].rrf_score > fused[1].rrf_score

