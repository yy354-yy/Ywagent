"""Item73：文件转换意图识别（shared；不依赖 core/agent）。"""

from __future__ import annotations

import re

_PDF_RE = re.compile(r"pdf", re.IGNORECASE)
_CONVERT_VERB_RE = re.compile(
    r"转换|转成|转为|转\s*出|转\s*pdf|变成|做成|弄成|改为|改成|变更为|导出|"
    r"输出|生成|保存为|另存为|convert|export|save\s+as",
    re.IGNORECASE,
)
_REFERENCE_RE = re.compile(
    r"这个|这份|该文件|该报告|该文档|上面的|上述|上文|前文|刚才|之前|已有|现有|原文件|"
    r"原报告|原文档|它|此文件|此报告|this\s+(?:file|report|document)|"
    r"existing|previous|上面那个|刚才那个|"
    r"(?:把|将)(?:这个|这份|该|上面的?)?"
    r"(?:文件|报告|文档|word|docx)",
    re.IGNORECASE,
)
_FILE_OBJECT_RE = re.compile(
    r"文件|报告|文档|word|docx|pdf", re.IGNORECASE)
# 用户要求同时新生成 Word 等其它交付物时，不按纯转换截走。
_ALSO_GENERATE_RE = re.compile(
    r"(?:word|docx|文档).{0,12}(?:和|与|及|、|and|\+).{0,12}pdf|"
    r"pdf.{0,12}(?:和|与|及|、|and|\+).{0,12}(?:word|docx|文档)|"
    r"同时生成|一并生成|分别生成|生成.{0,8}(?:word|docx).{0,8}pdf",
    re.IGNORECASE,
)


def is_docx_to_pdf_conversion_request(instruction: str) -> bool:
    """判断是否为“把已有文件/报告转换成 PDF”的确定性转换请求。

    命中条件：提及 PDF + 转换/输出动词 + 指代已有文件/报告；
    普通“生成一份 PDF 报告”、“同时生成 Word 和 PDF”不命中，保留原生成路径。
    """
    text = str(instruction or "").strip()
    if not text or not _PDF_RE.search(text):
        return False
    if _ALSO_GENERATE_RE.search(text):
        return False
    if not _CONVERT_VERB_RE.search(text):
        return False
    if not _FILE_OBJECT_RE.search(text):
        return False
    return bool(_REFERENCE_RE.search(text))
