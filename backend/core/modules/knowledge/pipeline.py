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
import queue
import re
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, text

from backend.shared.common.errors import ApiError
from backend.shared.common.ids import new_public_id
from backend.shared.common.timeutil import utcnow

logger = logging.getLogger(__name__)

# LLM 实际调用计数：按执行上下文隔离（入库与「试运行」可能并发，模块级全局会互相
# 覆盖）。注意原实现只有 `global _llm_call_count`、从未在模块层定义该名字，
# 首次真正调用大模型就抛 NameError，被清洗兜底策略吞成「该段保留规则清洗结果」。
_llm_calls: ContextVar[int] = ContextVar("knowledge_llm_calls", default=0)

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
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

# ---- 分段配置（M3-04 增强：通用分段 / 父子分段） -------------------------------
# 契约：document_version.parse_meta_json["chunk_config"]，上传时写入；
# 未指定时沿用 M1 口径（父子分段，父段=章节全文，子段≤128）。
CHUNK_MODE_GENERAL = "GENERAL"
CHUNK_MODE_PARENT_CHILD = "PARENT_CHILD"
CHUNK_MODE_HEADING = "HEADING"
CHUNK_MODE_SEMANTIC = "SEMANTIC"
CHUNK_MODE_QA = "QA"
CHUNK_MODES: tuple[str, ...] = (
    CHUNK_MODE_GENERAL, CHUNK_MODE_PARENT_CHILD, CHUNK_MODE_HEADING,
    CHUNK_MODE_QA, CHUNK_MODE_SEMANTIC,
)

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
            {"value": CHUNK_MODE_HEADING, "label": "按标题分段",
             "description": "按 Markdown/数字编号标题边界切块，适合章节层级清晰的长文档；无标题时确定性回退通用分段"},
            {"value": CHUNK_MODE_SEMANTIC, "label": "按语义分段",
             "description": "按语义主题边界切块（可插拔，当前无可用语义实现时确定性回退通用分段）"},
            {"value": CHUNK_MODE_QA, "label": "按问答分段",
             "description": "按 Q/问题 与回答对切块，适合 FAQ/客服问答语料；无问答标记时确定性回退通用分段"},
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
    heading_level: int | None = None


def doc_type_for(filename: str) -> str:
    suffix = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    return {"md": "MD", "txt": "MD", "pdf": "PDF", "docx": "WORD", "doc": "WORD",
            "xlsx": "EXCEL", "xls": "EXCEL", "html": "HTML",
            "png": "IMAGE", "jpg": "IMAGE", "jpeg": "IMAGE", "bmp": "IMAGE",
            "tif": "IMAGE", "tiff": "IMAGE", "webp": "IMAGE"}.get(suffix, "MD")


def parse_document(
    doc_type: str, data: bytes, *,
    ocr: dict[str, Any] | None = None, filename: str = "",
) -> list[Section]:
    """分类型解析出纯文本 + 章节；不可解析内容抛 KB-1001（→ FAILED）。

    ocr：清洗策略里 OCR 步骤的配置（route_key/lang/mode/backend/min_chars）。
    传入时：图片直接识别；PDF 文本不足（或 mode=FORCE）时回退 OCR。
    """
    try:
        if doc_type in ("MD", "WIKI", "CASE", "HTML"):
            return _parse_text(data.decode("utf-8"))
        if doc_type == "PDF":
            return _parse_pdf(data, ocr=ocr, filename=filename or "document.pdf")
        if doc_type == "IMAGE":
            return _parse_image(data, ocr=ocr, filename=filename or "image.png")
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


# ---- 文本清洗（parse → chunk 之间的加工步骤；提升切分与检索精度） ----

# 页码/页眉页脚模式（收紧：只匹配带明确页码标记的行，不误删裸数字内容行）
_PAGE_NO_RE = re.compile(
    r"^\s*[-—–—]{0,2}\s*(?:第\s*\d+\s*页(?:\s*[,，]\s*共\s*\d+\s*页)?|Page\s+\d+(?:\s+of\s+\d+)?|\d+\s*/\s*\d+)\s*[-—–—]{0,2}\s*$")
# 连续空白（3+ 空行 → 2 行）
_MULTI_BLANK_RE = re.compile(r"\n{3,}")
# 行内多余空格
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
# HTML 残留标签
_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
# HTML 实体
_HTML_ENTITY_RE = re.compile(r"&[a-zA-Z]+;|&#\d+;")
# Markdown 链接只保留文字
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
# 图片标记
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
# 全角空格 / 不可见字符
_INVISIBLE_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00a0]")


# ---- 清洗策略 ----

CLEAN_STRATEGY_NONE = "NONE"           # 不清洗，原样入库
CLEAN_STRATEGY_BASIC = "BASIC"         # 基础：去页码、空白归一化、不可见字符
CLEAN_STRATEGY_STANDARD = "STANDARD"   # 标准：基础 + HTML残留 + Markdown链接/图片
CLEAN_STRATEGY_CUSTOM = "CUSTOM"       # 自定义：用户配置正则替换与排除行

CLEAN_STRATEGIES = (CLEAN_STRATEGY_NONE, CLEAN_STRATEGY_BASIC,
                    CLEAN_STRATEGY_STANDARD, CLEAN_STRATEGY_CUSTOM)

DEFAULT_CLEAN_STRATEGY = CLEAN_STRATEGY_STANDARD


def normalize_clean_config(raw: Any) -> dict[str, Any]:
    """归一化清洗配置（非法输入回退标准清洗）。

    - 内置口径：{"strategy": NONE|BASIC|STANDARD|CUSTOM, custom_rules, exclude_patterns}
    - 策略库口径（M4-39）：{"strategy": "STRATEGY", strategy_id, strategy_name,
      steps: [...], llm_failure_policy}；steps 是上传时的快照，重跑可复现。
    """
    cfg = dict(raw) if isinstance(raw, dict) else {}
    strategy = str(cfg.get("strategy") or DEFAULT_CLEAN_STRATEGY).upper()
    if strategy not in CLEAN_STRATEGIES + (CLEAN_STRATEGY_STRATEGY,):
        strategy = DEFAULT_CLEAN_STRATEGY
    if strategy == CLEAN_STRATEGY_STRATEGY:
        try:
            strategy_id = int(cfg.get("strategy_id"))
        except (TypeError, ValueError):
            strategy_id = None
        policy = str(cfg.get("llm_failure_policy") or LLM_FAILURE_FALLBACK).upper()
        # STRATEGY 快照只允许冻结契约 5 键，不输出 custom_rules/exclude_patterns
        return {
            "strategy": strategy,
            "strategy_id": strategy_id,
            "strategy_name": str(cfg.get("strategy_name") or "")[:128],
            "steps": normalize_clean_steps(cfg.get("steps")),
            "llm_failure_policy": (
                policy if policy in LLM_FAILURE_POLICIES
                else LLM_FAILURE_FALLBACK),
        }
    rules = cfg.get("custom_rules")
    if not isinstance(rules, list):
        rules = []
    excludes = cfg.get("exclude_patterns")
    if not isinstance(excludes, list):
        excludes = []
    return {
        "strategy": strategy, "custom_rules": rules, "exclude_patterns": excludes,
    }


def clean_options() -> dict[str, Any]:
    """清洗策略选项（上传向导下拉）。"""
    return {
        "strategies": [
            {"value": CLEAN_STRATEGY_NONE,
             "label": "不清洗", "desc": "原文入库，不做任何处理"},
            {"value": CLEAN_STRATEGY_BASIC,
             "label": "基础清洗", "desc": "去页码/页眉页脚、空白归一化、去不可见字符"},
            {"value": CLEAN_STRATEGY_STANDARD,
             "label": "标准清洗（推荐）",
             "desc": "基础清洗 + 去HTML残留 + Markdown链接转文字 + 图片标记移除"},
            {"value": CLEAN_STRATEGY_CUSTOM,
             "label": "自定义规则",
             "desc": "在基础清洗之上，配置正则替换与排除行模式"},
        ],
        "default": DEFAULT_CLEAN_STRATEGY,
    }


def _apply_custom_rules(text: str, rules: list[dict[str, Any]]) -> str:
    """应用自定义规则：[{pattern, replacement, is_regex}, {exclude_pattern}]"""
    for rule in rules:
        pattern = str(rule.get("pattern") or "")
        if not pattern:
            continue
        replacement = str(rule.get("replacement") or "")
        try:
            if rule.get("is_regex", True):
                t = re.sub(pattern, replacement, text)
            else:
                t = text.replace(pattern, replacement)
        except re.error:
            continue
    return t


def _apply_exclude_lines(text: str, patterns: list[str]) -> str:
    """排除匹配行。"""
    if not patterns:
        return text
    compiled = []
    for p in patterns:
        try:
            compiled.append(re.compile(p))
        except re.error:
            continue
    if not compiled:
        return text
    lines = text.splitlines()
    kept = [ln for ln in lines if not any(rx.search(ln) for rx in compiled)]
    return "\n".join(kept)


def clean_section_text(text: str, *, strategy: str = DEFAULT_CLEAN_STRATEGY,
                       custom_rules: list[dict[str, Any]] | None = None,
                       exclude_patterns: list[str] | None = None) -> str:
    """按策略清洗单个章节文本。

    保护性跳过（所有策略）：``` 代码块内部（不归一化缩进）、Markdown 表格行
    （不归一化列对齐空格）、Markdown 标题行（只去行尾空白）。
    """
    if not text or strategy == CLEAN_STRATEGY_NONE:
        return text

    # 基础清洗（所有策略共享，CUSTOM 也包含）
    t = _INVISIBLE_RE.sub("", text)  # 不可见字符直接移除（不替换空格，避免词粘连）
    cleaned_lines: list[str] = []
    in_code_block = False
    for line in t.splitlines():
        stripped = line.strip()
        # 代码块围栏切开关（``` 或 ~~~）
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code_block = not in_code_block
            cleaned_lines.append(line.rstrip())
            continue
        if in_code_block:
            # 代码块内部只去行尾空白，保留缩进
            cleaned_lines.append(line.rstrip())
            continue
        # Markdown 表格行：保留列对齐空格
        if stripped.startswith("|") and stripped.endswith("|"):
            cleaned_lines.append(line.rstrip())
            continue
        line = line.rstrip()
        # 页码行：收紧为必须带上下文标记（"第X页"/"Page X"/"X/Y"），不再误删裸数字
        if _PAGE_NO_RE.match(line):
            continue
        # Markdown 标题行只去行尾空白
        if stripped.startswith("#"):
            cleaned_lines.append(line)
            continue
        line = _MULTI_SPACE_RE.sub(" ", line)
        cleaned_lines.append(line)
    t = "\n".join(cleaned_lines)
    t = _MULTI_BLANK_RE.sub("\n\n", t)

    # 标准清洗追加项
    if strategy in (CLEAN_STRATEGY_STANDARD, CLEAN_STRATEGY_CUSTOM):
        t = _HTML_TAG_RE.sub("", t)
        t = _HTML_ENTITY_RE.sub(" ", t)
        t = _MD_IMG_RE.sub("", t)
        t = _MD_LINK_RE.sub(r"\1", t)

    # 自定义规则
    if strategy == CLEAN_STRATEGY_CUSTOM and custom_rules:
        t = _apply_custom_rules(t, custom_rules)
    if strategy == CLEAN_STRATEGY_CUSTOM and exclude_patterns:
        t = _apply_exclude_lines(t, exclude_patterns)

    return t.strip()


def clean_sections(sections: list[Section], *,
                   strategy: str = DEFAULT_CLEAN_STRATEGY,
                   custom_rules: list[dict[str, Any]] | None = None,
                   exclude_patterns: list[str] | None = None) -> list[Section]:
    """按策略批量清洗章节文本（去零长度段落）。"""
    if strategy == CLEAN_STRATEGY_NONE:
        return sections
    out: list[Section] = []
    for sec in sections:
        cleaned = clean_section_text(sec.text, strategy=strategy,
                                     custom_rules=custom_rules,
                                     exclude_patterns=exclude_patterns)
        if cleaned:
            out.append(Section(section_path=sec.section_path, text=cleaned,
                               page_no=sec.page_no,
                               heading_level=sec.heading_level))
    return out


DEFAULT_CLEAN_STRATEGY = CLEAN_STRATEGY_STANDARD

# ---- 知识加工策略库（M4-39）：策略引用 + 有序步骤 -----------------------------
CLEAN_STRATEGY_STRATEGY = "STRATEGY"   # 引用策略库（steps 快照写进版本元数据）

LLM_SPLIT_MARKER = "@@YWSPLIT@@"
_SEMANTIC_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
LLM_FAILURE_FALLBACK = "FALLBACK"      # LLM 失败保留规则清洗结果继续入库
LLM_FAILURE_FAIL = "FAIL"              # LLM 失败整篇 FAILED（可重试）
LLM_FAILURE_POLICIES = (LLM_FAILURE_FALLBACK, LLM_FAILURE_FAIL)

CLEAN_STEP_NORMALIZE = "NORMALIZE"          # 页码/空白/不可见字符归一化
CLEAN_STEP_HTML_MD = "HTML_MD"              # HTML 残留 + Markdown 链接/图片
CLEAN_STEP_EXCLUDE_LINES = "EXCLUDE_LINES"  # 删除匹配行
CLEAN_STEP_REGEX_REPLACE = "REGEX_REPLACE"  # 正则/文本替换
CLEAN_STEP_SPLIT_SEPARATOR = "SPLIT_SEPARATOR"  # 按自定义分隔符机械分段
CLEAN_STEP_LLM_CLEAN = "LLM_CLEAN"          # 大模型清洗（去噪/纠错/断行修复）
CLEAN_STEP_LLM_SPLIT = "LLM_SPLIT"          # 大模型语义分段（插入切分边界）
CLEAN_STEP_OCR = "OCR"                      # OCR 识别（扫描件/图片；解析阶段执行）

OCR_MODE_AUTO = "AUTO"      # 仅当文本不足（扫描件/图片）时识别
OCR_MODE_FORCE = "FORCE"    # 强制识别并替换原文（内嵌文本乱码时用）
OCR_MODES: tuple[str, ...] = (OCR_MODE_AUTO, OCR_MODE_FORCE)

OCR_BACKEND_AUTO = "AUTO"   # 按模型名/地址自动识别 MinerU 或 PaddleOCR
OCR_BACKENDS: tuple[str, ...] = ("AUTO", "MINERU", "PADDLE", "GENERIC")

# 常见 OCR 语言码（PaddleOCR/MinerU 通用口径）
OCR_LANGS: tuple[tuple[str, str], ...] = (
    ("ch", "中文（简体）"),
    ("en", "英文"),
    ("chinese_cht", "中文（繁体）"),
    ("japan", "日文"),
    ("korean", "韩文"),
)
OCR_LANG_CODES: tuple[str, ...] = tuple(code for code, _ in OCR_LANGS)

