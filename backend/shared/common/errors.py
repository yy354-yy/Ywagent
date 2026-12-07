"""错误码注册表与 ApiError 异常族（README §4.6、07 §1.3/§8）。

唯一来源是仓库根 `contracts/schemas/errors.yaml`；`backend/shared/common/error_codes.py`
由 `scripts/gen_error_codes.py` 生成（M0-SH-02），运行期直接读常量，避免解析 YAML
和拼写漂移。未注册的码直接抛 ValueError，防止散落自造码。
信封固定 {code, message, details, request_id}。

`OPS_ERRORS_YAML` 仍可指向另一份 YAML（联调/测试替换用），此时按文件装载。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from backend.shared.common.logging import request_id_var

from .error_codes import ERROR_CODES


@dataclass(frozen=True)
class ErrorSpec:
    code: str
    name: str
    http_status: int | None  # None = 只作原因码，不作 HTTP 响应（如 DIAG-1101~1106）
    message: str


@lru_cache(maxsize=1)
def load_registry() -> dict[str, ErrorSpec]:
    override = os.environ.get("OPS_ERRORS_YAML")
    if override:
        data = yaml.safe_load(Path(override).read_text(encoding="utf-8"))
        items = data["codes"].items()
    else:
        items = ERROR_CODES.items()
    return {
        code: ErrorSpec(code, v["name"], v.get("http"), v["message"])
        for code, v in items
    }


def error_spec(code: str) -> ErrorSpec:
    reg = load_registry()
    if code not in reg:
        raise ValueError(f"错误码未注册（须登记 contracts/schemas/errors.yaml）: {code}")
    return reg[code]


def envelope(code: str, message: str | None = None, details: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = error_spec(code)
    return {
        "code": code,
        "message": message or spec.message,
        "details": details or {},
        "request_id": request_id_var.get(),
    }


class ApiError(Exception):
    """REST 统一错误信封异常。HTTP 状态取自注册表。"""

    def __init__(self, code: str, message: str | None = None, details: dict[str, Any] | None = None) -> None:
        spec = error_spec(code)
        if spec.http_status is None:
            raise ValueError(f"{code} 只作原因码，不能作为 HTTP 错误抛出")
        self.code = code
        self.message = message or spec.message
        self.details: dict[str, Any] = details or {}
        self.status_code = spec.http_status
        super().__init__(f"[{code}] {self.message}")

    def envelope(self) -> dict[str, Any]:
        return envelope(self.code, self.message, self.details)


class RevisionConflictError(ApiError):
    """CAS 更新影响 0 行（06 §1.1 R5）→ 409 COMMON-1409。"""

    def __init__(self, model: str, entity_id: Any, expected_revision: int) -> None:
        super().__init__(
            "COMMON-1409",
            details={"resource": model, "id": str(entity_id), "expected_revision": expected_revision},
        )


class NotCompletedError(ApiError):
    """骨架端点 501 占位。"""

    def __init__(self, resource: str = "") -> None:
        super().__init__("COMMON-0501", details={"resource": resource})
