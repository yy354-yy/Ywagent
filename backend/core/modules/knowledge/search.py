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
import re
from collections.abc import Callable
from typing import Any

from sqlalchemy import text as sa_text

from backend.core.engines.retrieval.engine import (
    ChannelHit,
    Reranker,
    RetrievalEngine,
    SearchResult,
)
from backend.core.infrastructure.search import extract_exact_terms, tokenize
from backend.settings import get_settings
from backend.shared.common.retrieval_progress import observe_channel

logger = logging.getLogger(__name__)

_PHRASE_SPLIT_RE = re.compile(r"[\s,，.。;；:：!！?？、|/]+")
_PHRASE_TRIM = "\"'“”‘’《》「」()（）[]【】，。？！；：、·…"


def _phrase_candidates(query: str, max_chars: int = 64) -> list[str]:
    """通用精确检索的短语候选：整句优先，其次空格/标点切片（≥2 字，最多 4 条）。

    整句只在不超过 max_chars 时使用；切片让「金仓 数据库迁移」这类多词查询
    也能按单个片段做原文匹配。纯标点、单字片段一律丢弃，避免噪声。
    """
    raw = " ".join((query or "").split()).strip().strip(_PHRASE_TRIM)
    if not raw:
        return []
    out: list[str] = []

    def _push(text: str) -> None:
        text = text.strip().strip(_PHRASE_TRIM).strip()
        if len(text) < 2 or text in out:
            return
        out.append(text)

    if len(raw) <= max(8, int(max_chars)):
        _push(raw)
    for part in _PHRASE_SPLIT_RE.split(raw):
        if len(out) >= 4:
            break
        _push(part)
    return out[:4]


