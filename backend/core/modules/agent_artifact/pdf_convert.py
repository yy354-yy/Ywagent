"""Item73：确定性 docx → PDF 转换（后端直读 python-docx + reportlab 重建）。

用于“把这个文件/这个报告/这份报告转换成 PDF”这类转换请求，不经模型写长代码、
不修改沙箱/runner 输入，直接在 artifact service 层解析既有 docx 并生成 PDF。
保留正文/标题、表格与内嵌栅格图片；中文字体优先使用系统 CJK 字体（Windows
msyh/simhei、Linux Noto/WQY），缺失时回退 reportlab CID 字体。
"""

from __future__ import annotations

import io
import logging
import os
import re
import threading
from typing import Any
from xml.sax.saxutils import escape

logger = logging.getLogger(__name__)


class PdfConversionError(ValueError):
    """docx 无法转换为 PDF（对外返回结构化失败，不抛栈给用户）。"""


_FONT_LOCK = threading.Lock()
_FONT_CACHE: tuple[str, str] | None = None

_CJK_FONT_CANDIDATES: tuple[tuple[str, int | None], ...] = (
    (r"C:\Windows\Fonts\msyh.ttc", 0),
    (r"C:\Windows\Fonts\simhei.ttf", None),
    (r"C:\Windows\Fonts\simsun.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", 0),
)
_BOLD_FONT_CANDIDATES: tuple[tuple[str, int | None], ...] = (
    (r"C:\Windows\Fonts\msyhbd.ttc", 0),
    (r"C:\Windows\Fonts\simhei.ttf", None),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
)


def _register_candidate(name: str, path: str, subfont_index: int | None) -> bool:
    if not path or not os.path.exists(path):
        return False
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        if subfont_index is None:
            font = TTFont(name, path)
        else:
            font = TTFont(name, path, subfontIndex=subfont_index)
        pdfmetrics.registerFont(font)
        return True
    except Exception:  # noqa: BLE001 —— 某个字体不可用时换下一候选
        logger.debug("register pdf font failed path=%s", path, exc_info=True)
        return False


def resolve_pdf_fonts() -> tuple[str, str]:
    """返回 (regular_font_name, bold_font_name)，进程内缓存。"""
    global _FONT_CACHE
    if _FONT_CACHE is not None:
        return _FONT_CACHE
    with _FONT_LOCK:
        if _FONT_CACHE is not None:
            return _FONT_CACHE
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont

        env_font = os.environ.get("AGENT_CJK_FONT") or ""
        regular = ""
        if env_font:
            if _register_candidate("ArtifactCJK", env_font,
                                  0 if env_font.lower().endswith(".ttc") else None):
                regular = "ArtifactCJK"
        if not regular:
            for path, sub in _CJK_FONT_CANDIDATES:
                if _register_candidate("ArtifactCJK", path, sub):
                    regular = "ArtifactCJK"
                    break
        if not regular:
            try:
                pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
                regular = "STSong-Light"
            except Exception:  # noqa: BLE001
                logger.warning("no CJK font available for PDF conversion")
                regular = "Helvetica"

        bold = ""
        if regular == "ArtifactCJK":
            for path, sub in _BOLD_FONT_CANDIDATES:
                if _register_candidate("ArtifactCJK-Bold", path, sub):
                    bold = "ArtifactCJK-Bold"
                    break
        if not bold:
            bold = regular
        _FONT_CACHE = (regular, bold)
        return _FONT_CACHE


