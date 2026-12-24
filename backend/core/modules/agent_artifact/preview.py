"""生成文件的安全预览解析（Item72）。

- docx：按文档顺序解析正文段落/标题、表格与内嵌栅格图片，输出与前端
  ``WordReader.vue`` 的 Block 结构一致（heading/paragraph/table/image）。
- 图片：直接转 data URL；md/txt/csv：文本段落。
- pdf/xlsx/pptx 等：暂不解析，返回 ``previewable=false`` 由前端提示下载。
- 仅读取 OOXML ``word/document.xml``、``word/_rels/document.xml.rels`` 与
  ``word/media`` 本地栅格图；忽略外链、宏、HTML；拒绝 DOCTYPE/ENTITY，限制
  压缩成员大小、图片数量与体积，避免 zip bomb / 超大响应。
"""

from __future__ import annotations

import base64
import io
import posixpath
import re
import zipfile
from xml.etree import ElementTree as ET

MAX_DOCX_BYTES = 20 * 1024 * 1024
MAX_DOCX_XML_BYTES = 8 * 1024 * 1024
MAX_RELS_XML_BYTES = 2 * 1024 * 1024
MAX_BODY_CHILDREN = 10_000
MAX_IMAGES = 24
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 24 * 1024 * 1024
MAX_INLINE_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 200_000

IMAGE_MIME: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
}
TEXT_EXTENSIONS = {"md", "txt", "csv"}
KNOWN_UNSUPPORTED_EXTENSIONS = {"pdf", "xlsx", "pptx", "doc", "xls", "ppt"}


class PreviewParseError(ValueError):
    """文档结构无法安全解析（对外只返回通用提示）。"""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_elements(el: ET.Element, local_name: str) -> list[ET.Element]:
    return [child for child in el if _local(child.tag) == local_name]


def _descendants(el: ET.Element, local_name: str) -> list[ET.Element]:
    return [node for node in el.iter() if _local(node.tag) == local_name]


def _attr_local(el: ET.Element, local_name: str) -> str:
    for key, value in el.attrib.items():
        if _local(key) == local_name:
            return value or ""
    return ""


def _plain_text(el: ET.Element) -> str:
    return "".join(node.text or "" for node in _descendants(el, "t"))


def _data_url(data: bytes, mime: str) -> str:
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _emoji_safe_name(name: str) -> str:
    return str(name or "").strip()


def _read_member(zf: zipfile.ZipFile, name: str, limit: int) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.is_dir() or info.file_size > limit:
        raise PreviewParseError("zip member too large")
    with zf.open(info) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise PreviewParseError("zip member too large")
    return data


def _reject_doctype(data: bytes) -> None:
    if re.search(rb"<!DOCTYPE|<!ENTITY", data, re.IGNORECASE):
        raise PreviewParseError("xml doctype prohibited")


def _read_rels(zf: zipfile.ZipFile) -> dict[str, str]:
    raw = _read_member(zf, "word/_rels/document.xml.rels", MAX_RELS_XML_BYTES)
    if not raw:
        return {}
    _reject_doctype(raw)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}
    rels: dict[str, str] = {}
    for node in root.iter():
        if _local(node.tag) != "Relationship":
            continue
        rel_id = _attr_local(node, "Id")
        target = _attr_local(node, "Target").replace("\\", "/")
        rel_type = _attr_local(node, "Type")
        if not rel_id or not target or not rel_type.lower().endswith("/image"):
            continue
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("//"):
            continue
        if target.startswith("/"):
            media_path = posixpath.normpath(target.lstrip("/"))
        elif target.startswith("word/"):
            media_path = posixpath.normpath(target)
        else:
            media_path = posixpath.normpath(posixpath.join("word", target))
        if (not media_path.startswith("word/media/")
                or ".." in media_path.split("/")
                or not re.fullmatch(r"word/media/[^/]+", media_path)):
            continue
        rels[rel_id] = media_path
    return rels


