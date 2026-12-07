#!/usr/bin/env python3
"""错误码常量模块生成器（M0-SH-02）。

唯一来源 `contracts/schemas/errors.yaml` → 生成 `backend/shared/common/error_codes.py`
（dict 常量，避免运行期 YAML 解析与拼写漂移）。生成文件禁止手改。

    python scripts/gen_error_codes.py           # 重新生成
    python scripts/gen_error_codes.py --check   # 只校验（CI / run_local_checks）

回滚：删除 `error_codes.py` 并把 `errors.load_registry()` 恢复为直接读 YAML 即可；
本脚本纯离线，不触碰数据库。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
YAML_PATH = ROOT / "contracts" / "schemas" / "errors.yaml"
OUT_PATH = ROOT / "backend" / "shared" / "common" / "error_codes.py"

HEADER = '''"""错误码常量（由 contracts/schemas/errors.yaml 生成，勿手改）。

生成：python scripts/gen_error_codes.py
校验：python scripts/gen_error_codes.py --check（scripts/run_local_checks.py 已接入）
"""

from __future__ import annotations

from typing import Any
'''


def load_entries(path: Path = YAML_PATH) -> dict[str, dict[str, Any]]:
    """errors.yaml → {code: {name, http, message}}（按码排序，生成结果稳定）。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = {
        code: {
            "name": spec["name"],
            "http": spec.get("http"),
            "message": spec["message"],
        }
        for code, spec in data["codes"].items()
    }
    return dict(sorted(entries.items()))


def render(entries: dict[str, dict[str, Any]]) -> str:
    lines = HEADER.rstrip("\n").splitlines()
    lines += ["", "ERROR_CODES: dict[str, dict[str, Any]] = {"]
    for code, spec in entries.items():
        name = json.dumps(spec["name"], ensure_ascii=False)
        message = json.dumps(spec["message"], ensure_ascii=False)
        lines.append(
            f'    "{code}": {{"name": {name}, "http": {spec["http"]!r}, "message": {message}}},'
        )
    lines += ["}", "", '__all__ = ["ERROR_CODES"]', ""]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    entries = load_entries()
    text = render(entries)
    if "--check" in argv:
        current = OUT_PATH.read_text(encoding="utf-8") if OUT_PATH.exists() else ""
        if current != text:
            print(
                "[gen_error_codes] 生成文件与 errors.yaml 不一致："
                "运行 python scripts/gen_error_codes.py",
                file=sys.stderr,
            )
            return 1
        print(f"[gen_error_codes] 一致：{len(entries)} 个错误码在 {OUT_PATH.name}")
        return 0
    OUT_PATH.write_text(text, encoding="utf-8", newline="\n")
    print(f"[gen_error_codes] 已生成 {OUT_PATH.relative_to(ROOT)}：{len(entries)} 个错误码")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