def _styles(font_regular: str, font_bold: str) -> dict[str, Any]:
    from reportlab.lib.colors import HexColor
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.styles import ParagraphStyle

    return {
        "body": ParagraphStyle(
            "ArtifactBody", fontName=font_regular, fontSize=10.5,
            leading=16, alignment=TA_LEFT, textColor=HexColor("#1F2937"),
            spaceAfter=4, wordWrap="CJK"),
        "title": ParagraphStyle(
            "ArtifactTitle", fontName=font_bold, fontSize=18,
            leading=24, alignment=TA_LEFT, textColor=HexColor("#111827"),
            spaceAfter=8, wordWrap="CJK"),
        "heading": ParagraphStyle(
            "ArtifactHeading", fontName=font_bold, fontSize=13.5,
            leading=19, alignment=TA_LEFT, textColor=HexColor("#111827"),
            spaceBefore=6, spaceAfter=4, wordWrap="CJK"),
        "cell": ParagraphStyle(
            "ArtifactCell", fontName=font_regular, fontSize=9,
            leading=12.5, alignment=TA_LEFT, textColor=HexColor("#1F2937"),
            wordWrap="CJK"),
        "cell_header": ParagraphStyle(
            "ArtifactCellHeader", fontName=font_bold, fontSize=9,
            leading=12.5, alignment=TA_LEFT, textColor=HexColor("#111827"),
            wordWrap="CJK"),
    }


def _plain_lines(text: str) -> str:
    cleaned = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return escape(cleaned).replace("\n", "<br/>")


def _paragraph_style_name(paragraph: Any) -> str:
    try:
        return str(paragraph.style.name or "")
    except Exception:  # noqa: BLE001
        return ""


def _is_heading(paragraph: Any) -> tuple[bool, bool]:
    style = _paragraph_style_name(paragraph)
    compact = style.replace(" ", "")
    if re.match(r"^(title|标题)$", compact, re.IGNORECASE):
        return True, True
    if re.match(r"^(heading|标题)\d", compact, re.IGNORECASE):
        return True, False
    return False, False


def _paragraph_images(paragraph: Any, document: Any) -> list[Any]:
    """提取段落中的内嵌栅格图片为 reportlab Image flowable。"""
    from docx.oxml.ns import qn
    from reportlab.lib.units import mm
    from reportlab.platypus import Image as RLImage

    result: list[Any] = []
    rel_ids: list[str] = []
    for blip in paragraph._p.iter(qn("a:blip")):
        rid = blip.get(qn("r:embed"))
        if rid:
            rel_ids.append(rid)
    vml_ns = "urn:schemas-microsoft-com:vml"
    r_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    for img in paragraph._p.iter(f"{{{vml_ns}}}imagedata"):
        rid = img.get(f"{{{r_ns}}}id")
        if rid:
            rel_ids.append(rid)
    seen: set[str] = set()
    for rid in rel_ids:
        if rid in seen:
            continue
        seen.add(rid)
        try:
            part = document.part.related_parts.get(rid)
        except Exception:  # noqa: BLE001
            part = None
        if part is None:
            continue
        blob = getattr(part, "blob", None)
        if not isinstance(blob, (bytes, bytearray)) or not blob:
            continue
        content_type = str(getattr(part, "content_type", "") or "").lower()
        if content_type and not content_type.startswith("image/"):
            continue
        try:
            from PIL import Image as PILImage

            with PILImage.open(io.BytesIO(bytes(blob))) as probe:
                width_px, height_px = probe.size
            if width_px <= 0 or height_px <= 0:
                continue
            max_width = 174 * mm
            max_height = 220 * mm
            scale = min(max_width / width_px, max_height / height_px)
            result.append(RLImage(
                io.BytesIO(bytes(blob)),
                width=width_px * scale, height=height_px * scale))
        except Exception:  # noqa: BLE001 —— 单张坏图跳过，不阻断整篇转换
            logger.debug("skip invalid embedded image rid=%s", rid, exc_info=True)
    return result