CLEAN_STEP_TYPES: tuple[str, ...] = (
    CLEAN_STEP_NORMALIZE, CLEAN_STEP_HTML_MD, CLEAN_STEP_EXCLUDE_LINES,
    CLEAN_STEP_REGEX_REPLACE, CLEAN_STEP_SPLIT_SEPARATOR, CLEAN_STEP_LLM_CLEAN,
    CLEAN_STEP_LLM_SPLIT, CLEAN_STEP_OCR,
)

STEP_LABELS: dict[str, str] = {
    CLEAN_STEP_NORMALIZE: "基础归一化",
    CLEAN_STEP_HTML_MD: "HTML/Markdown 清理",
    CLEAN_STEP_EXCLUDE_LINES: "排除指定行",
    CLEAN_STEP_REGEX_REPLACE: "正则/文本替换",
    CLEAN_STEP_SPLIT_SEPARATOR: "按分隔符分段",
    CLEAN_STEP_LLM_CLEAN: "大模型清洗",
    CLEAN_STEP_LLM_SPLIT: "大模型语义分段",
    CLEAN_STEP_OCR: "OCR 识别",
}

# LLM 步骤的默认提示词（前端通过 /clean-strategies/options 读取，可改可恢复）
DEFAULT_LLM_CLEAN_SYSTEM = (
    "你是知识库文本清洗助手。只输出清洗后的正文，不要解释、不要加代码围栏。"
    "要求：保留章节标题、表格文字、术语与数值；删除页眉页脚、页码、导航、广告、"
    "水印、乱码与重复行；修复明显的 OCR 断行与多余空格；不要总结、不要改写含义。"
)
DEFAULT_LLM_CLEAN_PROMPT = "{{text}}"
DEFAULT_LLM_SPLIT_SYSTEM = (
    "你是知识库文本分段助手。请在语义完整、主题切换的位置插入独占一行的标记 "
    "{{marker}}，不要改动、增删、总结任何其他文字，不要加代码围栏。"
)
DEFAULT_LLM_SPLIT_PROMPT = (
    "请对下面的正文做语义分段：在主题切换处插入独占一行的 {{marker}}；"
    "不要修改、增删或总结原文。\n\n{{text}}"
)

CLEAN_SEPARATOR_PRESETS: tuple[dict[str, str], ...] = (
    {"value": "\n\n", "label": "空行（段落）"},
    {"value": "\n", "label": "换行"},
    {"value": "。", "label": "句号"},
    {"value": "；", "label": "分号"},
    {"value": "\n---\n", "label": "Markdown 分隔线 ---"},
)

_PROMPT_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_LLM_CLEAN_VARS = ("max_chars", "instruction")
_LLM_SPLIT_VARS = ("target_chars", "marker", "instruction")
_MAX_PROMPT_CHARS = 4000
_MAX_SEPARATOR_CHARS = 32

_MAX_CLEAN_STEPS = 20
_LLM_PIECE_MIN_CHARS = 20
_LLM_SPLIT_MAX_CHARS = 12000      # 单章节超长时不再交给 LLM（成本/上下文护栏）
_LLM_SPLIT_KEEP_RATIO = 0.4       # LLM 输出比原文短于该比例视为改写，回退机械切分

# SEMANTIC 分段冻结契约 v2 硬上限（按现有 LLM_SPLIT 标记协议；超预算/超时/非法输出
# 由 chunk_sections_with_meta 确定性回退 GENERAL，不置 FAILED）。
SEMANTIC_MAX_TOTAL_CHARS = 60000  # 单文档交给语义分段 LLM 的总字符预算
SEMANTIC_MAX_CALLS = 20           # 单文档语义分段 LLM 最大调用次数
SEMANTIC_CALL_TIMEOUT_S = 30.0    # 单次调用超时（秒）
SEMANTIC_TOTAL_TIMEOUT_S = 90.0   # 整次运行语义分段总墙钟预算（秒）
SEMANTIC_MIN_TOTAL_CHARS = 200    # 文档总字符低于该值不调用模型，直接回退 GENERAL
SEMANTIC_MAX_SECTION_CHARS = 12000  # 单章节超过该值不调用模型，直接回退 GENERAL
SEMANTIC_KEEP_RATIO_MIN = 0.4     # 模型输出保留比例下限（含）
SEMANTIC_KEEP_RATIO_MAX = 1.05    # 模型输出保留比例上限（含）
SEMANTIC_TARGET_MULTIPLIER = 4
SEMANTIC_TARGET_MIN_CHARS = 400
SEMANTIC_TARGET_MAX_CHARS = 4000
SEMANTIC_FALLBACK_REASONS = (
    "semantic_model_unavailable",
    "semantic_input_too_short",
    "semantic_input_too_long",
    "semantic_budget_exceeded",
    "semantic_timeout",
    "semantic_no_boundary",
    "semantic_output_too_short",
    "semantic_output_expanded",
    "semantic_invalid_output",
    "semantic_model_error",
    "semantic_layout_missing",
)


def semantic_target_chars(chunk_size: Any) -> int:
    """SEMANTIC target_chars=min(max(chunk_size*4,400),4000)。"""
    try:
        size = int(chunk_size)
    except (TypeError, ValueError):
        size = 0
    return min(max(size * SEMANTIC_TARGET_MULTIPLIER, SEMANTIC_TARGET_MIN_CHARS),
               SEMANTIC_TARGET_MAX_CHARS)


def _semantic_precheck(
    sections: list[Section], *,
    max_total_chars: int = SEMANTIC_MAX_TOTAL_CHARS,
    max_calls: int = SEMANTIC_MAX_CALLS,
) -> None:
    """v2 调用前护栏：总字符过短/过长、单章节过长、调用数超限均不调用模型。"""
    texts = [sec.text or "" for sec in sections]
    nonempty = [t for t in texts if t.strip()]
    total = sum(len(t) for t in nonempty)
    if total < SEMANTIC_MIN_TOTAL_CHARS:
        raise SemanticChunkFallback("semantic_input_too_short")
    if any(len(t) > SEMANTIC_MAX_SECTION_CHARS for t in nonempty):
        raise SemanticChunkFallback("semantic_input_too_long")
    if total > int(max_total_chars):
        raise SemanticChunkFallback("semantic_budget_exceeded")
    if len(nonempty) > int(max_calls):
        raise SemanticChunkFallback("semantic_budget_exceeded")


class SemanticChunkFallback(Exception):
    """SEMANTIC 语义分段的确定性回退信号；reason 进入运行期回退审计。"""

    def __init__(self, reason: str) -> None:
        self.reason = str(reason or "semantic_model_error")[:128]
        super().__init__(self.reason)


def clean_step_options() -> list[dict[str, Any]]:
    """策略编辑器用的步骤类型清单（前端按 type 渲染不同表单）。"""
    return [
        {"type": CLEAN_STEP_NORMALIZE, "label": STEP_LABELS[CLEAN_STEP_NORMALIZE],
         "description": "删除页码/页眉页脚、压缩连续空行与行内空格、去除不可见字符",
         "disabled": False},
        {"type": CLEAN_STEP_HTML_MD, "label": STEP_LABELS[CLEAN_STEP_HTML_MD],
         "description": "删除 HTML 残留标签与实体，Markdown 图片标记移除、链接只留文字",
         "disabled": False},
        {"type": CLEAN_STEP_EXCLUDE_LINES, "label": STEP_LABELS[CLEAN_STEP_EXCLUDE_LINES],
         "description": "按正则匹配整行删除（如目录占位、导航栏、页脚声明），每行一条",
         "disabled": False},
        {"type": CLEAN_STEP_REGEX_REPLACE, "label": STEP_LABELS[CLEAN_STEP_REGEX_REPLACE],
         "description": "按正则或纯文本做替换（如把全角标点统一、删除水印串）",
         "disabled": False},
        {"type": CLEAN_STEP_SPLIT_SEPARATOR,
         "label": STEP_LABELS[CLEAN_STEP_SPLIT_SEPARATOR],
         "description": "按自定义分隔符把长章节切成多段（如空行、换行、句号、---）",
         "disabled": False,
         "separator_presets": [dict(p) for p in CLEAN_SEPARATOR_PRESETS]},
        {"type": CLEAN_STEP_LLM_CLEAN, "label": STEP_LABELS[CLEAN_STEP_LLM_CLEAN],
         "description": "调用对话模型清洗正文：去噪声、修复 OCR 断行、统一格式，不改写含义",
         "disabled": False,
         "default_system_prompt": DEFAULT_LLM_CLEAN_SYSTEM,
         "default_prompt_template": DEFAULT_LLM_CLEAN_PROMPT,
         "prompt_variables": list(_LLM_CLEAN_VARS)},
        {"type": CLEAN_STEP_LLM_SPLIT, "label": STEP_LABELS[CLEAN_STEP_LLM_SPLIT],
         "description": "调用对话模型在语义完整处插入分段边界，长章节拆成多个语义段后再切分",
         "disabled": False,
         "default_system_prompt": DEFAULT_LLM_SPLIT_SYSTEM,
         "default_prompt_template": DEFAULT_LLM_SPLIT_PROMPT,
         "prompt_variables": list(_LLM_SPLIT_VARS)},
        {"type": CLEAN_STEP_OCR, "label": STEP_LABELS[CLEAN_STEP_OCR],
         "description": "扫描件/图片先文字识别再清洗分段；解析阶段执行，支持 MinerU / PaddleOCR / 通用 OCR 服务",
         "disabled": False,
         "ocr_langs": [{"value": code, "label": label} for code, label in OCR_LANGS],
         "ocr_modes": [
             {"value": OCR_MODE_AUTO, "label": "自动（仅扫描件/图片）",
              "desc": "PDF 无可用文本或图片时识别，已有文本的文档不重复识别"},
             {"value": OCR_MODE_FORCE, "label": "强制识别",
              "desc": "无论是否已有文本都识别并替换，适合内嵌文本乱码的扫描件"},
         ],
         "ocr_backends": [
             {"value": "AUTO", "label": "自动识别（推荐）"},
             {"value": "MINERU", "label": "MinerU（/file_parse 整包解析）"},
             {"value": "PADDLE", "label": "PaddleOCR（/ocr 图片识别）"},
             {"value": "GENERIC", "label": "通用 /ocr 接口"},
         ]},
    ]


def _decode_separator(value: Any) -> str:
    """把用户输入的 \\n / \\t 等转义还原为真实字符。"""
    text = str(value or "")
    return (text.replace("\\r\\n", "\r\n").replace("\\n", "\n")
            .replace("\\r", "\r").replace("\\t", "\t"))


def _prompt_variables(template: str) -> set[str]:
    return set(_PROMPT_VAR_RE.findall(template or ""))


def _validate_prompt(template: Any, allowed: tuple[str, ...], field: str) -> str:
    """校验提示词长度与变量名；未知变量直接拒绝，避免运行时静默失效。"""
    text = str(template or "")
    if len(text) > _MAX_PROMPT_CHARS:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "too_long", "max": _MAX_PROMPT_CHARS})
    unknown = sorted(_prompt_variables(text) - set(allowed))
    if unknown:
        raise ApiError("COMMON-0422", details={
            "field": field, "reason": "unknown_variables",
            "unknown": unknown, "allowed": list(allowed)})
    return text


def _render_prompt(template: str, values: dict[str, Any]) -> str:
    """渲染 {{text}} / {{marker}} 等变量；未知变量在归一化阶段已拦截。"""
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise ApiError("COMMON-0422", details={
                "field": "prompt_template", "reason": f"unknown_variable: {key}"})
        return str(values[key])

    return _PROMPT_VAR_RE.sub(_replace, template or "")


