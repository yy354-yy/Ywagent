"""产物收集与白名单校验（Item68）。

只收集任务工作目录内、非内部目录、非符号链接、扩展名在白名单内的普通文件；
父进程验收产物：拒绝 symlink/reparse/硬链接/特殊文件，校验 OOXML zip 成员、
图片像素、PDF 头与文本 UTF-8；再校验单文件/总量/数量上限并计算 SHA-256。
"""

from __future__ import annotations

import hashlib
import io
import logging
import mimetypes
import os
import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# 产物白名单（WIP 契约 + 架构/审计要求的 jpeg）：docx/pptx/xlsx/csv/pdf/png/jpg/jpeg/md/txt
ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".docx", ".pptx", ".xlsx", ".csv", ".pdf",
    ".png", ".jpg", ".jpeg", ".md", ".txt",
)

_CONTENT_TYPES: dict[str, str] = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv; charset=utf-8",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

_INTERNAL_DIRS = frozenset({".runner", ".tmp", "__pycache__"})
_OOXML_EXTS = frozenset({".docx", ".pptx", ".xlsx"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg"})
_TEXT_EXTS = frozenset({".csv", ".md", ".txt"})

# 默认上限（可由环境变量覆盖；环境变量解析失败/越界时回退默认值）
DEFAULT_MAX_FILES = 20
DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024       # 20 MB
DEFAULT_MAX_TOTAL_BYTES = 50 * 1024 * 1024      # 50 MB
MAX_FILES_HARD = 100
MAX_FILE_BYTES_HARD = 200 * 1024 * 1024
MAX_TOTAL_BYTES_HARD = 500 * 1024 * 1024

# 内容验收上限
MAX_ZIP_MEMBERS = 500
MAX_ZIP_MEMBER_UNCOMPRESSED = 20 * 1024 * 1024
MAX_ZIP_TOTAL_UNCOMPRESSED = 200 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 100
MAX_IMAGE_PIXELS = 25_000_000
_WINDOWS_RESERVED_RE = re.compile(
    r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.IGNORECASE)
_WINDOWS_BAD_CHARS = frozenset('<>:"/\\|?*')


class ArtifactCollectionError(ValueError):
    """产物校验失败（路径越界/超限/非法文件）。"""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


@dataclass(frozen=True)
class ArtifactData:
    filename: str
    extension: str
    content_type: str
    size: int
    sha256: str
    data: bytes


@dataclass(frozen=True)
class ArtifactLimits:
    max_files: int = DEFAULT_MAX_FILES
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES

    @classmethod
    def from_env(cls) -> "ArtifactLimits":
        def _int(name: str, default: int, hard: int) -> int:
            raw = os.environ.get(name)
            if not raw:
                return default
            try:
                value = int(raw)
            except (TypeError, ValueError):
                return default
            if value <= 0:
                return default
            return min(value, hard)

        return cls(
            max_files=_int("OPS_AGENT_ARTIFACT_MAX_FILES", DEFAULT_MAX_FILES, MAX_FILES_HARD),
            max_file_bytes=_int(
                "OPS_AGENT_ARTIFACT_MAX_FILE_BYTES", DEFAULT_MAX_FILE_BYTES,
                MAX_FILE_BYTES_HARD),
            max_total_bytes=_int(
                "OPS_AGENT_ARTIFACT_MAX_TOTAL_BYTES", DEFAULT_MAX_TOTAL_BYTES,
                MAX_TOTAL_BYTES_HARD),
        )


def content_type_for(extension: str) -> str:
    ext = extension.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ArtifactCollectionError("extension_not_allowed", ext)
    return _CONTENT_TYPES.get(ext) or mimetypes.guess_type(f"x{ext}")[0] \
        or "application/octet-stream"


def _is_link_or_reparse(path: str) -> bool:
    """symlink 或 Windows reparse point/junction。"""
    try:
        if os.path.islink(path):
            return True
        st = os.lstat(path)
    except OSError:
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    # FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    return bool(attrs and (attrs & 0x400))


def _safe_filename(name: str) -> str:
    """只允许单层安全文件名；NFC、拒绝保留名/尾点空格/Windows 非法字符。"""
    if not isinstance(name, str):
        raise ArtifactCollectionError("invalid_filename", str(name)[:120])
    normalized = unicodedata.normalize("NFC", name)
    base = os.path.basename(normalized)
    if not base or base in (".", "..") or base != normalized:
        raise ArtifactCollectionError("invalid_filename", name[:120])
    if len(base) > 255 or any(ord(ch) < 32 or ord(ch) == 127 for ch in base):
        raise ArtifactCollectionError("invalid_filename", name[:120])
    if any(ch in _WINDOWS_BAD_CHARS for ch in base):
        raise ArtifactCollectionError("invalid_filename", name[:120])
    if base.endswith((" ", ".")):
        raise ArtifactCollectionError("invalid_filename", name[:120])
    if _WINDOWS_RESERVED_RE.match(base):
        raise ArtifactCollectionError("reserved_filename", name[:120])
    return base


def _validate_ooxml(data: bytes, filename: str) -> None:
    """OOXML 预检：合法 Zip、成员路径安全、无宏/OLE/嵌入/外部关系、限解压。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ArtifactCollectionError("invalid_ooxml", filename)
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise ArtifactCollectionError(
                "ooxml_too_many_members", f"{filename}: {len(infos)}")
        total = 0
        for info in infos:
            raw_name = info.filename or ""
            lower = raw_name.lower()
            norm = raw_name.replace("\\", "/")
            if norm.startswith("/") or re.match(r"^[a-zA-Z]:", norm):
                raise ArtifactCollectionError("ooxml_path_escape", raw_name[:120])
            parts = [part for part in norm.split("/") if part not in ("", ".")]
            if any(part == ".." for part in parts):
                raise ArtifactCollectionError("ooxml_path_escape", raw_name[:120])
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ArtifactCollectionError("ooxml_symlink_member", raw_name[:120])
            if any(
                part == "vbaproject.bin"
                or part.startswith("oleobject")
                or part in ("embeddings", "activex")
                for part in (p.lower() for p in parts)
            ) or "vbaproject.bin" in lower:
                raise ArtifactCollectionError("ooxml_macro_or_ole", raw_name[:120])
            if info.is_dir():
                continue
            size = int(info.file_size or 0)
            compressed = int(info.compress_size or 0)
            if size > MAX_ZIP_MEMBER_UNCOMPRESSED:
                raise ArtifactCollectionError(
                    "ooxml_member_too_large", f"{raw_name[:80]}: {size}")
            total += size
            if total > MAX_ZIP_TOTAL_UNCOMPRESSED:
                raise ArtifactCollectionError("ooxml_too_large", filename)
            if size > 1_000_000 and (
                compressed <= 0
                or size / max(compressed, 1) > MAX_ZIP_COMPRESSION_RATIO
            ):
                raise ArtifactCollectionError(
                    "ooxml_compression_ratio", f"{raw_name[:80]}")
            if lower.endswith(".rels") and size <= 2 * 1024 * 1024:
                try:
                    rel_data = archive.read(info)
                except Exception:  # noqa: BLE001
                    raise ArtifactCollectionError("invalid_ooxml", raw_name[:120])
                if (b'TargetMode="External"' in rel_data
                        or b"TargetMode='External'" in rel_data):
                    raise ArtifactCollectionError(
                        "ooxml_external_relationship", raw_name[:120])


def _validate_image(data: bytes, ext: str, filename: str) -> None:
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 —— Pillow 缺失时拒绝图片而非跳过验收
        raise ArtifactCollectionError("image_validator_unavailable", filename)
    expected = "PNG" if ext == ".png" else "JPEG"
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != expected:
                raise ArtifactCollectionError("invalid_image_format", filename)
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise ArtifactCollectionError(
                    "image_too_large", f"{filename}: {width}x{height}")
            image.verify()
    except ArtifactCollectionError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 含 DecompressionBombError/UnidentifiedImageError
        raise ArtifactCollectionError(
            "invalid_image", f"{filename}: {type(exc).__name__}")


def _validate_text(data: bytes, filename: str) -> None:
    if b"\x00" in data:
        raise ArtifactCollectionError("text_nul", filename)
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ArtifactCollectionError("invalid_utf8", filename)


def _validate_content(data: bytes, ext: str, filename: str) -> None:
    if not data:
        raise ArtifactCollectionError("empty_file", filename)
    if ext in _OOXML_EXTS:
        _validate_ooxml(data, filename)
    elif ext == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise ArtifactCollectionError("invalid_pdf", filename)
    elif ext in _IMAGE_EXTS:
        _validate_image(data, ext, filename)
    elif ext in _TEXT_EXTS:
        _validate_text(data, filename)


def collect_artifacts(
    workdir: str, limits: ArtifactLimits | None = None, *,
    internal_prefix: str | None = None,
) -> list[ArtifactData]:
    """收集工作目录中符合白名单的产物，超过上限/非法内容抛 ArtifactCollectionError。

    安全口径：
    - 工作目录本身不能是 symlink/reparse；
    - 不跟随符号链接/目录链接；拒绝 hardlink(nlink>1)、设备、管道等特殊文件；
    - 解析后真实路径必须仍在工作目录内；
    - 跳过 .runner/.tmp/__pycache__ 等内部目录与非白名单扩展名；
    - 先 lstat 再读，单文件/总量/数量任一超限拒绝整批（不部分上传）；
    - 父进程验收 OOXML/PDF/图片/文本魔数与结构。
    """
    cfg = limits or ArtifactLimits.from_env()
    if _is_link_or_reparse(workdir):
        raise ArtifactCollectionError("workdir_invalid", str(workdir))
    root_real = os.path.realpath(workdir)
    if not os.path.isdir(root_real):
        raise ArtifactCollectionError("workdir_missing", str(workdir))

    candidates: list[tuple[str, str, os.stat_result]] = []
    for current, dirnames, filenames in os.walk(root_real, followlinks=False):
        # 剪枝内部目录与符号链接/重解析目录
        kept_dirs: list[str] = []
        for dirname in dirnames:
            full = os.path.join(current, dirname)
            if dirname in _INTERNAL_DIRS or dirname.startswith("."):
                continue
            if _is_link_or_reparse(full):
                logger.warning("skip symlink/reparse dir in artifact workdir: %s", full)
                continue
            kept_dirs.append(dirname)
        dirnames[:] = sorted(kept_dirs)
        for filename in sorted(filenames):
            full = os.path.join(current, filename)
            if _is_link_or_reparse(full):
                continue
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                raise ArtifactCollectionError("invalid_file_type", filename[:120])
            if st.st_nlink > 1:
                raise ArtifactCollectionError("hardlink_not_allowed", filename[:120])
            ext = os.path.splitext(filename)[1].lower()
            if ext not in ALLOWED_EXTENSIONS:
                continue
            real = os.path.realpath(full)
            if os.path.commonpath([root_real, real]) != root_real:
                raise ArtifactCollectionError("path_escape", filename[:120])
            rel = os.path.relpath(full, root_real)
            parts = rel.split(os.sep)
            if any(part in _INTERNAL_DIRS or part.startswith(".") for part in parts):
                continue
            if internal_prefix and rel.startswith(internal_prefix):
                continue
            safe_name = _safe_filename(filename)
            candidates.append((safe_name, full, st))

    if len(candidates) > cfg.max_files:
        raise ArtifactCollectionError(
            "too_many_files", f"{len(candidates)} > {cfg.max_files}")

    total = 0
    for filename, _full, st in candidates:
        if st.st_size > cfg.max_file_bytes:
            raise ArtifactCollectionError(
                "file_too_large", f"{filename}: {st.st_size} > {cfg.max_file_bytes}")
        total += st.st_size
        if total > cfg.max_total_bytes:
            raise ArtifactCollectionError(
                "total_too_large", f"{total} > {cfg.max_total_bytes}")

    artifacts: list[ArtifactData] = []
    seen_names: set[str] = set()
    for filename, full, _st in sorted(candidates, key=lambda item: item[0]):
        if filename in seen_names:
            raise ArtifactCollectionError("duplicate_filename", filename)
        seen_names.add(filename)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(full, flags)
        except OSError:
            raise ArtifactCollectionError("file_unreadable", filename[:120])
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode):
                raise ArtifactCollectionError("invalid_file_type", filename[:120])
            if fst.st_nlink > 1:
                raise ArtifactCollectionError("hardlink_not_allowed", filename[:120])
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                data = handle.read(cfg.max_file_bytes + 1)
        finally:
            if fd >= 0:
                os.close(fd)
        if len(data) > cfg.max_file_bytes:
            raise ArtifactCollectionError(
                "file_too_large", f"{filename}: > {cfg.max_file_bytes}")
        ext = os.path.splitext(filename)[1].lower()
        _validate_content(data, ext, filename)
        artifacts.append(ArtifactData(
            filename=filename,
            extension=ext,
            content_type=content_type_for(ext),
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            data=data,
        ))
    return artifacts