def parse_docx_blocks(data: bytes) -> tuple[list[dict], bool]:
    """解析 docx 为前端 Block 列表；返回 (blocks, truncated)。"""
    if len(data) > MAX_DOCX_BYTES:
        raise PreviewParseError("docx too large")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            xml = _read_member(zf, "word/document.xml", MAX_DOCX_XML_BYTES)
            if xml is None:
                raise PreviewParseError("missing document.xml")
            _reject_doctype(xml)
            try:
                root = ET.fromstring(xml)
            except ET.ParseError as exc:
                raise PreviewParseError("invalid document.xml") from exc
            body = next(
                (node for node in root.iter() if _local(node.tag) == "body"),
                None,
            )
            if body is None:
                raise PreviewParseError("missing body")
            children = list(body)
            if len(children) > MAX_BODY_CHILDREN:
                raise PreviewParseError("too many body elements")
            rels = _read_rels(zf)
            image_cache: dict[str, dict[str, str]] = {}
            image_total = 0
            truncated = False

            def images_for(el: ET.Element) -> list[dict[str, str]]:
                nonlocal image_total, truncated
                refs: list[str] = []
                for node in _descendants(el, "blip"):
                    ref = _attr_local(node, "embed")
                    if ref:
                        refs.append(ref)
                for node in _descendants(el, "imagedata"):
                    ref = _attr_local(node, "id")
                    if ref:
                        refs.append(ref)
                found: list[dict[str, str]] = []
                for ref in refs:
                    known = image_cache.get(ref)
                    if known is not None:
                        found.append(known)
                        continue
                    if len(image_cache) >= MAX_IMAGES:
                        truncated = True
                        break
                    media_path = rels.get(ref)
                    if not media_path:
                        continue
                    ext = media_path.rsplit(".", 1)[-1].lower() if "." in media_path else ""
                    mime = IMAGE_MIME.get(ext)
                    if not mime:
                        continue
                    try:
                        info = zf.getinfo(media_path)
                    except KeyError:
                        continue
                    if (info.is_dir() or info.file_size > MAX_IMAGE_BYTES
                            or image_total + info.file_size > MAX_TOTAL_IMAGE_BYTES):
                        truncated = True
                        continue
                    with zf.open(info) as stream:
                        raw = stream.read(MAX_IMAGE_BYTES + 1)
                    if len(raw) > MAX_IMAGE_BYTES or image_total + len(raw) > MAX_TOTAL_IMAGE_BYTES:
                        truncated = True
                        continue
                    image_total += len(raw)
                    doc_pr = next(
                        (node for node in el.iter() if _local(node.tag) == "docPr"),
                        None,
                    )
                    alt = "文档内嵌图片"
                    if doc_pr is not None:
                        for attr in ("descr", "title", "name"):
                            value = _attr_local(doc_pr, attr).strip()
                            if value:
                                alt = value
                                break
                    block = {
                        "type": "image",
                        "src": _data_url(raw, mime),
                        "alt": alt,
                    }
                    image_cache[ref] = block
                    found.append(block)
                return found

            result: list[dict] = []
            for el in children:
                local_name = _local(el.tag)
                if local_name == "tbl":
                    rows: list[list[str]] = []
                    for row in _child_elements(el, "tr"):
                        cells: list[str] = []
                        for cell in _child_elements(row, "tc"):
                            paragraphs = _child_elements(cell, "p")
                            cells.append("\n".join(_plain_text(p) for p in paragraphs))
                        rows.append(cells)
                    if rows:
                        result.append({"type": "table", "rows": rows})
                    result.extend(images_for(el))
                elif local_name == "p":
                    style_nodes = _descendants(el, "pStyle")
                    style = _attr_local(style_nodes[0], "val") if style_nodes else ""
                    text = _plain_text(el)
                    if text:
                        kind = (
                            "heading"
                            if re.match(r"^(heading|title|标题|[1-6]$)", style, re.IGNORECASE)
                            else "paragraph"
                        )
                        result.append({"type": kind, "text": text})
                    result.extend(images_for(el))
            return result, truncated
    except zipfile.BadZipFile as exc:
        raise PreviewParseError("invalid docx zip") from exc


def _normalize_extension(filename: str, extension: str, content_type: str) -> str:
    ext = str(extension or "").lower().strip().lstrip(".")
    if not ext:
        name = _emoji_safe_name(filename)
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext:
        return ext
    ctype = str(content_type or "").lower()
    if "wordprocessingml" in ctype:
        return "docx"
    for key, mime in IMAGE_MIME.items():
        if ctype == mime:
            return key
    if ctype.startswith("text/"):
        return "txt"
    return ""


def build_artifact_preview(
    *, filename: str, extension: str, content_type: str, data: bytes,
) -> dict:
    """按文件类型返回安全预览载荷（不访问网络、不返回公开链接）。"""
    ext = _normalize_extension(filename, extension, content_type)
    size = len(data)
    base = {
        "filename": filename,
        "extension": f".{ext}" if ext else "",
        "content_type": content_type,
        "size": size,
        "preview_type": "unsupported",
        "previewable": False,
        "blocks": [],
        "truncated": False,
        "message": "",
    }
    if ext == "docx":
        base["preview_type"] = "docx"
        try:
            blocks, truncated = parse_docx_blocks(data)
        except PreviewParseError:
            base["message"] = "文档解析失败，请下载查看"
            return base
        except Exception:  # noqa: BLE001 —— 解析异常统一降级为下载提示
            base["message"] = "文档解析失败，请下载查看"
            return base
        if not blocks:
            base["message"] = "文档暂无可预览内容，请下载查看"
            return base
        base.update(previewable=True, blocks=blocks, truncated=truncated)
        return base

    mime = IMAGE_MIME.get(ext)
    if mime or str(content_type or "").lower() in IMAGE_MIME.values():
        base["preview_type"] = "image"
        if not mime:
            mime = str(content_type).lower()
            base["extension"] = "." + mime.split("/", 1)[-1].replace("jpeg", "jpg")
        if size > MAX_INLINE_IMAGE_BYTES:
            base["message"] = "图片较大，暂不支持在线预览，请下载查看"
            return base
        base.update(
            previewable=True,
            blocks=[{"type": "image", "src": _data_url(data, mime),
                     "alt": _emoji_safe_name(filename) or "图片"}],
        )
        return base

    if ext in TEXT_EXTENSIONS:
        base["preview_type"] = "text"
        text = data.decode("utf-8-sig", errors="replace")
        truncated = len(text) > MAX_TEXT_CHARS
        if truncated:
            text = text[:MAX_TEXT_CHARS]
        blocks = []
        if text:
            blocks.append({"type": "paragraph", "text": text})
        base.update(
            previewable=True,
            blocks=blocks,
            truncated=truncated,
            message="" if blocks else "文件内容为空，请下载查看",
        )
        return base

    if ext in KNOWN_UNSUPPORTED_EXTENSIONS:
        base["preview_type"] = ext
        base["message"] = "该格式暂不支持在线预览，请下载查看"
        return base

    base["message"] = "该文件暂不支持在线预览，请下载查看"
    return base
