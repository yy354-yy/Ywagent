"""M0-SH-02 错误码契约测试（生成同步 / 信封 request_id / SYS-* 收敛）。

覆盖：
- `backend/shared/common/error_codes.py` 与 `contracts/schemas/errors.yaml` 逐项一致
  （生成文件不手改，`scripts/gen_error_codes.py --check` 同一口径）；
- 注册表：HTTP 码带状态，原因码（http: null，如 DIAG-1101）不能作为 HTTP 错误抛出；
- 信封固定四字段，`request_id` 取当前上下文（07 §1.3 / §8）；
- `OPS_ERRORS_YAML` 覆盖仍可用（联调/测试替换）；
- 活动代码中不再出现 SYS-*（统一为 COMMON-*）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from backend.shared.common import errors
from backend.shared.common.error_codes import ERROR_CODES
from backend.shared.common.logging import request_id_var

ROOT = Path(__file__).resolve().parent.parent
ERRORS_YAML = ROOT / "contracts" / "schemas" / "errors.yaml"
GENERATED = ROOT / "backend" / "shared" / "common" / "error_codes.py"


def _yaml_entries() -> dict[str, dict]:
    data = yaml.safe_load(ERRORS_YAML.read_text(encoding="utf-8"))
    return {
        code: {"name": spec["name"], "http": spec.get("http"), "message": spec["message"]}
        for code, spec in data["codes"].items()
    }


def test_generated_module_matches_yaml() -> None:
    assert ERROR_CODES == _yaml_entries()
    assert GENERATED.read_text(encoding="utf-8").startswith('"""错误码常量（由')
    assert "勿手改" in GENERATED.read_text(encoding="utf-8").splitlines()[0]


def test_registry_keeps_http_and_reason_codes_apart() -> None:
    registry = errors.load_registry()
    assert set(registry) == set(ERROR_CODES)
    assert registry["COMMON-0404"].http_status == 404
    assert registry["DIAG-1101"].http_status is None
    with pytest.raises(ValueError, match="只作原因码"):
        errors.ApiError("DIAG-1101")


def test_envelope_carries_request_id() -> None:
    token = request_id_var.set("req-m0sh02")
    try:
        env = errors.ApiError("COMMON-0422", details={"field": "x"}).envelope()
    finally:
        request_id_var.reset(token)
    assert env == {"code": "COMMON-0422", "message": "校验失败",
                   "details": {"field": "x"}, "request_id": "req-m0sh02"}


def test_errors_yaml_override(tmp_path: Path) -> None:
    custom = tmp_path / "errors.yaml"
    custom.write_text(
        "version: 1\ncodes:\n  TEST-1001: {http: 418, name: teapot, message: 自定义}\n",
        encoding="utf-8")
    errors.load_registry.cache_clear()
    try:
        import os

        os.environ["OPS_ERRORS_YAML"] = str(custom)
        assert set(errors.load_registry()) == {"TEST-1001"}
        assert errors.error_spec("TEST-1001").http_status == 418
    finally:
        import os

        os.environ.pop("OPS_ERRORS_YAML", None)
        errors.load_registry.cache_clear()
    assert "COMMON-0404" in errors.load_registry()


def test_no_sys_codes_left_in_active_code() -> None:
    pattern = re.compile(r"\bSYS-[0-9]{4}\b")
    offenders: list[str] = []
    for base in ("backend", "probe", "tests", "scripts"):
        for f in (ROOT / base).rglob("*.py"):
            if "__pycache__" in f.parts:
                continue
            if pattern.search(f.read_text(encoding="utf-8")):
                offenders.append(str(f.relative_to(ROOT)))
    assert offenders == []
