"""知识三通道检索（M2-KN-03；02 §4、方案 §7.2）。

① 精确匹配通道：chunk_term 命中 query 分词全串/错误码样式（登记正则抽取）；
② 关键词通道（M1 简版）：jieba 分词 → chunk_term 评分（金仓全文索引形态按
   06 附录 A.1 实测选型，M2 先用 term 子表倒排近似，标注 M1 简版）；
③ 向量通道：query embed → Milvus 检索，expr 仅限 knowledge_set 成员 version_id
   集合（权限裁剪前置）；Milvus 不可用时降级跳过并标注 degraded。
→ 去重 → RRF(k=60) 融合 → 父段恢复 → 上下文预算 → 引用结构
（doc_name/version/seq/原文片段）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import text as sa_text

from backend.core.engines.retrieval.engine import (
    ChannelHit,
    RetrievalEngine,
    SearchResult,
)
from backend.core.infrastructure.search import extract_exact_terms, tokenize
from backend.settings import get_settings

logger = logging.getLogger(__name__)


def low_relevance(
    exact: list[ChannelHit], keyword: list[ChannelHit],
    vector: list[ChannelHit], min_score: float,
) -> tuple[bool, float]:
    """相关性闸门（纯函数）：无词面命中且向量最高余弦低于阈值 → 视为库内无相关内容。

    返回 (是否过滤, 向量最高分)。阈值由 `OPS_RETRIEVAL_MIN_VECTOR_SCORE` 控制。
    """
    best = max((h.score for h in vector), default=0.0)
    return (not exact and not keyword and best < min_score), best


class KnowledgeSearchService:
    """检索入口：search(knowledge_set_ids, query, top_k) —— 权限裁剪前置。"""

    def __init__(
        self, *,
        embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
        collection: str | None = None,
    ) -> None:
        self._embed_fn = embed_fn
        self._collection = collection

    # ---- 权限裁剪前置（02 §4.3：授权过滤列表，三通道同一列表） -----------------
    def allowed_versions(self, session: Any, knowledge_set_ids: list[int]) -> list[int]:
        """仅检索成员集内的活动已发布版本（成员 REMOVED / 非 PUBLISHED / 非活动
        一律排除；主体授权在 auth 层 require_permission 解析）。"""
        if not knowledge_set_ids:
            return []
        rows = session.execute(
            sa_text(
                "SELECT m.document_version_id FROM knowledge_set_member m "
                "JOIN document_version v ON v.doc_version_id = m.document_version_id "
                "JOIN knowledge_document d ON d.doc_id = v.document_id "
                "WHERE m.ks_id = ANY(:ks) AND m.status = 'ACTIVE' "
                "AND v.status = 'PUBLISHED' AND v.active_document_id IS NOT NULL "
                "AND d.status = 'ACTIVE'"
            ),
            {"ks": knowledge_set_ids},
        ).scalars().all()
        return [int(r) for r in rows]

    # ---- 三通道 ---------------------------------------------------------------
    def exact_channel(self, session: Any, query: str,
                      version_ids: list[int]) -> list[ChannelHit]:
        """① 精确匹配：错误码/IP/版本号样式（登记正则抽取）→ chunk_term 直查。"""
        if not version_ids:
            return []
        terms = [t for t, _ in extract_exact_terms(query)]
        if not terms:
            return []
        rows = session.execute(
            sa_text(
                "SELECT ct.chunk_id, c.document_version_id, count(DISTINCT ct.term) AS hits "
                "FROM chunk_term ct JOIN chunk c ON c.chunk_id = ct.chunk_id "
                "WHERE ct.term = ANY(:terms) "
                "AND c.document_version_id = ANY(:vids) "
                "GROUP BY ct.chunk_id, c.document_version_id "
                "ORDER BY hits DESC, ct.chunk_id LIMIT 50"
            ),
            {"terms": terms, "vids": version_ids},
        ).all()
        return [ChannelHit(chunk_id=int(r[0]), version_id=int(r[1]), rank=i + 1,
                           score=float(r[2]))
                for i, r in enumerate(rows)]

    def keyword_channel(self, session: Any, query: str,
                        version_ids: list[int]) -> list[ChannelHit]:
        """② 关键词通道（M1 简版）：query 分词 → chunk_term 命中数评分。

        M1 简版说明：金仓全文索引（GIN to_tsvector / lexemes 列索引形态）按
        06 附录 A.1 实测选型接入，本版用 chunk_term 子表倒排近似评分。
        """
        if not version_ids:
            return []
        tokens = tokenize(query)
        if not tokens:
            return []
        rows = session.execute(
            sa_text(
                "SELECT ct.chunk_id, c.document_version_id, count(DISTINCT ct.term) AS hits "
                "FROM chunk_term ct JOIN chunk c ON c.chunk_id = ct.chunk_id "
                "WHERE ct.term = ANY(:tokens) "
                "AND c.document_version_id = ANY(:vids) "
                "GROUP BY ct.chunk_id, c.document_version_id "
                "ORDER BY hits DESC, ct.chunk_id LIMIT :lim"
            ),
            {"tokens": tokens, "vids": version_ids,
             "lim": get_settings().retrieval_keyword_top_k},
        ).all()
        return [ChannelHit(chunk_id=int(r[0]), version_id=int(r[1]), rank=i + 1,
                           score=float(r[2]))
                for i, r in enumerate(rows)]

    def vector_channel(
        self, session: Any, query: str, version_ids: list[int],
        degraded: list[str],
    ) -> list[ChannelHit]:
        """③ 向量通道：query embed → Milvus（expr 限成员 version_id 集合）。

        Milvus/模型不可用 → 降级跳过（degraded 标注），不影响双通道结果。
        """
        if not version_ids:
            return []
        try:
            if self._embed_fn is None:
                from backend.core.modules.knowledge.pipeline import resolve_embed_route

                embed_fn, collection = resolve_embed_route()
            else:
                embed_fn = self._embed_fn
                collection = self._collection or "embed_local_test"
            vec = embed_fn([query])[0]
        except Exception as exc:  # noqa: BLE001 — 模型侧不可用同样降级
            logger.warning("vector channel degraded (embed): %s", exc)
            degraded.append("vector:embed_unavailable")
            return []
        try:
            from backend.core.infrastructure.milvus import MilvusVectorStore

            expr = f"version_id in {version_ids}"
            hits = MilvusVectorStore(collection).search(
                vec, get_settings().retrieval_vector_top_k, expr=expr)
        except Exception as exc:  # noqa: BLE001 — Milvus 不可用降级
            logger.warning("vector channel degraded (milvus): %s", exc)
            degraded.append("vector:milvus_unavailable")
            return []
        return [ChannelHit(chunk_id=h.chunk_id, version_id=h.version_id,
                           rank=i + 1, score=h.score)
                for i, h in enumerate(hits)]

    # ---- 主入口 ---------------------------------------------------------------
    def search(
        self, session: Any, knowledge_set_ids: list[int], query: str,
        top_k: int = 8,
    ) -> dict:
        """检索入口：三通道 → RRF 融合 → 父段恢复 → 预算 → 引用。"""
        version_ids = self.allowed_versions(session, knowledge_set_ids)
        if not version_ids or not query.strip():
            return {"query": query, "items": [], "citations": [],
                    "degraded": [], "total": 0}

        degraded: list[str] = []
        exact = self.exact_channel(session, query, version_ids)
        keyword = self.keyword_channel(session, query, version_ids)
        vector = self.vector_channel(session, query, version_ids, degraded)
        channels: dict[str, list[ChannelHit]] = {
            "exact": exact,
            "keyword": keyword,
            "vector": vector,
        }

        # 相关性闸门：库内没有词面命中时只看向量；最高余弦低于阈值说明“没有相关内容”，
        # 直接返回空，避免无关问题被 top-k 硬凑出引用（回答仍可基于常识但不带引用）。
        min_score = float(get_settings().retrieval_min_vector_score)
        skip, best_vector = low_relevance(exact, keyword, vector, min_score)
        if skip:
            return {
                "query": query, "items": [], "citations": [], "degraded": degraded,
                "debug": {
                    "best_vector_score": round(best_vector, 4),
                    "min_vector_score": min_score,
                    "filtered": "low_relevance",
                },
                "total": 0,
            }

        engine = RetrievalEngine(
            rrf_k=get_settings().retrieval_rrf_k,
            max_tokens=get_settings().retrieval_context_max_tokens,
            chunk_lookup=lambda ids: self._chunk_lookup(session, ids),
            doc_meta_lookup=lambda vids: self._doc_meta_lookup(session, vids),
            snippet_lookup=lambda ids: self._snippet_lookup(session, ids),
        )
        result: SearchResult = engine.postprocess(channels)
        result.degraded = degraded
        return {
            "query": query,
            "items": [
                {"chunk_id": c.chunk_id, "version_id": c.version_id,
                 "parent_chunk_id": c.parent_chunk_id, "rrf_score": round(c.rrf_score, 6),
                 "channels": c.channel_hits, "content": c.context_content,
                 "truncated": c.truncated}
                for c in result.items[:top_k]
            ],
            "citations": [
                {"doc_id": c.doc_id, "doc_name": c.doc_name, "version": c.version,
                 "chunk_seq": c.chunk_seq, "section_path": c.section_path,
                 "snippet": c.snippet, "document_version_id": c.document_version_id,
                 "chunk_id": c.chunk_id}
                for c in result.citations[:top_k]
            ],
            "degraded": result.degraded,
            "debug": result.debug,
            "total": len(result.items),
        }

    # ---- 装配查询（父段/引用元数据） --------------------------------------------
    @staticmethod
    def _chunk_lookup(session: Any, chunk_ids: list[int]) -> dict[int, tuple[int | None, str]]:
        """父段恢复：子段 → 父段内容；父段/无父子段 → 自身内容。"""
        if not chunk_ids:
            return {}
        rows = session.execute(
            sa_text(
                "SELECT c.chunk_id, c.parent_chunk_id, p.content, c.content "
                "FROM chunk c LEFT JOIN chunk p ON p.chunk_id = c.parent_chunk_id "
                "WHERE c.chunk_id = ANY(:ids)"
            ),
            {"ids": chunk_ids},
        ).all()
        out: dict[int, tuple[int | None, str]] = {}
        for cid, pid, pcontent, ccontent in rows:
            content = str(pcontent if pcontent is not None else ccontent or "")
            out[int(cid)] = (int(pid) if pid is not None else None, content)
        return out

    @staticmethod
    def _doc_meta_lookup(session: Any, version_ids: list[int]) -> dict[int, tuple[int, str, int]]:
        if not version_ids:
            return {}
        rows = session.execute(
            sa_text(
                "SELECT v.doc_version_id, d.doc_id, d.title, v.version "
                "FROM document_version v JOIN knowledge_document d "
                "ON d.doc_id = v.document_id WHERE v.doc_version_id = ANY(:vids)"
            ),
            {"vids": version_ids},
        ).all()
        return {int(r[0]): (int(r[1]), str(r[2]), int(r[3])) for r in rows}

    @staticmethod
    def _snippet_lookup(session: Any, chunk_ids: list[int]) -> dict[int, tuple[int, int, str | None, str]]:
        """引用片段：命中子段原文（父段恢复只影响上下文内容，不改变引用定位）。"""
        if not chunk_ids:
            return {}
        rows = session.execute(
            sa_text(
                "SELECT chunk_id, document_version_id, seq, section_path, content "
                "FROM chunk WHERE chunk_id = ANY(:ids)"
            ),
            {"ids": chunk_ids},
        ).all()
        out = {}
        for cid, vid, seq, spath, content in rows:
            snippet = str(content or "")
            out[int(cid)] = (int(seq), spath, snippet[:200])  # (seq, section_path, snippet)
        return out