def _append_paragraph(story: list[Any], paragraph: Any, document: Any,
                      styles: dict[str, Any]) -> None:
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph as RLParagraph
    from reportlab.platypus import Spacer

    text = str(paragraph.text or "").strip()
    images = _paragraph_images(paragraph, document)
    if text:
        is_heading, is_title = _is_heading(paragraph)
        style = styles["title"] if is_title else (
            styles["heading"] if is_heading else styles["body"])
        try:
            story.append(RLParagraph(_plain_lines(text), style))
        except Exception:  # noqa: BLE001 —— 极端字符导致排版失败时降级纯文本
            story.append(RLParagraph(escape(text), style))
    if images:
        story.extend(images)
    elif not text and not images:
        story.append(Spacer(1, 2 * mm))


def _cell_text(cell: Any) -> str:
    parts = [str(p.text or "").strip() for p in getattr(cell, "paragraphs", [])]
    return "\n".join(part for part in parts if part)


def _collect_table_images(table: Any, document: Any) -> list[Any]:
    images: list[Any] = []
    for row in getattr(table, "rows", []):
        for cell in getattr(row, "cells", []):
            for paragraph in getattr(cell, "paragraphs", []):
                images.extend(_paragraph_images(paragraph, document))
    return images


def _append_table(story: list[Any], table: Any, document: Any,
                  styles: dict[str, Any]) -> None:
    from reportlab.lib import colors
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph as RLParagraph
    from reportlab.platypus import Spacer
    from reportlab.platypus import Table as RLTable
    from reportlab.platypus import TableStyle

    raw_rows = []
    for row in getattr(table, "rows", []):
        raw_rows.append([_cell_text(cell) for cell in getattr(row, "cells", [])])
    if not raw_rows:
        return
    col_count = max((len(row) for row in raw_rows), default=0)
    if col_count <= 0:
        return
    data: list[list[Any]] = []
    for row_index, row in enumerate(raw_rows):
        style = styles["cell_header"] if row_index == 0 else styles["cell"]
        cells = []
        for col in range(col_count):
            text = row[col] if col < len(row) else ""
            cells.append(RLParagraph(_plain_lines(text) if text else "", style))
        data.append(cells)
    available = 174 * mm
    col_width = available / col_count
    flowable = RLTable(
        data, colWidths=[col_width] * col_count,
        repeatRows=1 if len(data) > 1 else 0, hAlign="LEFT")
    flowable.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#B7C0CC")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(flowable)
    story.extend(_collect_table_images(table, document))
    story.append(Spacer(1, 2 * mm))


def convert_docx_to_pdf_bytes(data: bytes) -> bytes:
    """将 docx 字节转换为 PDF 字节（保留标题/正文/表格/内嵌图与中文）。"""
    if not data:
        raise PdfConversionError("empty docx")
    if len(data) > 20 * 1024 * 1024:
        raise PdfConversionError("docx too large")
    try:
        from docx import Document

        document = Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise PdfConversionError("invalid docx") from exc
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import (
            Paragraph as RLParagraph,
            SimpleDocTemplate,
        )

        regular, bold = resolve_pdf_fonts()
        styles = _styles(regular, bold)
        story: list[Any] = []
        for child in document.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1] if "}" in child.tag else child.tag
            if tag == "p":
                from docx.text.paragraph import Paragraph as DocxParagraph

                paragraph = DocxParagraph(child, document)
                _append_paragraph(story, paragraph, document, styles)
            elif tag == "tbl":
                from docx.table import Table as DocxTable

                table = DocxTable(child, document)
                _append_table(story, table, document, styles)
        if not story:
            story.append(RLParagraph("（文档为空）", styles["body"]))
        out = io.BytesIO()
        SimpleDocTemplate(
            out, pagesize=A4,
            leftMargin=18 * mm, rightMargin=18 * mm,
            topMargin=16 * mm, bottomMargin=16 * mm,
            title="artifact-docx-to-pdf",
        ).build(story)
        pdf = out.getvalue()
        if not pdf.startswith(b"%PDF-"):
            raise PdfConversionError("pdf generation failed")
        return pdf
    except PdfConversionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise PdfConversionError("pdf render failed") from exc
