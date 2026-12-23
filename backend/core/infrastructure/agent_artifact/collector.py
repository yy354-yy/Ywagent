"""产物收集与白名单校验（Item68）。

只收集任务工作目录内、非内部目录、非符号链接、扩展名在白名单内的普通文件；
校验单文件大小/总大小/数量上限后读入内存并计算 SHA-256。
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# 产物白名单（冻结契约）：docx/pptx/xlsx/csv/pdf/png/jpg/md/txt
ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".docx", ".pptx", ".xlsx", ".csv", ".pdf",
    ".png", ".jpg", ".md", ".txt",
)

_CONTENT_TYPES: dict[str, str] = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv; charset=utf-8",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

_INTERNAL_DIRS = frozenset({".runner", ".tmp", "__pycache__"})

# 默认上限（可由环境变量覆盖；环境变量解析失败/越界时回退默认值）
DEFAULT_MAX_FILES = 20
DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024       # 20 MB
DEFAULT_MAX_TOTAL_BYTES = 50 * 1024 * 1024      # 50 MB
MAX_FILES_HARD = 100
MAX_FILE_BYTES_HARD = 200 * 1024 * 1024
MAX_TOTAL_BYTES_HARD = 500 * 1024 * 1024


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


def _safe_filename(name: str) -> str:
    """只允许单层安全文件名（不含路径分隔符/控制字符/..）。"""
    base = os.path.basename(name)
    if not base or base in (".", "..") or base != name:
        raise ArtifactCollectionError("invalid_filename", name[:120])
    if len(base) > 180 or any(ord(ch) < 32 or ord(ch) == 127 for ch in base):
        raise ArtifactCollectionError("invalid_filename", name[:120])
    if "/" in base or "\\" in base:
        raise ArtifactCollectionError("invalid_filename", name[:120])
    return base


def collect_artifacts(
    workdir: str, limits: ArtifactLimits | None = None, *,
    internal_prefix: str | None = None,
) -> list[ArtifactData]:
    """收集工作目录中符合白名单的产物，超过上限抛 ArtifactCollectionError。

    安全口径：
    - 不跟随符号链接/目录链接；解析后真实路径必须仍在工作目录内；
    - 跳过 .runner/.tmp/__pycache__ 等内部目录与非白名单扩展名；
    - 先 stat 再读，单文件/总量/数量任一超限拒绝整批（不部分上传）。
    """
    cfg = limits or ArtifactLimits.from_env()
    root_real = os.path.realpath(workdir)
    if not os.path.isdir(root_real):
        raise ArtifactCollectionError("workdir_missing", str(workdir))

    candidates: list[tuple[str, str, os.stat_result]] = []
    for current, dirnames, filenames in os.walk(root_real, followlinks=False):
        # 剪枝内部目录与符号链接目录
        kept_dirs: list[str] = []
        for dirname in dirnames:
            full = os.path.join(current, dirname)
            if dirname in _INTERNAL_DIRS or dirname.startswith("."):
                continue
            if os.path.islink(full):
                logger.warning("skip symlink dir in artifact workdir: %s", full)
                continue
            kept_dirs.append(dirname)
        dirnames[:] = sorted(kept_dirs)
        for filename in sorted(filenames):
            full = os.path.join(current, filename)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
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
            try:
                st = os.stat(full)
            except OSError:
                continue
            _safe_filename(filename)
            candidates.append((filename, full, st))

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
        with open(full, "rb") as handle:
            data = handle.read(cfg.max_file_bytes + 1)
        if len(data) > cfg.max_file_bytes:
            raise ArtifactCollectionError(
                "file_too_large", f"{filename}: > {cfg.max_file_bytes}")
        ext = os.path.splitext(filename)[1].lower()
        artifacts.append(ArtifactData(
            filename=filename,
            extension=ext,
            content_type=content_type_for(ext),
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            data=data,
        ))
    return artifacts