def normalize_clean_steps(raw: Any) -> list[dict[str, Any]]:
    """校验并归一化策略步骤；非法项抛 COMMON-0422（带步骤序号与字段）。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiError("COMMON-0422", details={
            "field": "steps", "reason": "must be list"})
    if len(raw) > _MAX_CLEAN_STEPS:
        raise ApiError("COMMON-0422", details={
            "field": "steps", "reason": "too_many", "max": _MAX_CLEAN_STEPS})
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        field = f"steps[{idx}]"
        if not isinstance(item, dict):
            raise ApiError("COMMON-0422", details={
                "field": field, "reason": "must be object"})
        stype = str(item.get("type") or "").upper()
        if stype not in CLEAN_STEP_TYPES:
            raise ApiError("COMMON-0422", details={
                "field": f"{field}.type", "allowed": list(CLEAN_STEP_TYPES)})
        step: dict[str, Any] = {"type": stype}
        if stype == CLEAN_STEP_EXCLUDE_LINES:
            patterns: list[str] = []
            for p in item.get("patterns") or []:
                text = str(p).strip()
                if not text:
                    continue
                if len(text) > 300:
                    raise ApiError("COMMON-0422", details={
                        "field": f"{field}.patterns", "reason": "too_long", "max": 300})
                try:
                    re.compile(text)
                except re.error as exc:
                    raise ApiError("COMMON-0422", details={
                        "field": f"{field}.patterns", "reason": f"invalid_regex: {exc}"})
                patterns.append(text)
            step["patterns"] = patterns[:50]
        elif stype == CLEAN_STEP_REGEX_REPLACE:
            pattern = str(item.get("pattern") or "").strip()
            if not pattern:
                raise ApiError("COMMON-0422", details={
                    "field": f"{field}.pattern", "reason": "empty"})
            if len(pattern) > 500:
                raise ApiError("COMMON-0422", details={
                    "field": f"{field}.pattern", "reason": "too_long", "max": 500})
            is_regex = bool(item.get("is_regex", True))
            if is_regex:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise ApiError("COMMON-0422", details={
                        "field": f"{field}.pattern", "reason": f"invalid_regex: {exc}"})
            step["pattern"] = pattern
            step["replacement"] = str(item.get("replacement") or "")[:500]
            step["is_regex"] = is_regex
        elif stype == CLEAN_STEP_SPLIT_SEPARATOR:
            separator = _decode_separator(item.get("separator"))
            if not separator:
                raise ApiError("COMMON-0422", details={
                    "field": f"{field}.separator", "reason": "empty"})
            if len(separator) > _MAX_SEPARATOR_CHARS:
                raise ApiError("COMMON-0422", details={
                    "field": f"{field}.separator", "reason": "too_long",
                    "max": _MAX_SEPARATOR_CHARS})
            step["separator"] = separator
            step["keep_separator"] = bool(item.get("keep_separator", False))
        elif stype == CLEAN_STEP_OCR:
            route_key = item.get("route_key")
            step["route_key"] = str(route_key).strip()[:64] if route_key else None
            lang = str(item.get("lang") or "ch").strip()
            step["lang"] = lang if lang in OCR_LANG_CODES else "ch"
            mode = str(item.get("mode") or OCR_MODE_AUTO).upper()
            step["mode"] = mode if mode in OCR_MODES else OCR_MODE_AUTO
            backend = str(item.get("backend") or OCR_BACKEND_AUTO).upper()
            step["backend"] = backend if backend in OCR_BACKENDS else OCR_BACKEND_AUTO
            try:
                min_chars = int(item.get("min_chars", 20))
            except (TypeError, ValueError):
                min_chars = 20
            step["min_chars"] = max(0, min(min_chars, 5000))
        elif stype in (CLEAN_STEP_LLM_CLEAN, CLEAN_STEP_LLM_SPLIT):
            route_key = item.get("route_key")
            step["route_key"] = str(route_key).strip()[:64] if route_key else None
            step["instruction"] = str(item.get("instruction") or "")[:1000]
            allowed = (_LLM_SPLIT_VARS if stype == CLEAN_STEP_LLM_SPLIT
                       else _LLM_CLEAN_VARS)
            step["system_prompt"] = _validate_prompt(
                item.get("system_prompt"), allowed, f"{field}.system_prompt")
            prompt_template = _validate_prompt(
                item.get("prompt_template"), allowed + ("text",),
                f"{field}.prompt_template")
            variables = _prompt_variables(prompt_template)
            if prompt_template and "text" not in variables:
                raise ApiError("COMMON-0422", details={
                    "field": f"{field}.prompt_template",
                    "reason": "missing_variable", "variable": "text"})
            if (stype == CLEAN_STEP_LLM_SPLIT and prompt_template
                    and "marker" not in variables):
                raise ApiError("COMMON-0422", details={
                    "field": f"{field}.prompt_template",
                    "reason": "missing_variable", "variable": "marker"})
            step["prompt_template"] = prompt_template
            if stype == CLEAN_STEP_LLM_SPLIT:
                try:
                    target = int(item.get("target_chars") or 1200)
                except (TypeError, ValueError):
                    target = 1200
                step["target_chars"] = max(200, min(target, 4000))
            else:
                try:
                    max_chars = int(item.get("max_chars") or 3000)
                except (TypeError, ValueError):
                    max_chars = 3000
                step["max_chars"] = max(500, min(max_chars, 6000))
        out.append(step)
    return out


def clean_steps_summary(steps: Any) -> str:
    """步骤中文摘要（列表页/上传向导展示）。"""
    normalized = normalize_clean_steps(steps)
    if not normalized:
        return "未配置步骤"
    return " → ".join(STEP_LABELS.get(s["type"], s["type"]) for s in normalized)


def _strip_code_fence(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        t = "\n".join(lines)
    return t.strip()


def _llm_complete(route_key: str | None, messages: list[dict[str, str]]) -> str:
    """调用对话模型（route_key=None 走平台默认 CHAT 路由）；失败抛 ApiError。"""
    _llm_calls.set(_llm_calls.get() + 1)
    from backend.core.engines.model_gateway.engine import ModelGateway

    result = ModelGateway().chat(
        messages, route_key=route_key, max_tokens=4096, temperature=0.1)
    return str(result.get("content") or "")


def _llm_clean_text(text: str, step: dict[str, Any]) -> str:
    """按 max_chars 分段调用大模型清洗，超短片段原样保留。"""
    max_chars = int(step.get("max_chars") or 3000)
    instruction = str(step.get("instruction") or "").strip()
    system = str(step.get("system_prompt") or "").strip() or DEFAULT_LLM_CLEAN_SYSTEM
    if instruction:
        system = f"{system}\n补充要求：{instruction}"
    system = _render_prompt(system, {
        "marker": LLM_SPLIT_MARKER, "max_chars": max_chars,
        "target_chars": max_chars, "instruction": instruction,
    })
    user_template = (str(step.get("prompt_template") or "").strip()
                     or DEFAULT_LLM_CLEAN_PROMPT)
    pieces = _split_text(text, max_chars, "\n\n", 0) or [text]
    cleaned: list[str] = []
    for piece in pieces:
        if len(piece) < _LLM_PIECE_MIN_CHARS:
            cleaned.append(piece)
            continue
        user_prompt = _render_prompt(user_template, {
            "text": piece, "max_chars": max_chars,
            "target_chars": max_chars, "instruction": instruction,
            "marker": LLM_SPLIT_MARKER,
        })
        content = _llm_complete(step.get("route_key"), [
            {"role": "system", "content": system},
            {"role": "user", "content": user_prompt},
        ])
        content = _strip_code_fence(content)
        cleaned.append(content or piece)
    return "\n\n".join(cleaned)


def _llm_split_section(sec: Section, step: dict[str, Any]) -> list[Section]:
    """大模型语义分段：在语义完整处插入标记，拆成多个 Section。"""
    target = int(step.get("target_chars") or 1200)
    text = sec.text or ""
    if len(text) <= target:
        return [sec]
    if len(text) > _LLM_SPLIT_MAX_CHARS:
        # 超长章节机械回退，避免把整章塞进模型上下文
        return [Section(section_path=f"{sec.section_path} · 片段{i + 1}", text=piece,
                        page_no=sec.page_no, heading_level=sec.heading_level)
                for i, piece in enumerate(_split_text(text, target, "\n\n", 0))]
    instruction = str(step.get("instruction") or "").strip()
    system = str(step.get("system_prompt") or "").strip() or DEFAULT_LLM_SPLIT_SYSTEM
    if instruction:
        system = f"{system}\n补充要求：{instruction}"
    values = {
        "marker": LLM_SPLIT_MARKER, "target_chars": target,
        "max_chars": target, "instruction": instruction,
    }
    system = _render_prompt(system, values)
    user_template = (str(step.get("prompt_template") or "").strip()
                     or DEFAULT_LLM_SPLIT_PROMPT)
    user_prompt = _render_prompt(user_template, {**values, "text": text})
    content = _strip_code_fence(_llm_complete(step.get("route_key"), [
        {"role": "system", "content": system},
        {"role": "user", "content": user_prompt},
    ]))
    parts = [p.strip() for p in (content or "").split(LLM_SPLIT_MARKER) if p.strip()]
    if len(parts) <= 1 or sum(len(p) for p in parts) < len(text) * _LLM_SPLIT_KEEP_RATIO:
        # 模型没插入标记或明显改写/截断：回退机械切分，保证不丢内容
        parts = _split_text(text, target, "\n\n", 0)
    return [Section(section_path=f"{sec.section_path} · 片段{i + 1}", text=piece,
                    page_no=sec.page_no, heading_level=sec.heading_level)
            for i, piece in enumerate(parts) if piece.strip()]


def _semantic_call_with_timeout(fn: Callable[[], Any], timeout_s: float) -> Any:
    """给单次语义分段 LLM 调用加超时（与 planner 同口径的守护线程实现）。"""
    result_q: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def _worker() -> None:
        try:
            result_q.put(("ok", fn()))
        except BaseException as exc:  # noqa: BLE001 — 交给调用方统一回退
            result_q.put(("err", exc))

    thread = threading.Thread(target=_worker, daemon=True,
                              name="knowledge-semantic-call")
    thread.start()
    try:
        kind, value = result_q.get(timeout=max(0.001, float(timeout_s)))
    except queue.Empty:
        raise TimeoutError(f"semantic_timeout_{timeout_s:g}s") from None
    if kind == "err":
        raise value
    return value


def _semantic_llm_complete(
    route_key: str | None, messages: list[dict[str, str]], *,
    usage_ctx: dict[str, Any], max_tokens: int = 4096,
) -> str:
    """按现有 LLM_SPLIT 对话模型协议调用（ModelGateway.chat），返回原始文本。"""
    _llm_calls.set(_llm_calls.get() + 1)
    from backend.core.engines.model_gateway.engine import ModelGateway

    try:
        result = ModelGateway().chat(
            messages, route_key=route_key, usage_ctx=usage_ctx,
            max_tokens=max_tokens, temperature=0.1)
    except SemanticChunkFallback:
        raise
    except ApiError as exc:
        code = str(getattr(exc, "code", "") or "").upper()
        # 仅路由未配置（MODEL-1003）归 semantic_model_unavailable；
        # MODEL-1001/熔断/其他上游 ApiError（含 HTTP500）归 semantic_model_error。
        if code == "MODEL-1003":
            raise SemanticChunkFallback("semantic_model_unavailable") from None
        raise SemanticChunkFallback("semantic_model_error") from None
    except Exception as exc:  # noqa: BLE001 — 网关/网络异常按 v3 原因收敛
        msg = str(exc).lower()
        # 非 ApiError 仅明确路由未配置才归 unavailable；HTTP500/网络错误归 model_error。
        if any(token in msg for token in (
                "route", "路由", "not configured", "未配置",
                "无可用", "no model")):
            raise SemanticChunkFallback("semantic_model_unavailable") from None
        raise SemanticChunkFallback("semantic_model_error") from None
    if not isinstance(result, dict):
        raise SemanticChunkFallback("semantic_invalid_output")
    if str(result.get("finish_reason") or "").lower() == "length":
        raise SemanticChunkFallback("semantic_invalid_output")
    content = result.get("content")
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8")
        except UnicodeDecodeError:
            raise SemanticChunkFallback("semantic_invalid_output") from None
    if not isinstance(content, str):
        raise SemanticChunkFallback("semantic_invalid_output")
    return content


def semantic_llm_chunk_fn(
    sections: list[Section], cfg: dict[str, Any], *,
    route_key: str | None = None,
    doc_id: int | None = None,
    doc_version_id: int | None = None,
    run_id: int | None = None,
    timeout_s: float = SEMANTIC_CALL_TIMEOUT_S,
    max_calls: int = SEMANTIC_MAX_CALLS,
    max_total_chars: int = SEMANTIC_MAX_TOTAL_CHARS,
    total_timeout_s: float = SEMANTIC_TOTAL_TIMEOUT_S,
) -> list[dict[str, Any]]:
    """SEMANTIC 分段默认调用器（冻结契约 v2）：复用 LLM_SPLIT 标记协议。

    调用前护栏：总字符 <200 / 单章节 >12000 不调用模型直接回退；预算为单文档
    ≤20 次调用、总输入 ≤60000 字、单次超时 30s、总墙钟 90s；target_chars =
    min(max(chunk_size*4,400),4000)。模型输出必须至少 2 段、保留比例 [0.4,1.05]，
    否则整篇回退 GENERAL（已调用部分不采用）。
    """
    started = time.monotonic()
    target = semantic_target_chars(cfg.get("chunk_size") or CHILD_MAX_TOKENS)
    _semantic_precheck(
        sections, max_total_chars=max_total_chars, max_calls=max_calls)
    if float(total_timeout_s) <= 0:
        raise SemanticChunkFallback("semantic_budget_exceeded")
    calls = 0
    out: list[dict[str, Any]] = []
    usage_ctx = {
        "app_ref": "knowledge_chunk_semantic",
        "doc_id": doc_id,
        "doc_version_id": doc_version_id,
        "run_id": run_id,
    }
    for sec in sections:
        text = sec.text or ""
        if not text.strip():
            continue
        if calls >= int(max_calls):
            raise SemanticChunkFallback("semantic_budget_exceeded")
        elapsed = time.monotonic() - started
        remaining = float(total_timeout_s) - elapsed
        if remaining <= 0:
            raise TimeoutError("semantic_timeout")
        calls += 1
        instruction = (
            "保持原文内容、顺序与标点完全不变，仅在主题切换处插入独占一行的标记；"
            "目标每段约 " + str(target) + " 字。")
        values = {
            "marker": LLM_SPLIT_MARKER, "target_chars": target,
            "max_chars": target, "instruction": instruction,
        }
        system = _render_prompt(DEFAULT_LLM_SPLIT_SYSTEM, values)
        user_prompt = _render_prompt(DEFAULT_LLM_SPLIT_PROMPT,
                                     {**values, "text": text})
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_prompt},
        ]
        content = _strip_code_fence(_semantic_call_with_timeout(
            lambda _messages=messages: _semantic_llm_complete(
                route_key, _messages, usage_ctx=usage_ctx),
            min(float(timeout_s), remaining),
        ))
        if _SEMANTIC_CTRL_RE.search(content):
            raise SemanticChunkFallback("semantic_invalid_output")
        raw_parts = content.split(LLM_SPLIT_MARKER)
        if len(raw_parts) < 2:
            raise SemanticChunkFallback("semantic_no_boundary")
        parts = [p.strip() for p in raw_parts if p.strip()]
        if not parts:
            raise SemanticChunkFallback("semantic_output_too_short")
        src_norm = "".join(text.split())
        out_norm = "".join("".join(parts).split())
        if not out_norm:
            raise SemanticChunkFallback("semantic_output_too_short")
        ratio = len(out_norm) / max(1, len(src_norm))
        if ratio < SEMANTIC_KEEP_RATIO_MIN:
            raise SemanticChunkFallback("semantic_output_too_short")
        if ratio > SEMANTIC_KEEP_RATIO_MAX:
            raise SemanticChunkFallback("semantic_output_expanded")
        if any(not p.strip() for p in raw_parts):
            raise SemanticChunkFallback("semantic_invalid_output")
        if len(parts) < 2:
            raise SemanticChunkFallback("semantic_no_boundary")
        pieces: list[str] = []
        for part in parts:
            if len(part) > target:
                pieces.extend(_split_text(part, target, "", 0))
            else:
                pieces.append(part)
        base_path = sec.section_path or "SEMANTIC"
        for idx, piece in enumerate(pieces):
            path = f"{base_path} · 语义{idx + 1}"
            out.append({
                "content": piece, "section_path": path[:255],
                "page_no": sec.page_no,
            })
    return out


def _semantic_section_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _semantic_raw_item(item: Any) -> tuple[str | None, str | None, int | None]:
    """从 semantic_fn 返回项提取 content/section_path/page_no。"""
    if isinstance(item, str):
        return item, None, None
    if isinstance(item, dict):
        content = item.get("content", item.get("text"))
        path = item.get("section_path")
        page_no = item.get("page_no")
        return (content if isinstance(content, str) else None,
                str(path) if path else None,
                page_no if isinstance(page_no, int) else None)
    return None, None, None


def _build_semantic_layout_from_raw(
    sections: list[Section], raw_chunks: Any,
) -> dict[str, Any] | None:
    """由语义分段结果生成确定性边界快照（章节 source_hash + 段字符偏移）。

    不保存模型原文/正文；仅保存每章节文本哈希与段落在章节原文中的字符偏移，
    供重试/resume/reindex 免 LLM 复现完全一致的切分。
    """
    if not isinstance(raw_chunks, list) or not raw_chunks:
        return None
    nonempty = [sec for sec in sections if (sec.text or "").strip()]
    if not nonempty:
        return None
    chapters: list[dict[str, Any]] = []
    for sec in nonempty:
        text = sec.text or ""
        chapters.append({
            "source_hash": _semantic_section_hash(text),
            "chars": len(text),
            "offsets": [],
        })
    segments: list[dict[str, Any]] = []
    sec_idx = 0
    cursor = 0
    for item in raw_chunks:
        content, _path, _page = _semantic_raw_item(item)
        if content is None or not content.strip():
            return None
        piece = content.strip()
        while sec_idx < len(nonempty):
            text = nonempty[sec_idx].text or ""
            pos = text.find(piece, cursor)
            if pos >= 0:
                end = pos + len(piece)
                chapters[sec_idx]["offsets"].append([pos, end])
                segment: dict[str, Any] = {
                    "chapter_index": sec_idx,
                    "source_hash": chapters[sec_idx]["source_hash"],
                    "start": pos,
                    "end": end,
                }
                base_path = nonempty[sec_idx].section_path or "SEMANTIC"
                piece_no = len(chapters[sec_idx]["offsets"])
                canonical_path = f"{base_path} · 语义{piece_no}"[:255]
                # 仅在旧/非规范路径时保留展示路径以兼容历史快照；规范初始路径不写入，
                # layout 结构保持 version/mode/chapters/segments 既有字段。
                if _path and _path[:255] != canonical_path:
                    segment["section_path"] = _path[:255]
                segments.append(segment)
                cursor = end
                break
            sec_idx += 1
            cursor = 0
        else:
            return None
    if any(not ch["offsets"] for ch in chapters):
        return None
    return {
        "version": 1,
        "mode": CHUNK_MODE_SEMANTIC,
        "chapters": chapters,
        "segments": segments,
    }


def semantic_layout_chunk_fn(
    sections: list[Section], layout: Any,
) -> list[dict[str, Any]]:
    """按已保存 semantic_layout 确定性复现语义分段；不调用 LLM。"""
    if not isinstance(layout, dict):
        raise SemanticChunkFallback("semantic_layout_missing")
    chapters = layout.get("chapters")
    if not isinstance(chapters, list):
        raise SemanticChunkFallback("semantic_layout_missing")
    nonempty = [sec for sec in sections if (sec.text or "").strip()]
    if len(chapters) != len(nonempty):
        raise SemanticChunkFallback("semantic_layout_missing")
    out: list[dict[str, Any]] = []
    segments = layout.get("segments")
    segment_cursor = 0
    for idx, (sec, chapter) in enumerate(zip(nonempty, chapters)):
        text = sec.text or ""
        if not isinstance(chapter, dict):
            raise SemanticChunkFallback("semantic_layout_missing")
        if chapter.get("source_hash") != _semantic_section_hash(text):
            raise SemanticChunkFallback("semantic_layout_missing")
        offsets = chapter.get("offsets")
        if not isinstance(offsets, list) or not offsets:
            raise SemanticChunkFallback("semantic_layout_missing")
        pieces: list[str] = []
        last_end = 0
        for pair in offsets:
            if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                    or not all(isinstance(v, int) and not isinstance(v, bool)
                               for v in pair)):
                raise SemanticChunkFallback("semantic_layout_missing")
            start, end = int(pair[0]), int(pair[1])
            if start < 0 or end <= start or end > len(text) or start < last_end:
                raise SemanticChunkFallback("semantic_layout_missing")
            piece = text[start:end].strip()
            if not piece:
                raise SemanticChunkFallback("semantic_layout_missing")
            pieces.append(piece)
            last_end = end
        base_path = sec.section_path or "SEMANTIC"
        for piece_idx, piece in enumerate(pieces):
            path = f"{base_path} · 语义{piece_idx + 1}"
            if isinstance(segments, list) and segment_cursor < len(segments):
                seg = segments[segment_cursor]
                if isinstance(seg, dict) and isinstance(
                        seg.get("section_path"), str) and seg["section_path"]:
                    path = seg["section_path"]
            segment_cursor += 1
            out.append({
                "content": piece,
                "section_path": path[:255],
                "page_no": sec.page_no,
                "chapter_index": idx,
            })
    return out


def document_failure_non_retryable(doc_version_id: int) -> bool:
    """确定性内容解析失败（如 KB-1001 坏 PDF）不可自动重试。

    以 version 终态 error_summary 的稳定错误码 + 失败阶段判定；仅 PARSE 阶段
    的 KB-1001 属于内容本身不可解析，瞬时依赖异常仍保留自动重试。
    """
    try:
        from backend.core.modules.knowledge.models import DocumentVersion
        from backend.shared.persistence.base import transactional

        @transactional()
        def _load() -> tuple[str | None, str | None, str | None]:
            from backend.shared.persistence.base import current_session

            row = current_session().get(DocumentVersion, int(doc_version_id))
            if row is None:
                return None, None, None
            return row.status, row.process_step, row.error_summary

        status, step, summary = _load()
    except Exception:  # noqa: BLE001 — 判定失败按可重试处理，避免误伤瞬时异常
        return False
    if status != "FAILED":
        return False
    text_value = str(summary or "")
    if step != "PARSE":
        return False
    return text_value.startswith((f"{ERR_PARSE_FAILED}:", ERR_PARSE_FAILED))


def _apply_html_md(text: str) -> str:
    t = _HTML_TAG_RE.sub("", text)
    t = _HTML_ENTITY_RE.sub(" ", t)
    t = _MD_IMG_RE.sub("", t)
    t = _MD_LINK_RE.sub(r"\1", t)
    return t


def _apply_text_step(text: str, step: dict[str, Any], warnings: list[str],
                     policy: str) -> str:
    """执行单个纯文本步骤（LLM_CLEAN 失败按 policy 回退或上抛）。"""
    stype = step["type"]
    if stype == CLEAN_STEP_NORMALIZE:
        return clean_section_text(text, strategy=CLEAN_STRATEGY_BASIC)
    if stype == CLEAN_STEP_HTML_MD:
        return _apply_html_md(text)
    if stype == CLEAN_STEP_EXCLUDE_LINES:
        return _apply_exclude_lines(text, list(step.get("patterns") or []))
    if stype == CLEAN_STEP_REGEX_REPLACE:
        return _apply_custom_rules(text, [step])
    if stype == CLEAN_STEP_LLM_CLEAN:
        try:
            return _llm_clean_text(text, step)
        except ApiError as exc:
            if policy == LLM_FAILURE_FAIL:
                raise
            warnings.append(
                f"大模型清洗失败（{exc.code}），该段保留规则清洗结果：{exc.message}")
            return text
        except Exception as exc:  # noqa: BLE001 — 网关/网络异常同口径
            if policy == LLM_FAILURE_FAIL:
                raise ApiError(ERR_PARSE_FAILED,
                               details={"reason": f"llm_clean: {exc}"}) from exc
            warnings.append(f"大模型清洗异常，该段保留规则清洗结果：{str(exc)[:120]}")
            return text
    return text


def _split_sections_by_separator(
    sec: Section, separator: str, keep_separator: bool,
) -> list[Section]:
    """按自定义分隔符机械分段；未命中分隔符时原样返回。"""
    text = sec.text or ""
    if not separator or separator not in text:
        return [sec]
    parts = text.split(separator)
    if keep_separator:
        parts = [p + separator for p in parts[:-1]] + [parts[-1]]
    parts = [p.strip() for p in parts if p.strip()]
    if len(parts) <= 1:
        return [sec]
    return [Section(section_path=f"{sec.section_path} · 片段{i + 1}", text=piece,
                    page_no=sec.page_no, heading_level=sec.heading_level)
            for i, piece in enumerate(parts)]


def ocr_request_from_steps(steps: Any) -> dict[str, Any] | None:
    """取策略里的 OCR 步骤配置（解析阶段使用；无 OCR 步骤返回 None）。"""
    for step in normalize_clean_steps(steps):
        if step["type"] == CLEAN_STEP_OCR:
            return step
    return None


def _ocr_sections(
    data: bytes, filename: str, cfg: dict[str, Any],
) -> list[Section]:
    """调用 OCR 模型把文件识别成章节（逐页优先，MinerU 整包则按 Markdown 切）。"""
    from backend.core.engines.model_gateway.engine import ModelGateway

    result = ModelGateway().ocr(
        data, filename=filename, route_key=cfg.get("route_key"),
        lang=str(cfg.get("lang") or "ch"),
        backend=str(cfg.get("backend") or "AUTO"))
    page_texts = [str(t) for t in (result.get("page_texts") or []) if str(t).strip()]
    if page_texts:
        return [Section(section_path=f"OCR 第 {index} 页", text=text, page_no=index)
                for index, text in enumerate(page_texts, start=1)]
    body = str(result.get("text") or "").strip()
    if not body:
        raise ApiError(ERR_PARSE_FAILED, details={"reason": "ocr_empty_text"})
    try:
        return _parse_text(body)
    except ApiError:
        return [Section(section_path="OCR", text=body)]


def _ocr_applied(sections: list[Section]) -> bool:
    return any(sec.section_path.startswith("OCR") for sec in sections)


def apply_clean_strategy(
    sections: list[Section], steps: Any, *,
    llm_failure_policy: str = LLM_FAILURE_FALLBACK,
    doc_type: str | None = None,
    trace: list[str] | None = None,
) -> tuple[list[Section], list[str]]:
    """按有序步骤执行清洗/语义分段；返回（章节列表, 警告列表）。

    trace：过程留痕（每步执行结果，含 LLM 实际调用次数），随清洗快照保存，
    供任务中心/清洗回看展示"到底做了什么"。

    OCR 步骤在解析阶段执行（见 parse_document），这里只做状态说明，
    避免对已识别文本重复调用 OCR 服务。
    """
    normalized = normalize_clean_steps(steps)
    policy = (llm_failure_policy if llm_failure_policy in LLM_FAILURE_POLICIES
              else LLM_FAILURE_FALLBACK)
    warnings: list[str] = []
    current = list(sections)
    ocr_done = _ocr_applied(current)

    def _mark(msg: str) -> None:
        if trace is not None:
            trace.append(msg)

    for step in normalized:
        stype = step["type"]
        if stype == CLEAN_STEP_OCR:
            if ocr_done:
                pages = sum(1 for sec in current if sec.section_path.startswith("OCR"))
                warnings.append(
                    f"OCR 已在解析阶段执行（识别 {pages or 1} 段），此处不重复调用")
                _mark(f"OCR 识别：已在解析阶段完成（{pages or 1} 段），跳过重复调用")
            elif doc_type == "IMAGE":
                warnings.append("OCR 未执行：未配置 OCR 模型路由，图片无法解析")
                _mark("OCR 识别：未执行（未配置 OCR 模型路由）")
            elif doc_type == "PDF":
                warnings.append("OCR 未触发：文档已有可用文本（自动模式）；如需强制识别请选「强制识别」")
                _mark("OCR 识别：未触发（PDF 已有文本层，自动模式）")
            else:
                warnings.append(
                    f"OCR 步骤仅对扫描件/图片生效，当前文档类型 {doc_type or '未知'} 已跳过")
                _mark(f"OCR 识别：跳过（文档类型 {doc_type or '未知'} 不适用）")
            continue
        if stype == CLEAN_STEP_SPLIT_SEPARATOR:
            before_n = len(current)
            nxt: list[Section] = []
            for sec in current:
                nxt.extend(_split_sections_by_separator(
                    sec, str(step.get("separator") or ""),
                    bool(step.get("keep_separator"))))
            current = nxt
            _mark(f"分隔符分段：{before_n} 段 → {len(current)} 段")
            continue
        if stype == CLEAN_STEP_LLM_SPLIT:
            _llm_calls.set(0)
            label = STEP_LABELS.get(stype, stype)
            nxt: list[Section] = []
            for sec in current:
                try:
                    nxt.extend(_llm_split_section(sec, step))
                except ApiError as exc:
                    if policy == LLM_FAILURE_FAIL:
                        raise
                    warnings.append(
                        f"大模型语义分段失败（{exc.code}），该章节保留原切分：{exc.message}")
                    nxt.append(sec)
                except Exception as exc:  # noqa: BLE001
                    if policy == LLM_FAILURE_FAIL:
                        raise ApiError(ERR_PARSE_FAILED,
                                       details={"reason": f"llm_split: {exc}"}) from exc
                    warnings.append(f"大模型语义分段异常，该章节保留原切分：{str(exc)[:120]}")
                    nxt.append(sec)
            current = nxt
            calls = _llm_calls.get()
            _mark(f"{label}：实际调用大模型 {calls} 次，"
                  f"切分为 {len(current)} 段" + ("" if calls else "（内容过短，未触发调用）"))
            continue
        label_g = STEP_LABELS.get(stype, stype)
        if stype == CLEAN_STEP_LLM_CLEAN:
            _llm_calls.set(0)
        before_n = len(current)
        nxt = []
        for sec in current:
            cleaned = _apply_text_step(sec.text, step, warnings, policy)
            if cleaned.strip():
                nxt.append(Section(section_path=sec.section_path, text=cleaned,
                                   page_no=sec.page_no,
                                   heading_level=sec.heading_level))
        current = nxt
        if stype == CLEAN_STEP_LLM_CLEAN:
            calls = _llm_calls.get()
            _mark(f"{label_g}：实际调用大模型 {calls} 次，处理 {before_n} 段"
                  if calls else
                  f"{label_g}：所有片段均过短，未触发大模型调用（处理 {before_n} 段）")
        else:
            _mark(f"{label_g}：处理 {before_n} 段 → 保留 {len(current)} 段")
    if not current:
        raise ApiError(ERR_PARSE_FAILED, details={"reason": "清洗后无有效内容"})
    return current, warnings


def preview_clean_text(
    text: str, steps: Any, *, llm_failure_policy: str = LLM_FAILURE_FALLBACK,
    max_chars: int = 20000,
) -> dict[str, Any]:
    """策略试运行：对一段样本文本逐步执行，返回每步字符变化与段落结果。

    只用于「知识加工」页预览，不入库、不调用切分/向量化。
    """
    normalized = normalize_clean_steps(steps)
    policy = (llm_failure_policy if llm_failure_policy in LLM_FAILURE_POLICIES
              else LLM_FAILURE_FALLBACK)
    source = (text or "")[:max(500, min(int(max_chars or 20000), 50000))]
    if not source.strip():
        raise ApiError("COMMON-0422", details={"field": "text", "reason": "empty"})
    current = [Section(section_path="预览原文", text=source)]
    warnings: list[str] = []
    trace: list[dict[str, Any]] = []
    for step in normalized:
        stype = step["type"]
        before_chars = sum(len(s.text) for s in current)
        started = time.monotonic()
        warning_start = len(warnings)
        try:
            if stype == CLEAN_STEP_OCR:
                warnings.append(
                    "OCR 在解析阶段对扫描件/图片生效，文本预览不重复识别；"
                    "上传扫描件或图片时即可验证识别效果")
            elif stype == CLEAN_STEP_SPLIT_SEPARATOR:
                nxt: list[Section] = []
                for sec in current:
                    nxt.extend(_split_sections_by_separator(
                        sec, str(step.get("separator") or ""),
                        bool(step.get("keep_separator"))))
                current = nxt
            elif stype == CLEAN_STEP_LLM_SPLIT:
                nxt: list[Section] = []
                for sec in current:
                    nxt.extend(_llm_split_section(sec, step))
                current = nxt
            else:
                nxt = []
                for sec in current:
                    cleaned = _apply_text_step(sec.text, step, warnings, policy)
                    if cleaned.strip():
                        nxt.append(Section(section_path=sec.section_path,
                                           text=cleaned, page_no=sec.page_no,
                                           heading_level=sec.heading_level))
                current = nxt
        except ApiError as exc:
            if policy == LLM_FAILURE_FAIL:
                raise
            warnings.append(f"{STEP_LABELS.get(stype, stype)} 失败（{exc.code}）：{exc.message}")
        except Exception as exc:  # noqa: BLE001
            if policy == LLM_FAILURE_FAIL:
                raise ApiError(ERR_PARSE_FAILED,
                               details={"reason": f"preview: {exc}"}) from exc
            warnings.append(f"{STEP_LABELS.get(stype, stype)} 异常：{str(exc)[:120]}")
        after_chars = sum(len(s.text) for s in current)
        trace.append({
            "type": stype,
            "label": STEP_LABELS.get(stype, stype),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "chars_before": before_chars,
            "chars_after": after_chars,
            "section_count": len(current),
            "warnings": warnings[warning_start:],
        })
    sections = [{
        "section_path": sec.section_path,
        "chars": len(sec.text),
        "preview": sec.text[:200],
    } for sec in current[:60]]
    return {
        "before": source,
        "after": "\n\n".join(sec.text for sec in current),
        "chars_before": len(source),
        "chars_after": sum(len(sec.text) for sec in current),
        "section_count": len(current),
        "sections": sections,
        "trace": trace,
        "warnings": warnings,
    }


def _parse_text(content: str) -> list[Section]:
    """md/txt 直读：markdown 标题切章节（无标题整体一段）。"""
    sections: list[Section] = []
    path: list[str] = []
    buf: list[str] = []
    current_level: int | None = None

    def _flush() -> None:
        text_body = "\n".join(buf).strip()
        if text_body:
            sections.append(Section(section_path=" / ".join(path) or "ROOT",
                                    text=text_body,
                                    heading_level=current_level))
        buf.clear()

    for line in content.splitlines():
        m = MD_HEADING_RE.match(line)
        if m:
            _flush()
            level = len(m.group(1))
            path = path[: level - 1] + [m.group(2).strip()]
            current_level = level
        else:
            buf.append(line)
    _flush()
    if not sections:  # 全空文件也判解析失败
        raise ApiError(ERR_PARSE_FAILED, details={"reason": "empty document"})
    return sections


def _parse_pdf(
    data: bytes, *, ocr: dict[str, Any] | None = None, filename: str = "document.pdf",
) -> list[Section]:
    import io

    import pdfplumber

    pages: list[tuple[int, str]] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            pages.append((page_no, (page.extract_text() or "").strip()))
    if ocr:
        min_chars = int(ocr.get("min_chars") or 20)
        total = sum(len(body) for _, body in pages)
        forced = str(ocr.get("mode") or OCR_MODE_AUTO) == OCR_MODE_FORCE
        scanned = not pages or total < min_chars * max(1, len(pages))
        if forced or scanned:
            try:
                return _ocr_sections(data, filename, ocr)
            except ApiError:
                if forced or not total:
                    raise
                logger.warning(
                    "PDF 文本不足且 OCR 失败，回退内嵌文本（%s 字）", total,
                    exc_info=True)
    sections = [Section(section_path=f"page {page_no}", text=body, page_no=page_no)
                for page_no, body in pages if body]
    if not sections:
        raise ApiError(ERR_PARSE_FAILED, details={
            "reason": "no extractable text",
            "hint": "扫描件请在清洗策略中加入并配置「OCR 识别」步骤",
        })
    return sections


def _parse_image(
    data: bytes, *, ocr: dict[str, Any] | None = None, filename: str = "image.png",
) -> list[Section]:
    """图片文档：必须配置 OCR 步骤，否则给出可操作提示。"""
    if not ocr:
        raise ApiError(ERR_PARSE_FAILED, details={
            "reason": "image_requires_ocr",
            "hint": "图片文档需要在清洗策略中加入「OCR 识别」步骤并配置 OCR 模型",
        })
    return _ocr_sections(data, filename, ocr)


def _parse_docx(data: bytes) -> list[Section]:
    import io

    import docx as pydocx

    document = pydocx.Document(io.BytesIO(data))
    sections: list[Section] = []
    path: list[str] = []
    buf: list[str] = []
    current_level: int | None = None
    for para in document.paragraphs:
        style = (para.style.name or "").lower()
        body = para.text.strip()
        if style.startswith("heading") and body:
            if buf:
                sections.append(Section(" / ".join(path) or "ROOT",
                                        "\n".join(buf).strip(),
                                        heading_level=current_level))
                buf.clear()
            try:
                level = int(style.rsplit(" ", 1)[-1])
            except ValueError:
                level = 1
            path = path[: level - 1] + [body]
            current_level = level
        elif body:
            buf.append(para.text)
    if buf:
        sections.append(Section(" / ".join(path) or "ROOT",
                                "\n".join(buf).strip(),
                                heading_level=current_level))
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


_HEADING_LINE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^#{1,6}\s+\S"),
    re.compile(r"^第[0-9一二三四五六七八九十百千]+[章节部分篇](?:\s|[:：、.．]|$)"),
    re.compile(r"^[一二三四五六七八九十百]+[、.．]\s*\S"),
    re.compile(r"^\d+(?:\.\d+)*[、.．)]?\s+\S"),
)
_QA_QUESTION_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*{0,2})"
    r"(?:Q(?:uestion)?|问题?|FAQ)[ \t]*[0-9一二三四五六七八九十]*"
    r"[ \t]*(?:\*{0,2})[ \t]*[:：.、)）][ \t]*(.*)$",
    re.IGNORECASE)
_QA_ANSWER_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*{0,2})"
    r"(?:A(?:nswer)?|回答?|答案?)[ \t]*[0-9一二三四五六七八九十]*"
    r"[ \t]*(?:\*{0,2})[ \t]*[:：.、)）][ \t]*(.*)$",
    re.IGNORECASE)
_GENERIC_SECTION_PATHS = {"ROOT", "-", "OCR"}


def _is_heading_line(line: str) -> bool:
    text_body = str(line or "").strip()
    if not text_body or len(text_body) > 120:
        return False
    return any(pattern.match(text_body) for pattern in _HEADING_LINE_PATTERNS)


def _meaningful_section_path(path: Any) -> bool:
    value = str(path or "").strip()
    if not value:
        return False
    low = value.lower()
    if value in _GENERIC_SECTION_PATHS:
        return False
    if low.startswith("page ") or low.startswith("ocr") or low.startswith("sheet"):
        return False
    return True


def _heading_title(line: str) -> str:
    title = MD_HEADING_RE.sub(r"\2", line.strip()).strip()
    return title[:120] or "标题"


def chunk_sections(sections: list[Section],
                   config: dict[str, Any] | None = None,
                   *, semantic_fn: Callable[..., Any] | None = None,
                   ) -> list[ChunkDraft]:
    """按分段配置切块（兼容旧签名，忽略运行期回退元数据）。"""
    drafts, _ = chunk_sections_with_meta(
        sections, config, semantic_fn=semantic_fn)
    return drafts


def chunk_sections_with_meta(
    sections: list[Section],
    config: dict[str, Any] | None = None,
    *,
    semantic_fn: Callable[..., Any] | None = None,
) -> tuple[list[ChunkDraft], dict[str, Any] | None]:
    """按分段配置切块，返回 (drafts, runtime_fallback_meta)。

    - GENERAL：不分父子，按分隔符 + chunk_size 平铺切块；
    - PARENT_CHILD：父段=章节全文（保留上下文），子段按分隔符切到 chunk_size，
      章节本身不超过 chunk_size 时只落父段（parent_chunk_id 留空）；保持既有
      「未按 parent_size 截断」口径；
    - HEADING：按 Markdown/中文编号/数字编号标题行或解析器章节路径切块；无标题或
      标题锚点过少 → 确定性回退 GENERAL；
    - QA：按 Q/问题/问 标记切问答对；无问答标记或过短 → 确定性回退 GENERAL；
    - SEMANTIC：可插拔 semantic_fn(sections, cfg)；未注入/异常/超时/输出非法/内容
      不一致/过短 → 确定性回退 GENERAL。

    运行期回退 meta 仅含白名单字段（无 raw 输出/正文）：
    {runtime_fallback, runtime_fallback_reason, runtime_fallback_from_mode,
     applied_mode}；无回退返回 None。
    """
    from backend.core.infrastructure.search import lexemes_text

    cfg = normalize_chunk_config(config)
    mode = cfg["mode"]
    separator = cfg["separator"]
    chunk_size = int(cfg["chunk_size"])
    overlap = int(cfg["overlap"])

    def _terms(content: str) -> list[tuple[str, str]]:
        return chunk_terms(content)

    def _draft(text_body: str, sec: Section,
               parent: ChunkDraft | None = None,
               path: str | None = None) -> ChunkDraft:
        return ChunkDraft(
            content=text_body, token_count=_tokens(text_body),
            section_path=(path or sec.section_path)[:255], page_no=sec.page_no,
            parent=parent, terms=_terms(text_body),
            lexemes=lexemes_text(text_body),
        )

    def _emit_flat(sec: Section, text_body: str, path: str | None) -> list[ChunkDraft]:
        pieces = _split_text(text_body, chunk_size, separator, overlap)
        out: list[ChunkDraft] = []
        multi = len(pieces) > 1
        for idx, piece in enumerate(pieces):
            piece_path = (f"{path} · 片段{idx + 1}" if multi and path else path)
            out.append(_draft(piece, sec, path=piece_path))
        return out

    def _general() -> list[ChunkDraft]:
        drafts: list[ChunkDraft] = []
        for sec in sections:
            if not (sec.text or "").strip():
                continue
            drafts.extend(_emit_flat(sec, sec.text, sec.section_path))
        return drafts

    def _parent_child() -> list[ChunkDraft]:
        drafts: list[ChunkDraft] = []
        for sec in sections:
            if not (sec.text or "").strip():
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

    def _fallback(reason: str) -> tuple[list[ChunkDraft], dict[str, Any]]:
        meta = {
            "runtime_fallback": True,
            "runtime_fallback_reason": reason[:128],
            "runtime_fallback_from_mode": mode,
            "applied_mode": CHUNK_MODE_GENERAL,
        }
        return _general(), meta

    if mode == CHUNK_MODE_GENERAL:
        return _general(), None
    if mode == CHUNK_MODE_PARENT_CHILD:
        return _parent_child(), None

    if mode == CHUNK_MODE_HEADING:
        nonempty = [sec for sec in sections if (sec.text or "").strip()]
        if not any(sec.heading_level is not None for sec in nonempty):
            return _fallback("heading_structure_unavailable")
        groups: list[tuple[str, list[Section]]] = []
        for sec in nonempty:
            top = (sec.section_path or "ROOT").split(" / ", 1)[0].strip() or "ROOT"
            if groups and groups[-1][0] == top:
                groups[-1][1].append(sec)
            else:
                groups.append((top, [sec]))
        drafts: list[ChunkDraft] = []
        for _top, group_secs in groups:
            pending_text = ""
            pending_sec: Section | None = None
            pending_path: str | None = None
            for sec in group_secs:
                text_body = sec.text or ""
                if len(text_body) > chunk_size:
                    if pending_text and pending_sec is not None:
                        drafts.extend(_emit_flat(
                            pending_sec, pending_text, pending_path))
                    pending_text = ""
                    pending_sec = None
                    pending_path = None
                    drafts.extend(_emit_flat(sec, text_body, sec.section_path))
                    continue
                candidate = (f"{pending_text}\n\n{text_body}"
                             if pending_text else text_body)
                if pending_text and len(candidate) <= chunk_size:
                    pending_text = candidate
                else:
                    if pending_text and pending_sec is not None:
                        drafts.extend(_emit_flat(
                            pending_sec, pending_text, pending_path))
                    pending_text = text_body
                    pending_sec = sec
                    pending_path = sec.section_path
            if pending_text and pending_sec is not None:
                drafts.extend(_emit_flat(
                    pending_sec, pending_text, pending_path))
        return drafts, None

    if mode == CHUNK_MODE_QA:
        emissions: list[tuple[str, Section, str, str]] = []
        for sec in sections:
            if not (sec.text or "").strip():
                continue
            residual: list[str] = []
            current_q: str | None = None
            current_raw: list[str] = []
            answer_lines: list[str] = []
            has_answer = False
            pair_idx = 0

            def _flush_residual(_sec: Section = sec,
                                _residual: list[str] = residual) -> None:
                if _residual:
                    joined = "\n".join(_residual).strip()
                    if joined:
                        emissions.append(
                            ("residual", _sec, joined, _sec.section_path))
                    _residual.clear()

            def _finish_q(_sec: Section = sec) -> None:
                nonlocal current_q, current_raw, answer_lines, has_answer, pair_idx
                if current_q is None:
                    return
                answer = "\n".join(
                    line for line in answer_lines if line.strip()).strip()
                if has_answer and answer:
                    _flush_residual()
                    pair_idx += 1
                    pair_text = f"Q: {current_q}\nA: {answer}"
                    emissions.append((
                        "pair", _sec, pair_text,
                        f"{_sec.section_path} / 问答{pair_idx}"))
                else:
                    residual.extend(current_raw)
                current_q = None
                current_raw = []
                answer_lines = []
                has_answer = False

            for line in (sec.text or "").splitlines():
                qmatch = _QA_QUESTION_RE.match(line)
                if qmatch:
                    _finish_q()
                    current_q = (qmatch.group(1) or "").strip()
                    current_raw = [line]
                    answer_lines = []
                    has_answer = False
                    continue
                if current_q is not None:
                    amatch = _QA_ANSWER_RE.match(line)
                    if amatch and not has_answer:
                        has_answer = True
                        first = (amatch.group(1) or "").strip()
                        if first:
                            answer_lines.append(first)
                        current_raw.append(line)
                        continue
                    if has_answer:
                        answer_lines.append(line.strip())
                    current_raw.append(line)
                    continue
                residual.append(line)
            _finish_q()
            _flush_residual()
        if not any(kind == "pair" for kind, *_rest in emissions):
            return _fallback("qa_structure_unavailable")
        drafts = []
        for kind, sec, text_body, path in emissions:
            drafts.extend(_emit_flat(sec, text_body, path))
        return drafts, None

    if mode == CHUNK_MODE_SEMANTIC:
        if semantic_fn is None:
            return _fallback("semantic_model_unavailable")
        try:
            _semantic_precheck(sections)
            raw_chunks = semantic_fn(sections, dict(cfg))
        except SemanticChunkFallback as exc:
            return _fallback(exc.reason)
        except TimeoutError:
            return _fallback("semantic_timeout")
        except Exception:  # noqa: BLE001 — 语义调用失败一律确定性回退
            return _fallback("semantic_model_error")
        if not isinstance(raw_chunks, list) or not raw_chunks:
            return _fallback("semantic_invalid_output")
        parsed: list[tuple[str, str | None, int | None]] = []
        for item in raw_chunks:
            if isinstance(item, str):
                content = item
                path = None
                page_no = None
                if len(sections) == 1 and sections[0].section_path:
                    path = sections[0].section_path
                    page_no = sections[0].page_no
            elif isinstance(item, dict):
                content = item.get("content", item.get("text"))
                path = item.get("section_path")
                page_no = item.get("page_no")
            else:
                return _fallback("semantic_invalid_output")
            if not isinstance(content, str) or not content.strip():
                return _fallback("semantic_invalid_output")
            if _SEMANTIC_CTRL_RE.search(content):
                return _fallback("semantic_invalid_output")
            parsed.append((content, str(path) if path else None,
                           page_no if isinstance(page_no, int) else None))
        joined_src = "".join("".join((s.text or "").split()) for s in sections)
        joined_out = "".join(
            "".join(content.split()) for content, _p, _pg in parsed)
        if not joined_out:
            return _fallback("semantic_output_too_short")
        ratio = len(joined_out) / max(1, len(joined_src))
        if ratio < SEMANTIC_KEEP_RATIO_MIN:
            return _fallback("semantic_output_too_short")
        if ratio > SEMANTIC_KEEP_RATIO_MAX:
            return _fallback("semantic_output_expanded")
        drafts: list[ChunkDraft] = []
        for content, path, page_no in parsed:
            base_path = str(path or "SEMANTIC")[:255]
            sec = Section(section_path=base_path, text=content, page_no=page_no)
            drafts.extend(_emit_flat(sec, content.strip(), path))
        return drafts, None

    raise ApiError("COMMON-0422", details={
        "field": "chunk_config.mode", "allowed": list(CHUNK_MODES)})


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
    run_id: int | None = None,
    pipeline_id: int | None = None,
    replan: bool = False,
) -> str:
    """单版本全管道（parse→clean→[plan]→chunk→embed→index→publish）；返回终态状态串。

    - embed_fn/collection 可注入（测试用确定性 TestEmbeddingPort）；缺省走
      ModelGateway EMBEDDING 路由。
    - run_id/pipeline_id/replan：流水线文档携带运行记录与可选强制重新规划；
      缺省（None/False）完全保持原有人工上传处理语义。
    - 各阶段短事务推进状态（04 §8）；Milvus/embed 为阶段间阶段外 IO。
    - 全程留痕：start/stage/end 各一行日志（stage 由 `_stage` 打），
      便于现场定位「卡在哪一步」。
    """
    from time import perf_counter

    started = perf_counter()
    logger.info("knowledge.process start doc_version=%s rebuild_collection=%s run_id=%s",
                doc_version_id, rebuild_collection, run_id)
    try:
        final = _process_document(
            doc_version_id, embed_fn=embed_fn, collection=collection,
            rebuild_collection=rebuild_collection, run_id=run_id,
            pipeline_id=pipeline_id, replan=replan)
    except Exception:
        logger.exception("knowledge.process error doc_version=%s elapsed=%.1fs",
                         doc_version_id, perf_counter() - started)
        raise
    logger.info("knowledge.process end doc_version=%s result=%s elapsed=%.1fs",
                doc_version_id, final, perf_counter() - started)
    return final


def _process_document(
    doc_version_id: int, *,
    embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    collection: str | None = None,
    rebuild_collection: str | None = None,
    run_id: int | None = None,
    pipeline_id: int | None = None,
    replan: bool = False,
) -> str:
    """`process_document` 的实现体（保持原有阶段顺序与终态语义）。"""
    if not _stage(doc_version_id, "PARSE", "PARSING"):
        if run_id is not None:
            _finish_run_noop(run_id, doc_version_id)
        return "PUBLISHED"
    if run_id is not None:
        _run_stage(run_id, "PARSE")
    meta = _load_for_parse(doc_version_id)  # (doc_id, doc_type, minio_key)

    # ---- parse + 清洗（按上传时选定的策略） ----
    clean_warnings: list[str] = []
    try:
        raw = _load_object(meta[2])
        parse_meta = _load_parse_meta(doc_version_id)
        clean_cfg = parse_meta.get("clean_config") if isinstance(parse_meta, dict) else None
        clean_cfg = normalize_clean_config(clean_cfg)
        clean_binding_meta = (
            parse_meta.get("clean_config_binding")
            if isinstance(parse_meta, dict) else None)
        if isinstance(clean_binding_meta, dict) and clean_binding_meta.get("fallback"):
            clean_fallback_meta: Any = {
                "reason": clean_binding_meta.get("reason")}
        else:
            clean_fallback_meta = None
        ocr_cfg = None
        if clean_cfg["strategy"] == CLEAN_STRATEGY_STRATEGY:
            ocr_cfg = ocr_request_from_steps(clean_cfg.get("steps"))
        filename = "document.pdf" if meta[1] == "PDF" else "image.png"
        sections = parse_document(meta[1], raw, ocr=ocr_cfg, filename=filename)
        if run_id is not None:
            _run_stage(run_id, "CLEAN")
        raw_chars = sum(len(sec.text or "") for sec in sections)
        clean_trace: list[str] = []
        if clean_cfg["strategy"] == CLEAN_STRATEGY_STRATEGY:
            sections, clean_warnings = apply_clean_strategy(
                sections, clean_cfg.get("steps"),
                llm_failure_policy=clean_cfg.get("llm_failure_policy")
                or LLM_FAILURE_FALLBACK,
                doc_type=meta[1], trace=clean_trace)
            for warning in clean_warnings:
                logger.warning("knowledge clean warning doc_version=%s: %s",
                               doc_version_id, warning)
        else:
            sections = clean_sections(
                sections, strategy=clean_cfg["strategy"],
                custom_rules=clean_cfg.get("custom_rules", []),
                exclude_patterns=clean_cfg.get("exclude_patterns", []))
        if not sections:
            raise ApiError(ERR_PARSE_FAILED, details={"reason": "清洗后无有效内容"})
        if isinstance(clean_fallback_meta, dict):
            fallback_reason = (
                clean_fallback_meta.get("reason")
                or clean_fallback_meta.get("runtime_fallback_reason")
                or "strategy_unavailable")
            clean_warnings.insert(
                0,
                "清洗策略不可用，已确定性回退 STANDARD"
                f"（原因：{str(fallback_reason)[:120]}）")
        # 清洗结果快照：给运维/知识管理员回看“清洗成什么样”，不参与检索。
        _save_clean_result(doc_version_id, sections, raw_chars=raw_chars,
                           clean_cfg=clean_cfg, warnings=clean_warnings,
                           trace=clean_trace)
    except ApiError as exc:
        _mark_failed(doc_version_id, "PARSE", exc.code,
                     str(exc.details or exc.message), run_id=run_id)
        return "FAILED"
    except Exception as exc:  # noqa: BLE001 — 对象存储缺失/不可达等 → FAILED 可重跑 PARSE
        _mark_failed(doc_version_id, "PARSE", ERR_PARSE_FAILED, str(exc)[:500],
                     run_id=run_id)
        return "FAILED"
    logger.info("knowledge.parse done doc_version=%s sections=%s raw_chars=%s clean_chars=%s",
                doc_version_id, len(sections), raw_chars,
                sum(len(sec.text or "") for sec in sections))

    # ---- pipeline plan（仅流水线运行；失败回退，不阻断文档入库） ----
    meta_before_plan = parse_meta if isinstance(parse_meta, dict) else {}
    decision: dict[str, Any] | None = None
    chunk_config: dict[str, Any] | None = None
    if run_id is not None or pipeline_id is not None:
        chunk_config, decision = _resolve_pipeline_decision(
            doc_version_id, doc_id=meta[0], doc_type=meta[1], sections=sections,
            run_id=run_id, pipeline_id=pipeline_id, replan=replan)
    _stage(doc_version_id, "CHUNK", "CHUNKING")
    if run_id is not None:
        _run_stage(run_id, "CHUNK")

    # ---- chunk ----
    try:
        requested_chunk_config = (
            chunk_config if chunk_config is not None
            else _load_chunk_config(doc_version_id))
        semantic_fn = None
        new_semantic_layout: dict[str, Any] | None = None
        if isinstance(requested_chunk_config, dict) and (
                str(requested_chunk_config.get("mode") or "").upper()
                == CHUNK_MODE_SEMANTIC):
            existing_layout = meta_before_plan.get("semantic_layout") or (
                parse_meta.get("semantic_layout")
                if isinstance(parse_meta, dict) else None)
            snapshot_decision = meta_before_plan.get("pipeline_decision")
            snapshot_cfg = (
                snapshot_decision.get("applied_config")
                if isinstance(snapshot_decision, dict) else None)
            snapshot_semantic = bool(
                isinstance(snapshot_cfg, dict)
                and str(snapshot_cfg.get("mode") or "").upper()
                == CHUNK_MODE_SEMANTIC
                and not replan)
            layout_required = bool(
                not isinstance(existing_layout, dict)
                and (meta_before_plan.get("semantic_layout_required")
                     or snapshot_semantic))
            if isinstance(existing_layout, dict) and existing_layout:
                def semantic_fn(secs: list[Section], cfg: dict[str, Any],
                                *, _layout: dict[str, Any] = existing_layout
                                ) -> list[dict[str, Any]]:
                    return semantic_layout_chunk_fn(secs, _layout)
            elif layout_required:
                def semantic_fn(secs: list[Section], cfg: dict[str, Any]
                                ) -> list[dict[str, Any]]:
                    raise SemanticChunkFallback("semantic_layout_missing")
            else:
                def semantic_fn(secs: list[Section], cfg: dict[str, Any],
                                *, _decision: dict[str, Any] | None = decision,
                                _doc_id: int = meta[0]) -> list[dict[str, Any]]:
                    nonlocal new_semantic_layout
                    try:
                        _write_parse_meta_key(
                            doc_version_id, "semantic_layout_required", True)
                    except Exception as exc:  # noqa: BLE001 — 标记失败不阻断调用
                        logger.warning(
                            "knowledge.semantic mark required failed "
                            "doc_version=%s: %s", doc_version_id, exc)
                    raw = semantic_llm_chunk_fn(
                        secs, cfg, route_key=(_decision or {}).get("route_key"),
                        doc_id=_doc_id, doc_version_id=doc_version_id,
                        run_id=run_id)
                    built = _build_semantic_layout_from_raw(secs, raw)
                    if built is None:
                        raise SemanticChunkFallback("semantic_invalid_output")
                    new_semantic_layout = built
                    return raw
        drafts, runtime_fallback = chunk_sections_with_meta(
            sections, requested_chunk_config, semantic_fn=semantic_fn)
        if runtime_fallback:
            logger.warning(
                "knowledge.chunk runtime fallback doc_version=%s from=%s reason=%s",
                doc_version_id, runtime_fallback.get("runtime_fallback_from_mode"),
                runtime_fallback.get("runtime_fallback_reason"))
            try:
                decision, chunk_config = _apply_runtime_fallback(
                    doc_version_id, run_id, requested_chunk_config,
                    decision, runtime_fallback)
            except Exception as exc:  # noqa: BLE001 — 审计回写失败不得阻断入库
                logger.warning("knowledge.chunk runtime fallback persist failed "
                               "doc_version=%s: %s", doc_version_id, exc)
        elif new_semantic_layout is not None:
            try:
                _write_parse_meta_key(
                    doc_version_id, "semantic_layout", new_semantic_layout)
            except Exception as exc:  # noqa: BLE001 — 快照失败不得阻断入库
                logger.warning("knowledge.semantic layout persist failed "
                               "doc_version=%s: %s", doc_version_id, exc)
        _write_chunks(doc_version_id, drafts)
    except ApiError as exc:
        _mark_failed(doc_version_id, "CHUNK", exc.code,
                     str(exc.details or exc.message), run_id=run_id)
        return "FAILED"
    except Exception as exc:  # noqa: BLE001
        _mark_failed(doc_version_id, "CHUNK", ERR_PARSE_FAILED, str(exc)[:500],
                     run_id=run_id)
        return "FAILED"
    logger.info("knowledge.chunk done doc_version=%s chunks=%s", doc_version_id, len(drafts))
    _stage(doc_version_id, "INDEX", "INDEXING")
    if run_id is not None:
        _run_stage(run_id, "INDEX")

    # ---- embed（未配置 → 停 INDEXING 前置，标 KN-1001 等待配置） ----
    try:
        if embed_fn is None:
            embed_fn, collection = resolve_embed_route()
        elif collection is None:
            collection = "embed_local_test"
        logger.info("knowledge.embed start doc_version=%s chunks=%s collection=%s",
                    doc_version_id, len(drafts), collection)
        vectors = embed_fn([d.content for d in drafts])
        if not vectors or len(vectors) != len(drafts):
            raise RuntimeError(
                f"embed 返回 {len(vectors)} 向量 != {len(drafts)} 段")
        logger.info("knowledge.embed done doc_version=%s vectors=%s",
                    doc_version_id, len(vectors))
    except ApiError as exc:
        if exc.code == ERR_EMBED_NOT_CONFIGURED:
            _mark_awaiting_config(doc_version_id,
                                  str(exc.details or exc.message), run_id=run_id)
            return "INDEXING"
        _mark_failed(doc_version_id, "INDEX", exc.code,
                     str(exc.details or exc.message), run_id=run_id)
        return "FAILED"
    except Exception as exc:  # noqa: BLE001 — 网关/向量库异常可重跑 INDEX
        _mark_failed(doc_version_id, "INDEX", ERR_VECTOR_UNAVAILABLE,
                     str(exc)[:500], run_id=run_id)
        return "FAILED"

    # ---- 写 Milvus（阶段外 IO，失败 → FAILED 可重跑 INDEX）----
    try:
        if rebuild_collection:
            from backend.core.infrastructure.milvus import MilvusVectorStore

            MilvusVectorStore(rebuild_collection).delete_by_version(doc_version_id)
        _index_vectors(collection, doc_version_id, meta[0], drafts, vectors)
    except Exception as exc:  # noqa: BLE001
        _mark_failed(doc_version_id, "INDEX", ERR_VECTOR_UNAVAILABLE,
                     str(exc)[:500], run_id=run_id)
        return "FAILED"

    # ---- publish（可空激活键切换；04 §8 PROCESSING→PUBLISHED 动作） ----
    _publish(meta[0], doc_version_id, collection, run_id=run_id,
             fallback=bool((decision or {}).get("fallback")),
             decision=decision)
    return "PUBLISHED"


# ---- 内部：流水线运行/规划（m4_0033） -------------------------------------------
def _run_stage(run_id: int | None, stage: str) -> None:
    """推进 knowledge_pipeline_run.stage（仅 RUNNING 运行；失败只告警不阻断文档）。"""
    if run_id is None:
        return
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
        if run is None or run.status != "RUNNING":
            return
        if run.stage == stage:
            return
        run.stage = stage
        run.updated_at = utcnow()
        run.updated_by = "pipeline"
        run.revision = int(run.revision or 1) + 1

    try:
        _run()
    except Exception as exc:  # noqa: BLE001 — 运行阶段留痕失败不得导致入库失败
        logger.warning("knowledge.pipeline run stage update failed run=%s stage=%s: %s",
                       run_id, stage, exc)


def _load_run_context(run_id: int) -> dict[str, Any] | None:
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> dict[str, Any] | None:
        from backend.shared.persistence.base import current_session

        run = current_session().get(KnowledgePipelineRun, int(run_id))
        if run is None:
            return None
        return {
            "run_id": int(run.run_id),
            "pipeline_id": int(run.pipeline_id),
            "doc_version_id": int(run.doc_version_id),
            "model_route_key": run.model_route_key,
            "status": run.status,
        }

    return _run()


def _load_pipeline_policy(pipeline_id: int) -> tuple[dict[str, Any], str | None]:
    from backend.core.modules.knowledge.models import KnowledgePipeline
    from backend.core.modules.knowledge.planner import effective_pipeline_policy
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> tuple[dict[str, Any], str | None]:
        from backend.shared.persistence.base import current_session

        row = current_session().get(KnowledgePipeline, int(pipeline_id))
        if row is None:
            return {}, None
        try:
            policy = effective_pipeline_policy(row)
        except ApiError:
            policy = {}
        return policy, row.model_route_key

    return _run()


def _synthetic_fallback(
    policy: dict[str, Any], route_key: str | None, error_text: str,
) -> dict[str, Any]:
    """planner 自身异常时的最后一道确定性回退快照（保证不阻断文档）。"""
    from backend.core.modules.knowledge.planner import (
        PLANNER_PROMPT_VERSION,
        fallback_chunk_config,
    )

    applied = fallback_chunk_config(policy)
    safe_error = str(error_text)[:300]
    reason = f"LLM 规划失败，使用确定性回退配置：{safe_error}"[:1000]
    return {
        "prompt_version": PLANNER_PROMPT_VERSION,
        "source": "FALLBACK",
        "fallback": True,
        "fallback_reason": safe_error,
        "parse_error": None,
        "error_code": None,
        "error_reason": safe_error,
        "route_key": route_key,
        "model_name": None,
        "provider": None,
        "config_id": None,
        "finish_reason": None,
        "tokens": None,
        "prompt_tokens": None,
        "completion_tokens": None,
        "latency_ms": 0,
        "reason": reason,
        "confidence": None,
        "adjustments": [],
        "applied_config": applied,
        "requested_config": None,
        "input_digest": None,
        "input_stats": None,
    }


def _resolve_pipeline_decision(
    doc_version_id: int, *, doc_id: int, doc_type: str,
    sections: list[Section], run_id: int | None, pipeline_id: int | None,
    replan: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """决定流水线分段配置：人工覆盖 > 复用决策快照 > LLM 规划（失败回退）。

    返回 (applied_config, decision_snapshot)。非流水线文档不会被调用。
    """
    from backend.core.modules.knowledge.planner import (
        PLANNER_PROMPT_VERSION,
        normalize_pipeline_policy,
        plan_chunk_config,
    )

    meta = _load_parse_meta(doc_version_id)
    meta = meta if isinstance(meta, dict) else {}
    ctx = _load_run_context(run_id) if run_id is not None else None
    effective_run_id = int(run_id) if run_id is not None else None
    effective_pipeline_id = (
        ctx["pipeline_id"] if ctx is not None
        else (int(pipeline_id) if pipeline_id is not None else None))
    route_key = ctx.get("model_route_key") if ctx is not None else None
    policy_raw: dict[str, Any] = {}
    if effective_pipeline_id is not None:
        policy_raw, pipeline_route = _load_pipeline_policy(effective_pipeline_id)
        if route_key is None:
            route_key = pipeline_route
    if effective_pipeline_id is None and effective_run_id is None:
        return None, None
    try:
        policy = normalize_pipeline_policy(policy_raw)
    except ApiError:
        policy = normalize_pipeline_policy({})

    # 1) 人工覆盖：PUT chunk-config 明确调整过分段 → 优先于历史/LLM 决策
    override = meta.get("pipeline_manual_override")
    if not replan and isinstance(override, dict):
        override_cfg = override.get("chunk_config")
        if isinstance(override_cfg, dict):
            try:
                applied = normalize_chunk_config(override_cfg)
            except ApiError:
                applied = None
            if applied is not None:
                from backend.core.modules.knowledge.planner import (
                    manual_chunk_decision,
                )

                decision = manual_chunk_decision(
                    applied, prompt_version=PLANNER_PROMPT_VERSION)
                if route_key and not decision.get("route_key"):
                    decision["route_key"] = route_key
                _save_plan(doc_version_id, effective_run_id, applied, decision,
                           model_route_key=route_key)
                return applied, decision

    # 2) 复用决策快照（重试/重建索引/改清洗策略默认不重新调用 LLM）
    snapshot = meta.get("pipeline_decision")
    if not replan and isinstance(snapshot, dict):
        snapshot_cfg = snapshot.get("applied_config")
        if isinstance(snapshot_cfg, dict):
            try:
                applied = normalize_chunk_config(snapshot_cfg)
            except ApiError:
                applied = None
            if applied is not None:
                decision = dict(snapshot)
                decision["applied_config"] = applied
                decision["fallback"] = bool(decision.get("fallback"))
                if route_key and not decision.get("route_key"):
                    decision["route_key"] = route_key
                _save_plan(doc_version_id, effective_run_id, applied, decision,
                           model_route_key=route_key)
                return applied, decision

    # 3) LLM 规划（planner 内部对所有失败回退；此处再兜底一次）
    _run_stage(effective_run_id, "PLAN")
    try:
        decision = plan_chunk_config(
            sections, doc_type=doc_type, route_key=route_key, policy=policy,
            run_id=effective_run_id, doc_id=doc_id,
            doc_version_id=doc_version_id)
        if not isinstance(decision, dict):
            decision = _synthetic_fallback(policy, route_key, "invalid_decision_snapshot")
        try:
            applied = normalize_chunk_config(decision.get("applied_config") or {})
        except ApiError as exc:
            decision = _synthetic_fallback(
                policy, route_key, f"invalid_applied_config:{exc.code}")
            applied = decision["applied_config"]
        decision["applied_config"] = applied
        if not isinstance(decision.get("fallback"), bool):
            decision["fallback"] = False
    except Exception as exc:  # noqa: BLE001 — 规划意外异常也不得中断入库
        logger.exception("knowledge.pipeline planner unexpected error doc_version=%s",
                         doc_version_id)
        decision = _synthetic_fallback(
            policy, route_key, f"planner_exception:{type(exc).__name__}:{exc}"[:250])
        applied = decision["applied_config"]
    _save_plan(doc_version_id, effective_run_id, applied, decision,
               model_route_key=route_key)
    return applied, decision


def _save_plan(
    doc_version_id: int, run_id: int | None, chunk_config: dict[str, Any],
    decision: dict[str, Any], *, model_route_key: str | None = None,
    stage: str | None = "PLAN",
) -> None:
    """同事务保存 parse_meta_json(chunk_config + pipeline_decision) 与 run 快照。

    stage=None 时保留 run 当前 stage（运行期回退发生在 CHUNK 阶段，不把阶段拨回 PLAN）。
    """
    from backend.core.modules.knowledge.models import (
        DocumentVersion,
        KnowledgePipelineRun,
    )
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        version = s.get(DocumentVersion, int(doc_version_id), with_for_update=True)
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        run = None
        if run_id is not None:
            run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
            latest_run_id = s.execute(
                text(
                    "SELECT run_id FROM knowledge_pipeline_run "
                    "WHERE doc_version_id = :v ORDER BY run_id DESC LIMIT 1"),
                {"v": int(doc_version_id)}).scalar()
            # 旧任务写回保护：非当前运行/已终态/非本版本直接丢弃，不覆盖新运行快照
            if (run is None or int(run.doc_version_id) != int(doc_version_id)
                    or latest_run_id is None or int(latest_run_id) != int(run_id)
                    or run.status != "RUNNING"):
                return
        from backend.core.modules.knowledge.planner import project_decision

        projected = project_decision(decision)
        safe_decision = projected or {}
        meta = dict(version.parse_meta_json or {})
        meta["chunk_config"] = chunk_config
        meta["pipeline_decision"] = safe_decision
        meta.pop("pipeline_manual_override", None)
        adjustments = safe_decision.get("adjustments")
        has_runtime_adjustment = isinstance(adjustments, list) and any(
            isinstance(a, dict) and a.get("type") == "mode_runtime_fallback"
            for a in adjustments)
        if safe_decision.get("runtime_fallback") or has_runtime_adjustment:
            meta.pop("semantic_layout", None)
            meta.pop("semantic_layout_required", None)
        if run is not None:
            pipeline_meta = dict(meta.get("pipeline") or {})
            pipeline_meta["run_id"] = int(run_id)
            pipeline_meta["generation"] = int(run.generation or 1)
            pipeline_meta["pipeline_revision"] = int(run.pipeline_revision or 1)
            meta["pipeline"] = pipeline_meta
        version.parse_meta_json = meta
        if run is not None:
            if stage is not None:
                run.stage = stage
            run.decision_json = safe_decision
            run.chunk_config_json = chunk_config
            if model_route_key is not None:
                run.model_route_key = model_route_key
            run.error_code = None
            run.error_summary = None
            run.updated_at = utcnow()
            run.updated_by = "pipeline"
            run.revision = int(run.revision or 1) + 1
        s.flush()

    _run()


def _apply_runtime_fallback(
    doc_version_id: int, run_id: int | None,
    original_config: dict[str, Any], decision: dict[str, Any] | None,
    fallback_meta: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """CHUNK 运行期回退 GENERAL（冻结契约 v2）。

    - 流水线：保留 decision.source（如 LLM）/fallback=false/requested_config，仅把
      applied_config.mode 改为 GENERAL，并在 adjustments 追加
      mode_runtime_fallback{from_mode,to_mode,reason}；run 阶段保持 CHUNK，
      run.status 仍为 SUCCEEDED（不置 FALLBACK）。
    - 手动上传：没有 pipeline_decision，记录 parse_meta_json.chunk_adjustment，
      并把 chunk_config 更新为实际应用的 GENERAL 配置。
    """
    from backend.shared.persistence.base import transactional

    original = normalize_chunk_config(original_config)
    fallback_cfg = normalize_chunk_config({**original, "mode": CHUNK_MODE_GENERAL})
    reason = str(fallback_meta.get("runtime_fallback_reason") or "runtime_fallback")[:128]
    from_mode = str(fallback_meta.get("runtime_fallback_from_mode")
                    or original.get("mode") or "")[:32]
    adjustment = {
        "type": "mode_runtime_fallback",
        "from_mode": from_mode,
        "to_mode": CHUNK_MODE_GENERAL,
        "reason": reason,
    }
    if decision is not None:
        updated = dict(decision)
        adjustments = updated.get("adjustments")
        clean_adjustments = ([a for a in adjustments if isinstance(a, dict)]
                             if isinstance(adjustments, list) else [])
        clean_adjustments.append(adjustment)
        updated["adjustments"] = clean_adjustments[:20]
        updated["applied_config"] = fallback_cfg
        _save_plan(doc_version_id, run_id, fallback_cfg, updated, stage=None)
        return updated, fallback_cfg

    @transactional()
    def _record_manual() -> None:
        from backend.core.modules.knowledge.models import DocumentVersion
        from backend.shared.persistence.base import current_session

        s = current_session()
        version = s.get(DocumentVersion, int(doc_version_id), with_for_update=True)
        if version is None:
            return
        meta = dict(version.parse_meta_json or {})
        meta["chunk_config"] = fallback_cfg
        meta["chunk_adjustment"] = adjustment
        meta.pop("semantic_layout", None)
        meta.pop("semantic_layout_required", None)
        version.parse_meta_json = meta

    _record_manual()
    return None, fallback_cfg


def _finish_run_noop(run_id: int, doc_version_id: int) -> None:
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
        if run is None or run.status != "RUNNING":
            return
        if int(run.doc_version_id) != int(doc_version_id):
            return
        run.status = "CANCELED"
        run.error_code = "ALREADY_PUBLISHED"
        run.error_summary = "文档已发布，忽略流水线重跑"
        run.finished_at = utcnow()
        run.updated_at = utcnow()
        run.updated_by = "pipeline"
        run.revision = int(run.revision or 1) + 1

    _run()


def resume_pipeline_run(run_id: int | None, doc_version_id: int) -> bool:
    """自动重试同一 job/run 时把 RUN 从 FAILED 恢复为 RUNNING（P0-3）。

    仅当 run 属于该 doc_version 且当前为 FAILED 时恢复；清空错误/结束时间，
    保留 stage 与决策快照，后续阶段/规划/发布/失败回写才会继续生效。
    返回是否恢复（run 不存在/版本不匹配/非 FAILED 时 False）。
    """
    if run_id is None:
        return False
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> bool:
        from backend.shared.persistence.base import current_session

        s = current_session()
        run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
        if run is None or int(run.doc_version_id) != int(doc_version_id):
            return False
        if run.status != "FAILED":
            return False
        run.status = "RUNNING"
        run.error_code = None
        run.error_summary = None
        run.finished_at = None
        run.updated_at = utcnow()
        run.updated_by = "worker"
        run.revision = int(run.revision or 1) + 1
        return True

    return _run()


def mark_pipeline_run_failed(
    run_id: int | None, doc_version_id: int, error_code: str,
    error_summary: str, *, stage: str | None = None,
) -> None:
    """Worker 兜底：流水线任务异常未被管道内部捕获时把运行置 FAILED。"""
    if run_id is None:
        return
    mark_pipeline_run_terminal(
        run_id, doc_version_id, status="FAILED", error_code=error_code,
        error_summary=error_summary, stage=stage)


def sync_canceled_job_run(
    session: Any, job_id: int, reason: str = "任务被取消",
) -> bool:
    """取消 job 已落 CANCELED 时同步收敛其流水线 run 与未完成版本。

    覆盖 worker 未领取场景（PENDING/RETRYING 直接取消、租约过期 RUNNING 直接
    取消、sweep_cancel_requested 兜底）：此前 run 停留 RUNNING、版本停留
    UPLOADED/PARSING 等中间态，导致 retry/replan/重处理全部被“活动运行”拒绝。
    与取消 job 处于同一事务（调用方持有 session），幂等；更新该 job 关联的
    RUNNING/FAILED run（退避期 run 已先落 FAILED），不覆盖已发布/已终态版本。
    """
    from backend.core.modules.knowledge.models import (
        DocumentVersion,
        KnowledgePipelineRun,
    )

    row = session.execute(text(
        "SELECT run_id FROM knowledge_pipeline_run WHERE job_id = :j "
        "ORDER BY run_id DESC LIMIT 1"), {"j": int(job_id)}).first()
    if row is None:
        return False
    run = session.get(KnowledgePipelineRun, int(row[0]), with_for_update=True)
    if run is None or str(run.status) not in ("RUNNING", "FAILED"):
        return False
    reason_text = str(reason or "任务被取消")[:400]
    run.status = "CANCELED"
    run.error_code = "CANCELED"
    run.error_summary = f"CANCELED: {reason_text}"[:900]
    run.finished_at = utcnow()
    run.revision = int(run.revision or 1) + 1
    run.updated_at = utcnow()
    run.updated_by = "cancel_sync"
    ver = session.get(
        DocumentVersion, int(run.doc_version_id), with_for_update=True)
    if ver is not None and str(ver.status) not in (
            "PUBLISHED", "DEPRECATED", "FAILED", "MANUAL_REVIEW",
            "INDEX_STALE"):
        ver.status = "FAILED"
        ver.error_summary = f"CANCELED: {reason_text}"[:900]
        ver.revision = int(ver.revision or 1) + 1
        ver.updated_at = utcnow()
        ver.updated_by = "cancel_sync"
    return True


def mark_pipeline_run_canceled(
    run_id: int | None, doc_version_id: int, reason: str = "任务被取消",
) -> None:
    mark_pipeline_run_terminal(
        run_id, doc_version_id, status="CANCELED", error_code="CANCELED",
        error_summary=reason)


def mark_pipeline_run_terminal(
    run_id: int | None, doc_version_id: int, *, status: str,
    error_code: str, error_summary: str, stage: str | None = None,
) -> None:
    if run_id is None:
        return
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    if status not in ("FAILED", "CANCELED"):
        status = "FAILED"

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
        if run is None or int(run.doc_version_id) != int(doc_version_id):
            return
        if run.status != "RUNNING":
            return
        run.status = status
        if stage in ("PARSE", "CLEAN", "PLAN", "CHUNK", "INDEX", "DONE"):
            run.stage = stage
        run.error_code = str(error_code)[:64]
        run.error_summary = f"{error_code}: {error_summary}"[:900]
        run.finished_at = utcnow()
        run.updated_at = utcnow()
        run.updated_by = "pipeline"
        run.revision = int(run.revision or 1) + 1

    _run()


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
        # 阶段留痕：现场排查「入库卡在哪一步」的唯一依据（每次提交一行）
        logger.info("knowledge.pipeline stage=%s status=%s doc_version=%s from=%s",
                    step, status, doc_version_id, row[0])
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
    meta = _load_parse_meta(doc_version_id)
    return normalize_chunk_config(meta.get("chunk_config"))


def _load_parse_meta(doc_version_id: int) -> dict[str, Any]:
    """读版本级 parse_meta_json（chunk_config + clean_config）。"""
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
        return row[0] if isinstance(row[0], dict) else {}

    return _run()


def _load_object(minio_key: str) -> bytes:
    from backend.core.infrastructure.minio import read_original

    return read_original(minio_key)


# ---- 清洗结果快照（M4-47：看清“清洗成什么样”） ---------------------------------
_CLEAN_RESULT_MAX_CHARS = 1_200_000  # 单版本快照正文上限，超出截断并标记


def _save_clean_result(
    doc_version_id: int,
    sections: list[Section],
    *,
    raw_chars: int,
    clean_cfg: dict[str, Any],
    warnings: list[str],
    trace: list[str] | None = None,
) -> None:
    """把清洗后的章节文本写进 parse_meta_json.clean_result（best-effort，不影响入库）。

    只做回看，不参与检索；超过上限时按章节顺序截断并置 truncated=true。
    """
    try:
        budget = _CLEAN_RESULT_MAX_CHARS
        truncated = False
        items: list[dict[str, Any]] = []
        clean_chars = 0
        for sec in sections:
            body = sec.text or ""
            clean_chars += len(body)
            if budget <= 0:
                truncated = True
                break
            if len(body) > budget:
                body = body[:budget]
                truncated = True
            budget -= len(body)
            items.append({
                "section_path": sec.section_path,
                "page_no": sec.page_no,
                "chars": len(sec.text or ""),
                "text": body,
            })
        strategy = str(clean_cfg.get("strategy") or "")
        snapshot = {
            "strategy": strategy,
            "strategy_id": clean_cfg.get("strategy_id"),
            "step_trace": trace or [],
            "step_summary": (clean_steps_summary(clean_cfg.get("steps"))
                             if strategy == CLEAN_STRATEGY_STRATEGY else ""),
            "raw_chars": int(raw_chars),
            "clean_chars": int(clean_chars),
            "section_count": len(sections),
            "warnings": warnings[:20],
            "truncated": truncated,
            "saved_at": utcnow().isoformat(),
            "sections": items,
        }
        _write_parse_meta_key(doc_version_id, "clean_result", snapshot)
    except Exception as exc:  # noqa: BLE001 — 快照失败不得影响文档入库
        logger.warning("knowledge clean_result snapshot failed doc_version=%s: %s",
                       doc_version_id, exc)


def _write_parse_meta_key(doc_version_id: int, key: str, value: Any) -> None:
    """在短事务内合并写 parse_meta_json 的一个键（保留 chunk_config/clean_config）。"""
    from backend.core.modules.knowledge.models import DocumentVersion
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        session = current_session()
        version = session.get(DocumentVersion, doc_version_id, with_for_update=True)
        if version is None:
            raise ApiError(ERR_DOC_NOT_FOUND, details={"doc_version_id": doc_version_id})
        meta = dict(version.parse_meta_json or {})
        meta[key] = value
        version.parse_meta_json = meta

    _run()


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


def reindex_vectors(
    doc_version_id: int, *,
    embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    collection: str | None = None,
    rebuild_collection: str | None = None,
    run_id: int | None = None,
) -> str:
    """只重建向量与 BM25 索引：复用已落库分段，不重跑解析/清洗/分段。

    适用场景：Milvus 集合丢失、BM25 升级、索引巡检发现行数漂移。
    重跑解析会再次调用 LLM 清洗（结果不确定），导致分段内容变化并触发
    KN-1003 chunk_layout_changed；向量修复不应有这种副作用。
    run_id：流水线文档的向量重建运行记录（复用 parse_meta_json 决策快照）。
    """
    meta = _load_for_parse(doc_version_id)  # (doc_id, doc_type, minio_key)
    if not _stage(doc_version_id, "INDEX", "INDEXING"):
        if run_id is not None:
            _finish_run_noop(run_id, doc_version_id)
        return "PUBLISHED"
    if run_id is not None:
        _run_stage(run_id, "INDEX")
    rows = _load_chunks_for_reindex(doc_version_id)
    if not rows:
        logger.warning("knowledge.reindex no chunks doc_version=%s → FAILED", doc_version_id)
        _mark_failed(doc_version_id, "INDEX", ERR_DOC_STATE,
                     "no_chunks_to_reindex", run_id=run_id)
        return "FAILED"
    logger.info("knowledge.reindex start doc_version=%s chunks=%s collection=%s",
                doc_version_id, len(rows), collection or "embed_route")

    try:
        if embed_fn is None:
            embed_fn, collection = resolve_embed_route()
        elif collection is None:
            collection = "embed_local_test"
        vectors = embed_fn([content for _, _, content in rows])
        if not vectors or len(vectors) != len(rows):
            raise RuntimeError(f"embed 返回 {len(vectors)} 向量 != {len(rows)} 段")
    except ApiError as exc:
        if exc.code == ERR_EMBED_NOT_CONFIGURED:
            _mark_awaiting_config(doc_version_id,
                                  str(exc.details or exc.message), run_id=run_id)
            return "INDEXING"
        _mark_failed(doc_version_id, "INDEX", exc.code,
                     str(exc.details or exc.message), run_id=run_id)
        return "FAILED"
    except Exception as exc:  # noqa: BLE001
        _mark_failed(doc_version_id, "INDEX", ERR_VECTOR_UNAVAILABLE,
                     str(exc)[:500], run_id=run_id)
        return "FAILED"

    try:
        if rebuild_collection:
            from backend.core.infrastructure.milvus import MilvusVectorStore

            MilvusVectorStore(rebuild_collection).delete_by_version(doc_version_id)
        from types import SimpleNamespace

        drafts = [SimpleNamespace(db_id=cid, seq_no=seq, content=content)
                  for cid, seq, content in rows]
        _index_vectors(collection, doc_version_id, meta[0], drafts, vectors)
    except Exception as exc:  # noqa: BLE001
        _mark_failed(doc_version_id, "INDEX", ERR_VECTOR_UNAVAILABLE,
                     str(exc)[:500], run_id=run_id)
        return "FAILED"
    decision: dict[str, Any] | None = None
    if run_id is not None:
        meta_json = _load_parse_meta(doc_version_id)
        snap = meta_json.get("pipeline_decision") if isinstance(meta_json, dict) else None
        if isinstance(snap, dict):
            decision = snap
    _publish(meta[0], doc_version_id, collection, run_id=run_id,
             fallback=bool((decision or {}).get("fallback")),
             decision=decision)
    logger.info("knowledge.reindex done doc_version=%s chunks=%s collection=%s",
                doc_version_id, len(rows), collection)
    return "PUBLISHED"


def _load_chunks_for_reindex(doc_version_id: int) -> list[tuple[int, int, str]]:
    """读已落库分段 (chunk_id, seq, content)；父段/子段全部参与索引。"""
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> list[tuple[int, int, str]]:
        from backend.shared.persistence.base import current_session

        rows = current_session().execute(
            text("SELECT chunk_id, seq, content FROM chunk "
                 "WHERE document_version_id = :i ORDER BY seq"),
            {"i": doc_version_id},
        ).all()
        return [(int(r[0]), int(r[1]), str(r[2] or "")) for r in rows]

    return _run()


def _index_vectors(collection: str, doc_version_id: int, doc_id: int,
                   drafts: list[ChunkDraft], vectors: list[list[float]]) -> None:
    """写 Milvus + chunk.vector_state=DONE/embedding_collection（索引短事务）。"""
    from backend.core.infrastructure.milvus import MilvusVectorStore, VectorRecord
    from backend.shared.persistence.base import transactional

    store = MilvusVectorStore(collection)
    store.upsert([
        VectorRecord(
            chunk_id=d.db_id, doc_id=doc_id, version_id=doc_version_id,
            chunk_seq=d.seq_no, vector=vec, text=d.content or "",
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


def _publish(
    doc_id: int, doc_version_id: int, collection: str, *,
    run_id: int | None = None, fallback: bool = False,
    decision: dict[str, Any] | None = None,
) -> int:
    """PUBLISHED + 激活键切换 + 旧版本 SUPERSEDED 下架（04 §8 同事务动作）。

    流水线运行时同事务把 run 置 SUCCEEDED/FALLBACK、stage=DONE 并落决策快照。
    """
    from backend.core.engines.task.models import Outbox
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> int:
        from backend.shared.persistence.base import current_session

        s = current_session()
        now = utcnow()
        status = s.execute(text(
            "SELECT status FROM document_version WHERE doc_version_id = :id FOR UPDATE"
        ), {"id": doc_version_id}).first()
        if status is None:
            raise ApiError(ERR_DOC_STATE, details={"doc_version_id": doc_version_id,
                                                   "status": "MISSING"})
        status = status[0]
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
        if run_id is not None:
            run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
            if run is not None and int(run.doc_version_id) == int(doc_version_id):
                if run.status == "RUNNING":
                    run.status = "FALLBACK" if fallback else "SUCCEEDED"
                    run.stage = "DONE"
                    if decision is not None:
                        from backend.core.modules.knowledge.planner import (
                            project_decision,
                        )

                        run.decision_json = project_decision(decision) or {}
                    run.error_code = None
                    run.error_summary = None
                    run.finished_at = now
                    run.updated_at = now
                    run.updated_by = "pipeline"
                    run.revision = int(run.revision or 1) + 1
        return 1 if old is not None else 0

    return _run()


def _mark_failed(
    doc_version_id: int, step: str, code: str, detail: str,
    *, run_id: int | None = None,
) -> None:
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        s.execute(
            text("UPDATE document_version SET status = 'FAILED', process_step = :p, "
                 "error_summary = :e, revision = revision + 1, updated_at = now(), "
                 "updated_by = 'pipeline' WHERE doc_version_id = :i"),
            {"p": step, "e": f"{code}: {detail}"[:900], "i": doc_version_id},
        )
        if run_id is not None:
            run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
            if (run is not None and run.status == "RUNNING"
                    and int(run.doc_version_id) == int(doc_version_id)):
                run.status = "FAILED"
                if step in ("PARSE", "CLEAN", "PLAN", "CHUNK", "INDEX", "DONE"):
                    run.stage = step
                run.error_code = str(code)[:64]
                run.error_summary = f"{code}: {detail}"[:900]
                run.finished_at = utcnow()
                run.updated_at = utcnow()
                run.updated_by = "pipeline"
                run.revision = int(run.revision or 1) + 1

    _run()
    logger.warning("knowledge.pipeline FAILED step=%s code=%s doc_version=%s detail=%s",
                   step, code, doc_version_id, str(detail)[:200])


def _mark_awaiting_config(
    doc_version_id: int, message: str, *, run_id: int | None = None,
) -> None:
    """KN-1001：停 INDEXING 前置等待配置（process_step=INDEX，重试续跑）。"""
    from backend.core.modules.knowledge.models import KnowledgePipelineRun
    from backend.shared.persistence.base import transactional

    @transactional()
    def _run() -> None:
        from backend.shared.persistence.base import current_session

        s = current_session()
        summary = f"{ERR_EMBED_NOT_CONFIGURED}: {message}"[:900]
        s.execute(
            text("UPDATE document_version SET status = 'INDEXING', process_step = 'INDEX', "
                 "error_summary = :e, revision = revision + 1, updated_at = now(), "
                 "updated_by = 'pipeline' WHERE doc_version_id = :i"),
            {"e": summary, "i": doc_version_id},
        )
        if run_id is not None:
            run = s.get(KnowledgePipelineRun, int(run_id), with_for_update=True)
            if (run is not None and run.status == "RUNNING"
                    and int(run.doc_version_id) == int(doc_version_id)):
                run.stage = "INDEX"
                run.error_code = ERR_EMBED_NOT_CONFIGURED
                run.error_summary = summary
                run.updated_at = utcnow()
                run.updated_by = "pipeline"
                run.revision = int(run.revision or 1) + 1

    _run()


# ---- 上传辅助 ------------------------------------------------------------------
def upload_payload_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
