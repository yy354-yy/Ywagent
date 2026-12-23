"""受控 Python 文件生成执行器（Item68）。

独立子进程执行模型生成的 Python 脚本，产物收集后由 Service 写入 MinIO/DB。
本包不依赖数据库、API 或模型网关，可独立单测；agent 王国不得直接 import，
经 shared/contracts 的 artifact 契约与 bootstrap 绑定访问。
"""

from __future__ import annotations

from .collector import (
    ALLOWED_EXTENSIONS,
    ArtifactCollectionError,
    ArtifactData,
    ArtifactLimits,
    collect_artifacts,
    content_type_for,
)
from .runner import (
    DEFAULT_TIMEOUT_S,
    MAX_TIMEOUT_S,
    ExecutionResult,
    SandboxError,
    SandboxRunner,
    SandboxSettings,
    build_sandbox_env,
    get_default_runner,
    run_python_script,
)

__all__ = [
    "ALLOWED_EXTENSIONS",
    "ArtifactCollectionError",
    "ArtifactData",
    "ArtifactLimits",
    "DEFAULT_TIMEOUT_S",
    "MAX_TIMEOUT_S",
    "ExecutionResult",
    "SandboxError",
    "SandboxRunner",
    "SandboxSettings",
    "build_sandbox_env",
    "collect_artifacts",
    "content_type_for",
    "get_default_runner",
    "run_python_script",
]
