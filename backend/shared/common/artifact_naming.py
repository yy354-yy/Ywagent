"""Item72：产物默认文件名的主题提炼、安全清洗、限长与防重名。

设计约束：
- 默认文件名优先取本次报告主题（决策/写码 title）、用户明确主题或会话上文中的报告标题；
- 禁止把“报告 / 分析报告 / 新建文档”等通用占位名，或用户口误“生策划给你”当文件名；
- 清洗 Windows 非法字符、控制字符、路径分隔符、首尾点号/空格，限制主体长度（Windows 255 字节上限内）；
- 保留产物真实扩展名（docx/pdf/pptx/xlsx/csv/png/jpg/md/txt），同批同名自动追加 _2/_3；
- 文件名写入产物库后，artifact filename/name、下载 Content-Disposition 均使用同一名称。
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

MAX_FILENAME_STEM_CHARS = 60

_FILE_EXT_RE = re.compile(
    r"\.(?:docx?|pptx?|xlsx?|csv|pdf|png|jpe?g|md|txt)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_ILLEGAL_FILENAME_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')
_WHITESPACE_RE = re.compile(r"[ \t\u3000]+")
_TYPO_PHRASE = "生策划给你"

# 请求外层动作/指代/载体词（仅从用户请求/title 中剥离，不用于清洗报告标题正文）。
_REQUEST_NOISE_RE = re.compile(
    r"(?:麻烦|请|帮我|帮忙|给我|把|将|这个|这份|那份|这些|那些|上述|上面|刚才|"
    r"前面|新建|空白|未命名|导出|生成|制作|输出|保存为|另存为|转换?为?|转成|做成|下载|"
    r"word|docx?|ppt|pptx|excel|xlsx|csv|pdf|markdown|txt|md|"
    r"文件|文档|附件|下载链接|一份|一个|生策划给你)",
    re.IGNORECASE,
)
_TRAILING_PARTICLE_RE = re.compile(
    r"(?:给我|一下|吧|呗|好吗|可以吗|谢谢|的|了)$")

_GENERIC_NAMES_CN = frozenset({
    "报告", "分析报告", "新建文档", "文档", "文件", "新建文件", "新建报告",
    "空白文档", "空白文件", "未命名", "未命名文档", "未命名文件", "报告文档",
    "总结报告", "数据分析报告", "模拟数据分析报告", "模拟报告", "测试报告",
    "示例报告", "结果", "数据", "内容", "新建表格", "空白表格",
})
_GENERIC_NAMES_EN = frozenset({
    "report", "analysisreport", "document", "newdocument", "untitled",
    "untitleddocument", "file", "newfile", "output", "fileoutput",
})
_GENERIC_DYNAMIC_RE = re.compile(
    r"^(?:新建|空白|未命名)?(?:文档|文件|报告|分析报告|报告文档)(?:\d+)?$")

_WINDOWS_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

_REPORT_NOUN_RE = re.compile(
    r"(?:分析报告|评估报告|总结报告|调研报告|巡检报告|根因分析报告|"
    r"报告|方案|计划|总结)$")


def _normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("\u200b", "").replace("\ufeff", "")
    return text.strip()


def _compact_for_compare(value: object) -> str:
    text = _normalize_text(value).casefold()
    text = _FILE_EXT_RE.sub("", text)
    text = re.sub(r"[\s_\-()（）【】\[\]《》「」“”\"'.,，。:：;；/\\]+", "", text)
    return text


def _contains_typo(value: object) -> bool:
    return _TYPO_PHRASE in _normalize_text(value)


def is_generic_or_typo_filename(
    stem: str, *, include_english: bool = True,
) -> bool:
    """主体是否属于通用占位名/口误/空名（需替换为语义化主题名）。"""
    norm = _compact_for_compare(stem)
    if not norm:
        return True
    raw = _normalize_text(stem)
    if _TYPO_PHRASE in raw or _TYPO_PHRASE in norm:
        return True
    if norm in _GENERIC_NAMES_CN or _GENERIC_DYNAMIC_RE.match(norm):
        return True
    if include_english and norm in _GENERIC_NAMES_EN:
        return True
    return not any(ch.isalnum() for ch in raw)


def is_meaningful_title(value: str) -> bool:
    """主题是否可用于命名（非空、非通用占位名、非口误、含有效字符）。"""
    raw = _normalize_text(value)
    if not raw:
        return False
    if _contains_typo(raw):
        return False
    if len(raw) < 2:
        return False
    if not any(ch.isalnum() for ch in raw):
        return False
    return not is_generic_or_typo_filename(raw, include_english=True)


def clean_artifact_title(raw: object, *, from_request: bool = False,
                         max_chars: int = MAX_FILENAME_STEM_CHARS) -> str:
    """清理候选主题：去扩展名、Markdown/引号、非法文件名字符与口误。"""
    text = _normalize_text(raw)
    if not text:
        return ""
    # 去掉常见 Markdown 修饰与角色前缀
    text = re.sub(r"^(?:#{1,6}\s*|\*\*\s*|[-*]\s+|>\s*)", "", text)
    text = re.sub(r"^(?:助手|用户|assistant|user)\s*[：:]\s*", "", text,
                  flags=re.IGNORECASE)
    text = _FILE_EXT_RE.sub(" ", text)
    text = text.replace(_TYPO_PHRASE, " ")
    if from_request:
        text = _REQUEST_NOISE_RE.sub(" ", text)
        text = _TRAILING_PARTICLE_RE.sub("", text.strip())
    else:
        text = re.sub(r"^(?:以下是|下面是|这是|如下|标题|报告标题|文档标题|主题)"
                      r"\s*[：:]\s*", "", text)
        text = text.replace(_TYPO_PHRASE, " ")
    text = _ILLEGAL_FILENAME_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    text = re.sub(r"^[\s，。：:、,.!?！？；;\"'“”‘’《》「」【】\[\]()（）\-—_]+",
                  "", text)
    text = re.sub(r"[\s，。：:、,.!?！？；;\"'“”‘’《》「」【】\[\]()（）\-—_]+$",
                  "", text)
    text = re.sub(r"^[ .]+|[ .]+$", "", text)
    if len(text) > max_chars:
        text = re.sub(r"[\s ._，。：:、,.!?！？；;]+$", "", text[:max_chars])
    if not is_meaningful_title(text):
        return ""
    return text


def extract_topic_from_request(text: str) -> str:
    """从用户请求中提炼主题；仅当主题明确且非通用占位时返回。"""
    raw = _normalize_text(text)
    if not raw:
        return ""
    # 显式“标题/报告名称/文件名”优先
    marker = re.search(
        r"(?:文件标题|报告名称|文档标题|输出文件名|文件名|标题|主题)"
        r"\s*[：:]\s*([^\n\r]{2,120})", raw)
    if marker:
        candidate = clean_artifact_title(marker.group(1), from_request=True)
        if candidate:
            return candidate
    cleaned = clean_artifact_title(raw, from_request=True)
    if not cleaned:
        return ""
    # 长请求中优先取含报告/方案等名词的短句，避免把整段需求当文件名
    clauses = [c.strip() for c in re.split(r"[\n\r。；;！？!?]+", cleaned)
               if c.strip()]
    for clause in clauses:
        if len(clause) <= 50:
            candidate = clean_artifact_title(clause, from_request=True)
            if candidate:
                return candidate
    m = re.search(
        r"(.{0,48}?(?:分析报告|评估报告|总结报告|调研报告|巡检报告|"
        r"根因分析报告|报告|方案|计划|总结))", cleaned)
    if m:
        candidate = clean_artifact_title(m.group(1), from_request=True)
        if candidate:
            return candidate
    return clean_artifact_title(cleaned[:50], from_request=True)


_SECTION_HEADING_RE = re.compile(
    r"^(?:[一二三四五六七八九十]+\s*[、.．]|\d+\s*[、.．]|第[一二三四五六七八九十\d]+[章节部分])"
    r"|(?:背景|概述|总体情况|总体情况说明|结论|建议|根因|原因|措施|风险|"
    r"参考资料|参考来源|参考|附录|目录|问题|下一步|改进建议|数据说明)$")


def _strip_history_role(line: str) -> str:
    return re.sub(
        r"^(?:助手|用户|assistant|user)\s*[：:]\s*", "", line.strip(),
        flags=re.IGNORECASE)


def _is_section_heading(candidate: str) -> bool:
    if _SECTION_HEADING_RE.search(candidate):
        return True
    return len(candidate) <= 4 and not has_report_noun(candidate)


def _extract_history_candidate(line: str, *, from_request: bool,
                               mode: str = "other") -> str:
    content = _strip_history_role(line)
    if not content:
        return ""
    if mode == "h1":
        m = re.match(r"^#\s+(.+)$", content)
        if m:
            return clean_artifact_title(m.group(1), from_request=from_request)
        return ""
    if mode == "bold":
        m = re.match(r"^\*\*(.+?)\*\*\s*$", content)
        if m:
            return clean_artifact_title(m.group(1), from_request=from_request)
        return ""
    if mode == "explicit":
        m = re.match(
            r"^(?:报告标题|文档标题|标题|主题)\s*[：:]\s*(.+)$", content)
        if m:
            return clean_artifact_title(m.group(1), from_request=from_request)
        return ""
    if mode == "subheading":
        m = re.match(r"^#{2,6}\s+(.+)$", content)
        if not m:
            return ""
        candidate = clean_artifact_title(m.group(1), from_request=from_request)
        if candidate and not _is_section_heading(candidate):
            return candidate
        return ""
    if mode == "quote":
        for quote_re in (r"《([^》]{2,80})》", r"「([^」]{2,80})」",
                         r"“([^”]{2,80})”"):
            for m in re.finditer(quote_re, content):
                candidate = clean_artifact_title(
                    m.group(1), from_request=from_request)
                if candidate:
                    return candidate
        return ""
    if len(content) <= 160:
        m = re.match(
            r"^(?:以下是|下面是|这是|如下)?\s*(.{2,60}?"
            r"(?:分析报告|评估报告|总结报告|调研报告|巡检报告|"
            r"根因分析报告|报告|方案|计划|总结))[：:。]?$", content)
        if m:
            candidate = clean_artifact_title(
                m.group(1), from_request=from_request)
            if candidate and not _is_section_heading(candidate):
                return candidate
    return ""


def _extract_from_history_lines(lines: list[str], *, strict: bool = False) -> str:
    # 标题优先级：H1 → 加粗标题 → 显式“标题：” → 二级及以下标题（过滤章节小标题）
    for mode in ("h1", "bold", "explicit", "subheading"):
        for line in reversed(lines):
            candidate = _extract_history_candidate(
                line, from_request=False, mode=mode)
            if candidate:
                return candidate
    for line in reversed(lines):
        candidate = _extract_history_candidate(
            line, from_request=False, mode="quote")
        if candidate:
            return candidate
    for line in reversed(lines):
        candidate = _extract_history_candidate(
            line, from_request=False, mode="other")
        if candidate:
            return candidate
    if strict:
        return ""
    # 再从用户历史请求/助手短句提炼（限短句，避免把结论长文当文件名）
    for line in reversed(lines):
        content = _strip_history_role(line)
        if not content or len(content) > 300:
            continue
        if len(content) <= 120:
            candidate = extract_topic_from_request(content)
            if candidate and not _is_section_heading(candidate):
                return candidate
        for m in re.finditer(
            r"([^，,。；;：:\n]{2,48}?(?:分析报告|评估报告|总结报告|"
            r"调研报告|巡检报告|根因分析报告|报告))", content):
            candidate = clean_artifact_title(m.group(1), from_request=True)
            if candidate:
                return candidate
    return ""


def extract_topic_from_history(history_text: str) -> str:
    """从会话上文提炼主题：最新助手报告优先（H1→加粗→标题→引号→短句）。"""
    text = _normalize_text(history_text)
    if not text:
        return ""
    # 多轮会话时先只看最后一条助手消息；严格找标题，避免把“报告已生成”当主题。
    labels = list(re.finditer(r"(?m)^(?:助手|assistant)\s*[：:]", text))
    if labels:
        latest_block = text[labels[-1].end():]
        latest_lines = [ln.strip() for ln in latest_block.splitlines() if ln.strip()]
        candidate = _extract_from_history_lines(latest_lines, strict=True)
        if candidate:
            return candidate
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return _extract_from_history_lines(lines)


def fallback_artifact_title(now: datetime | None = None) -> str:
    """无可用主题时的兜底名：带日期，避免裸“报告/分析报告/新建文档”。"""
    moment = now or datetime.now()
    return f"智能整理_{moment:%Y%m%d}"


def derive_artifact_title(
    instruction: str = "", title: str = "", history_text: str = "",
    *, now: datetime | None = None,
) -> str:
    """按优先级确定语义主题：显式 title → 用户请求主题 → 上文报告标题 → 兜底。"""
    explicit = clean_artifact_title(title, from_request=True)
    if explicit:
        return explicit
    from_instruction = extract_topic_from_request(instruction)
    if from_instruction:
        return from_instruction
    from_history = extract_topic_from_history(history_text)
    if from_history:
        return from_history
    return fallback_artifact_title(now)


def sanitize_filename_stem(
    raw: object, *, max_chars: int = MAX_FILENAME_STEM_CHARS,
    fallback: str = "",
) -> str:
    """安全文件主体名：NFKC、去扩展名/非法字符/控制字符、限长、避开保留名。"""
    text = _normalize_text(raw)
    text = _FILE_EXT_RE.sub(" ", text)
    text = _ILLEGAL_FILENAME_RE.sub("", text)
    text = text.replace("\r", " ").replace("\n", " ")
    text = _WHITESPACE_RE.sub(" ", text).strip()
    text = text.strip(" .")
    if len(text) > max_chars:
        text = text[:max_chars]
    text = text.strip(" .")
    if not text:
        if fallback:
            return sanitize_filename_stem(fallback, max_chars=max_chars)
        return ""
    if text.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        text = f"文档_{text}"
        if len(text) > max_chars:
            text = text[:max_chars].rstrip(" .")
    return text


def ensure_unique_filename(
    stem: str, extension: str, used_names: set[str], *,
    max_chars: int = MAX_FILENAME_STEM_CHARS,
) -> str:
    """按真实扩展名拼出文件名；同批重名自动追加 _2/_3（大小写不敏感）。"""
    ext = str(extension or "").lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"
    base = sanitize_filename_stem(stem, max_chars=max_chars, fallback="文档")
    candidate = f"{base}{ext}"
    index = 2
    while candidate.casefold() in used_names:
        suffix = f"_{index}"
        trimmed = base[:max(1, max_chars - len(suffix))].rstrip(" ._") or "文档"
        candidate = f"{trimmed}{suffix}{ext}"
        index += 1
    used_names.add(candidate.casefold())
    return candidate


def has_report_noun(title: str) -> bool:
    return bool(_REPORT_NOUN_RE.search(_normalize_text(title)))
