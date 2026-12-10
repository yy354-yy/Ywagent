"""Milvus VectorStore 实现（02 §4.2 VectorStore 协议；standalone/Lite 同 SDK）。

集合按 embedding 模型建：embed_{config_id}（任务卡口径，02 §4.3 模型版本集合
emb_{model_config_id}_v{dim} 的 v1.4 简化：维度由首次入库向量决定并记录）。
字段（任务卡 M2-KN-02）：vec / id(chunk_id 主键) / doc_id / version_id / chunk_seq。
度量 COSINE。所有调用带超时；连接失败上抛 KnMilvusError，由调用方决定降级
（检索向量通道跳过；管道置 KN-1003/KN-1004）。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

METRIC_COSINE = "COSINE"
TEXT_FIELD = "text"
SPARSE_FIELD = "sparse"
BM25_FUNCTION = "bm25_fn"

# BM25 就绪缓存的 TTL（秒）：检索每轮都要判断，避免每次 describe + count；
# 集合重建/删除时主动失效，最长 30s 内自愈。
_BM25_READY_TTL_S = 30
_BM25_READY_CACHE: dict[str, tuple[float, bool]] = {}


def _invalidate_bm25_cache(collection: str) -> None:
    _BM25_READY_CACHE.pop(collection, None)


def _is_bm25_function(fn: Any) -> bool:
    """兼容 pymilvus 返回枚举/字符串两种形态判断 BM25 Function。"""
    raw = fn.get("type")
    return (
        getattr(raw, "name", None) == "BM25"
        or getattr(raw, "value", None) == 1
        or str(raw) in ("1", "FunctionType.BM25")
    )


class KnMilvusError(RuntimeError):
    """Milvus 连接/操作失败（调用方据此降级）。"""


@dataclass
class VectorRecord:
    """入库记录（字段名与集合 schema 一致）。

    text：Milvus ≥2.5 BM25 全文检索字段（原始 chunk 文本；BM25 Function
    自动生成稀疏向量，客户端不传）。2.4 环境/旧集合忽略该字段。"""

    chunk_id: int
    doc_id: int
    version_id: int
    chunk_seq: int
    vector: list[float]
    text: str = ""


@dataclass
class ScoredChunk:
    """检索命中（02 §4.2 ScoredChunk）。"""

    chunk_id: int
    version_id: int
    doc_id: int
    chunk_seq: int
    score: float


def _milvus_uri() -> str:
    import os

    uri = os.environ.get("OPS_MILVUS_URI")
    if uri:
        return uri
    from backend.settings import get_settings

    return get_settings().milvus_uri or "http://192.168.27.129:19530"


def _connect() -> Any:
    """惰性连接（settings/env 直读；进程内复用 connections）。"""
    import os

    from pymilvus import connections

    from backend.settings import get_settings

    uri = os.environ.get("OPS_MILVUS_URI") or get_settings().milvus_uri or _milvus_uri()
    if not uri:
        raise KnMilvusError("OPS_MILVUS_URI 未配置")
    try:
        existing = connections.list_connections()
        if not any(alias == "default" and info for alias, info in existing):
            connections.connect(alias="default", uri=uri, timeout=10)
    except Exception as exc:
        raise KnMilvusError(f"Milvus 连接失败: {exc}") from exc
    return connections


class MilvusVectorStore:
    """VectorStore 协议的 Milvus 实现（pymilvus ORM 风格，standalone/Lite 同 SDK）。"""

    def __init__(self, collection: str) -> None:
        self.collection = collection

    # ---- 管理 ----
    def collection_status(self, *, with_stats: bool = True) -> dict:
        """集合结构探测：是否存在 / 行数 / 维度 / BM25 是否就绪。

        bm25_ready 需同时满足：text 字段、sparse 字段、BM25 Function(text→sparse)、
        sparse 已建索引。旧集合（Milvus 2.4 或 M2 早期）返回 False，调用方据此
        降级 chunk_term，或传 upgrade=True 触发重建。
        with_stats=False 跳过 count(*)，供写入/检索前的轻量判断（索引批次高频调用）。
        """
        client = self._client()
        if not client.has_collection(self.collection):
            return {"exists": False, "rows": 0, "bm25_ready": False, "dim": None}
        desc = client.describe_collection(self.collection)
        fields = {str(f.get("name")): f for f in (desc.get("fields") or [])}
        functions = desc.get("functions") or []
        try:
            indexes = {str(x) for x in client.list_indexes(self.collection)}
        except Exception:  # noqa: BLE001 — 个别 SDK 版本无该接口
            indexes = set()
        dim = None
        params = (fields.get("vec") or {}).get("params") or {}
        if params.get("dim") is not None:
            try:
                dim = int(params["dim"])
            except (TypeError, ValueError):
                dim = None
        bm25_ready = bool(
            TEXT_FIELD in fields and SPARSE_FIELD in fields
            and any(
                _is_bm25_function(fn)
                and TEXT_FIELD in (fn.get("input_field_names") or [])
                and SPARSE_FIELD in (fn.get("output_field_names") or [])
                for fn in functions
            )
            and (not indexes or SPARSE_FIELD in indexes)
        )
        rows = 0
        if with_stats:
            try:
                # count(*) 排除逻辑删除；get_collection_stats 的 row_count 在
                # delete+insert（重建索引）后仍含墓碑，不能用于漂移判断。
                client.load_collection(self.collection)
                rows = int(client.query(
                    collection_name=self.collection, filter="",
                    output_fields=["count(*)"])[0]["count(*)"])
            except Exception:  # noqa: BLE001 — 统计失败不影响可用性判断
                try:
                    rows = int(client.get_collection_stats(self.collection)
                               .get("row_count", 0))
                except Exception:  # noqa: BLE001
                    rows = 0
        return {"exists": True, "rows": rows, "bm25_ready": bm25_ready, "dim": dim,
                "fields": sorted(fields), "indexes": sorted(indexes)}

    def bm25_ready(self) -> bool:
        """BM25 是否就绪（带 30s 进程内缓存；检索高频路径使用）。"""
        cached = _BM25_READY_CACHE.get(self.collection)
        if cached is not None and time.time() - cached[0] < _BM25_READY_TTL_S:
            return cached[1]
        ready = bool(self.collection_status(with_stats=False).get("bm25_ready"))
        _BM25_READY_CACHE[self.collection] = (time.time(), ready)
        return ready

    def ensure_collection(self, dim: int, *, upgrade: bool = False) -> bool:
        """集合不存在则建；返回 BM25 是否就绪。

        字段：vec/id/doc_id/version_id/chunk_seq + text + sparse；
        BM25 Function 自动把 text 生成稀疏向量（chinese 分析器），
        支持原生 BM25 全文检索与稠密/稀疏混合检索。

        - 已存在且 BM25 就绪 → True（幂等，不重复建）；
        - 已存在但缺 text/sparse（旧集合）→ 默认 False（写端退化为纯向量，
          检索端降级 chunk_term）；upgrade=True 时删集合重建，调用方必须
          重新索引该集合内的所有版本（向量本体不落库，重建即丢失）。
        """
        from pymilvus import CollectionSchema, DataType, FieldSchema, Function, FunctionType, utility

        cached = _BM25_READY_CACHE.get(self.collection)
        if cached is not None and cached[1] and time.time() - cached[0] < _BM25_READY_TTL_S:
            return True
        _connect()
        status = self.collection_status(with_stats=False)
        if status["exists"]:
            if status["bm25_ready"]:
                return True
            if not upgrade:
                logger.warning(
                    "Milvus 集合 %s 缺少 BM25 字段/索引，关键词通道将降级 chunk_term",
                    self.collection)
                return False
            logger.warning(
                "Milvus 集合 %s 缺少 BM25 schema，按升级请求重建（需重新索引该集合内版本）",
                self.collection)
            # 安全网：重建前自动打快照（best-effort；Milvus 3.0 Snapshots）
            try:
                snap_name = f"rebuild_backup_{self.collection}_{int(time.time())}"
                self._client().create_snapshot(
                    snapshot_name=snap_name, collection_name=self.collection,
                    description="auto snapshot before BM25 schema rebuild")
                logger.info("pre-rebuild snapshot created: %s", snap_name)
            except Exception as exc:  # noqa: BLE001 — 快照失败不阻断重建
                logger.warning("pre-rebuild snapshot failed (继续重建): %s", exc)
            if utility.has_collection(self.collection, using="default"):
                utility.drop_collection(self.collection, using="default")
            else:
                self.drop_collection()
            _invalidate_bm25_cache(self.collection)
        fields = [
            FieldSchema("id", DataType.INT64, is_primary=True),
            FieldSchema("vec", DataType.FLOAT_VECTOR, dim=dim),
            FieldSchema("doc_id", DataType.INT64),
            FieldSchema("version_id", DataType.INT64),
            FieldSchema("chunk_seq", DataType.INT64),
        ]
        functions = []
        fields.append(FieldSchema(
                TEXT_FIELD, DataType.VARCHAR, max_length=65535,
                enable_analyzer=True,
                enable_match=True,
                analyzer_params={"type": "chinese"},
            ))
        fields.append(FieldSchema(SPARSE_FIELD, DataType.SPARSE_FLOAT_VECTOR))
        functions.append(Function(
            name=BM25_FUNCTION, function_type=FunctionType.BM25,
            input_field_names=[TEXT_FIELD], output_field_names=[SPARSE_FIELD],
        ))
        schema = CollectionSchema(fields, description="knowledge chunk vectors",
                                  functions=functions)
        from pymilvus import MilvusClient
        from pymilvus.milvus_client import IndexParams

        client = MilvusClient(uri=_milvus_uri(), timeout=30)
        client.create_collection(self.collection, schema=schema)
        ip = IndexParams()
        ip.add_index(field_name="vec", index_type="HNSW", metric_type=METRIC_COSINE,
                     params={"M": 16, "efConstruction": 200})
        ip.add_index(field_name=SPARSE_FIELD, index_type="SPARSE_INVERTED_INDEX",
                     metric_type="BM25")
        ip.add_index(field_name=TEXT_FIELD, index_type="INVERTED")
        client.create_index(self.collection, index_params=ip)
        client.load_collection(self.collection)
        _BM25_READY_CACHE[self.collection] = (time.time(), True)
        return True

    def collection_stats(self) -> dict:
        from pymilvus import Collection, utility

        _connect()
        if not utility.has_collection(self.collection, using="default"):
            return {"exists": False, "rows": 0}
        col = Collection(self.collection, using="default")
        return {"exists": True, "rows": col.num_entities}

    def drop_collection(self) -> None:
        from pymilvus import Collection, utility

        _connect()
        if utility.has_collection(self.collection, using="default"):
            Collection(self.collection, using="default").drop()
        _invalidate_bm25_cache(self.collection)

    # ---- 写 ----
    def upsert(self, records: list[VectorRecord]) -> None:
        """写入/覆盖向量；集合支持 BM25 时同时写 text 触发稀疏索引。

        旧集合（无 text/sparse）退化为纯向量写入，返回后由检索端降级
        chunk_term；需要 BM25 时走 POST /knowledge/vector-index/upgrade 重建。
        """
        if not records:
            return
        from pymilvus import MilvusClient

        bm25_ready = self.ensure_collection(dim=len(records[0].vector))
        client = MilvusClient(uri=_milvus_uri(), timeout=60)
        rows = []
        for r in records:
            row = {
                "id": r.chunk_id, "vec": r.vector, "doc_id": r.doc_id,
                "version_id": r.version_id, "chunk_seq": r.chunk_seq,
            }
            if bm25_ready:
                # text 是 BM25 Function 的输入字段；空串给一个空格避免分析器空输入
                row[TEXT_FIELD] = (r.text or " ")[:20000]
            rows.append(row)
        client.upsert(collection_name=self.collection, data=rows)
        client.flush(self.collection)

    def delete_by_version(self, version_id: int) -> int:
        """按 version_id 删除（VECTOR_PURGE 异步清理）。"""
        from pymilvus import utility

        _connect()
        if not utility.has_collection(self.collection, using="default"):
            return 0
        client = self._client()
        client.delete(collection_name=self.collection,
                      filter=f"version_id == {int(version_id)}")
        client.flush(self.collection)
        return 0

    # ---- 读 ----
    def count_by_version(self, version_id: int) -> int:
        from pymilvus import utility

        _connect()
        if not utility.has_collection(self.collection, using="default", timeout=10):
            return 0
        client = self._client()
        client.load_collection(self.collection)
        rows = client.query(
            collection_name=self.collection,
            filter=f"version_id == {int(version_id)}", output_fields=["count(*)"])
        return int(rows[0]["count(*)"])

    def _client(self) -> Any:
        from pymilvus import MilvusClient

        return MilvusClient(uri=_milvus_uri(), timeout=60)

    def search(
        self, vector: list[float], top_k: int, expr: str | None = None,
    ) -> list[ScoredChunk]:
        """向量检索（expr=权限过滤前置：version_id in [...]）。"""
        from pymilvus import utility

        _connect()
        if not utility.has_collection(self.collection, using="default"):
            return []
        client = self._client()
        client.load_collection(self.collection)
        results = client.search(
            collection_name=self.collection,
            data=[vector],
            anns_field="vec",
            search_params={"metric_type": METRIC_COSINE, "params": {"ef": 96}},
            limit=top_k,
            filter=expr or "",
            output_fields=["doc_id", "version_id", "chunk_seq"],
        )
        hits: list[ScoredChunk] = []
        for group in (results if isinstance(results, list) else [results]):
            for row in group:
                ent = row.entity
                hits.append(ScoredChunk(
                    chunk_id=int(row.id),
                    version_id=int(ent.get("version_id")),
                    doc_id=int(ent.get("doc_id")),
                    chunk_seq=int(ent.get("chunk_seq")),
                    score=float(row.distance),
                ))
        return hits

    def hybrid_search(
        self, query_text: str, vector: list[float], top_k: int,
        expr: str | None = None, rrf_k: int = 60,
        drop_ratio_search: float | None = None,
    ) -> list[ScoredChunk]:
        """Milvus 原生混合检索：稠密（语义）+ BM25 稀疏（关键词）一次查询，
        服务端 RRF 融合（替代外层手动三通道 RRF 的 keyword+vector 两路）。

        集合 BM25 未就绪 → 返回空，调用方降级旧双通道。"""
        from pymilvus import AnnSearchRequest, RRFRanker

        if not self.bm25_ready():
            return []
        from backend.settings import get_settings

        settings = get_settings()
        ratio = (settings.retrieval_bm25_drop_ratio_search
                 if drop_ratio_search is None else drop_ratio_search)
        client = self._client()
        client.load_collection(self.collection)
        req_dense = AnnSearchRequest(
            data=[vector], anns_field="vec",
            param={"metric_type": METRIC_COSINE, "params": {"ef": 96}},
            limit=top_k, expr=expr or "")
        req_sparse = AnnSearchRequest(
            data=[query_text], anns_field=SPARSE_FIELD,
            param={"metric_type": "BM25",
                   "params": {"drop_ratio_search": ratio}},
            limit=top_k, expr=expr or "")
        results = client.hybrid_search(
            collection_name=self.collection,
            reqs=[req_dense, req_sparse],
            ranker=RRFRanker(rrf_k),
            limit=top_k,
            output_fields=["doc_id", "version_id", "chunk_seq"],
        )
        hits: list[ScoredChunk] = []
        for group in (results if isinstance(results, list) else [results]):
            for row in group:
                ent = row.entity
                hits.append(ScoredChunk(
                    chunk_id=int(row.id),
                    version_id=int(ent.get("version_id")),
                    doc_id=int(ent.get("doc_id")),
                    chunk_seq=int(ent.get("chunk_seq")),
                    score=float(row.score),
                ))
        return hits

    def text_match(
        self, terms: list[str], top_k: int, expr: str | None = None,
    ) -> list[ScoredChunk]:
        """Milvus 原生 TEXT_MATCH 精确匹配（分析器分词 + INVERTED 索引）。

        terms 内任一词命中即返回（OR 语义）；精确通道错误码/IP/版本号首选。
        无相关评分（精确匹配无排序语义），score 恒 1.0。"""
        from pymilvus import utility

        kept = [str(t).replace('"', "") for t in (terms or []) if str(t).strip()]
        if not kept:
            return []
        _connect()
        if not utility.has_collection(self.collection, using="default"):
            return []
        client = self._client()
        client.load_collection(self.collection)
        tm = 'TEXT_MATCH(text, "{}")'.format(" ".join(kept))
        full = f"{tm} and {expr}" if expr else tm
        rows = client.query(
            collection_name=self.collection,
            filter=full, limit=top_k,
            output_fields=["doc_id", "version_id", "chunk_seq"],
        )
        return [ScoredChunk(
            chunk_id=int(r["id"]), version_id=int(r["version_id"]),
            doc_id=int(r["doc_id"]), chunk_seq=int(r["chunk_seq"]), score=1.0,
        ) for r in (rows or [])]

    # ---- 快照（集合级备份/恢复；重切/批量重建前安全网） ----

    def snapshot_create(self, name: str, description: str = "") -> None:
        """创建集合快照（名称全局唯一，建议带集合前缀）。"""
        self._client().create_snapshot(
            snapshot_name=name, collection_name=self.collection,
            description=description)

    def snapshot_list(self) -> list[dict]:
        """列出该集合的快照（原始结构返回，调用方适配）。"""
        out = self._client().list_snapshots(collection_name=self.collection)
        if isinstance(out, dict):
            return out.get("snapshots") or [out]
        return out or []

    def snapshot_drop(self, name: str) -> None:
        self._client().drop_snapshot(snapshot_name=name)

    def snapshot_restore(self, name: str, target_collection: str) -> dict:
        """把快照恢复到目标集合（异步任务；返回恢复作业信息）。"""
        info = self._client().restore_snapshot(
            snapshot_name=name, source_collection_name=self.collection,
            target_collection_name=target_collection)
        return info if isinstance(info, dict) else {"raw": str(info)}

    def search_bm25(
        self, query_text: str, top_k: int, expr: str | None = None,
        drop_ratio_search: float | None = None,
    ) -> list[ScoredChunk]:
        """Milvus ≥2.5 原生 BM25 全文检索（服务端 chinese 分析器 + IDF 评分）。

        传入原始查询文本即可（BM25 Function 服务端生成稀疏向量）；
        集合不含 sparse 字段（2.4 环境/旧集合）→ 返回空，调用方降级 chunk_term。
        """
        from backend.settings import get_settings

        settings = get_settings()
        if not settings.retrieval_bm25_enabled:
            return []
        if not self.bm25_ready():
            return []
        client = self._client()
        client.load_collection(self.collection)
        ratio = (settings.retrieval_bm25_drop_ratio_search
                 if drop_ratio_search is None else drop_ratio_search)
        results = client.search(
            collection_name=self.collection,
            data=[query_text],
            anns_field=SPARSE_FIELD,
            search_params={"metric_type": "BM25",
                           "params": {"drop_ratio_search": ratio}},
            limit=top_k,
            filter=expr or "",
            output_fields=["doc_id", "version_id", "chunk_seq"],
        )
        hits: list[ScoredChunk] = []
        for group in (results if isinstance(results, list) else [results]):
            for row in group:
                ent = row.entity
                hits.append(ScoredChunk(
                    chunk_id=int(row.id),
                    version_id=int(ent.get("version_id")),
                    doc_id=int(ent.get("doc_id")),
                    chunk_seq=int(ent.get("chunk_seq")),
                    score=float(row.score),
                ))
        return hits