def _token_phrases(query: str, max_terms: int = 4) -> list[str]:
    """分词兜底短语：中文长句无空格时取较长实词（≥3 字，长词优先，最多 4 条）。"""
    tokens = [t for t in tokenize(query) if len(t) >= 3 and not t.isdigit()]
    out: list[str] = []
    for tok in sorted(tokens, key=len, reverse=True):
        if tok not in out:
            out.append(tok)
    return out[:max_terms]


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
        # 关键词通道实际生效路径（bm25 / chunk_term / none），写入检索 debug
        self.keyword_source = "none"
        self.keyword_degraded: str | None = None
        # 重排降级原因（route_missing / unavailable / empty），写入 degraded
        self.rerank_degraded: str | None = None
        self.rerank_error: str | None = None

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
        """① 精确匹配：原文短语（通用，M4-60）+ 登记精确项（错误码/IP/版本号）。

        - 原文短语：查询整句或空格/标点切片，作为子串在分段正文里匹配，
          按出现次数排序（大小写不敏感）；中文、英文、型号都能用；
        - 登记精确项：chunk_term 等值匹配（错误码统一大写），保留原有能力。
        两路按 chunk_id 去重，短语命中排在前面；名次交给外层 RRF 统一计分。
        """
        if not version_ids:
            return []
        settings = get_settings()
        limit = max(1, int(settings.retrieval_exact_phrase_top_k))
        merged: dict[int, list[Any]] = {}
        order: list[int] = []

        def _add(chunk_id: int, version_id: int, score: float) -> None:
            if chunk_id in merged:
                if score > merged[chunk_id][1]:
                    merged[chunk_id][1] = float(score)
                return
            merged[chunk_id] = [int(version_id), float(score)]
            order.append(chunk_id)

        if settings.retrieval_exact_phrase_enabled:
            def _scan(phrase: str) -> None:
                rows = session.execute(
                    sa_text(
                        "SELECT c.chunk_id, c.document_version_id, "
                        "  (length(lower(c.content)) - "
                        "   length(replace(lower(c.content), lower(:p), ''))) "
                        "   / greatest(length(:p), 1) AS occ "
                        "FROM chunk c "
                        "WHERE c.document_version_id = ANY(:vids) "
                        "  AND position(lower(:p) in lower(c.content)) > 0 "
                        "ORDER BY occ DESC, length(c.content) ASC, c.chunk_id "
                        "LIMIT :lim"
                    ),
                    {"p": phrase, "vids": version_ids, "lim": limit},
                ).all()
                for r in rows:
                    _add(int(r[0]), int(r[1]), float(r[2] or 0) + 1.0)

            phrases = _phrase_candidates(
                query, settings.retrieval_exact_phrase_max_chars)
            for phrase in phrases:
                _scan(phrase)
            # 中文长句没有空格时，整句精确匹配往往落空：退回分词片段补一次，
            # 让「数据库连接池耗尽」这类查询也能按「连接池」做原文命中。
            if not order and len(phrases) <= 1:
                for phrase in _token_phrases(query):
                    _scan(phrase)

        terms = [t for t, _ in extract_exact_terms(query)]
        if terms:
            rows = session.execute(
                sa_text(
                    "SELECT ct.chunk_id, c.document_version_id, "
                    "  count(DISTINCT ct.term) AS hits "
                    "FROM chunk_term ct JOIN chunk c ON c.chunk_id = ct.chunk_id "
                    "WHERE ct.term = ANY(:terms) "
                    "AND c.document_version_id = ANY(:vids) "
                    "GROUP BY ct.chunk_id, c.document_version_id "
                    "ORDER BY hits DESC, ct.chunk_id LIMIT 50"
                ),
                {"terms": terms, "vids": version_ids},
            ).all()
            for r in rows:
                # 登记精确项比子串命中断言更强，加分让它排在短语命中之前
                _add(int(r[0]), int(r[1]), float(r[2]) * 10.0)

        return [ChannelHit(chunk_id=cid, version_id=int(merged[cid][0]),
                           rank=i + 1, score=merged[cid][1])
                for i, cid in enumerate(order[:limit])]

    def keyword_channel(self, session: Any, query: str,
                        version_ids: list[int]) -> list[ChannelHit]:
        """② 关键词通道：Milvus ≥2.5 原生 BM25 全文检索（真算法：IDF + 长度归一化）。

        - 集合 BM25 就绪 → 服务端 chinese 分析器检索；无命中时再用 chunk_term
          兜底补召回（BM25 词表与用户词典存在差异）；
        - Milvus 不可用 / 集合无 sparse 字段（2.4 或旧集合）→ 降级 chunk_term
          子表倒排近似评分（M1 简版，金仓全文索引形态按 06 附录 A.1 实测选型）。
        实际路径记录在 self.keyword_source，供检索 debug 与前端诊断展示。
        """
        self.keyword_source = "none"
        if not version_ids:
            return []
        settings = get_settings()
        if settings.retrieval_bm25_enabled:
            try:
                if self._embed_fn is None:
                    from backend.core.modules.knowledge.pipeline import resolve_embed_route

                    _, collection = resolve_embed_route()
                else:
                    collection = self._collection or "embed_local_test"
                from backend.core.infrastructure.milvus import MilvusVectorStore

                expr = f"version_id in {version_ids}"
                store = MilvusVectorStore(collection)
                if store.bm25_ready():
                    hits = store.search_bm25(
                        query, settings.retrieval_keyword_top_k, expr=expr)
                    if hits:
                        self.keyword_source = "bm25"
                        return [ChannelHit(
                            chunk_id=h.chunk_id, version_id=h.version_id,
                            rank=i + 1, score=h.score)
                            for i, h in enumerate(hits)]
                    # BM25 有效但无命中：继续走 chunk_term 补召回
                    self.keyword_source = "bm25_empty"
                else:
                    self.keyword_source = "legacy_collection"
            except Exception as exc:  # noqa: BLE001 — Milvus 不可用降级
                logger.warning("keyword channel bm25 degraded: %s", exc)
                self.keyword_degraded = "keyword:bm25_unavailable"
                self.keyword_source = "bm25_error"
        fallback = self._keyword_channel_chunkterm(session, query, version_ids)
        if fallback and self.keyword_source in (
                "bm25_empty", "legacy_collection", "bm25_error"):
            self.keyword_source = "chunk_term_fallback"
        elif not fallback and self.keyword_source == "none":
            self.keyword_source = "chunk_term"
        return fallback

    def _keyword_channel_chunkterm(
        self, session: Any, query: str, version_ids: list[int],
    ) -> list[ChannelHit]:
        """chunk_term 近似评分（M1 简版降级路径）。"""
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
    def _build_reranker(self, top_n: int) -> Reranker | None:
        """按 RERANK 路由装配重排器；路由未配置时返回 None（检索继续走 RRF）。"""
        from backend.core.engines.model_gateway.engine import (
            CAPABILITY_RERANK,
            ERR_NOT_CONFIGURED,
            ModelGateway,
        )
        from backend.shared.common.errors import ApiError

        gateway = ModelGateway()
        try:
            route = gateway.resolve(CAPABILITY_RERANK)
        except ApiError as exc:
            self.rerank_degraded = (
                "rerank:route_missing" if exc.code == ERR_NOT_CONFIGURED
                else f"rerank:{exc.code}")
            self.rerank_error = str(exc.details or exc)[:200]
            return None
        except Exception as exc:  # noqa: BLE001 — 重排是增强项，异常一律降级
            self.rerank_degraded = "rerank:unavailable"
            self.rerank_error = f"{type(exc).__name__}: {exc}"[:200]
            return None

        settings = get_settings()
        return Reranker(
            lambda query, documents: gateway.rerank(query, documents, top_n=top_n),
            top_n=top_n,
            max_candidates=settings.retrieval_rerank_candidates,
            model=route.model_name,
        )

    def search(
        self, session: Any, knowledge_set_ids: list[int], query: str,
        top_k: int = 8, *,
        rerank_enabled: bool | None = None, rerank_top_n: int | None = None,
        keyword_weight: float | None = None,
    ) -> dict:
        """检索入口：三通道 → RRF 融合 → 重排 → 父段恢复 → 预算 → 引用。

        rerank_enabled/rerank_top_n 由调用方按知识库检索策略传入；None 表示用全局
        settings 默认值（默认开启）。
        """
        version_ids = self.allowed_versions(session, knowledge_set_ids)
        if not version_ids or not query.strip():
            return {"query": query, "items": [], "citations": [],
                    "degraded": [], "total": 0}

        degraded: list[str] = []
        exact, keyword, vector = [], [], []
        if keyword_weight != 0:
            with observe_channel('exact') as progress:
                exact = self.exact_channel(session, query, version_ids)
                progress['count'] = len(exact)
            with observe_channel('keyword') as progress:
                keyword = self.keyword_channel(session, query, version_ids)
                progress.update(count=len(keyword), degraded=bool(self.keyword_degraded))
        if keyword_weight != 1:
            with observe_channel('vector') as progress:
                vector = self.vector_channel(session, query, version_ids, degraded)
                progress.update(count=len(vector), degraded=bool(degraded))
        if self.keyword_degraded:
            degraded.append(self.keyword_degraded)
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
                    "keyword_source": self.keyword_source,
                    "channel_counts": {k: len(v) for k, v in channels.items()},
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

        settings = get_settings()
        want_rerank = (settings.retrieval_rerank_enabled
                       if rerank_enabled is None else bool(rerank_enabled))
        reranker = None
        if want_rerank:
            top_n = int(rerank_top_n if rerank_top_n is not None
                        else settings.retrieval_rerank_top_n)
            reranker = self._build_reranker(top_n)
            if reranker is None and self.rerank_degraded:
                degraded.append(self.rerank_degraded)

        result: SearchResult = engine.postprocess(
            channels, query=query, reranker=reranker, keyword_weight=keyword_weight,
            text_lookup=lambda ids: self._rerank_text_lookup(session, ids),
        )
        result.degraded = list(dict.fromkeys(degraded + result.degraded))
        debug: dict = {
            **result.debug,
            "keyword_source": self.keyword_source,
            "channel_counts": {k: len(v) for k, v in channels.items()},
        }
        if reranker is None:
            debug["rerank"] = {
                "enabled": bool(want_rerank), "source": "disabled" if not want_rerank else "unavailable",
                "error": self.rerank_error,
            }
        return {
            "query": query,
            "items": [
                {"chunk_id": c.chunk_id, "version_id": c.version_id,
                 "parent_chunk_id": c.parent_chunk_id, "rrf_score": round(c.rrf_score, 6),
                 "rrf_score_before_rerank": (None if c.rrf_score_before_rerank is None
                                             else round(c.rrf_score_before_rerank, 6)),
                 "rerank_score": (None if c.rerank_score is None
                                  else round(c.rerank_score, 6)),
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
            "debug": debug,
            "total": len(result.items),
        }

    # ---- 装配查询（父段/引用元数据） --------------------------------------------
    @staticmethod
    def _rerank_text_lookup(session: Any, chunk_ids: list[int]) -> dict[int, str]:
        """重排打分文本：用命中的子段原文（更聚焦），不用父段全文。"""
        if not chunk_ids:
            return {}
        rows = session.execute(
            sa_text("SELECT chunk_id, content FROM chunk WHERE chunk_id = ANY(:ids)"),
            {"ids": chunk_ids},
        ).all()
        return {int(r[0]): str(r[1] or "") for r in rows}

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
