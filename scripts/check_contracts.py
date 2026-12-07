#!/usr/bin/env python3
"""契约检查（M0-CI-04）。退出码非 0 表示违规。

检查项：
1. 错误码字面量注册：扫描 backend/**.py 中的错误码（``[A-Z]{2,8}-[0-9]{4}``），
   全部必须在 contracts/schemas/errors.yaml 注册。形如 INC-20261130-000143 的
   业务编号（码后还有数字）不计入。07 §7/§8 文档冻结样例无样例文件，跳过。
2. 诊断规则双 Schema：diagnostic-rule.schema.json 与 diagnostic-rule.draft.schema.json
   均可 json.load 且为合法 JSON Schema 对象；draft 顶层 required 只允许含 code
   （07 §7 v1.4 口径：半成品草稿可保存）。

运行：python scripts/check_contracts.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
ERRORS_YAML = ROOT / "contracts" / "schemas" / "errors.yaml"
SCHEMAS = ROOT / "contracts" / "schemas"

ERROR_CODE_RE = re.compile(r"\b([A-Z]{2,8}-[0-9]{4})(?![0-9])")

# 07 章引用的冻结 Schema 样例（文档内嵌，无独立样例文件）：当前跳过实物校验。
DOC_FROZEN_SAMPLES: list[str] = []


def load_registered_codes(path: Path = ERRORS_YAML) -> set[str]:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return set(data["codes"].keys())


GENERATED_ERROR_MODULE = Path("shared") / "common" / "error_codes.py"


def scan_error_code_literals(root: Path = BACKEND) -> dict[str, list[str]]:
    """返回 {错误码: [出现文件相对路径]}（backend/**.py 全量文本扫描）。

    跳过生成文件 `shared/common/error_codes.py`：它是 errors.yaml 的镜像，
    计入会掩盖"业务代码自造码"这一检查目标。
    """
    found: dict[str, list[str]] = {}
    for f in sorted(root.rglob("*.py")):
        if "__pycache__" in f.parts:
            continue
        rel = str(f.relative_to(root))
        if Path(rel) == GENERATED_ERROR_MODULE:
            continue
        for m in ERROR_CODE_RE.finditer(f.read_text(encoding="utf-8")):
            found.setdefault(m.group(1), []).append(rel)
    return found


def check_error_codes() -> list[str]:
    registered = load_registered_codes()
    violations: list[str] = []
    for code, files in scan_error_code_literals().items():
        if code not in registered:
            uniq = ", ".join(sorted(set(files)))
            violations.append(f"错误码未注册（errors.yaml）: {code}（出现于 {uniq}）")
    return violations


def check_schemas() -> list[str]:
    violations: list[str] = []
    for name in ("diagnostic-rule.schema.json", "diagnostic-rule.draft.schema.json"):
        p = SCHEMAS / name
        try:
            schema = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            violations.append(f"Schema 无法加载/非法 JSON: {name}: {exc}")
            continue
        if not isinstance(schema, dict) or schema.get("type") != "object":
            violations.append(f"Schema 结构异常（应为 object 类型 JSON Schema）: {name}")
    # draft 顶层 required 只允许含 code（07 §7 v1.4 口径）
    draft = SCHEMAS / "diagnostic-rule.draft.schema.json"
    if draft.is_file():
        try:
            required = json.loads(draft.read_text(encoding="utf-8")).get("required", [])
            if isinstance(required, list) and set(required) - {"code"}:
                violations.append(
                    f"draft Schema 顶层 required 超出 v1.4 口径（只允许 code）: {required}"
                )
        except (OSError, json.JSONDecodeError):
            pass  # 加载失败已在上面报告
    return violations


def check_module_cross_imports() -> list[str]:
    """modules 横向依赖近似检查（import-linter contract ⑤）：
    跨模块 import 只允许 `from backend.core.modules.Y.service import ...`。
    """
    modules_dir = BACKEND / "core" / "modules"
    if not modules_dir.is_dir():
        return []
    pattern = re.compile(
        r"^\s*(?:from|import)\s+backend\.core\.modules\.(\w+)([\w.]*)", re.MULTILINE
    )
    violations: list[str] = []
    for f in sorted(modules_dir.rglob("*.py")):
        if "__pycache__" in f.parts:
            continue
        current = f.relative_to(modules_dir).parts[0]
        rel = str(f.relative_to(BACKEND))
        for m in pattern.finditer(f.read_text(encoding="utf-8")):
            target, rest = m.group(1), m.group(2)
            if target == current:
                continue  # 同模块内部
            if rest == ".service":  # 仅允许 import 对方 service 模块本体
                continue
            violations.append(
                f"modules 横向依赖违规（只许 from backend.core.modules.{target}.service import ...）: "
                f"{rel}: {m.group(0).strip()!r}"
            )
    return violations


def check_generated_error_codes() -> list[str]:
    """生成文件与 errors.yaml 同步（M0-SH-02）：不一致须重跑 gen_error_codes.py。"""
    import importlib.util

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from backend.shared.common.error_codes import ERROR_CODES

    spec = importlib.util.spec_from_file_location(
        "gen_error_codes", ROOT / "scripts" / "gen_error_codes.py")
    if spec is None or spec.loader is None:  # pragma: no cover - 文件缺失
        return ["缺少 scripts/gen_error_codes.py"]
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    generated = module.load_entries()
    if generated != ERROR_CODES:
        return ["error_codes.py 与 errors.yaml 不一致：运行 python scripts/gen_error_codes.py"]
    return []


def main() -> int:
    violations = (check_error_codes() + check_schemas() + check_module_cross_imports()
                  + check_generated_error_codes())
    if violations:
        print(f"[check_contracts] 发现 {len(violations)} 项违规：")
        for v in violations:
            print(f"  - {v}")
        return 1
    codes = len(scan_error_code_literals())
    print(f"[check_contracts] 通过：错误码字面量 {codes} 种全部已注册；error_codes.py 与 "
          f"errors.yaml 同步；双 Schema 合法；"
          f"modules 横向依赖合规；文档冻结样例 {len(DOC_FROZEN_SAMPLES)} 项（跳过实物校验）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
