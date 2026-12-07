"""知识入库管道（M2-KN-02；方案 §7.1、02 §4.1、04 §8）。

流程：upload（原件入 MinIO + knowledge_document/document_version(UPLOADED)）
→ parse（md/txt 直读；pdf/docx/xlsx 按类型解析出纯文本+章节）
→ chunk（按段落+最大 token 切父/子段写 chunk + jieba 分词写 chunk_term）
→ embed（ModelGateway.embed capability=EMBEDDING；未配置 → 停 INDEXING 前置标
  KN-1001 等待配置，重试接口重新入队）
→ 写 Milvus（集合 embed_{config_id}，字段 vec/id/doc_id/version_id/chunk_seq）
→ PUBLISHED（可空激活键切换：旧活动版本 DEPRECATED(SUPERSEDED) + outbox(VECTOR_PURGE)）。

状态机（04 §8 压缩口径）：UPLOADED→(PARSING/CHUNKING/INDEXING 记 process_step)→
PUBLISHED / FAILED（KB-1001 记 error_summary，可从 process_step 重跑）。
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, text

from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

logger = logging.getLogger(__name__)

# ---- 错误码（contracts/schemas/errors.yaml 已登记） --------------------------
ERR_EMBED_NOT_CONFIGURED = "KN-1001"  # embedding 模型未配置 → INDEXING 前置等待
ERR_DOC_NOT_FOUND = "KN-1002"
ERR_DOC_STATE = "KN-1003"
ERR_PARSE_FAILED = "KB-1001"
ERR_VECTOR_UNAVAILABLE = "KN-1004"

EMBED_NOT_CONFIGURED = "MODEL-1003"   # 网关路由未配置（触发 KN-1001 的原因码）

# 切分参数（M1 简版：CJK 字符 ≈ 1 token 估算，确定性切分）
PARENT_MAX_TOKENS = 512
CHILD_MAX_TOKENS = 128
PARAGRAPH_RE = re.compile(r"\n\s*\n")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

# ---- 分段配置（M3-04 增强：通用分段 / 父子分段） -------------------------------
# 契约：document_version.parse_meta_json["chunk_config"]，上传时写入；
# 未指定时沿用 M1 口径（父子分段，父段=章节全文，子段≤128）。
CHUNK_MODE_GENERAL = "GENERAL"
CHUNK_MODE_PARENT_CHILD = "PARENT_CHILD"
CHUNK_MODES: tuple[str, ...] = (CHUNK_MODE_GENERAL, CHUNK_MODE_PARENT_CHILD)

SEPARATOR_PRESETS: tuple[dict[str, str], ...] = (
    {"value": "PARAGRAPH", "label": "按段落（空行）", "separator": "\n\n"},
    {"value": "LINE", "label": "按换行", "separator": "\n"},
    {"value": "SENTENCE", "label": "按句号", "separator": "。"},
    {"value": "CUSTOM", "label": "自定义", "separator": ""},
)

DEFAULT_CHUNK_CONFIG: dict[str, Any] = {
    "mode": CHUNK_MODE_PARENT_CHILD,
    "separator_preset": "PARAGRAPH",
    "separator": "\n\n",
    "chunk_size": CHILD_MAX_TOKENS,
    "overlap": 0,
    "parent_size": PARENT_MAX_TOKENS,
}

_CHUNK_SIZE_MIN = 32
_CHUNK_SIZE_MAX = 4096


def chunk_options() -> dict[str, Any]:
    """前端向导用的分段选项（模式说明 + 分隔符预设 + 默认值 + 约束）。"""
    return {
        "modes": [
            {"value": CHUNK_MODE_GENERAL, "label": "通用分段",
             "description": "按分隔符把全文切成等长片段，结构简单，适合短文档与问答语料"},
            {"value": CHUNK_MODE_PARENT_CHILD, "label": "父子分段",
             "description": "先按章节保留父段全文，再切子段用于检索，命中后回填父段上下文"},
        ],
        "separator_presets": [dict(item) for item in SEPARATOR_PRESETS],
        "defaults": dict(DEFAULT_CHUNK_CONFIG),
        "limits": {
            "chunk_size_min": _CHUNK_SIZE_MIN, "chunk_size_max": _CHUNK_SIZE_MAX,
            "overlap_max_ratio": 0.5, "separator_max_length": 8,
        },
    }


def normalize_chunk_config(raw: Any) -> dict[str, Any]:
    """校验并补默认值的分段配置；非法值抛 COMMON-0422（字段级提示）。"""
    from backend.shared.common.errors import ApiError

    cfg = dict(DEFAULT_CHUNK_CONFIG)
    if raw is not None:
        if not isinstance(raw, dict):
            raise ApiError("COMMON-0422", details={
                "field": "chunk_config", "reason": "must be object"})
        cfg.update({k: v for k, v in raw.items() if v is not None})

    mode = str(cfg.get("mode") or CHUNK_MODE_PARENT_CHILD).upper()
    if mode not in CHUNK_MODES:
        raise ApiError("COMMON-0422", details={
            "field": "chunk_config.mode", "allowed": list(CHUNK_MODES)})

    preset = str(cfg.get("separator_preset") or "PARAGRAPH").upper()
    separators = {item["value"]: item["separator"] for item in SEPARATOR_PRESETS}
    if preset not in separators:
        raise ApiError("COMMON-0422", details={
            "field": "chunk_config.separator_preset", "allowed": list(separators)})

    separator = str(cfg.get("separator") or separators[preset])
    if preset != "CUSTOM":
        separator = separators[preset]
    if not separator:
        raise ApiError("COMMON-0422", details={
            "field": "chunk_config.separator", "reason": "empty"})
    if len(separator) > 8:
        raise ApiError("COMMON-0422", details={
            "field": "chunk_config.separator", "reason": "too_long", "max": 8})

    def _int(name: str, default: int) -> int:
        try:
            return int(cfg.get(name, default))
        except (TypeError, ValueError) as exc:
            raise ApiError("COMMON-0422", details={
                "field": f"chunk_config.{name}", "reason": "not_int"}) from exc

    chunk_size = _int("chunk_size", DEFAULT_CHUNK_CONFIG["chunk_size"])
    if not (_CHUNK_SIZE_MIN <= chunk_size <= _CHUNK_SIZE_MAX):
        raise ApiError("COMMON-0422", details={
            "field": "chunk_config.chunk_size",
            "range": [_CHUNK_SIZE_MIN, _CHUNK_SIZE_MAX]})
    parent_size = _int("parent_size", max(chunk_size, PARENT_MAX_TOKENS))
    if not (_CHUNK_SIZE_MIN <= parent_size <= _CHUNK_SIZE_MAX * 8):
        raise ApiError("COMMON-0422", details={
            "field": "chunk_config.parent_size",
            "range": [_CHUNK_SIZE_MIN, _CHUNK_SIZE_MAX * 8]})
    overlap = _int("overlap", 0)
    if overlap < 0 or overlap > chunk_size // 2:
        raise ApiError("COMMON-0422", details={
            "field": "chunk_config.overlap", "max": chunk_size // 2})

    return {
        "mode": mode,
        "separator_preset": preset,
        "separator": separator,
        "chunk_size": chunk_size,
        "overlap": overlap,
        "parent_size": parent_size,
    }



# ---- 解析（方案 §7.1：md/txt 直读；pdf/docx/xlsx 按类型解析） -------------------
@dataclass
class Section:
    """解析出的章节（保留章节路径与页码，方案 §7.1）。"""

    section_path: str
    text: str
    page_no: int | None = None


def doc_type_for(filename: str) -> str:
    suffix = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    return {"md": "MD", "txt": "MD", "pdf": "PDF", "docx": "WORD", "doc": "WORD",
            "xlsx": "EXCEL", "xls": "EXCEL", "html": "HTML"}.get(suffix, "MD")


def parse_document(doc_type: str, data: bytes) -> list[Section]:
    """分类型解析出纯文本 + 章节；不可解析内容抛 KB-1001（→ FAILED）。"""
    try:
        if doc_type in ("MD", "WIKI", "CASE", "HTML"):
            return _parse_text(data.decode("utf-8"))
        if doc_type == "PDF":
            return _parse_pdf(data)
        if doc_type == "WORD":
            return _parse_docx(data)
        if doc_type == "EXCEL":
            return _parse_xlsx(data)
    except ApiError:
        raise
    except UnicodeDecodeError as exc:
        raise ApiError(ERR_PARSE_FAILED, details={"reason": f"decode: {exc}"}) from exc
    except Exception as exc:
        raise ApiError(ERR_PARSE_FAILED, details={"reason": str(exc)[:200]}) from exc
    raise ApiError(ERR_PARSE_FAILED, details={"reason": f"unsupported doc_type {doc_type}"})


def _parse_text(content: str) -> list[Section]:
    """md/txt 直读：markdown 标题切章节（无标题整体一段）。"""
    sections: list[Section] = []
    path: list[str] = []
    buf: list[str] = []

    def _flush() -> None:
        text_body = "\n".join(buf).strip()
        if text_body:
            sections.append(Section(section_path=" / ".join(path) or "ROOT",
                                    text=text_body))
        buf.clear()

    for line in content.splitlines():
        m = MD_HEADING_RE.match(line)
        if m:
            _flush()
            level = len(m.group(1))
            path = path[: level - 1] + [m.group(2).strip()]
        else:
            buf.append(line)
    _flush()
    if not sections:  # 全空文件也判解析失败
        raise ApiError(ERR_PARSE_FAILED, details={"reason": "empty document"})
    return sections


def _parse_pdf(data: bytes) -> list[Section]:
    import io

    import pdfplumber

    sections: list[Section] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            body = (page.extract_text() or "").strip()
            if body:
                sections.append(Section(section_path=f"page {page_no}", text=body,
                                        page_no=page_no))
    if not sections:
        raise ApiError(ERR_PARSE_FAILED, details={"reason": "no extractable text"})
    return sections


def _parse_docx(data: bytes) -> list[Section]:
    import io

    import docx as pydocx

    document = pydocx.Document(io.BytesIO(data))
    sections: list[Section] = []
    path: list[str] = []
    buf: list[str] = []
    for para in document.paragraphs:
        style = (para.style.name or "").lower()
        body = para.text.strip()
        if style.startswith("heading") and body:
            if buf:
                sections.append(Section(" / ".join(path) or "ROOT",
                                        "\n".join(buf).strip()))
                buf.clear()
            try:
                level = int(style.rsplit(" ", 1)[-1])
            except ValueError:
                level = 1
            path = path[: level - 1] + [body]
        elif body:
            buf.append(para.text)
    if buf:
        sections.append(Section(" / ".join(path) or "ROOT", "\n".join(buf).strip()))
    if not sections:
        raise ApiError(ERR_PARSE_FAILED, details={"reason": "no extractable text"})
    return sections


def _parse_xlsx(data: bytes) -> list[Section]:
    import io

    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    sections: list[Section] = []
    for sheet in wb.worksheets:
        lines = [
            "\t".join("" if c is None else str(c) for c in row)
            for row in sheet.iter_rows(values_only=True)
        ]
        body = "\n".join(lines).strip()
        if body:
            sections.append(Section(section_path=sheet.title, text=body))
    wb.close()
    if not sections:
        raise ApiError(ERR_PARSE_FAILED, details={"reason": "no extractable text"})
    return sections


# ---- 切分（父子段：父=章节全文，子=超限章节的定长子块；02 §4.1 结构切分） ---------
@dataclass
class ChunkDraft:
    """切分草稿（parent 指父段草稿或 None；db_id/seq_no 落库回填）。"""

    content: str
    token_count: int
    section_path: str
    page_no: int | None
    parent: ChunkDraft | None = None
    terms: list[tuple[str, str]] = field(default_factory=list)
    lexemes: str = ""
    db_id: int | None = None
    seq_no: int = 0


def _tokens(text_body: str) -> int:
    return max(1, len(text_body))


def chunk_terms(content: str) -> list[tuple[str, str]]:
    """chunk_term 词项：精确项（错误码/IP/版本号）+ jieba 分词 token。

    供管道切分与「人工修改分段后重新索引」共用，保证两条路径口径一致。
    """
    from backend.core.infrastructure.search import extract_exact_terms, tokenize

    seen: dict[str, str] = {}
    for term, kind in extract_exact_terms(content):
        seen[term] = kind
    for tok in tokenize(content):
        seen.setdefault(tok, "OTHER")
    return list(seen.items())


def estimate_token_count(content: str) -> int:
    """与管道一致的字数口径（CJK 字符 ≈ 1 token 的确定性估算）。"""
    return _tokens(content)


def _split_text(content: str, max_tokens: int, separator: str = "\n\n",
                overlap: int = 0) -> list[str]:
    """按分隔符聚合切到 max_tokens 上限；单段超限再定长切（支持重叠）。"""
    if not content.strip():
        return []
    parts = ([p.strip() for p in content.split(separator) if p.strip()]
             if separator else [content.strip()])
    overlap = max(0, min(int(overlap or 0), max_tokens // 2))
    step = max(1, max_tokens - overlap)
    pieces: list[str] = []
    buf = ""
    for part in parts:
        if len(part) > max_tokens:  # 单段超限：定长切（保留 overlap）
            if buf:
                pieces.append(buf)
                buf = ""
            for i in range(0, len(part), step):
                piece = part[i:i + max_tokens]
                if piece:
                    pieces.append(piece)
            continue
        candidate = f"{buf}{separator}{part}" if buf else part
        if len(candidate) <= max_tokens:
            buf = candidate
            continue
        if buf:
            pieces.append(buf)
        buf = (f"{buf[-overlap:]}{separator}{part}" if overlap and buf else part)
        while len(buf) > max_tokens:
            pieces.append(buf[:max_tokens])
            buf = buf[max_tokens - overlap:] if overlap else buf[max_tokens:]
    if buf:
        pieces.append(buf)
    return pieces


def chunk_sections(sections: list[Section],
                   config: dict[str, Any] | None = None) -> list[ChunkDraft]:
    """按分段配置切块（默认兼容 M1 父子分段口径，确定性）。

    - GENERAL：不分父子，按分隔符 + chunk_size 平铺切块；
    - PARENT_CHILD：父段=章节全文（保留上下文），子段按分隔符切到 chunk_size，
      章节本身不超过 chunk_size 时只落父段（parent_chunk_id 留空）。

    chunk_term 词项：精确项（错误码/IP/版本号，登记正则）+ jieba 分词 token
    （term_kind=OTHER，关键词通道 M1 简版倒排）。
    """
    from backend.core.infrastructure.search import lexemes_text

    cfg = normalize_chunk_config(config)

    def _terms(content: str) -> list[tuple[str, str]]:
        return chunk_terms(content)

    def _draft(text_body: str, sec: Section,
               parent: ChunkDraft | None = None) -> ChunkDraft:
        return ChunkDraft(
            content=text_body, token_count=_tokens(text_body),
            section_path=sec.section_path, page_no=sec.page_no,
            parent=parent, terms=_terms(text_body),
            lexemes=lexemes_text(text_body),
        )

    mode = cfg["mode"]
    separator = cfg["separator"]
    chunk_size = int(cfg["chunk_size"])
    overlap = int(cfg["overlap"])

    drafts: list[ChunkDraft] = []
    for sec in sections:
        if not (sec.text or "").strip():
            continue
        if mode == CHUNK_MODE_GENERAL:
            for piece in _split_text(sec.text, chunk_size, separator, overlap):
                drafts.append(_draft(piece, sec))
            continue

        parent = _draft(sec.text, sec)
        drafts.append(parent)
        if _tokens(sec.text) <= chunk_size:
            continue
        children = _split_text(sec.text, chunk_size, separator, overlap)
        if len(children) <= 1:
            continue
        for piece in children:
            if piece.strip() == sec.text.strip():
                continue
            drafts.append(_draft(piece, sec, parent=parent))
    return drafts


# ---- 索引（embed + Milvus） ----------------------------------------------------
def resolve_embed_route() -> tuple[Callable[[list[str]], list[list[float]]], str]:
    """ModelGateway 路由适配：resolve(EMBEDDING) → embed 闭包 + 集合名 embed_{config_id}。

    未配置（MODEL-1003）→ ApiError(KN-1001)；上游失败原样上抛由调用方定 FAILED。
    """
    from backend.core.engines.model_gateway.engine import (
        CAPABILITY_EMBEDDING,
        ModelGateway,
    )

    gateway = ModelGateway()
    try:
        route = gateway.resolve(CAPABILITY_EMBEDDING)
    except ApiError as exc:
        if exc.code == EMBED_NOT_CONFIGURED:
            raise ApiError(ERR_EMBED_NOT_CONFIGURED, details={
                "reason": "embedding 模型路由未配置（MODEL-1003），等待配置后重试",
                "cause": EMBED_NOT_CONFIGURED,
            }) from exc
        raise

    def _embed(texts: list[str]) -> list[list[float]]:
        return gateway.embed(texts)

    if route.config_id is None:
        # 环境变量兜底路由无 config_id：集合名用稳定占位（模型版本集合演进 TODO）
        return _embed, "embed_env_default"
    return _embed, f"embed_{route.config_id}"


def purge_vectors(collection: str, version_id: int) -> None:
    """向量清理（VECTOR_PURGE 消费端；Milvus 不可达仅记日志不阻断 outbox 推进——
    下架后检索已按激活键/成员表过滤，向量残留由一致性巡检兜底）。"""
    try:
        from backend.core.infrastructure.milvus import MilvusVectorStore

        MilvusVectorStore(collection).delete_by_version(version_id)
    except Exception as exc:  # noqa: BLE001 — 清理失败留 outbox 重试由扫描兜底
        logger.warning("vector purge failed collection=%s version=%s: %s",
                       collection, version_id, exc)


# ---- 管道主流程 ----------------------------------------------------------------
def process_document(
    doc_version_id: int, *,
    embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    collection: str | None = None,
    rebuild_collection: str | None = None,
) -> str:
    """单版本全管道（parse→chunk→embed→index→publish）；返回终态状态串。

    - embed_fn/collection 可注入（测试用确定性 TestEmbeddingPort）；缺省走
      ModelGateway EMBEDDING 路由。
    - 各阶段短事务推进状态（04 §8）；Milvus/embed 为阶段间阶段外 IO。
    """
    if not _stage(doc_version_id, "PARSE", "PARSING"):
        return "PUBLISHED"
    meta = _load_for_parse(doc_version_id)  # (doc_id, doc_type, minio_key)

    # ---- parse ----
    try:
        raw = _load_object(meta[2])
        sections = parse_document(meta[1], raw)
    except ApiError as exc:
        _mark_failed(doc_version_id, "PARSE", exc.code, str(exc.details or exc.message))
        return "FAILED"
    except Exception as exc:  # noqa: BLE001 — 对象存储缺失/不可达等 → FAILED 可重跑 PARSE
        _mark_failed(doc_version_id, "PARSE", ERR_PARSE_FAILED, str(exc)[:500])
        return "FAILED"
    _stage(doc_version_id, "CHUNK", "CHUNKING")

    # ---- chunk ----
    try:
        drafts = chunk_sections(sections, _load_chunk_config(doc_version_id))
        _write_chunks(doc_version_id, drafts)
    except ApiError as exc:
        _mark_failed(doc_version_id, "CHUNK", exc.code, str(exc.details or exc.message))
        return "FAILED"
    except Exception as exc:  # noqa: BLE001
        _mark_failed(doc_version_id, "CHUNK", ERR_PARSE_FAILED, str(exc)[:500])
        return "FAILED"
    _stage(doc_version_id, "INDEX", "INDEXING")

    # ---- embed（未配置 → 停 INDEXING 前置，标 KN-1001 等待配置） ----
    try:
        if embed_fn is None:
            embed_fn, collection = resolve_embed_route()
        elif collection is None:
            collection = "embed_local_test"
        vectors = embed_fn([d.content for d in drafts])
        if not vectors or len(vectors) != len(drafts):
            raise RuntimeError(
                f"embed 返回 {len(vectors)} 向量 != {len(drafts)} 段")
    except ApiError as exc:
        if exc.code == ERR_EMBED_NOT_CONFIGURED:
            _mark_awaiting_config(doc_version_id, str(exc.details or exc.message))
            return "INDEXING"
        _mark_failed(doc_version_id, "INDEX", exc.code, str(exc.details or exc.message))
        return "FAILED"
    except Exception as exc:  # noqa: BLE001 — 网关/向量库异常可重跑 INDEX
        _mark_failed(doc_version_id, "INDEX", ERR_VECTOR_UNAVAILABLE, str(exc)[:500])
        return "FAILED"

    # ---- 写 Milvus（阶段外 IO，失败 → FAILED 可重跑 INDEX）----
    try:
        if rebuild_collection:
            from backend.core.infrastructure.milvus import MilvusVectorStore

            MilvusVectorStore(rebuild_collection).delete_by_version(doc_version_id)
        _index_vectors(collection, doc_version_id, meta[0], drafts, vectors)
    except Exception as exc:  # noqa: BLE001
        _mark_failed(doc_version_id, "INDEX", ERR_VECTOR_UNAVAILABLE, str(exc)[:500])
        return "FAILED"

    # ---- publish（可空激活键切换；04 §8 PROCESSING→PUBLISHED 动作） ----
    _publish(meta[0], doc_version_id, collection)
    return "PUBLISHED"


# ---- 内部：状态推进与落库（均短事务） --------------------------------------------
def _stage(doc_version_id: int, step: str, status: str) -> bool:
    """UPLOADED/FAILED/MANUAL_REVIEW/中间态 → 下一阶段态（04 §8 压缩口径）。"""
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> bool:
        from backend.shared.persistence.base import current_session

        s = current_session()
        row = s.execute(
            text("SELECT status FROM document_version WHERE doc_version_id = :i "
                 "FOR UPDATE"),
            {"i": doc_version_id},
        ).first()
        if row is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        if row[0] == "PUBLISHED" and step == "PARSE":
            return False
        allowed = {"UPLOADED", "FAILED", "MANUAL_REVIEW", "INDEX_STALE",
                   "PARSING", "CHUNKING", "INDEXING"}
        if row[0] not in allowed:
            raise ApiError(ERR_DOC_STATE, details={
                "doc_version_id": doc_version_id, "status": row[0], "step": step})
        s.execute(
            text("UPDATE document_version SET status = :s, process_step = :p, "
                 "error_summary = NULL, revision = revision + 1, updated_at = now(), "
                 "updated_by = 'pipeline' WHERE doc_version_id = :i"),
            {"s": status, "p": step, "i": doc_version_id},
        )
        return True

    return _run()


def _load_for_parse(doc_version_id: int) -> tuple[int, str, str]:
    """读 (doc_id, doc_type, minio_key)。"""
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> tuple[int, str, str]:
        from backend.shared.persistence.base import current_session

        row = current_session().execute(
            text("SELECT v.document_id, d.doc_type, v.minio_key "
                 "FROM document_version v JOIN knowledge_document d "
                 "ON d.doc_id = v.document_id WHERE v.doc_version_id = :i"),
            {"i": doc_version_id},
        ).first()
        if row is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        return int(row[0]), str(row[1]), str(row[2] or "")

    return _run()


def _load_chunk_config(doc_version_id: int) -> dict[str, Any]:
    """读版本级分段配置（parse_meta_json.chunk_config），缺省走 M1 口径。"""
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict[str, Any]:
        from backend.shared.persistence.base import current_session

        row = current_session().execute(
            text("SELECT parse_meta_json FROM document_version "
                 "WHERE doc_version_id = :i"),
            {"i": doc_version_id},
        ).first()
        if row is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        meta = row[0] if isinstance(row[0], dict) else {}
        return normalize_chunk_config(meta.get("chunk_config"))

    return _run()


def _load_object(minio_key: str) -> bytes:
    from backend.core.infrastructure.minio import read_original

    return read_original(minio_key)


def _write_chunks(doc_version_id: int, drafts: list[ChunkDraft]) -> None:
    """chunk + chunk_term 落库（短事务；seq 全版本连续，父段先于子段）。"""
    from backend.core.modules.knowledge.models import Chunk, ChunkTerm
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        existing = s.execute(select(Chunk).where(
            Chunk.document_version_id == doc_version_id,
        ).order_by(Chunk.seq)).scalars().all()
        if existing:
            if len(existing) != len(drafts) or any(
                saved.content != draft.content for saved, draft in zip(existing, drafts)
            ):
                raise ApiError(ERR_DOC_STATE, details={"doc_version_id": doc_version_id,
                                                       "reason": "chunk_layout_changed"})
            for saved, draft in zip(existing, drafts):
                draft.db_id = saved.chunk_id
                draft.seq_no = saved.seq
            return
        seq = 1
        for draft in drafts:
            parent_id = draft.parent.db_id if draft.parent is not None else None
            chunk = Chunk(
                document_version_id=doc_version_id, seq=seq,
                content=draft.content, parent_chunk_id=parent_id,
                section_path=draft.section_path, page_no=draft.page_no,
                lexemes=draft.lexemes, token_count=draft.token_count,
                vector_state="PENDING",
            )
            s.add(chunk)
            s.flush()
            draft.db_id = chunk.chunk_id
            draft.seq_no = seq
            for term, kind in draft.terms:
                s.add(ChunkTerm(chunk_id=chunk.chunk_id, term=term, term_kind=kind))
            seq += 1

    _run()


def _index_vectors(collection: str, doc_version_id: int, doc_id: int,
                   drafts: list[ChunkDraft], vectors: list[list[float]]) -> None:
    """写 Milvus + chunk.vector_state=DONE/embedding_collection（索引短事务）。"""
    from backend.core.infrastructure.milvus import MilvusVectorStore, VectorRecord
    from backend.shared.persistence.base import transactional

    store = MilvusVectorStore(collection)
    store.upsert([
        VectorRecord(
            chunk_id=d.db_id, doc_id=doc_id, version_id=doc_version_id,
            chunk_seq=d.seq_no, vector=vec,
        )
        for d, vec in zip(drafts, vectors)
    ])

    @transactional()
    def _mark() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        for d in drafts:
            s.execute(
                text("UPDATE chunk SET vector_state = 'DONE', embedding_collection = :c, "
                     "index_version = 'v1', updated_at = now(), updated_by = 'pipeline' "
                     "WHERE chunk_id = :i"),
                {"c": collection, "i": d.db_id},
            )

    _mark()


def _publish(doc_id: int, doc_version_id: int, collection: str) -> int:
    """PUBLISHED + 激活键切换 + 旧版本 SUPERSEDED 下架（04 §8 同事务动作）。"""
    from backend.core.engines.task.models import Outbox
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:
        from backend.shared.persistence.base import current_session

        s = current_session()
        now = utcnow()
        status = s.execute(text(
            "SELECT status FROM document_version WHERE doc_version_id = :id FOR UPDATE"
        ), {"id": doc_version_id}).scalar_one()
        if status != "INDEXING":
            raise ApiError(ERR_DOC_STATE, details={"doc_version_id": doc_version_id, "status": status})
        # 旧活动版本：激活键置 NULL + DEPRECATED(SUPERSEDED) + PURGE_PENDING + outbox
        old = s.execute(
            text("SELECT doc_version_id, embedding_collection FROM document_version "
                 "WHERE document_id = :d AND active_document_id = :d "
                 "AND doc_version_id != :i FOR UPDATE"),
            {"d": doc_id, "i": doc_version_id},
        ).first()
        if old is not None:
            s.execute(
                text("UPDATE document_version SET active_document_id = NULL, "
                     "status = 'DEPRECATED', deprecated_at = :now, "
                     "deprecate_reason = 'SUPERSEDED', revision = revision + 1, "
                     "updated_at = :now, updated_by = 'pipeline' "
                     "WHERE doc_version_id = :i"),
                {"now": now, "i": old[0]},
            )
            s.execute(
                text("UPDATE chunk SET vector_state = 'PURGE_PENDING', "
                     "updated_at = :now, updated_by = 'pipeline' "
                     "WHERE document_version_id = :i"),
                {"now": now, "i": old[0]},
            )
            s.add(Outbox(
                public_id=new_public_id(),
                purpose="VECTOR_PURGE",
                operation_key=f"VECTOR_PURGE:{int(old[0])}",
                payload_json={"version_id": int(old[0]),
                              "collection": old[1] or collection},
                created_by="pipeline",
            ))
        # 新版本：激活键 + 双写 OK + PUBLISHED
        s.execute(
            text("UPDATE document_version SET active_document_id = :d, "
                 "status = 'PUBLISHED', index_vector_ok = TRUE, index_keyword_ok = TRUE, "
                 "embedding_collection = :c, published_at = :now, "
                 "revision = revision + 1, updated_at = :now, "
                 "updated_by = 'pipeline' WHERE doc_version_id = :i"),
            {"d": doc_id, "c": collection, "now": now, "i": doc_version_id},
        )
        s.execute(
            text("UPDATE knowledge_document SET current_version_id = :i, "
                 "status = 'ACTIVE', revision = revision + 1, updated_at = :now, "
                 "updated_by = 'pipeline' WHERE doc_id = :d"),
            {"i": doc_version_id, "now": now, "d": doc_id},
        )
        return 1 if old is not None else 0

    return _run()


def _mark_failed(doc_version_id: int, step: str, code: str, detail: str) -> None:
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        current_session().execute(
            text("UPDATE document_version SET status = 'FAILED', process_step = :p, "
                 "error_summary = :e, revision = revision + 1, updated_at = now(), "
                 "updated_by = 'pipeline' WHERE doc_version_id = :i"),
            {"p": step, "e": f"{code}: {detail}"[:900], "i": doc_version_id},
        )

    _run()


def _mark_awaiting_config(doc_version_id: int, message: str) -> None:
    """KN-1001：停 INDEXING 前置等待配置（process_step=INDEX，重试续跑）。"""
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        current_session().execute(
            text("UPDATE document_version SET status = 'INDEXING', process_step = 'INDEX', "
                 "error_summary = :e, revision = revision + 1, updated_at = now(), "
                 "updated_by = 'pipeline' WHERE doc_version_id = :i"),
            {"e": f"{ERR_EMBED_NOT_CONFIGURED}: {message}"[:900], "i": doc_version_id},
        )

    _run()


# ---- 上传辅助 ------------------------------------------------------------------
def upload_payload_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
