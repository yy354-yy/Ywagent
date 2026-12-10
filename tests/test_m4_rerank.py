"""M4-61 重排接入检索链路（默认开启，失败自动降级）。

覆盖：
- Reranker：按模型分重排并截断 top_n；未打分候选垫后；
- Reranker：重排服务异常/空结果 → degraded，保持 RRF 顺序；
- Reranker：0/1 条候选不白调重排；
- KnowledgeService.effective_rerank_policy：库配置缺省=开启、显式关闭=关闭、多库取最大 top_n；
- search() 端到端：注入假重排器后 items 带 rerank_score 且按分数降序、debug.rerank 标注来源。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.test_m2_knowledge_kn import embed_port

pytestmark = pytest.mark.usefixtures("kingbase_engine")

PREFIX = "TESTRERANK"

MD_DOC = """# 备份手册

## 全量备份

核心数据库每日凌晨执行全量备份，使用 xtrabackup 物理备份，
备份完成后必须校验备份集可用性。

## 连接池

网关返回 ODB-2001 表示上游数据库连接池耗尽，应检查连接池上限配置。
"""


@pytest.fixture(autouse=True)
def _cleanup(kingbase_engine):
    yield
    stmts = [
        "DELETE FROM job_attempt WHERE job_id IN (SELECT job_id FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id FROM document_version WHERE created_by = 'pytest-rerank'))",
        "DELETE FROM job WHERE business_key IN (SELECT 'knowledge:' || doc_version_id FROM document_version WHERE created_by = 'pytest-rerank')",
        "DELETE FROM chunk_term WHERE chunk_id IN (SELECT chunk_id FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-rerank'))",
        "DELETE FROM chunk WHERE document_version_id IN (SELECT doc_version_id FROM document_version WHERE created_by = 'pytest-rerank')",
        "DELETE FROM knowledge_set_member WHERE ks_id IN (SELECT ks_id FROM knowledge_set WHERE created_by = 'pytest-rerank')",
        "DELETE FROM document_version WHERE created_by = 'pytest-rerank'",
        "DELETE FROM knowledge_set WHERE created_by = 'pytest-rerank'",
        "DELETE FROM knowledge_document WHERE created_by = 'pytest-rerank'",
    ]
    for stmt in stmts:
        try:
            with kingbase_engine.begin() as conn:
                conn.execute(text(stmt))
        except Exception:  # noqa: BLE001 — 清理不阻断用例
            pass


def _cand(chunk_id: int, score: float):
    from backend.core.engines.retrieval.engine import RetrievalCandidate

    return RetrievalCandidate(chunk_id=chunk_id, version_id=1, rrf_score=score)


# ---- 1. 按模型分重排 + top_n 截断 --------------------------------------------
def test_reranker_reorders_and_truncates():
    from backend.core.engines.retrieval.engine import Reranker

    cands = [_cand(1, 0.9), _cand(2, 0.8), _cand(3, 0.7)]

    def _fn(query, documents):
        # 故意与 RRF 顺序相反：3 > 2 > 1
        return [{"index": 0, "score": 0.1}, {"index": 1, "score": 0.5},
                {"index": 2, "score": 0.9}]

    rr = Reranker(_fn, top_n=2, max_candidates=20, model="fake-rerank")
    out = rr.reorder(cands, "备份", lambda ids: {i: f"doc{i}" for i in ids})
    assert [c.chunk_id for c in out] == [3, 2]
    assert out[0].rerank_score == 0.9
    assert out[0].rrf_score_before_rerank == 0.7
    assert rr.last_info["source"] == "model" and rr.last_info["kept"] == 2
    assert rr.degraded is None


# ---- 2. 重排异常 → 降级保持 RRF 顺序 -----------------------------------------
def test_reranker_degrades_on_error():
    from backend.core.engines.retrieval.engine import Reranker

    cands = [_cand(1, 0.9), _cand(2, 0.8)]

    def _boom(query, documents):
        raise RuntimeError("rerank down")

    rr = Reranker(_boom, top_n=8)
    out = rr.reorder(cands, "备份", lambda ids: {i: f"doc{i}" for i in ids})
    assert [c.chunk_id for c in out] == [1, 2]
    assert rr.degraded == "rerank:unavailable"
    assert rr.last_info["source"] == "degraded"
    assert all(c.rerank_score is None for c in out)

    # 空打分同样降级
    rr2 = Reranker(lambda q, d: [], top_n=8)
    out2 = rr2.reorder(cands, "备份", lambda ids: {i: f"doc{i}" for i in ids})
    assert [c.chunk_id for c in out2] == [1, 2]
    assert rr2.degraded == "rerank:empty"


# ---- 3. 0/1 条候选不调用重排 -------------------------------------------------
def test_reranker_skips_single_candidate():
    from backend.core.engines.retrieval.engine import Reranker

    calls = []

    def _fn(query, documents):
        calls.append(documents)
        return [{"index": 0, "score": 1.0}]

    rr = Reranker(_fn, top_n=8)
    out = rr.reorder([_cand(1, 0.9)], "备份", lambda ids: {i: "doc" for i in ids})
    assert [c.chunk_id for c in out] == [1]
    assert calls == [] and rr.last_info["source"] == "skipped"


# ---- 4. 检索策略：缺省开启 / 显式关闭 / 多库取最大 ---------------------------
def test_effective_rerank_policy(sessionmaker_):
    from backend.core.modules.knowledge.models import KnowledgeSet
    from backend.core.modules.knowledge.service import KnowledgeService
    from backend.shared.common.ids import new_public_id

    s = sessionmaker_()
    try:
        def _ks(config):
            ks = KnowledgeSet(public_id=new_public_id(),
                              name=f"{PREFIX}-{uuid.uuid4().hex[:8]}",
                              retriever_config_json=config,
                              created_by="pytest-rerank", updated_by="pytest-rerank")
            s.add(ks)
            s.flush()
            return int(ks.ks_id)

        unset = _ks({})
        on8 = _ks({"rerank_enabled": True, "rerank_top_n": 8})
        on12 = _ks({"rerank_enabled": True, "rerank_top_n": 12})
        off = _ks({"rerank_enabled": False})

        assert KnowledgeService.effective_rerank_policy(s, [unset]) == (True, 8)
        assert KnowledgeService.effective_rerank_policy(s, [off]) == (False, None)
        assert KnowledgeService.effective_rerank_policy(s, [on8, on12]) == (True, 12)
        assert KnowledgeService.effective_rerank_policy(s, [off, unset]) == (True, 8)
        assert KnowledgeService.effective_rerank_policy(s, []) == (None, None)
    finally:
        s.rollback()
        s.close()


# ---- 5. search() 端到端：注入假重排器，结果按重排分排序 ----------------------
def test_search_applies_rerank(sessionmaker_, monkeypatch):
    from backend.core.engines.retrieval.engine import Reranker
    from backend.core.infrastructure.milvus import MilvusVectorStore
    from backend.core.modules.knowledge import pipeline
    from backend.core.modules.knowledge.search import KnowledgeSearchService
    from backend.shared.persistence.base import transactional

    col = f"embed_{PREFIX}_{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(pipeline, "resolve_embed_route", lambda: (embed_port, col))
    # conftest 默认关闭重排以隔离外部服务；本用例验证接入，需显式打开
    from backend.settings import get_settings

    monkeypatch.setattr(get_settings(), "retrieval_rerank_enabled", True)

    def _fake_build(self, top_n):
        return Reranker(
            # 让后一条候选拿到更高分，验证顺序确实由重排决定
            lambda q, docs: [{"index": i, "score": float(i) + 1.0}
                             for i in range(len(docs))],
            top_n=top_n, model="fake-rerank")

    monkeypatch.setattr(KnowledgeSearchService, "_build_reranker", _fake_build)

    s = sessionmaker_()
    try:
        from backend.core.modules.knowledge.models import KnowledgeSet
        from backend.shared.common.ids import new_public_id

        ks = KnowledgeSet(public_id=new_public_id(),
                          name=f"{PREFIX}-{uuid.uuid4().hex[:8]}",
                          created_by="pytest-rerank", updated_by="pytest-rerank")
        s.add(ks)
        s.flush()
        ks_id = int(ks.ks_id)

        from backend.core.modules.knowledge.service import KnowledgeService

        out = KnowledgeService().upload_document(
            s, filename="rerank.md", data=MD_DOC.encode(),
            knowledge_set_ids=[ks_id], created_by="pytest-rerank")
        s.commit()
        vid = int(out["doc_version_id"])
        assert pipeline.process_document(vid, embed_fn=embed_port, collection=col) == "PUBLISHED"

        @transactional()
        def _search():
            from backend.shared.persistence.base import current_session

            return KnowledgeSearchService(embed_fn=embed_port, collection=col).search(
                current_session(), [ks_id], "全量备份 连接池", top_k=5)

        res = _search()
        assert res["total"] >= 1, res
        assert res["debug"]["rerank"]["source"] == "model"
        assert res["debug"]["rerank"]["model"] == "fake-rerank"
        scores = [i["rerank_score"] for i in res["items"]]
        assert all(s is not None for s in scores), res["items"]
        assert scores == sorted(scores, reverse=True), scores
        assert all(i["rrf_score_before_rerank"] is not None for i in res["items"])
    finally:
        s.close()
        MilvusVectorStore(col).drop_collection()
