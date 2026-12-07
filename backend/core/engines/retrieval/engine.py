"""检索引擎（M2-KN-03；02 §4）：RRF 融合 / 父段恢复 / 上下文预算 / 引用结构。

分层约束：engines 层禁止 import core.modules（import-linter 契约），故本引擎只实现
与存储无关的通用组件，各通道的 DB/Milvus 查询在 modules/knowledge/search.py 装配：

    QueryProcessor（权限过滤前置 · 精确项抽取）        ← modules/knowledge/search.py
      ├─ ExactChannel   chunk_term 精确匹配            ← modules/knowledge/search.py
      ├─ KeywordChannel jieba lexemes（M1 简版）        ← modules/knowledge/search.py
      └─ VectorChannel  Milvus（infrastructure.milvus）← modules/knowledge/search.py
    → 去重(chunk_id) → RRFFusion(k=60) → ParentExpander → BudgetAllocator
    → CitationBuilder → SearchResult                   ← 本引擎
"""

from __future__ import annotations

from dataclasses import dataclass, field


# ---- 数据结构 ----------------------------------------------------------------
@dataclass
class ChannelHit:
    """单通道召回：chunk_id 去重键 + 通道内名次（rank 从 1 起）。"""

    chunk_id: int
    version_id: int
    rank: int
    score: float = 0.0


@dataclass
class RetrievalCandidate:
    """融合后的候选（含父段恢复与预算裁剪结果）。"""

    chunk_id: int
    version_id: int
    parent_chunk_id: int | None = None
    rrf_score: float = 0.0
    channel_hits: list[str] = field(default_factory=list)
    context_content: str = ""     # 父段恢复后的上下文内容
    context_tokens: int = 0
    truncated: bool = False       # 预算截断标志


@dataclass
class Citation:
    """引用结构（方案 §7.2：文档标识/版本/seq/原文片段）。"""

    doc_id: int
    doc_name: str
    version: int
    chunk_seq: int
    section_path: str | None
    snippet: str
    document_version_id: int | None = None
    chunk_id: int | None = None  # 评测/精确定位用；对外保持向后兼容的可选字段


@dataclass
class SearchResult:
    """检索结果（citations 供生成引用；degraded 记录降级通道）。"""

    items: list[RetrievalCandidate]
    citations: list[Citation]
    degraded: list[str] = field(default_factory=list)   # e.g. ["vector:milvus_unavailable"]
    debug: dict = field(default_factory=dict)           # 各路召回（调试视图，02 §4.4）


# ---- 组件（02 §4.1 管道后半段，均无 IO） ----------------------------------------
class RRFFusion:
    """RRF 融合：score = Σ 1/(k + rank_i)，k=60（02 §4.3 冻结）。"""

    def __init__(self, k: int = 60) -> None:
        self.k = k

    def fuse(self, channels: dict[str, list[ChannelHit]]) -> list[RetrievalCandidate]:
        """按 chunk_id 去重融合；输出按融合分降序。"""
        merged: dict[int, RetrievalCandidate] = {}
        for name, hits in channels.items():
            for hit in hits:
                cand = merged.get(hit.chunk_id)
                if cand is None:
                    cand = RetrievalCandidate(
                        chunk_id=hit.chunk_id, version_id=hit.version_id,
                    )
                    merged[hit.chunk_id] = cand
                cand.rrf_score += 1.0 / (self.k + hit.rank)
                cand.channel_hits.append(name)
        return sorted(merged.values(), key=lambda c: c.rrf_score, reverse=True)


class ParentExpander:
    """父段恢复：命中子段 → 取父段内容（02 §4.3 ParentExpander）。

    chunk_lookup(chunk_ids) → {chunk_id: (parent_chunk_id, content)}，由调用方注入
    （DB 查询留在 modules 层，本引擎无 IO）。
    """

    def __init__(self, chunk_lookup) -> None:
        self._lookup = chunk_lookup

    def expand(self, candidates: list[RetrievalCandidate]) -> None:
        info = self._lookup([c.chunk_id for c in candidates])
        for cand in candidates:
            parent_id, content = info.get(cand.chunk_id, (None, ""))
            cand.parent_chunk_id = parent_id
            # 有父段恢复父段全文；无父段（父段本身命中）用自己的内容
            cand.context_content = content or ""
            cand.context_tokens = len(cand.context_content)


class BudgetAllocator:
    """上下文预算：token 上限（settings.retrieval_context_max_tokens）内按融合序保留。"""

    def __init__(self, max_tokens: int) -> None:
        self.max_tokens = max_tokens

    def allocate(self, candidates: list[RetrievalCandidate]) -> list[RetrievalCandidate]:
        kept: list[RetrievalCandidate] = []
        used = 0
        for cand in candidates:
            if used >= self.max_tokens:
                break
            budget = self.max_tokens - used
            if cand.context_tokens <= budget:
                used += cand.context_tokens
                kept.append(cand)
            else:
                # 预算不足：截取前 budget 字符（CJK 近似 token）
                cand.context_content = cand.context_content[:budget]
                cand.context_tokens = budget
                cand.truncated = True
                used += budget
                kept.append(cand)
                break
        return kept


class CitationBuilder:
    """引用结构装配：doc 元数据由调用方注入（modules 层查主库）。"""

    def __init__(self, doc_meta_lookup) -> None:
        """doc_meta_lookup(version_ids) → {version_id: (doc_id, doc_name, version, seq_map)}。

        seq_map: {chunk_id: chunk_seq}（引用定位到段序号）。
        """
        self._lookup = doc_meta_lookup

    def build(
        self, candidates: list[RetrievalCandidate], snippet_lookup,
    ) -> list[Citation]:
        """snippet_lookup(chunk_ids) → {chunk_id: (version_id, seq, section_path, snippet)}。"""
        if not candidates:
            return []
        meta = self._lookup([c.version_id for c in candidates])
        snippets = snippet_lookup([c.chunk_id for c in candidates])
        out: list[Citation] = []
        for cand in candidates:
            base = meta.get(cand.version_id)
            snip = snippets.get(cand.chunk_id)
            if base is None or snip is None:
                continue
            doc_id, doc_name, version = base
            seq, section_path, snippet = snip
            out.append(Citation(
                doc_id=doc_id, doc_name=doc_name, version=version,
                chunk_seq=seq, section_path=section_path, snippet=snippet,
                document_version_id=cand.version_id,
                chunk_id=cand.chunk_id,
            ))
        return out


class RetrievalEngine:
    """检索引擎门面（02 §4.2 协议）：装配融合/父段/预算/引用四组件。"""

    def __init__(
        self, rrf_k: int = 60, max_tokens: int = 4096,
        chunk_lookup=None, doc_meta_lookup=None, snippet_lookup=None,
    ) -> None:
        self.fusion = RRFFusion(k=rrf_k)
        self.expander = ParentExpander(chunk_lookup or (lambda ids: {}))
        self.budget = BudgetAllocator(max_tokens)
        self.citations = CitationBuilder(doc_meta_lookup or (lambda vids: {}))
        self._snippet_lookup = snippet_lookup or (lambda ids: {})

    def postprocess(self, channels: dict[str, list[ChannelHit]]) -> SearchResult:
        """通道召回 → 融合 → 父段恢复 → 预算 → 引用（管道后半段）。"""
        fused = self.fusion.fuse(channels)
        self.expander.expand(fused)
        kept = self.budget.allocate(fused)
        cites = self.citations.build(kept, self._snippet_lookup)
        return SearchResult(
            items=kept, citations=cites,
            debug={name: [h.chunk_id for h in hits] for name, hits in channels.items()},
        )
